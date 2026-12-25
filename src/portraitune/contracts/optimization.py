"""Canonical v1 contracts for photo assessment and optimization."""

from typing import Literal

from pydantic import Field, field_validator, model_validator

from .v1 import ContractModel


PhotoId = str


class PhotoAssessmentItem(ContractModel):
    photo_id: PhotoId = Field(min_length=1, max_length=80)
    composition: str = Field(min_length=1, max_length=1200)
    lighting: str = Field(min_length=1, max_length=1200)
    expression: str = Field(min_length=1, max_length=1200)
    clothing: str = Field(min_length=1, max_length=1200)
    background: str = Field(min_length=1, max_length=1200)
    authenticity: Literal["credible", "misleading", "uncertain"]
    profile_suitability: float = Field(ge=0, le=1)
    face_count: int = Field(ge=0, le=20)
    confidence: float = Field(ge=0, le=1)


class PhotoAssessmentResponse(ContractModel):
    assessments: list[PhotoAssessmentItem] = Field(min_length=1, max_length=20)


class EnhancementPlanItem(ContractModel):
    photo_id: PhotoId = Field(min_length=1, max_length=80)
    priority: int = Field(ge=1, le=10)
    method: Literal["retain", "deterministic", "generative"]
    rationale: str = Field(min_length=1, max_length=1200)
    adjustments: dict[str, float] = Field(default_factory=dict)
    instructions: str | None = Field(default=None, max_length=1600)
    generation_scope: Literal["localized_cleanup", "lighting"] | None = None
    risk_flags: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("adjustments")
    @classmethod
    def safe_adjustments(cls, value: dict[str, float]) -> dict[str, float]:
        if set(value) - {"brightness", "contrast", "color"}:
            raise ValueError("unsupported deterministic adjustment")
        if any(not 0.8 <= amount <= 1.2 for amount in value.values()):
            raise ValueError("deterministic adjustment is outside the safe range")
        return value

    @model_validator(mode="after")
    def method_is_consistent(self):
        if self.method == "generative":
            if not self.instructions or not self.generation_scope:
                raise ValueError("generative plans require bounded instructions and scope")
            if self.adjustments:
                raise ValueError("generative plans cannot also request deterministic adjustments")
        elif self.instructions or self.generation_scope:
            raise ValueError("non-generative plans cannot contain generation instructions")
        if self.method == "retain" and self.adjustments:
            raise ValueError("retain plans cannot contain adjustments")
        return self


class EnhancementPlanResponse(ContractModel):
    plans: list[EnhancementPlanItem] = Field(min_length=1, max_length=20)


class IdentityAssessmentItem(ContractModel):
    photo_id: PhotoId = Field(min_length=1, max_length=80)
    verdict: Literal["same_person", "different_person", "uncertain"]
    face_structure_preserved: Literal["yes", "no", "uncertain"]
    recognizable_features_preserved: Literal["yes", "no", "uncertain"]
    body_proportions_preserved: Literal["yes", "no", "uncertain"]
    apparent_age_preserved: Literal["yes", "no", "uncertain"]
    confidence: float = Field(ge=0, le=1)
    concerns: list[str] = Field(default_factory=list, max_length=12)


class IdentityAssessmentResponse(ContractModel):
    assessments: list[IdentityAssessmentItem] = Field(min_length=1, max_length=20)


class QualityAssessmentItem(ContractModel):
    photo_id: PhotoId = Field(min_length=1, max_length=80)
    realism: Literal["realistic", "uncertain", "unrealistic"]
    artifact_severity: Literal["none", "minor", "major", "uncertain"]
    instruction_adherence: Literal["pass", "partial", "fail", "uncertain"]
    authenticity: Literal["credible", "misleading", "uncertain"]
    unauthorized_modifications: list[
        Literal[
            "identity", "face", "age", "body", "clothing",
            "achievement", "lifestyle", "background", "other",
        ]
    ] = Field(default_factory=list, max_length=12)
    improvement_score: float = Field(ge=0, le=1)
    confidence: float = Field(ge=0, le=1)
    concerns: list[str] = Field(default_factory=list, max_length=12)


