"""Loopback-only local HTTP interface for portraitune-web."""

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

from pydantic import ValidationError

from .artifacts import Artifact
from .contracts import CONTRACTS
from .contracts.optimization import (
    ApiErrorContract,
    CandidateReviewRequest,
    OptimizationRequestContract,
    OptimizationRunContract,
    OptimizationStatus,
    PhotoContract,
    PhotoInventoryContract,
    PortfolioContract,
    PortfolioItemContract,
    PortfolioUpdateRequest,
)
from .contracts.evaluation import (
    BlindPairCreateRequest,
    BlindPreferenceRequest,
    BenchmarkManifestCreateRequest,
    BenchmarkManifestReceiptContract,
    CalibrationRequestContract,
    ExperimentApprovalRequest,
    ExperimentCreateRequest,
    EvaluationReviewStatusRequest,
    HumanEvaluationJudgmentRequest,
)
from .engine import ExecutionEngine
from .evaluation import EvaluationService
from .evaluation_store import EvidenceConflict
from .images import MAX_IMAGE_BYTES, inspect_image
from .optimization import OptimizationService
from .optimization_store import OptimizationBusy, OptimizationStore


_API_PREFIX = "/api/v1"
_ORIGINS = {
    "http://127.0.0.1:4173", "http://localhost:4173",
    "http://127.0.0.1:4174", "http://localhost:4174",
}
_IMAGE_PATH = re.compile(r"^[0-9a-f-]{36}$")


