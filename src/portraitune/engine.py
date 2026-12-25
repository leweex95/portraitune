"""Bounded execution orchestration with durable task checkpoints."""

import hashlib
import json
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .artifacts import ArtifactStore
from .config import Settings, ensure_private_root
from .database import Database
from .execution_store import (
    CacheBusy,
    ExecutionBudgetError,
    ExecutionBusy,
    ExecutionStore,
)
from .images import (
    CredentialPreservationError,
    ImageValidationError,
    has_content_credentials,
    sanitize_image,
)
from .providers import providers
from .providers.http import ProviderError


class ExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    operation: str
    provider: str
    model: str = Field(min_length=1, max_length=200)
    artifact_ids: list[str] = Field(min_length=1, max_length=20)
    prompt: str = Field(min_length=1, max_length=20000)
    prompt_version: str = Field(min_length=1, max_length=100)
    parameters: dict = Field(default_factory=dict)
    independent: bool = False
    max_inferences: int = Field(ge=1, le=20)
    max_generations: int = Field(ge=0, le=20)
    max_cost_usd: Decimal = Field(ge=0)
    request_cost_reserve_usd: Decimal = Field(ge=0)

    @field_validator("operation")
    @classmethod
    def valid_operation(cls, value: str) -> str:
        if value not in {"analyze", "edit"}:
            raise ValueError("operation must be analyze or edit")
        return value

    @field_validator("provider")
    @classmethod
    def valid_provider(cls, value: str) -> str:
        if value not in {"openai", "gemini"}:
            raise ValueError("provider must be openai or gemini")
        return value

    @field_validator("parameters")
    @classmethod
    def no_ignored_parameters(cls, value: dict) -> dict:
        if value:
            raise ValueError("provider parameters are not implemented; refusing to ignore them")
        return value


class PaidInferenceBlocked(RuntimeError):
    pass


