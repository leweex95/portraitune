"""Bounded photo optimization, independent validation, and portfolio selection."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Protocol, cast

from pydantic import BaseModel

from .artifacts import Artifact
from .config import Settings
from .contracts.optimization import (
    BlindComparisonItem,
    CandidateContract,
    CandidateProvenanceContract,
    EnhancementPlanItem,
    IdentityAssessmentItem,
    LocalIdentityEvidenceContract,
    OptimizationRequestContract,
    PortfolioItemContract,
    PortfolioResponse,
    PhotoAssessmentItem,
    QualityAssessmentItem,
)
from .engine import (
    ExecutionEngine,
    ExecutionFailure,
    ExecutionRequest,
    PaidInferenceBlocked,
)
from .evaluation import EvaluationService
from .images import inspect_image
from .identity import IdentityEvidence, IdentityEvidenceStatus, LocalFaceEmbedder
from .optimization_store import OptimizationStore
from .photo_processing import (
    ContactSheet,
    apply_adjustments,
    blind_comparison_sheet,
    contact_sheet,
    identity_comparison_sheet,
)
from .prompts import PROMPTS, PromptError, parse_prompt_response, render_prompt


@dataclass(frozen=True)
class InferenceResult:
    content: str | bytes
    execution_id: str
    provider: str
    requested_model: str
    served_model: str | None
    cost_usd: Decimal | None
    cost_status: Literal["measured", "estimated", "unavailable", "not_applicable"]
    prompt_id: str | None = None
    independent: bool = False
    cache_hit: bool = False
    seed: int | None = None


class InferenceGateway(Protocol):
    fixture: bool

    def analyze(
        self, prompt_id: str, parameters: dict, sheet: ContactSheet,
        references: list[str], provider: str, model: str,
    ) -> InferenceResult: ...

    def edit(
        self, prompt: str, artifact_id: str, provider: str, model: str,
        *, independent: bool = False,
    ) -> InferenceResult: ...


class EngineInferenceGateway:
    """Runs every paid operation through the M1 execution and budget safeguards."""

    fixture = False

    def __init__(self, engine: ExecutionEngine):
        self.engine = engine

    def analyze(
        self, prompt_id: str, parameters: dict, sheet: ContactSheet,
        references: list[str], provider: str, model: str,
    ) -> InferenceResult:
        image = self.engine.artifacts.add(
            sheet.image, "analysis", "image/jpeg", ".jpg"
        )
        prompt = render_prompt(prompt_id, **parameters)
        return self._execute(
            "analyze", provider, model, image.artifact_id, prompt, prompt_id,
            references,
        )

    def edit(
        self, prompt: str, artifact_id: str, provider: str, model: str,
        *, independent: bool = False,
    ) -> InferenceResult:
        return self._execute(
            "edit", provider, model, artifact_id, prompt, "P03", [artifact_id],
            independent=independent,
        )

    def _execute(
        self, operation: str, provider: str, model: str, artifact_id: str,
        prompt: str, prompt_id: str, references: list[str],
        *, independent: bool = False,
    ) -> InferenceResult:
        settings = self.engine.settings
        request = ExecutionRequest(
            operation=operation,
            provider=provider,
            model=model,
            artifact_ids=[artifact_id],
            prompt=prompt,
            prompt_version=PROMPTS[prompt_id].versioned_id,
            independent=independent,
            max_inferences=settings.max_inferences,
            max_generations=settings.max_generations,
            max_cost_usd=settings.max_spend_usd,
            request_cost_reserve_usd=settings.request_cost_reserve_usd,
        )
        execution_id, status = self.engine.execute(
            request,
            allow_private_inputs=operation == "analyze",
            provenance_input_ids=references,
        )
        if status != "completed":
            raise ExecutionFailure(status)
        task = self.engine.store.tasks(execution_id)[0]
        _, data = self.engine.artifacts.read(task["output_artifact_id"])
        if operation == "analyze":
            try:
                content: str | bytes = data.decode("utf-8")
            except UnicodeDecodeError:
                raise PromptError("analysis response is not valid UTF-8") from None
        else:
            content = data
        provenance = self.engine.store.task_provenance(task["task_id"])
        return InferenceResult(
            content=content,
            execution_id=execution_id,
            provider=provenance["provider"] if provenance else provider,
            requested_model=provenance["requested_model"] if provenance else model,
            served_model=provenance.get("served_model") if provenance else None,
            cost_usd=(
                Decimal(provenance["cost_usd"])
                if provenance and provenance.get("cost_usd") is not None
                else None
            ),
            cost_status=cast(
                Literal["measured", "estimated", "unavailable", "not_applicable"],
                provenance.get("cost_status", "unavailable") if provenance else "unavailable",
            ),
            prompt_id=prompt_id,
            independent=bool(self.engine.store.get(execution_id)["independent"]),
            cache_hit=bool(task["cache_hit"]),
        )


class OptimizationBudgetError(ValueError):
    pass


class _Budget:
    def __init__(
        self, settings: Settings, fixture: bool,
        limits: tuple[int, int, Decimal] | None = None,
    ):
        self.settings = settings
        self.fixture = fixture
        self.max_generations = limits[0] if limits else settings.max_generations
        self.max_inferences = limits[1] if limits else settings.max_inferences
        self.max_spend_usd = limits[2] if limits else settings.max_spend_usd
        self.inferences = 0
        self.generations = 0
        self.spent_usd = Decimal("0")

    def preflight(self, photo_count: int, variants: int) -> None:
        max_generations = photo_count * variants
        max_inferences = 6 + max_generations
        if max_generations > self.max_generations:
            raise OptimizationBudgetError("configured generation budget is too small")
        if max_inferences > self.max_inferences:
            raise OptimizationBudgetError("configured inference budget is too small")
        reserve = self.settings.request_cost_reserve_usd
        if not self.fixture and reserve * max_inferences > self.max_spend_usd:
            raise OptimizationBudgetError("configured cost budget is too small")

    def take(self, generation: bool = False) -> None:
        if self.inferences + 1 > self.max_inferences:
            raise OptimizationBudgetError("per-run inference limit reached")
        if generation and self.generations + 1 > self.max_generations:
            raise OptimizationBudgetError("per-run generation limit reached")
        if (
            not self.fixture
            and self.spent_usd + self.settings.request_cost_reserve_usd
            > self.max_spend_usd
        ):
            raise OptimizationBudgetError("per-run cost limit reached")
        self.inferences += 1
        self.generations += int(generation)

    def record(self, result: InferenceResult) -> None:
        if self.fixture:
            return
        actual = result.cost_usd or Decimal("0")
        self.spent_usd += max(self.settings.request_cost_reserve_usd, actual)
        if self.spent_usd > self.max_spend_usd:
            raise OptimizationBudgetError("aggregate pipeline cost limit reached")


@dataclass
class _Draft:
    candidate_id: str
    source: Artifact
    output: Artifact
    variant: int
    method: Literal["deterministic", "generative"]
    plan: EnhancementPlanItem
    identity: IdentityAssessmentItem | None = None
    local_identity: IdentityEvidence | None = None
    quality: QualityAssessmentItem | None = None
    comparison: BlindComparisonItem | None = None
    comparison_winner: str | None = None
    recommended: bool = False
    status: Literal["pending_review", "accepted", "rejected", "manual_review"] = "pending_review"
    rejection_reasons: list[str] | None = None
    warnings: list[str] | None = None
    generation_execution_id: str | None = None
    generation_provenance: InferenceResult | None = None
    created_at: str = ""


class OptimizationService:
    def __init__(
        self,
        engine: ExecutionEngine,
        *,
        identity: LocalFaceEmbedder | None = None,
        gateway: InferenceGateway | None = None,
    ):
        self.engine = engine
        self.settings = engine.settings
        self.store = OptimizationStore(engine.database)
        self.evaluation = EvaluationService(engine)
        self.identity = identity or LocalFaceEmbedder(
            engine.root, self.settings.identity_threshold
        )
        self.gateway = gateway or EngineInferenceGateway(engine)

    def create_run(self, request: OptimizationRequestContract) -> str:
        self._validate_inputs(request)
        self.evaluation.validate_optimization_request(request)
        run_id = self.store.create_run(request)
        if request.experiment_id:
            try:
                self.evaluation.reserve_experiment_run(
                    request.experiment_id, run_id, request
                )
            except ValueError:
                self.store.set_state(
                    run_id, "failed", "Experiment budget would be exceeded",
                    "budget_exceeded",
                )
                raise
        self.store.set_portfolio(run_id, self._original_portfolio(request.artifact_ids))
        return run_id

    def run(self, run_id: str, request: OptimizationRequestContract) -> dict:
        budget_limits = self.evaluation.experiment_run_budget(run_id)
        try:
            _Budget(self.settings, self.gateway.fixture, budget_limits).preflight(
                len(request.artifact_ids), request.variants_per_photo
            )
        except OptimizationBudgetError as exc:
            return self._fail(run_id, "budget_exceeded", str(exc))
        budget = _Budget(self.settings, self.gateway.fixture, budget_limits)
        drafts: list[_Draft] = []
        executions: list[InferenceResult] = []
        try:
            self.store.set_state(run_id, "assessment", "Assessing original photographs")
            originals = [self.engine.artifacts.get(item) for item in request.artifact_ids]
            source_data = {
                item.artifact_id: self.engine.artifacts.read(item.artifact_id)[1]
                for item in originals
            }
            sheet = contact_sheet([(item.artifact_id, source_data[item.artifact_id]) for item in originals])
            assessment_result = self._analyze(
                budget, "P01", {"photo_ids": list(sheet.labels)}, sheet,
                request.artifact_ids, request.provider, request.model,
            )
            executions.append(assessment_result)
            assessments = _map_batch(
                parse_prompt_response("P01", _text(assessment_result)),
                "assessments", sheet.labels,
            )
            assessment_by_source = {
                sheet.labels[label]: item.model_copy(
                    update={"photo_id": sheet.labels[label]}
                )
                for label, item in assessments.items()
            }
            self.store.update_report(run_id, {
                "assessments": {
                    source_id: model.model_dump(mode="json")
                    for source_id, model in assessment_by_source.items()
                }
            })
            self.store.set_state(run_id, "planning", "Building conservative enhancement plans")
            if request.benchmark_id:
                benchmark_plans = self.evaluation.benchmark_plans(request)
                plan_by_source = {
                    source_id: EnhancementPlanItem.model_validate(value)
                    for source_id, value in benchmark_plans.items()
                }
            else:
                plan_result = self._analyze(
                    budget, "P02",
                    {"assessments": [
                        {
                            **assessments[label].model_dump(mode="json"),
                            "photo_id": label,
                        }
                        for label in sheet.labels
                    ]},
                    sheet, request.artifact_ids, request.provider, request.model,
                )
                executions.append(plan_result)
                plans = _map_batch(
                    parse_prompt_response("P02", _text(plan_result)), "plans", sheet.labels
                )
                plan_by_source = {
                    sheet.labels[label]: item.model_copy(
                        update={"photo_id": sheet.labels[label]}
                    )
                    for label, item in plans.items()
                }
            retention_reasons, needs_review, has_rejected_original = (
                _original_retention_reasons(
                    assessment_by_source, plan_by_source,
                    self.settings.evaluation_confidence_threshold,
                )
            )
            self.store.update_report(run_id, {
                "plans": {
                    source_id: model.model_dump(mode="json")
                    for source_id, model in plan_by_source.items()
                },
                "original_retention_reasons": retention_reasons,
            })
            drafts = self._create_drafts(
                run_id, request, originals, source_data, assessment_by_source,
                plan_by_source, budget, executions,
            )
            if not drafts:
                self.store.set_portfolio(run_id, self._original_portfolio(request.artifact_ids))
                if needs_review:
                    self.store.set_state(run_id, "manual_review", "Originals retained pending photo review")
                elif has_rejected_original:
                    self.store.set_state(run_id, "rejected", "Misleading or unsafe originals were not edited")
                else:
                    self.store.set_state(run_id, "completed", "No enhancement was justified; originals retained")
                return self.store.get_run(run_id)
            self._validate_drafts(
                run_id, request, drafts, source_data, budget, executions
            )
            self._select_portfolio(run_id, request, originals, drafts, budget, executions)
            self._propose_improvements(run_id, request, drafts, budget, executions)
            for draft in drafts:
                self.store.save_candidate(self._candidate_contract(
                    run_id, draft, executions, assessment_by_source[draft.source.artifact_id]
                ))
            self.store.update_report(run_id, {
                "budget": {
                    "inferences_used": budget.inferences,
                    "generations_used": budget.generations,
                    "inference_limit": self.settings.max_inferences,
                    "generation_limit": self.settings.max_generations,
                    "max_spend_usd": str(self.settings.max_spend_usd),
                    "reserved_spend_usd": str(
                        self.settings.request_cost_reserve_usd * budget.inferences
                    ),
                    "recorded_spend_usd": str(budget.spent_usd),
                    "fixture_mode": self.gateway.fixture,
                },
                "prompt_versions": {
                    key: value.versioned_id for key, value in PROMPTS.items()
                },
                "identity_limitations": {
                    "model_status": self.identity.load_status,
                    "threshold": self.identity.threshold,
                    "threshold_status": "provisional",
                },
            })
            if needs_review or any(draft.status == "manual_review" for draft in drafts):
                self.store.set_state(run_id, "manual_review", "One or more candidates need human review")
            elif any(draft.recommended for draft in drafts):
                self.store.set_state(run_id, "completed", "Candidates are ready for human acceptance")
            else:
                self.store.set_state(run_id, "rejected", "No candidate demonstrated acceptable improvement")
        except (PromptError, ExecutionFailure, PaidInferenceBlocked, ValueError, OSError) as exc:
            code = _error_code(exc)
            if drafts:
                self._save_review_drafts(run_id, drafts, executions)
                self.store.set_state(run_id, "manual_review", "Mandatory validation was unavailable", code)
            else:
                self._fail(run_id, code, "Optimization stopped safely; original photographs were retained")
        except Exception:
            if drafts:
                self._save_review_drafts(run_id, drafts, executions)
                self.store.set_state(
                    run_id, "manual_review", "Mandatory validation failed safely",
                    "internal_error",
                )
            else:
                self._fail(
                    run_id, "internal_error",
                    "Optimization stopped safely; original photographs were retained",
                )
        result = self.store.get_run(run_id)
        if request.benchmark_id and result["candidates"]:
            try:
                self.evaluation.record_candidates(
                    request, result["candidates"], fixture_mode=self.gateway.fixture
                )
                self.store.update_report(run_id, {
                    "benchmark_evidence_status": "recorded",
                    "benchmark_manifest": (
                        f"{request.benchmark_id}@{request.benchmark_version}"
                    ),
                })
            except (ValueError, OSError):
                self.store.update_report(run_id, {
                    "benchmark_evidence_status": "incomplete",
                    "benchmark_evidence_error": (
                        "Generation provenance did not match the benchmark manifest."
                    ),
                })
        return self.store.get_run(run_id)

    def _validate_inputs(self, request: OptimizationRequestContract) -> None:
        if len(set(request.artifact_ids)) != len(request.artifact_ids):
            raise ValueError("photo inventory cannot contain duplicate artifacts")
        for artifact_id in request.artifact_ids:
            if self.engine.artifacts.get(artifact_id).kind != "original":
                raise ValueError("optimization accepts immutable originals only")

    def _original_portfolio(self, artifact_ids: list[str]) -> list[PortfolioItemContract]:
        return [
            PortfolioItemContract(
                artifact_id=artifact_id,
                source_artifact_id=artifact_id,
                position=index,
                selected=True,
                is_original=True,
            )
            for index, artifact_id in enumerate(artifact_ids, start=1)
        ]

    def _analyze(
        self, budget: _Budget, prompt_id: str, parameters: dict, sheet: ContactSheet,
        references: list[str], provider: str, model: str,
    ) -> InferenceResult:
        budget.take()
        result = self.gateway.analyze(
            prompt_id, parameters, sheet, references, provider, model
        )
        budget.record(result)
        return result

    def _create_drafts(
        self, run_id: str, request: OptimizationRequestContract,
        originals: list[Artifact], source_data: dict[str, bytes],
        assessments: dict[str, PhotoAssessmentItem],
        plans: dict[str, EnhancementPlanItem], budget: _Budget,
        executions: list[InferenceResult],
    ) -> list[_Draft]:
        drafts = []
        for source in originals:
            assessment = assessments[source.artifact_id]
            plan = plans[source.artifact_id]
            if assessment.confidence < self.settings.evaluation_confidence_threshold:
                continue
            if assessment.face_count != 1 or assessment.authenticity != "credible":
                continue
            if plan.method == "retain":
                continue
            if plan.method == "generative" and not _safe_generation_plan(plan):
                continue
            for variant in range(1, request.variants_per_photo + 1):
                started = _now()
                generation = None
                if plan.method == "deterministic":
                    offset = (variant - (request.variants_per_photo + 1) / 2) * 0.02
                    data, media_type, suffix = apply_adjustments(
                        source_data[source.artifact_id], plan.adjustments, offset
                    )
                    output = self.engine.artifacts.add(data, "derived", media_type, suffix)
                else:
                    self.store.set_state(run_id, "generative_edit", "Generating bounded candidates")
                    budget.take(generation=True)
                    edit_prompt = render_prompt(
                        "P03", instructions=plan.instructions or "",
                        scope=plan.generation_scope or "lighting",
                        variant=(
                            "benchmark-replicate"
                            if request.independent_generations
                            else variant
                        ),
                    )
                    generation = self.gateway.edit(
                        edit_prompt, source.artifact_id, request.provider, request.model,
                        independent=request.independent_generations,
                    )
                    budget.record(generation)
                    executions.append(generation)
                    if not isinstance(generation.content, bytes):
                        raise PromptError("image editor returned non-image content")
                    _, media_type, suffix = inspect_image(generation.content)
                    output = self.engine.artifacts.add(
                        generation.content, "derived", media_type, suffix
                    )
                drafts.append(_Draft(
                    str(uuid.uuid4()), source, output, variant,
                    cast(Literal["deterministic", "generative"], plan.method), plan,
                    generation_execution_id=generation.execution_id if generation else None,
                    generation_provenance=generation,
                    created_at=started,
                ))
        return drafts

    def _validate_drafts(
        self, run_id: str, request: OptimizationRequestContract,
        drafts: list[_Draft], source_data: dict[str, bytes], budget: _Budget,
        executions: list[InferenceResult],
    ) -> None:
        self.store.set_state(run_id, "identity_validation", "Checking local and independent identity evidence")
        identity_sheet, identity_results = self._identity_evaluation(
            request, drafts, source_data, budget, executions
        )
        del identity_sheet
        for draft in drafts:
            draft.identity = identity_results.get(draft.candidate_id)
            draft.local_identity = self.identity.compare(
                source_data[draft.source.artifact_id],
                self.engine.artifacts.read(draft.output.artifact_id)[1],
            )
            self._identity_gate(draft)
        quality_drafts = [draft for draft in drafts if draft.status != "rejected"]
        if quality_drafts:
            self.store.set_state(run_id, "quality_validation", "Checking realism, artifacts, and allowed changes")
            self._quality_evaluation(request, quality_drafts, budget, executions)
            for draft in quality_drafts:
                self._quality_gate(draft)
        comparable = [draft for draft in drafts if draft.status != "rejected"]
        if comparable:
            self.store.set_state(run_id, "blind_comparison", "Running randomized blinded comparisons")
            self._blind_evaluation(request, comparable, source_data, budget, executions)
            for draft in comparable:
                self._comparison_gate(draft)

    def _identity_evaluation(
        self, request: OptimizationRequestContract, drafts: list[_Draft],
        source_data: dict[str, bytes], budget: _Budget,
        executions: list[InferenceResult],
    ) -> tuple[ContactSheet, dict[str, IdentityAssessmentItem]]:
        pairs = [
            (
                draft.candidate_id, source_data[draft.source.artifact_id],
                self.engine.artifacts.read(draft.output.artifact_id)[1],
            )
            for draft in drafts
        ]
        sheet = identity_comparison_sheet(pairs)
        result = self._analyze(
            budget, "P04", {"photo_ids": list(sheet.labels)}, sheet,
            [
                ref for draft in drafts
                for ref in (draft.source.artifact_id, draft.output.artifact_id)
            ],
            request.evaluator_provider, request.evaluator_model,
        )
        executions.append(result)
        return sheet, {
            sheet.labels[label]: item.model_copy(
                update={"photo_id": sheet.labels[label]}
            )
            for label, item in _map_batch(
                parse_prompt_response("P04", _text(result)),
                "assessments", sheet.labels,
            ).items()
        }

    def _quality_evaluation(
        self, request: OptimizationRequestContract, drafts: list[_Draft],
        budget: _Budget, executions: list[InferenceResult],
    ) -> None:
        sheet = contact_sheet([
            (draft.candidate_id, self.engine.artifacts.read(draft.output.artifact_id)[1])
            for draft in drafts
        ])
        instructions = {
            label: _plan_summary(drafts, candidate_id)
            for label, candidate_id in sheet.labels.items()
        }
        result = self._analyze(
            budget, "P05", {"candidate_instructions": instructions}, sheet,
            [draft.output.artifact_id for draft in drafts],
            request.evaluator_provider, request.evaluator_model,
        )
        executions.append(result)
        parsed = _map_batch(
            parse_prompt_response("P05", _text(result)), "assessments", sheet.labels
        )
        for label, item in parsed.items():
            draft = _find_draft(drafts, sheet.labels[label])
            draft.quality = item.model_copy(update={"photo_id": draft.candidate_id})

    def _blind_evaluation(
        self, request: OptimizationRequestContract, drafts: list[_Draft],
        source_data: dict[str, bytes], budget: _Budget,
        executions: list[InferenceResult],
    ) -> None:
        pairs = [
            (
                draft.candidate_id, source_data[draft.source.artifact_id],
                self.engine.artifacts.read(draft.output.artifact_id)[1],
            )
            for draft in drafts
        ]
        sheet = blind_comparison_sheet(pairs)
        result = self._analyze(
            budget, "P06", {"pair_ids": list(sheet.labels)}, sheet,
            [
                ref for draft in drafts
                for ref in (draft.source.artifact_id, draft.output.artifact_id)
            ],
            request.evaluator_provider, request.evaluator_model,
        )
        executions.append(result)
        parsed = _map_batch(
            parse_prompt_response("P06", _text(result)),
            "comparisons", sheet.labels,
        )
        for pair_id, item in parsed.items():
            draft = _find_draft(drafts, sheet.labels[pair_id])
            if item.winner in {"left", "right"}:
                winner_is_candidate = (
                    sheet.left_candidate[pair_id] if item.winner == "left"
                    else not sheet.left_candidate[pair_id]
                )
                if not winner_is_candidate:
                    draft.comparison_winner = "original"
                else:
                    draft.comparison_winner = "candidate"
            draft.comparison = item

    def _identity_gate(self, draft: _Draft) -> None:
        if draft.identity is None or draft.local_identity is None:
            _review(draft, "identity_validation_unavailable")
            return
        local = draft.local_identity.status
        independent = draft.identity
        if independent.verdict == "different_person" and local == IdentityEvidenceStatus.DRIFT:
            _reject(draft, "identity_drift")
            return
        preserved = (
            independent.face_structure_preserved,
            independent.recognizable_features_preserved,
            independent.body_proportions_preserved,
            independent.apparent_age_preserved,
        )
        if "no" in preserved:
            _reject(draft, "unauthorized_physical_modification")
            return
        if (
            local == IdentityEvidenceStatus.DRIFT
            and independent.verdict == "same_person"
        ):
            _review(draft, "conflicting_identity_evaluations")
            return
        if (
            local == IdentityEvidenceStatus.MATCH
            and independent.verdict == "different_person"
        ):
            _review(draft, "conflicting_identity_evaluations")
            return
        if (
            local != IdentityEvidenceStatus.MATCH
            or independent.verdict != "same_person"
            or any(item != "yes" for item in preserved)
            or independent.confidence < self.settings.evaluation_confidence_threshold
        ):
            _review(draft, _identity_warning(local))

    def _quality_gate(self, draft: _Draft) -> None:
        if draft.quality is None:
            _review(draft, "quality_validation_unavailable")
            return
        quality = draft.quality
        if quality.unauthorized_modifications:
            _reject(draft, "unauthorized_modification")
            for item in quality.unauthorized_modifications:
                _reject(draft, f"unauthorized_{item}")
            return
        if (
            quality.realism == "unrealistic"
            or quality.artifact_severity == "major"
            or quality.instruction_adherence == "fail"
            or quality.authenticity == "misleading"
        ):
            _reject(draft, "quality_gate_failed")
            return
        if (
            quality.realism != "realistic"
            or quality.artifact_severity != "none"
            or quality.instruction_adherence != "pass"
            or quality.authenticity != "credible"
            or quality.confidence < self.settings.evaluation_confidence_threshold
        ):
            _review(draft, "quality_assessment_uncertain")

    def _comparison_gate(self, draft: _Draft) -> None:
        if draft.comparison is None:
            _review(draft, "blind_comparison_unavailable")
            return
        if draft.comparison_winner == "original":
            _reject(draft, "no_demonstrated_improvement")
        elif (
            draft.comparison_winner != "candidate"
            or draft.comparison.confidence < self.settings.evaluation_confidence_threshold
        ):
            _review(draft, "blind_comparison_ambiguous")
        elif draft.status != "rejected" and draft.status != "manual_review":
            draft.recommended = True
            draft.status = "pending_review"

    def _select_portfolio(
        self, run_id: str, request: OptimizationRequestContract,
        originals: list[Artifact], drafts: list[_Draft], budget: _Budget,
        executions: list[InferenceResult],
    ) -> None:
        choices = {}
        for source in originals:
            best = next((
                item for item in drafts
                if item.source.artifact_id == source.artifact_id and item.recommended
            ), None)
            choices[source.artifact_id] = best.output.artifact_id if best else source.artifact_id
        images = [
            (source_id, self.engine.artifacts.read(artifact_id)[1])
            for source_id, artifact_id in choices.items()
        ]
        sheet = contact_sheet(images)
        try:
            self.store.set_state(run_id, "selection", "Ordering a complementary portfolio")
            result = self._analyze(
                budget, "P07", {"photo_ids": list(sheet.labels)}, sheet,
                list(choices.values()), request.evaluator_provider, request.evaluator_model,
            )
            executions.append(result)
            output = cast(PortfolioResponse, parse_prompt_response("P07", _text(result)))
            ranked = output.ranked_photo_ids
            if len(set(ranked)) != len(ranked) or set(ranked) - set(sheet.labels):
                raise PromptError("portfolio selector returned unknown or duplicate photos")
            items = []
            for position, label in enumerate(ranked, start=1):
                source_id = sheet.labels[label]
                items.append(PortfolioItemContract(
                    artifact_id=source_id,
                    source_artifact_id=source_id,
                    candidate_id=None,
                    position=position,
                    selected=True,
                    is_original=True,
                ))
            self.store.set_portfolio(run_id, items or self._original_portfolio(request.artifact_ids))
        except (PromptError, ExecutionFailure, PaidInferenceBlocked, OptimizationBudgetError):
            self.store.update_report(run_id, {"portfolio_status": "originals_retained_fallback"})
            self.store.set_portfolio(run_id, self._original_portfolio(request.artifact_ids))
            for draft in drafts:
                if draft.recommended:
                    _review(draft, "portfolio_selection_unavailable")

    def _propose_improvements(
        self, run_id: str, request: OptimizationRequestContract, drafts: list[_Draft],
        budget: _Budget, executions: list[InferenceResult],
    ) -> None:
        failures = [
            {"candidate_id": item.candidate_id, "codes": item.rejection_reasons or item.warnings or []}
            for item in drafts if item.status in {"rejected", "manual_review"}
        ]
        if not failures:
            return
        if budget.inferences >= self.settings.max_inferences:
            self.store.update_report(run_id, {"failure_analysis_status": "budget_exhausted"})
            return
        images = [
            (item.candidate_id, self.engine.artifacts.read(item.output.artifact_id)[1])
            for item in drafts if item.status in {"rejected", "manual_review"}
        ]
        if not images:
            return
        try:
            sheet = contact_sheet(images)
            result = self._analyze(
                budget, "P08", {"failures": failures}, sheet,
                [item.output.artifact_id for item in drafts if item.status in {"rejected", "manual_review"}],
                request.evaluator_provider, request.evaluator_model,
            )
            executions.append(result)
            proposals = parse_prompt_response("P08", _text(result))
            self.store.update_report(run_id, {
                "failure_analysis_status": "completed",
                "prompt_improvement_proposals": proposals.model_dump(mode="json")["proposals"],
            })
        except (PromptError, ExecutionFailure, PaidInferenceBlocked, OptimizationBudgetError):
            self.store.update_report(run_id, {"failure_analysis_status": "unavailable"})

    def _candidate_contract(
        self, run_id: str, draft: _Draft, executions: list[InferenceResult],
        assessment: PhotoAssessmentItem,
    ) -> CandidateContract:
        identity = draft.identity or _unknown_identity(draft.candidate_id)
        quality = draft.quality or _unknown_quality(draft.candidate_id)
        comparison = draft.comparison or _unknown_comparison(draft.candidate_id)
        local = draft.local_identity
        input_ids = [draft.source.artifact_id]
        params = {
            "method": draft.method,
            "plan": draft.plan.model_dump(mode="json"),
            "variant": (
                "benchmark-replicate"
                if draft.generation_provenance and draft.generation_provenance.independent
                else draft.variant
            ),
            "local_identity": local.status.value if local else "unavailable",
            "local_similarity": local.similarity if local else None,
            "threshold": local.threshold if local else self.settings.identity_threshold,
            "assessment_confidence": assessment.confidence,
        }
        digest = hashlib.sha256(
            json.dumps(params, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        generation = draft.generation_provenance
        provenance = CandidateProvenanceContract(
            method=draft.method,
            input_artifact_ids=input_ids,
            input_sha256=draft.source.sha256,
            prompt_versions={
                item.prompt_id: PROMPTS[item.prompt_id].versioned_id
                for item in executions
                if item.prompt_id is not None and item.prompt_id in PROMPTS
            } | ({"P03": PROMPTS["P03"].versioned_id} if generation else {}),
            provider=generation.provider if generation else "local",
            requested_model=generation.requested_model if generation else "portraitune-deterministic-v1",
            served_model=generation.served_model if generation else None,
            execution_ids=[item.execution_id for item in executions],
            generation_execution_id=(
                generation.execution_id if generation else None
            ),
            independent_replicate=(
                generation.independent if generation and draft.method == "generative" else False
            ),
            cached_execution=(
                generation.cache_hit if generation and draft.method == "generative" else False
            ),
            seed=generation.seed if generation else None,
            parameters_sha256=digest,
            started_at=draft.created_at or _now(),
            finished_at=_now(),
            cost_status=generation.cost_status if generation else "not_applicable",
            cost_usd=float(generation.cost_usd) if generation and generation.cost_usd is not None else (
                0.0 if not generation else None
            ),
        )
        return CandidateContract(
            candidate_id=draft.candidate_id,
            run_id=run_id,
            source_artifact_id=draft.source.artifact_id,
            artifact_id=draft.output.artifact_id,
            variant=draft.variant,
            method=draft.method,
            status=draft.status,
            recommended=draft.recommended,
            rejection_reasons=draft.rejection_reasons or [],
            warnings=draft.warnings or [],
            identity=identity,
            local_identity=LocalIdentityEvidenceContract(
                status=local.status.value if local else "model_unavailable",
                original_face_count=local.original_face_count if local else None,
                candidate_face_count=local.candidate_face_count if local else None,
                similarity=local.similarity if local else None,
                threshold=local.threshold if local else self.settings.identity_threshold,
                threshold_status=local.threshold_status if local else "provisional",
            ),
            quality=quality,
            blind_comparison=comparison,
            provenance=provenance,
        )

    def _save_review_drafts(
        self, run_id: str, drafts: list[_Draft], executions: list[InferenceResult]
    ) -> None:
        for draft in drafts:
            _review(draft, "mandatory_validation_unavailable")
            draft.identity = draft.identity or _unknown_identity(draft.candidate_id)
            draft.quality = draft.quality or _unknown_quality(draft.candidate_id)
            draft.comparison = draft.comparison or _unknown_comparison(draft.candidate_id)
            draft.local_identity = draft.local_identity or IdentityEvidence(
                IdentityEvidenceStatus.MODEL_UNAVAILABLE, None, None, None,
                self.settings.identity_threshold,
            )
            self.store.save_candidate(self._candidate_contract(
                run_id, draft, executions, _unknown_assessment(draft.source.artifact_id)
            ))

    def _fail(self, run_id: str, code: str, progress: str) -> dict:
        artifact_ids = self.store.get_run(run_id)["request"]["artifact_ids"]
        self.store.set_portfolio(
            run_id, self._original_portfolio(artifact_ids),
        )
        self.store.set_state(run_id, "failed", progress, code)
        return self.store.get_run(run_id)


def _map_batch(response: BaseModel, field: str, labels: dict[str, str]) -> dict:
    values = getattr(response, field)
    parsed = {item.photo_id if hasattr(item, "photo_id") else item.pair_id: item for item in values}
    expected = set(labels)
    if set(parsed) != expected or len(parsed) != len(values):
        raise PromptError("structured response omitted, duplicated, or invented a photo id")
    return parsed


def _text(result: InferenceResult) -> str:
    if not isinstance(result.content, str):
        raise PromptError("analytical prompt returned image data")
    return result.content


def _safe_generation_plan(plan: EnhancementPlanItem) -> bool:
    instructions = (plan.instructions or "").lower()
    prohibited = (
        "face", "skin", "eye", "nose", "mouth", "jaw", "hair", "age", "body",
        "weight", "muscle", "clothes", "clothing", "outfit", "achievement",
        "lifestyle", "background", "add a person", "add an object", "replace",
        "beautify", "younger", "older",
    )
    if any(term in instructions for term in prohibited):
        return False
    if plan.generation_scope == "lighting":
        return bool(instructions.strip())
    return plan.generation_scope == "localized_cleanup" and any(
        term in instructions for term in ("dust", "sensor", "small spot")
    )


def _identity_warning(status: IdentityEvidenceStatus) -> str:
    return {
        IdentityEvidenceStatus.MODEL_UNAVAILABLE: "local_embedding_unavailable",
        IdentityEvidenceStatus.NO_FACE: "face_not_detected",
        IdentityEvidenceStatus.MULTIPLE_FACES: "multiple_faces_detected",
        IdentityEvidenceStatus.UNRELIABLE: "embedding_unreliable",
        IdentityEvidenceStatus.ERROR: "embedding_error",
        IdentityEvidenceStatus.DRIFT: "identity_drift",
    }.get(status, "identity_assessment_uncertain")


def _reject(draft: _Draft, reason: str) -> None:
    draft.status = "rejected"
    draft.recommended = False
    draft.rejection_reasons = list(dict.fromkeys([*(draft.rejection_reasons or []), reason]))


def _review(draft: _Draft, warning: str) -> None:
    if draft.status != "rejected":
        draft.status = "manual_review"
        draft.recommended = False
    draft.warnings = list(dict.fromkeys([*(draft.warnings or []), warning]))


def _find_draft(drafts: list[_Draft], candidate_id: str) -> _Draft:
    for draft in drafts:
        if draft.candidate_id == candidate_id:
            return draft
    raise PromptError("structured response referenced an unknown candidate")


def _plan_summary(drafts: list[_Draft], candidate_id: str) -> dict:
    draft = _find_draft(drafts, candidate_id)
    return {
        "allowed_method": draft.method,
        "allowed_adjustments": draft.plan.adjustments,
        "allowed_scope": draft.plan.generation_scope,
        "allowed_instructions": draft.plan.instructions,
    }


def _unknown_identity(candidate_id: str) -> IdentityAssessmentItem:
    return IdentityAssessmentItem(
        photo_id=candidate_id, verdict="uncertain",
        face_structure_preserved="uncertain",
        recognizable_features_preserved="uncertain",
        body_proportions_preserved="uncertain",
        apparent_age_preserved="uncertain", confidence=0,
        concerns=["identity_evaluation_unavailable"],
    )


def _unknown_quality(candidate_id: str) -> QualityAssessmentItem:
    return QualityAssessmentItem(
        photo_id=candidate_id, realism="uncertain", artifact_severity="uncertain",
        instruction_adherence="uncertain", authenticity="uncertain",
        improvement_score=0, confidence=0, concerns=["quality_evaluation_unavailable"],
    )


def _unknown_comparison(candidate_id: str) -> BlindComparisonItem:
    return BlindComparisonItem(
        pair_id=candidate_id, winner="uncertain", confidence=0,
        rationale="blind_comparison_unavailable",
    )


def _unknown_assessment(photo_id: str) -> PhotoAssessmentItem:
    return PhotoAssessmentItem(
        photo_id=photo_id, composition="unavailable", lighting="unavailable",
        expression="unavailable", clothing="unavailable", background="unavailable",
        authenticity="uncertain", profile_suitability=0, face_count=0, confidence=0,
    )


def _original_retention_reasons(
    assessments: dict[str, PhotoAssessmentItem],
    plans: dict[str, EnhancementPlanItem],
    confidence_threshold: float,
) -> tuple[dict[str, list[str]], bool, bool]:
    reasons = {}
    needs_review = False
    rejected = False
    for photo_id, assessment in assessments.items():
        codes = []
        if assessment.face_count == 0:
            codes.append("face_not_detected")
            needs_review = True
        elif assessment.face_count > 1:
            codes.append("multiple_faces_detected")
            needs_review = True
        if assessment.confidence < confidence_threshold:
            codes.append("assessment_unreliable")
            needs_review = True
        if assessment.authenticity == "uncertain":
            codes.append("authenticity_uncertain")
            needs_review = True
        elif assessment.authenticity == "misleading":
            codes.append("misleading_representation")
            rejected = True
        plan = plans[photo_id]
        if plan.method == "retain":
            codes.append("original_retained_no_edit_justified")
        elif plan.method == "generative" and not _safe_generation_plan(plan):
            codes.append("unsafe_generation_plan")
            needs_review = True
        if codes:
            reasons[photo_id] = codes
    return reasons, needs_review, rejected


def _error_code(exc: Exception) -> str:
    if isinstance(exc, PromptError):
        return "malformed_response"
    if isinstance(exc, PaidInferenceBlocked):
        return "paid_inference_disabled"
    if isinstance(exc, ExecutionFailure):
        return exc.code
    if isinstance(exc, OptimizationBudgetError):
        return "budget_exceeded"
    return "validation_unavailable"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