class QualityAssessmentResponse(ContractModel):
    assessments: list[QualityAssessmentItem] = Field(min_length=1, max_length=20)


class BlindComparisonItem(ContractModel):
    pair_id: str = Field(min_length=8, max_length=80)
    winner: Literal["left", "right", "tie", "uncertain"]
    confidence: float = Field(ge=0, le=1)
    rationale: str = Field(min_length=1, max_length=800)


class BlindComparisonResponse(ContractModel):
    comparisons: list[BlindComparisonItem] = Field(min_length=1, max_length=20)


class PortfolioResponse(ContractModel):
    ranked_photo_ids: list[PhotoId] = Field(min_length=1, max_length=20)
    complementary_coverage: list[str] = Field(default_factory=list, max_length=20)
    confidence: float = Field(ge=0, le=1)


class PromptImprovementProposal(ContractModel):
    prompt_id: Literal["P01", "P02", "P03", "P04", "P05", "P06", "P07"]
    failure_code: str = Field(min_length=1, max_length=80)
    proposed_change: str = Field(min_length=1, max_length=1200)
    supporting_evidence: str = Field(min_length=1, max_length=1200)


class FailureAnalysisResponse(ContractModel):
    proposals: list[PromptImprovementProposal] = Field(max_length=20)


class PhotoContract(ContractModel):
    artifact_id: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    media_type: Literal["image/jpeg", "image/png", "image/webp"]
    byte_length: int = Field(ge=1)
    created_at: str = Field(min_length=1)
    assessment: PhotoAssessmentItem | None = None
    plan: EnhancementPlanItem | None = None


class PhotoInventoryContract(ContractModel):
    photos: list[PhotoContract] = Field(max_length=20)


class OptimizationRequestContract(ContractModel):
    artifact_ids: list[str] = Field(min_length=1, max_length=20)
    provider: Literal["openai", "gemini"]
    model: str = Field(min_length=1, max_length=200)
    evaluator_provider: Literal["openai", "gemini"]
    evaluator_model: str = Field(min_length=1, max_length=200)
    variants_per_photo: int = Field(default=1, ge=1, le=3)
    benchmark_id: str | None = Field(default=None, min_length=1, max_length=100)
    benchmark_version: int | None = Field(default=None, ge=1)
    configuration_id: str | None = Field(default=None, min_length=1, max_length=100)
    experiment_id: str | None = Field(default=None, min_length=1, max_length=100)
    independent_generations: bool = False

    @model_validator(mode="after")
    def evaluator_is_independent(self):
        if (self.provider, self.model) == (self.evaluator_provider, self.evaluator_model):
            raise ValueError("evaluation must use a distinct provider/model identity")
        benchmark_values = (
            self.benchmark_id, self.benchmark_version, self.configuration_id
        )
        if any(value is not None for value in benchmark_values) and any(
            value is None for value in benchmark_values
        ):
            raise ValueError("benchmark id, version, and configuration must be supplied together")
        if self.experiment_id and not self.benchmark_id:
            raise ValueError("experiments require a benchmark manifest")
        if self.benchmark_id and not self.independent_generations:
            raise ValueError("benchmark generations must bypass cached executions")
        return self


class OptimizationStatus(ContractModel):
    run_id: str = Field(min_length=1)
    state: Literal[
        "queued", "assessment", "planning", "deterministic_edit",
        "generative_edit", "identity_validation", "quality_validation",
        "blind_comparison", "selection", "completed", "rejected",
        "manual_review", "failed", "interrupted",
    ]
    progress: str = Field(min_length=1, max_length=400)
    error_code: str | None = None
    created_at: str = Field(min_length=1)
    updated_at: str = Field(min_length=1)