class LocalApi:
    def __init__(
        self,
        engine: ExecutionEngine,
        *,
        service: OptimizationService | None = None,
        async_optimizations: bool = True,
    ):
        self.engine = engine
        self.service = service or OptimizationService(engine)
        self.store = OptimizationStore(engine.database)
        self.evaluation = EvaluationService(engine)
        self.async_optimizations = async_optimizations
        self._workers = ThreadPoolExecutor(max_workers=1, thread_name_prefix="portraitune")
        self._lock = threading.Lock()

    def close(self) -> None:
        self._workers.shutdown(wait=False, cancel_futures=True)

    def dispatch(
        self, method: str, path: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        origin = headers.get("Origin", "")
        if origin and origin not in _ORIGINS:
            return self._response(403, {"code": "origin_denied", "message": "Local origin is not allowed"})
        cors = {"Access-Control-Allow-Origin": origin, "Vary": "Origin"} if origin else {}
        if method == "OPTIONS":
            cors.update({
                "Access-Control-Allow-Methods": "GET, POST, PUT, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, X-Filename",
                "Access-Control-Max-Age": "300",
            })
            return 204, cors, b""
        if len(body) > MAX_IMAGE_BYTES + 1024:
            return self._response(413, {"code": "request_too_large", "message": "Request exceeds the local size limit"}, cors)
        try:
            status, content_type, payload = self._route(method, urlsplit(path).path, headers, body)
            cors["Content-Type"] = content_type
            cors["Cache-Control"] = "no-store"
            cors["X-Content-Type-Options"] = "nosniff"
            return status, cors, payload
        except (ValidationError, json.JSONDecodeError):
            return self._response(400, {"code": "invalid_request", "message": "Request does not match the v1 contract"}, cors)
        except OptimizationBusy:
            return self._response(409, {"code": "optimization_busy", "message": "Another optimization is active"}, cors)
        except EvidenceConflict as exc:
            return self._response(409, {"code": "evidence_conflict", "message": str(exc)[:400]}, cors)
        except FileNotFoundError:
            return self._response(404, {"code": "not_found", "message": "Requested local resource was not found"}, cors)
        except ValueError as exc:
            message = str(exc)
            code = "not_found" if "not found" in message else "invalid_request"
            return self._response(404 if code == "not_found" else 400, {"code": code, "message": message[:400]}, cors)
        except Exception:
            return self._response(500, {"code": "internal_error", "message": "Local operation failed safely"}, cors)

    def _route(
        self, method: str, path: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, str, bytes]:
        if path == _API_PREFIX + "/contracts" and method == "GET":
            return _json_response(200, {"schema_version": "1.0", "contracts": sorted(CONTRACTS)})
        if path.startswith(_API_PREFIX + "/contracts/") and method == "GET":
            return self._contract(path.rsplit("/", 1)[-1])
        if path == _API_PREFIX + "/photos" and method == "GET":
            return self._photos()
        if path == _API_PREFIX + "/evaluation/dashboard" and method == "GET":
            return _json_response(
                200, self.evaluation.dashboard().model_dump(mode="json")
            )
        if path == _API_PREFIX + "/evaluation/manifests" and method == "GET":
            return _json_response(200, {
                "schema_version": "1.0",
                "manifests": [
                    BenchmarkManifestReceiptContract(
                        benchmark_id=item.benchmark_id,
                        version=item.version,
                        created_at=item.created_at,
                        content_sha256=item.content_sha256,
                        sample_count=len(item.samples),
                        configuration_ids=[
                            config.configuration_id for config in item.configurations
                        ],
                    ).model_dump(mode="json")
                    for item in self.evaluation.store.manifests()
                ],
            })
        if path == _API_PREFIX + "/evaluation/manifests" and method == "POST":
            request = BenchmarkManifestCreateRequest.model_validate_json(body)
            manifest = self.evaluation.create_manifest(request)
            receipt = BenchmarkManifestReceiptContract(
                benchmark_id=manifest.benchmark_id,
                version=manifest.version,
                created_at=manifest.created_at,
                content_sha256=manifest.content_sha256,
                sample_count=len(manifest.samples),
                configuration_ids=[
                    config.configuration_id for config in manifest.configurations
                ],
            )
            return _json_response(201, receipt.model_dump(mode="json"))
        if path == _API_PREFIX + "/evaluation/calibration" and method == "POST":
            request = CalibrationRequestContract.model_validate_json(body)
            return _json_response(
                200, self.evaluation.calibrate(request).model_dump(mode="json")
            )
        if path == _API_PREFIX + "/evaluation/judgments" and method == "POST":
            request = HumanEvaluationJudgmentRequest.model_validate_json(body)
            judgment = self.evaluation.add_human_judgment(request)
            return _json_response(201, judgment.model_dump(mode="json"))
        if path == _API_PREFIX + "/evaluation/review-status" and method == "POST":
            request = EvaluationReviewStatusRequest.model_validate_json(body)
            status = self.evaluation.review_status(request)
            return _json_response(200, status.model_dump(mode="json"))
        if path == _API_PREFIX + "/evaluation/blind-pairs" and method == "POST":
            request = BlindPairCreateRequest.model_validate_json(body)
            task = self.evaluation.create_blind_review_task(request)
            return _json_response(201, task.model_dump(mode="json"))
        if path.startswith(_API_PREFIX + "/evaluation/blind-pairs/"):
            return self._blind_pair_route(method, path, body)
        if path == _API_PREFIX + "/evaluation/experiments" and method == "GET":
            return _json_response(200, {
                "schema_version": "1.0",
                "experiments": [
                    item.model_dump(mode="json")
                    for item in self.evaluation.store.experiments()
                ],
            })
        if path == _API_PREFIX + "/evaluation/experiments" and method == "POST":
            request = ExperimentCreateRequest.model_validate_json(body)
            experiment = self.evaluation.create_experiment(request)
            return _json_response(201, experiment.model_dump(mode="json"))
        if path.startswith(_API_PREFIX + "/evaluation/experiments/"):
            return self._experiment_route(method, path, body)
        if path == _API_PREFIX + "/photos" and method == "POST":
            return self._ingest(headers, body)
        if path.startswith(_API_PREFIX + "/photos/") and method == "GET":
            return self._photo_image(path)
        if (
            path.startswith(_API_PREFIX + "/candidates/")
            and path.endswith("/image") and method == "GET"
        ):
            return self._candidate_image(path)
        if path == _API_PREFIX + "/optimizations" and method == "GET":
            return _json_response(200, {
                "schema_version": "1.0", "runs": self.store.list_runs()
            })
        if path == _API_PREFIX + "/optimizations" and method == "POST":
            return self._start_optimization(body)
        if path.startswith(_API_PREFIX + "/optimizations/") and method == "GET":
            return self._get_optimization(path)
        if (
            path.startswith(_API_PREFIX + "/candidates/")
            and path.endswith("/review") and method == "POST"
        ):
            return self._review_candidate(path, body)
        if path.startswith(_API_PREFIX + "/optimizations/") and path.endswith("/portfolio") and method == "PUT":
            return self._update_portfolio(path, body)
        raise FileNotFoundError

    def _blind_pair_route(
        self, method: str, path: str, body: bytes
    ) -> tuple[int, str, bytes]:
        parts = path.split("/")
        if (
            len(parts) == 8 and parts[6] == "images" and method == "GET"
        ):
            media_type, data = self.evaluation.blind_review_image(parts[5], parts[7])
            return 200, media_type, data
        if len(parts) == 7 and parts[6] == "judgment" and method == "POST":
            request = BlindPreferenceRequest.model_validate_json(body)
            result = self.evaluation.add_blind_preference(parts[5], request)
            return _json_response(201, result.model_dump(mode="json"))
        raise FileNotFoundError

    def _experiment_route(
        self, method: str, path: str, body: bytes
    ) -> tuple[int, str, bytes]:
        parts = path.split("/")
        if len(parts) != 7:
            raise FileNotFoundError
        experiment_id = unquote(parts[5])
        action = parts[6]
        if method == "POST" and action == "evaluate":
            result = self.evaluation.evaluate_experiment(experiment_id)
            return _json_response(200, result.model_dump(mode="json"))
        if method == "POST" and action == "promote":
            request = ExperimentApprovalRequest.model_validate_json(body)
            result = self.evaluation.promote(experiment_id, request)
            return _json_response(200, result.model_dump(mode="json"))
        if method == "POST" and action == "rollback":
            request = ExperimentApprovalRequest.model_validate_json(body)
            result = self.evaluation.rollback(experiment_id, request)
            return _json_response(200, result.model_dump(mode="json"))
        raise FileNotFoundError

    def _contract(self, name: str) -> tuple[int, str, bytes]:
        name = unquote(name).removesuffix(".schema.json")
        model = CONTRACTS.get(name)
        if model is None:
            raise FileNotFoundError
        schema = model.model_json_schema()
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        return _json_response(200, schema)

    def _photos(self) -> tuple[int, str, bytes]:
        latest = self.store.list_runs()
        reports = [
            self.store.get_run(row["run_id"])["report"]
            for row in latest if row["state"] not in {"failed", "interrupted"}
        ]
        assessments = {}
        plans = {}
        for report in reports:
            for artifact_id, value in report.get("assessments", {}).items():
                assessments.setdefault(artifact_id, value)
            for artifact_id, value in report.get("plans", {}).items():
                plans.setdefault(artifact_id, value)
        photos = []
        for artifact in self.engine.artifacts.originals():
            assessment = assessments.get(artifact.artifact_id)
            plan = plans.get(artifact.artifact_id)
            photos.append(PhotoContract.model_validate({
                "artifact_id": artifact.artifact_id, "sha256": artifact.sha256,
                "media_type": artifact.media_type, "byte_length": artifact.byte_length,
                "created_at": artifact.created_at, "assessment": assessment, "plan": plan,
            }))
        inventory = PhotoInventoryContract(photos=photos)
        return _json_response(200, inventory.model_dump(mode="json"))

    def _ingest(
        self, headers: dict[str, str], body: bytes
    ) -> tuple[int, str, bytes]:
        if not body or len(body) > MAX_IMAGE_BYTES:
            raise ValueError("photo is empty or exceeds the 14 MB limit")
        originals = self.engine.artifacts.originals()
        if len(originals) >= 20:
            raise ValueError("local inventory cannot exceed 20 originals")
        _, media_type, suffix = inspect_image(body)
        artifact = self.engine.artifacts.add(body, "original", media_type, suffix)
        return _json_response(201, _photo_contract(artifact).model_dump(mode="json"))

    def _photo_image(self, path: str) -> tuple[int, str, bytes]:
        parts = path.split("/")
        if len(parts) != 6 or parts[-1] != "image" or not _IMAGE_PATH.fullmatch(parts[-2]):
            raise FileNotFoundError
        artifact, data = self.engine.artifacts.read(parts[-2])
        if artifact.kind != "original":
            raise FileNotFoundError
        return 200, artifact.media_type, data

    def _candidate_image(self, path: str) -> tuple[int, str, bytes]:
        parts = path.split("/")
        if len(parts) != 6 or parts[-1] != "image":
            raise FileNotFoundError
        candidate = self.store.candidate(parts[-2])
        artifact, data = self.engine.artifacts.read(candidate.artifact_id)
        if artifact.kind != "derived":
            raise FileNotFoundError
        return 200, artifact.media_type, data

    def _start_optimization(self, body: bytes) -> tuple[int, str, bytes]:
        request = OptimizationRequestContract.model_validate_json(body)
        with self._lock:
            run_id = self.service.create_run(request)
            if self.async_optimizations:
                try:
                    self._workers.submit(self.service.run, run_id, request)
                except RuntimeError:
                    self.store.set_state(run_id, "failed", "Local worker is unavailable", "worker_unavailable")
                    raise
                status = self.store.get_run(run_id)
                return _json_response(202, _status_only(status))
        result = self.service.run(run_id, request)
        return _json_response(200, _status_only(result))

    def _get_optimization(self, path: str) -> tuple[int, str, bytes]:
        run_id = path.rsplit("/", 1)[-1]
        run = self.store.get_run(run_id)
        contract = OptimizationRunContract.model_validate(run)
        return _json_response(200, contract.model_dump(mode="json"))

    def _review_candidate(self, path: str, body: bytes) -> tuple[int, str, bytes]:
        candidate_id = path.split("/")[-2]
        review = CandidateReviewRequest.model_validate_json(body)
        candidate = self.store.review_candidate(candidate_id, review.decision, review.note)
        return _json_response(200, candidate.model_dump(mode="json"))

    def _update_portfolio(self, path: str, body: bytes) -> tuple[int, str, bytes]:
        run_id = path.split("/")[-2]
        update = PortfolioUpdateRequest.model_validate_json(body)
        self._validate_portfolio(run_id, update.items)
        self.store.set_portfolio(run_id, update.items)
        return _json_response(
            200, PortfolioContract.model_validate({
                "items": self.store.portfolio(run_id)
            }).model_dump(mode="json")
        )

    def _validate_portfolio(
        self, run_id: str, items: list[PortfolioItemContract]
    ) -> None:
        if len(items) > 20 or len({item.artifact_id for item in items}) != len(items):
            raise ValueError("portfolio must contain at most 20 unique photographs")
        candidates = {
            item["candidate_id"]: item
            for item in self.store.candidates(run_id)
        }
        for item in items:
            artifact = self.engine.artifacts.get(item.artifact_id)
            if item.is_original:
                if artifact.kind != "original" or item.artifact_id != item.source_artifact_id:
                    raise ValueError("portfolio original reference is invalid")
                continue
            candidate = candidates.get(item.candidate_id or "")
            if (
                not candidate or candidate["status"] != "accepted"
                or candidate["artifact_id"] != item.artifact_id
                or candidate["source_artifact_id"] != item.source_artifact_id
            ):
                raise ValueError("candidate must be explicitly accepted before portfolio use")

    @staticmethod
    def _response(
        status: int, value: dict, headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        content = json.dumps(ApiErrorContract.model_validate(value).model_dump(mode="json")).encode()
        return status, {"Content-Type": "application/json", **(headers or {})}, content


def _photo_contract(artifact: Artifact) -> PhotoContract:
    return PhotoContract.model_validate({
        "artifact_id": artifact.artifact_id, "sha256": artifact.sha256,
        "media_type": artifact.media_type, "byte_length": artifact.byte_length,
        "created_at": artifact.created_at,
    })


def _json_response(status: int, value: dict) -> tuple[int, str, bytes]:
    return status, "application/json", json.dumps(value, separators=(",", ":")).encode()


def _status_only(value: dict) -> dict:
    keys = (
        "schema_version", "run_id", "state", "progress", "error_code",
        "created_at", "updated_at",
    )
    return OptimizationStatus.model_validate({
        key: value[key] for key in keys if key in value
    }).model_dump(mode="json")


def _handler(api: LocalApi):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self._dispatch()

        def do_POST(self):
            self._dispatch()

        def do_PUT(self):
            self._dispatch()

        def do_OPTIONS(self):
            self._dispatch()

        def _dispatch(self):
            host = urlsplit("//" + self.headers.get("Host", "")).hostname
            if host not in {"127.0.0.1", "localhost"} or self.client_address[0] not in {"127.0.0.1", "::1"}:
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400)
                return
            if length < 0 or length > MAX_IMAGE_BYTES + 1024:
                self.send_error(413)
                return
            body = self.rfile.read(length) if length else b""
            status, headers, content = api.dispatch(
                self.command, self.path,
                {key: value for key, value in self.headers.items()}, body,
            )
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            if content:
                try:
                    self.wfile.write(content)
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                    return

        def log_message(self, format, *args):
            return

    return Handler


def serve_local(engine: ExecutionEngine, port: int = 8765) -> None:
    if not 0 <= port <= 65535:
        raise ValueError("local API port must be between 0 and 65535")
    api = LocalApi(engine)
    server = ThreadingHTTPServer(("127.0.0.1", port), _handler(api))
    server.daemon_threads = True
    try:
        print(f"Portraitune local API listening on http://127.0.0.1:{port}{_API_PREFIX}")
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        api.close()
