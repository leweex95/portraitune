"""Canonical v1 benchmark, evaluation, and experiment contracts."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator

from .v1 import ContractModel


_PROMPT_IDS = {f"P{number:02d}" for number in range(1, 9)}
_SHA256 = r"^[a-f0-9]{64}$"


class EvaluationConfigurationContract(ContractModel):
    configuration_id: str = Field(min_length=1, max_length=100)
    provider: Literal["openai", "gemini"]
    model: str = Field(min_length=1, max_length=200)
    evaluator_provider: Literal["openai", "gemini"]
    evaluator_model: str = Field(min_length=1, max_length=200)
    variants_per_photo: int = Field(ge=1, le=3)
    prompt_versions: dict[str, str] = Field(min_length=8, max_length=8)

    @model_validator(mode="after")
    def require_all_runtime_prompts_and_distinct_evaluator(self):
        if set(self.prompt_versions) != _PROMPT_IDS:
            raise ValueError("configuration must pin all eight runtime prompt versions")
        if (self.provider, self.model) == (self.evaluator_provider, self.evaluator_model):
            raise ValueError("evaluation must use a distinct provider/model identity")
        return self


class BenchmarkSampleContract(ContractModel):
    sample_id: str = Field(min_length=1, max_length=100)
    subject_group_id: str = Field(min_length=1, max_length=100)
    partition: Literal["development", "calibration", "held_out"]
    original_artifact_id: str = Field(min_length=1, max_length=100)
    original_sha256: str = Field(pattern=_SHA256)
    instruction_ref: str = Field(min_length=1, max_length=200)
    editing_instructions: str = Field(min_length=1, max_length=1600)
    generation_scope: Literal["localized_cleanup", "lighting"]
    human_reference_ids: list[str] = Field(default_factory=list, max_length=100)


class BenchmarkManifestCreateRequest(ContractModel):
    benchmark_id: str = Field(min_length=1, max_length=100)
    version: int = Field(ge=1)
    configurations: list[EvaluationConfigurationContract] = Field(min_length=1, max_length=32)
    samples: list[BenchmarkSampleContract] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def reject_duplicate_or_leaking_samples(self):
        sample_ids = [sample.sample_id for sample in self.samples]
        artifact_ids = [sample.original_artifact_id for sample in self.samples]
        hashes = [sample.original_sha256 for sample in self.samples]
        configuration_ids = {item.configuration_id for item in self.configurations}
        if len(set(sample_ids)) != len(sample_ids):
            raise ValueError("benchmark sample identifiers must be unique")
        if len(set(artifact_ids)) != len(artifact_ids):
            raise ValueError("an original may appear only once in a manifest")
        if len(set(hashes)) != len(hashes):
            raise ValueError("duplicate photographs and variants are not independent samples")
        if len(configuration_ids) != len(self.configurations):
            raise ValueError("configuration identifiers must be unique")
        partitions: dict[str, str] = {}
        for sample in self.samples:
            previous = partitions.setdefault(sample.subject_group_id, sample.partition)
            if previous != sample.partition:
                raise ValueError("related photographs and variants cannot cross partitions")
        return self


class BenchmarkManifestContract(BenchmarkManifestCreateRequest):
    created_at: datetime
    content_sha256: str = Field(pattern=_SHA256)


class BenchmarkManifestReceiptContract(ContractModel):
    benchmark_id: str = Field(min_length=1, max_length=100)
    version: int = Field(ge=1)
    created_at: datetime
    content_sha256: str = Field(pattern=_SHA256)
    sample_count: int = Field(ge=1, le=1000)
    configuration_ids: list[str] = Field(min_length=1, max_length=32)


class GenerationObservationContract(ContractModel):
    generation_id: str = Field(min_length=1, max_length=100)
    benchmark_id: str = Field(min_length=1, max_length=100)
    manifest_version: int = Field(ge=1)
    sample_id: str = Field(min_length=1, max_length=100)
    subject_group_id: str = Field(min_length=1, max_length=100)
    configuration_id: str = Field(min_length=1, max_length=100)
    candidate_id: str | None = Field(default=None, max_length=100)
    output_artifact_id: str | None = Field(default=None, max_length=100)
    replicate_index: int = Field(ge=1, le=1000)
    execution_id: str | None = Field(default=None, min_length=1, max_length=100)
    method: Literal["deterministic", "generative"]
    evidence_origin: Literal["live", "fixture"] = "live"
    independent_replicate: bool
    cached_execution: bool
    seed: int | None = None
    provider: str = Field(min_length=1, max_length=80)
    requested_model: str = Field(min_length=1, max_length=200)
    served_model: str | None = Field(default=None, max_length=200)
    prompt_version: str = Field(min_length=1, max_length=40)
    parameters_sha256: str = Field(pattern=_SHA256)
    identity_similarity: float | None = Field(default=None, ge=-1, le=1)
    automated_identity_outcome: Literal[
        "preserved", "not_preserved", "uncertain", "unavailable"
    ]
    execution_status: Literal["completed", "failed", "interrupted"]
    cost_status: Literal["measured", "estimated", "unavailable", "not_applicable"]
    cost_usd: Decimal | None = Field(default=None, ge=0)
    latency_ms: int | None = Field(default=None, ge=0)
    created_at: datetime

    @model_validator(mode="after")
    def cached_work_is_not_an_independent_replicate(self):
        if self.independent_replicate and self.cached_execution:
            raise ValueError("a cached execution cannot count as an independent replicate")
        if self.method == "deterministic" and self.independent_replicate:
            raise ValueError("deterministic edits are not stochastic replicates")
        if self.method == "generative" and self.execution_id is None:
            raise ValueError("generative evidence must reference its provider execution")
        if self.execution_status == "completed" and (
            self.candidate_id is None or self.output_artifact_id is None
        ):
            raise ValueError("completed generations require a persisted candidate artifact")
        if self.execution_status != "completed" and (
            self.candidate_id is not None or self.output_artifact_id is not None
        ):
            raise ValueError("failed generations cannot claim a candidate artifact")
        return self


class HumanEvaluationJudgmentRequest(ContractModel):
    candidate_id: str = Field(min_length=1, max_length=100)
    reviewer_id: str = Field(min_length=1, max_length=100)
    identity_preservation: Literal["preserved", "not_preserved", "uncertain"]
    authenticity: Literal["authentic", "misleading", "uncertain"]
    visual_quality: int = Field(ge=1, le=5)
    visual_artifact_present: bool
    instruction_adherence: Literal["pass", "fail", "uncertain"]


class HumanEvaluationJudgmentContract(HumanEvaluationJudgmentRequest):
    judgment_id: str = Field(min_length=1, max_length=100)
    benchmark_id: str = Field(min_length=1, max_length=100)
    manifest_version: int = Field(ge=1)
    sample_id: str = Field(min_length=1, max_length=100)
    subject_group_id: str = Field(min_length=1, max_length=100)
    reference_provenance_sha256: str = Field(pattern=_SHA256)
    source: Literal["human"] = "human"
    reviewed_at: datetime


class BlindReviewTaskContract(ContractModel):
    pair_id: str = Field(min_length=32, max_length=100)
    left_image_url: str = Field(min_length=1, max_length=300)
    right_image_url: str = Field(min_length=1, max_length=300)
    expires_at: datetime


class BlindPreferenceRequest(ContractModel):
    reviewer_id: str = Field(min_length=1, max_length=100)
    winner: Literal["left", "right", "tie", "uncertain"]


class BlindPreferenceContract(BlindPreferenceRequest):
    pair_id: str = Field(min_length=32, max_length=100)
    benchmark_id: str = Field(min_length=1, max_length=100)
    manifest_version: int = Field(ge=1)
    sample_id: str = Field(min_length=1, max_length=100)
    subject_group_id: str = Field(min_length=1, max_length=100)
    presentation: Literal["randomized"] = "randomized"
    source: Literal["human"] = "human"
    reviewed_at: datetime


class EvaluationReviewStatusRequest(ContractModel):
    reviewer_id: str = Field(min_length=1, max_length=100)


class EvaluationReviewStatusContract(ContractModel):
    human_judged_candidate_ids: list[str] = Field(default_factory=list, max_length=10000)
    blind_preferred_candidate_ids: list[str] = Field(default_factory=list, max_length=10000)


MetricName = Literal[
    "facial_embedding_similarity",
    "human_identity_preservation",
    "identity_rejection_rate",
    "visual_artifact_rate",
    "instruction_adherence",
    "blind_enhancement_preference_rate",
    "output_quality_variance",
    "accepted_generation_rate",
    "inter_evaluator_agreement",
    "false_acceptance_rate",
    "false_rejection_rate",
    "cost_per_accepted_image",
    "execution_latency",
    "provider_reliability",
    "observed_model_drift",
]


class MetricResultContract(ContractModel):
    name: MetricName
    value: float | None
    status: Literal["measured", "estimated", "provisional", "unavailable"]
    unit: str = Field(min_length=1, max_length=40)
    numerator: float | None = None
    denominator: int = Field(ge=0)
    observations: int = Field(ge=0)
    subjects: int = Field(ge=0)
    interval_low: float | None = None
    interval_high: float | None = None
    confidence_level: float | None = Field(default=0.95, gt=0, lt=1)
    statistical_unit: Literal["subject_group", "generation", "accepted_image"]
    definition: str = Field(min_length=1, max_length=500)
    limitation: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def validate_measurement_and_interval(self):
        if self.status == "unavailable" and self.value is not None:
            raise ValueError("unavailable metrics cannot claim a measured value")
        if (self.interval_low is None) != (self.interval_high is None):
            raise ValueError("uncertainty intervals require both bounds")
        if (
            self.interval_low is not None
            and self.interval_high is not None
            and self.interval_low > self.interval_high
        ):
            raise ValueError("uncertainty interval bounds are reversed")
        return self


class EvaluationCoverageContract(ContractModel):
    manifests: int = Field(ge=0)
    samples: int = Field(ge=0)
    development_subjects: int = Field(ge=0)
    calibration_subjects: int = Field(ge=0)
    held_out_subjects: int = Field(ge=0)
    independent_generations: int = Field(ge=0)
    cached_executions: int = Field(ge=0)
    fixture_generations: int = Field(ge=0)
    reviewed_subjects: int = Field(ge=0)
    evidence_sufficiency: Literal["sufficient", "insufficient", "unavailable"]
    missing_evidence: list[str] = Field(default_factory=list, max_length=30)


class ProviderModelSummaryContract(ContractModel):
    provider: str = Field(min_length=1, max_length=80)
    requested_model: str = Field(min_length=1, max_length=200)
    served_models: list[str] = Field(default_factory=list, max_length=20)
    executions: int = Field(ge=0)
    failures: int = Field(ge=0)
    reliability: float | None = Field(default=None, ge=0, le=1)
    latency_ms_mean: float | None = Field(default=None, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cost_usd: Decimal | None = Field(default=None, ge=0)
    evidence_status: Literal["measured", "estimated", "provisional", "unavailable"]


class ExperimentCreateRequest(ContractModel):
    experiment_id: str = Field(min_length=1, max_length=100)
    benchmark_id: str = Field(min_length=1, max_length=100)
    manifest_version: int = Field(ge=1)
    champion_configuration_id: str = Field(min_length=1, max_length=100)
    challenger_configuration_id: str = Field(min_length=1, max_length=100)
    max_generations: int = Field(ge=1, le=100)
    max_inferences: int = Field(ge=1, le=500)
    max_spend_usd: Decimal = Field(gt=0, max_digits=10, decimal_places=4)
    minimum_subjects: int = Field(default=20, ge=20, le=500)

    @model_validator(mode="after")
    def champion_and_challenger_must_differ(self):
        if self.champion_configuration_id == self.challenger_configuration_id:
            raise ValueError("champion and challenger configurations must differ")
        return self


class ExperimentSummaryContract(ExperimentCreateRequest):
    state: Literal[
        "planned", "running", "insufficient_evidence", "rejected",
        "awaiting_human_approval", "promoted", "rolled_back", "stopped",
    ]
    reason: str = Field(min_length=1, max_length=300)
    approved_by: str | None = Field(default=None, max_length=100)
    paired_calibration_subjects: int = Field(default=0, ge=0)
    paired_held_out_subjects: int = Field(default=0, ge=0)
    criteria: list["ExperimentCriterionContract"] = Field(default_factory=list, max_length=10)
    created_at: datetime
    updated_at: datetime


class ExperimentCriterionContract(ContractModel):
    name: Literal[
        "identity_preservation", "authenticity", "visual_quality",
        "instruction_adherence", "provider_reliability", "cost_per_accepted_image",
    ]
    champion_value: float | None = None
    challenger_value: float | None = None
    difference: float | None = None
    interval_low: float | None = None
    interval_high: float | None = None
    status: Literal["pass", "fail", "insufficient_evidence"]
    definition: str = Field(min_length=1, max_length=300)


ExperimentSummaryContract.model_rebuild()


class CalibrationRequestContract(ContractModel):
    benchmark_id: str = Field(min_length=1, max_length=100)
    manifest_version: int = Field(ge=1)


class CalibrationSummaryContract(ContractModel):
    status: Literal["empirical", "blocked", "unavailable"]
    threshold: float | None = Field(default=None, ge=0, le=1)
    calibration_subjects: int = Field(ge=0)
    calibration_preserved_subjects: int = Field(ge=0)
    calibration_drift_subjects: int = Field(ge=0)
    held_out_subjects: int = Field(ge=0)
    held_out_balanced_accuracy: float | None = Field(default=None, ge=0, le=1)
    held_out_balanced_accuracy_interval_low: float | None = Field(default=None, ge=0, le=1)
    held_out_balanced_accuracy_interval_high: float | None = Field(default=None, ge=0, le=1)
    held_out_false_acceptance_rate: float | None = Field(default=None, ge=0, le=1)
    held_out_false_rejection_rate: float | None = Field(default=None, ge=0, le=1)
    limitation: str = Field(min_length=1, max_length=300)


class BlindPairCreateRequest(ContractModel):
    candidate_id: str = Field(min_length=1, max_length=100)
    reviewer_id: str = Field(min_length=1, max_length=100)


class ExperimentApprovalRequest(ContractModel):
    approved_by: str = Field(min_length=1, max_length=100)


class PromotionEventContract(ContractModel):
    event_id: str = Field(min_length=1, max_length=100)
    experiment_id: str = Field(min_length=1, max_length=100)
    action: Literal["promote", "rollback"]
    configuration_id: str = Field(min_length=1, max_length=100)
    previous_configuration_id: str | None = Field(default=None, max_length=100)
    approved_by: str = Field(min_length=1, max_length=100)
    created_at: datetime


class ExecutionHistoryContract(ContractModel):
    execution_id: str = Field(min_length=1, max_length=100)
    status: Literal["queued", "running", "completed", "failed", "interrupted"]
    operation: Literal["analyze", "edit"]
    provider: str = Field(min_length=1, max_length=80)
    requested_model: str = Field(min_length=1, max_length=200)
    created_at: datetime
    task_count: int = Field(ge=0)
    completed_count: int = Field(ge=0)
    error_code: str | None = Field(default=None, max_length=100)


class EvaluationDashboardContract(ContractModel):
    coverage: EvaluationCoverageContract
    calibration: CalibrationSummaryContract
    metrics: list[MetricResultContract] = Field(min_length=15, max_length=15)
    providers: list[ProviderModelSummaryContract] = Field(max_length=100)
    executions: list[ExecutionHistoryContract] = Field(max_length=100)
    experiments: list[ExperimentSummaryContract] = Field(max_length=100)
    promotion_history: list[PromotionEventContract] = Field(max_length=100)
    active_configuration_id: str | None = Field(default=None, max_length=100)


EVALUATION_CONTRACTS = {
    "benchmark-manifest-create": BenchmarkManifestCreateRequest,
    "benchmark-manifest": BenchmarkManifestContract,
    "benchmark-manifest-receipt": BenchmarkManifestReceiptContract,
    "evaluation-generation": GenerationObservationContract,
    "human-evaluation-judgment-request": HumanEvaluationJudgmentRequest,
    "human-evaluation-judgment": HumanEvaluationJudgmentContract,
    "blind-review-task": BlindReviewTaskContract,
    "blind-preference-request": BlindPreferenceRequest,
    "blind-preference": BlindPreferenceContract,
    "evaluation-review-status-request": EvaluationReviewStatusRequest,
    "evaluation-review-status": EvaluationReviewStatusContract,
    "metric-result": MetricResultContract,
    "evaluation-coverage": EvaluationCoverageContract,
    "provider-model-summary": ProviderModelSummaryContract,
    "experiment-create": ExperimentCreateRequest,
    "experiment-summary": ExperimentSummaryContract,
    "calibration-request": CalibrationRequestContract,
    "calibration-summary": CalibrationSummaryContract,
    "blind-pair-create": BlindPairCreateRequest,
    "experiment-approval": ExperimentApprovalRequest,
    "promotion-event": PromotionEventContract,
    "execution-history": ExecutionHistoryContract,
    "evaluation-dashboard": EvaluationDashboardContract,
}