class ExecutionFailure(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(f"execution stopped ({code})")


class ExecutionEngine:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.root = ensure_private_root(settings)
        self.database = Database(self.root / "state.sqlite3")
        self.artifacts = ArtifactStore(self.root, self.database, settings.retention_days)
        self.store = ExecutionStore(self.database)
        self.provider_map = providers(settings)

    def execute(
        self,
        request: ExecutionRequest,
        *,
        allow_private_inputs: bool = False,
        provenance_input_ids: list[str] | None = None,
    ) -> tuple[str, str]:
        self._validate_budget(request)
        cache_keys = []
        for artifact_id in request.artifact_ids:
            artifact = self.artifacts.get(artifact_id)
            allowed = artifact.kind == "original" or (
                allow_private_inputs and artifact.kind in {"analysis", "derived"}
            )
            if not allowed:
                raise ValueError("executions require immutable original artifacts")
            cache_keys.append(self._cache_key(request, artifact.sha256))
        input_ids = sorted(set(provenance_input_ids or []))
        for artifact_id in input_ids:
            self.artifacts.get(artifact_id)
        execution_id = self.store.create(request, cache_keys, input_ids)
        status = self._run(execution_id)
        return execution_id, status

    def resume(self, execution_id: str) -> str:
        return self._run(execution_id)

    def _run(self, execution_id: str) -> str:
        self.store.start(
            execution_id, self.settings.max_concurrency,
            int(self.settings.timeout_seconds) * 2 + 60,
        )
        execution = self.store.get(execution_id)
        failure: str | None = None
        try:
            for task in self.store.tasks(execution_id):
                if task["state"] != "pending":
                    continue
                claimed = False
                try:
                    outcome, cached = self.store.claim_task(task["task_id"])
                    if outcome == "skip":
                        continue
                    if outcome == "cached":
                        if cached is None:
                            self.store.invalidate_cached_task(task["task_id"])
                            failure = "cache_integrity"
                            break
                        try:
                            self.artifacts.read(cached["output_artifact_id"])
                        except (OSError, ValueError):
                            self.store.invalidate_cached_task(task["task_id"])
                            failure = "cache_integrity"
                            break
                        continue
                    if outcome != "claimed":
                        continue
                    claimed = True
                    self._authorize_paid(execution)
                    self._execute_task(execution, task)
                except Exception as exc:
                    failure = self._safe_code(exc)
                    if claimed:
                        self.store.fail_task(
                            task["task_id"], failure, self._may_have_reached_provider(exc)
                        )
                    elif not isinstance(exc, (CacheBusy, ExecutionBudgetError)):
                        self.store.fail_task(task["task_id"], failure, False)
                    break
        finally:
            status = self.store.finish(execution_id)
        if failure:
            if failure == "paid_inference_disabled":
                raise PaidInferenceBlocked(
                    "paid inference is disabled or lacks configured limits"
                ) from None
            raise ExecutionFailure(failure) from None
        return status

    def _execute_task(self, execution: dict, task: dict) -> None:
        artifact, original = self.artifacts.read(task["input_artifact_id"])
        if execution["operation"] == "edit" and has_content_credentials(original):
            raise CredentialPreservationError(
                "provider editing cannot preserve embedded content credentials"
            )
        provider_image, media_type, _ = sanitize_image(original)
        provider = self.provider_map[execution["provider"]]
        start = datetime.now(timezone.utc)
        timer = time.perf_counter()
        if execution["operation"] == "analyze":
            result = provider.analyze(
                execution["requested_model"], execution["prompt"],
                provider_image, media_type,
            )
        else:
            result = provider.edit(
                execution["requested_model"], execution["prompt"],
                provider_image, media_type,
            )
        if (
            result.provider != execution["provider"]
            or result.requested_model != execution["requested_model"]
        ):
            raise ProviderError(execution["provider"], "provider_identity_mismatch")
        latency_ms = int((time.perf_counter() - timer) * 1000)
        finished = datetime.now(timezone.utc)
        output = self._save_result(execution["operation"], result)
        cost, cost_status = self._cost(execution["operation"], result)
        params_hash = hashlib.sha256(
            json.dumps(
                {
                    "provider_parameters": self._effective_parameters(execution),
                    "input_sha256": artifact.sha256,
                    "input_artifact_ids": sorted({
                        task["input_artifact_id"],
                        *json.loads(execution.get("provenance_inputs_json", "[]")),
                    }),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        self.store.complete_task(
            task["task_id"], output,
            {
                "provider": result.provider,
                "requested_model": result.requested_model,
                "served_model": result.served_model,
                "prompt_version": execution["prompt_version"],
                "parameters_sha256": params_hash,
                "started_at": start.isoformat(),
                "finished_at": finished.isoformat(),
                "latency_ms": latency_ms,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "cost_usd": str(cost) if cost is not None else None,
                "cost_status": cost_status,
                "provider_request_id": result.provider_request_id,
                "input_artifact_ids": sorted({
                    task["input_artifact_id"],
                    *json.loads(execution.get("provenance_inputs_json", "[]")),
                }),
                "input_sha256": artifact.sha256,
            },
            bool(execution["independent"]),
        )

    def _save_result(self, operation: str, result):
        if operation == "analyze":
            if not isinstance(result.text, str) or not result.text.strip():
                raise ProviderError(result.provider, "malformed_response")
            return self.artifacts.add(
                result.text.encode("utf-8"), "analysis", "text/plain", ".txt"
            )
        if not isinstance(result.image, bytes):
            raise ProviderError(result.provider, "malformed_response")
        try:
            safe_image, media_type, image_format = sanitize_image(result.image)
        except CredentialPreservationError:
            raise ProviderError(result.provider, "response_credential_conflict") from None
        extension = {"jpeg": ".jpg", "png": ".png", "webp": ".webp"}[image_format]
        return self.artifacts.add(safe_image, "derived", media_type, extension)

    def _authorize_paid(self, execution: dict) -> None:
        if not self.settings.allow_paid_inference:
            raise PaidInferenceBlocked("paid inference disabled")
        if (
            self.settings.max_spend_usd <= 0
            or Decimal(execution["max_cost_usd"]) <= 0
            or Decimal(execution["request_cost_reserve_usd"]) <= 0
        ):
            raise PaidInferenceBlocked("paid inference budget missing")
        if (
            Decimal(execution["max_cost_usd"]) > self.settings.max_spend_usd
            or Decimal(execution["request_cost_reserve_usd"])
            != self.settings.request_cost_reserve_usd
            or execution["max_inferences"] > self.settings.max_inferences
            or execution["max_generations"] > self.settings.max_generations
        ):
            raise PaidInferenceBlocked(
                "saved execution budget exceeds current configured limits"
            )
        if execution["provider"] == "openai" and not self.settings.openai_api_key:
            raise ProviderError("openai", "missing_credentials")
        if execution["provider"] == "gemini" and not self.settings.gemini_api_key:
            raise ProviderError("gemini", "missing_credentials")

    def _validate_budget(self, request: ExecutionRequest) -> None:
        if request.max_inferences > self.settings.max_inferences:
            raise ValueError("request inference cap exceeds configured limit")
        if request.max_generations > self.settings.max_generations:
            raise ValueError("request generation cap exceeds configured limit")
        if request.max_cost_usd > self.settings.max_spend_usd:
            raise ValueError("request cost cap exceeds configured spend limit")
        if request.request_cost_reserve_usd != self.settings.request_cost_reserve_usd:
            raise ValueError("request reserve must match configured per-call reserve")

    def _cost(self, operation: str, result) -> tuple[Decimal | None, str]:
        if result.cost_usd is not None:
            return result.cost_usd, "measured"
        if operation == "analyze" and result.input_tokens is not None:
            input_rate = self.settings.input_usd_per_million_tokens
            output_rate = self.settings.output_usd_per_million_tokens
            if input_rate is not None and output_rate is not None and result.output_tokens is not None:
                amount = (
                    Decimal(result.input_tokens) * input_rate
                    + Decimal(result.output_tokens) * output_rate
                ) / Decimal(1_000_000)
                return amount, "estimated"
        return None, "unavailable"

    @staticmethod
    def _effective_parameters(execution: dict) -> dict:
        if execution["provider"] == "openai" and execution["operation"] == "analyze":
            return {"detail": "auto"}
        if execution["provider"] == "openai" and execution["operation"] == "edit":
            return {"n": 1, "output_format": "provider-default"}
        if execution["provider"] == "gemini" and execution["operation"] == "edit":
            return {"response_format": {"type": "image", "mime_type": "image/png"}}
        return {}

    @staticmethod
    def _cache_key(request: ExecutionRequest, input_hash: str) -> str:
        value = {
            "operation": request.operation,
            "provider": request.provider,
            "model": request.model,
            "input_sha256": input_hash,
            "prompt_sha256": hashlib.sha256(request.prompt.encode("utf-8")).hexdigest(),
            "prompt_version": request.prompt_version,
            "parameters": {},
        }
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _safe_code(exc: Exception) -> str:
        if isinstance(exc, PaidInferenceBlocked):
            return "paid_inference_disabled"
        if isinstance(exc, ProviderError):
            return exc.code
        if isinstance(exc, ExecutionBudgetError):
            return "budget_exceeded"
        if isinstance(exc, CacheBusy):
            return "cache_busy"
        if isinstance(exc, ExecutionBusy):
            return "execution_busy"
        if isinstance(exc, CredentialPreservationError):
            return "credential_preservation_required"
        if isinstance(exc, ImageValidationError):
            return "invalid_image"
        if isinstance(exc, ValidationError):
            return "invalid_request"
        return "internal_error"

    @staticmethod
    def _may_have_reached_provider(exc: Exception) -> bool:
        if isinstance(exc, ProviderError):
            return exc.code in {
                "timeout", "transport_error", "malformed_response", "response_too_large",
                "http_408", "http_5", "http_502", "http_503", "http_504",
            } or exc.code.startswith(("http_5", "response_"))
        return not isinstance(
            exc, (PaidInferenceBlocked, ExecutionBudgetError, CacheBusy, ExecutionBusy,
                  CredentialPreservationError, ImageValidationError, ValueError)
        )

    def validate_request_file(self, path: Path) -> ExecutionRequest:
        resolved = path.expanduser().resolve()
        if _inside(self.root, resolved):
            return self._load_request(resolved)
        raise ValueError("execution request file must be inside private data storage")

    def _load_request(self, path: Path) -> ExecutionRequest:
        try:
            if path.stat().st_size > 100_000:
                raise ValueError("request file too large")
            value = json.loads(path.read_text(encoding="utf-8"))
            value["request_cost_reserve_usd"] = str(self.settings.request_cost_reserve_usd)
            request = ExecutionRequest.model_validate(value)
        except (OSError, json.JSONDecodeError, ValidationError, TypeError):
            raise ValueError("private execution request file is invalid") from None
        self._validate_budget(request)
        return request


def _inside(root: Path, path: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False
