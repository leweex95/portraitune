"""Canonical Pydantic definitions for the public v1 contracts."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    schema_version: Literal["1.0"] = "1.0"


class ExecutionStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


class ExecutionContract(ContractModel):
    execution_id: str = Field(min_length=1)
    status: ExecutionStatus
    operation: Literal["analyze", "edit"]
    provider: str = Field(min_length=1)
    requested_model: str = Field(min_length=1)
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    task_count: int = Field(ge=1, le=20)
    completed_task_count: int = Field(ge=0, le=20)
    independent: bool = False


class ArtifactContract(ContractModel):
    artifact_id: str = Field(min_length=1)
    kind: Literal["original", "analysis", "derived"]
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    media_type: str = Field(min_length=1)
    byte_length: int = Field(ge=0)
    created_at: datetime


class MetricStatus(StrEnum):
    MEASURED = "measured"
    ESTIMATED = "estimated"
    UNAVAILABLE = "unavailable"


class NumericMetric(ContractModel):
    value: int | Decimal | None = None
    status: MetricStatus
    unit: str = Field(min_length=1)


class ProvenanceContract(ContractModel):
    provenance_id: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    artifact_id: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    requested_model: str = Field(min_length=1)
    served_model: str | None = None
    prompt_version: str = Field(min_length=1)
    parameters_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    started_at: datetime
    finished_at: datetime
    latency_ms: NumericMetric
    input_tokens: NumericMetric
    output_tokens: NumericMetric
    cost_usd: NumericMetric
    input_artifact_ids: list[str] = Field(default_factory=list)
    input_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class CapabilityStatus(StrEnum):
    DOCUMENTED = "documented"
    FIXTURE_VERIFIED = "fixture-verified"
    LIVE_VERIFIED = "live-verified"
    UNSUPPORTED = "unsupported"
    UNVERIFIED = "unverified"


class ProviderCapabilityContract(ContractModel):
    provider: str = Field(min_length=1)
    capability: str = Field(min_length=1)
    status: CapabilityStatus
    evidence_url: str | None = None
    model_scope: str | None = None


CONTRACTS = {
    "execution": ExecutionContract,
    "artifact": ArtifactContract,
    "provenance": ProvenanceContract,
    "provider-capability": ProviderCapabilityContract,
}