class CandidateProvenanceContract(ContractModel):
    method: Literal["deterministic", "generative"]
    input_artifact_ids: list[str] = Field(min_length=1, max_length=20)
    input_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    prompt_versions: dict[str, str] = Field(min_length=1)
    provider: str = Field(min_length=1)
    requested_model: str = Field(min_length=1)
    served_model: str | None = None
    execution_ids: list[str] = Field(default_factory=list, max_length=20)
    generation_execution_id: str | None = Field(default=None, max_length=100)
    independent_replicate: bool = False
    cached_execution: bool = False
    seed: int | None = None
    parameters_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    started_at: str = Field(min_length=1)
    finished_at: str = Field(min_length=1)
    cost_status: Literal["measured", "estimated", "unavailable", "not_applicable"]
    cost_usd: float | None = Field(default=None, ge=0)


class LocalIdentityEvidenceContract(ContractModel):
    status: Literal[
        "match", "drift", "model_unavailable", "no_face", "multiple_faces",
        "unreliable", "error",
    ]
    original_face_count: int | None = Field(default=None, ge=0, le=20)
    candidate_face_count: int | None = Field(default=None, ge=0, le=20)
    similarity: float | None = Field(default=None, ge=-1, le=1)
    threshold: float = Field(ge=0, le=1)
    threshold_status: Literal["provisional", "calibrated"] = "provisional"


class CandidateContract(ContractModel):
    candidate_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    source_artifact_id: str = Field(min_length=1)
    artifact_id: str = Field(min_length=1)
    variant: int = Field(ge=1, le=3)
    method: Literal["deterministic", "generative"]
    status: Literal["pending_review", "accepted", "rejected", "manual_review"]
    recommended: bool
    rejection_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    identity: IdentityAssessmentItem
    local_identity: LocalIdentityEvidenceContract
    quality: QualityAssessmentItem
    blind_comparison: BlindComparisonItem
    provenance: CandidateProvenanceContract
    review_note: str | None = None


class CandidateReviewRequest(ContractModel):
    decision: Literal["accepted", "rejected"]
    note: str | None = Field(default=None, max_length=1000)


class PortfolioItemContract(ContractModel):
    artifact_id: str = Field(min_length=1)
    source_artifact_id: str = Field(min_length=1)
    candidate_id: str | None = None
    position: int = Field(ge=1, le=20)
    selected: bool = True
    is_original: bool


class PortfolioContract(ContractModel):
    items: list[PortfolioItemContract] = Field(max_length=20)


class OptimizationListContract(ContractModel):
    runs: list[OptimizationStatus] = Field(max_length=100)


class OptimizationRunContract(OptimizationStatus):
    request: OptimizationRequestContract
    report: dict
    candidates: list[CandidateContract] = Field(max_length=60)
    portfolio: list[PortfolioItemContract] = Field(max_length=20)


class PortfolioUpdateRequest(ContractModel):
    items: list[PortfolioItemContract] = Field(max_length=20)


class ApiErrorContract(ContractModel):
    code: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=400)


OPTIMIZATION_CONTRACTS = {
    "photo-assessment": PhotoAssessmentResponse,
    "enhancement-plan": EnhancementPlanResponse,
    "identity-assessment": IdentityAssessmentResponse,
    "quality-assessment": QualityAssessmentResponse,
    "blind-comparison": BlindComparisonResponse,
    "portfolio-response": PortfolioResponse,
    "failure-analysis": FailureAnalysisResponse,
    "portfolio": PortfolioContract,
    "photo": PhotoContract,
    "photo-inventory": PhotoInventoryContract,
    "optimization-request": OptimizationRequestContract,
    "optimization-status": OptimizationStatus,
    "optimization-list": OptimizationListContract,
    "optimization-run": OptimizationRunContract,
    "candidate": CandidateContract,
    "candidate-provenance": CandidateProvenanceContract,
    "local-identity-evidence": LocalIdentityEvidenceContract,
    "candidate-review": CandidateReviewRequest,
    "portfolio-update": PortfolioUpdateRequest,
    "api-error": ApiErrorContract,
}
