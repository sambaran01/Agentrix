"""Typed evidence and outcomes for recorded-run regression comparisons."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ComparisonStatus(StrEnum):
    MATCH = "MATCH"
    REGRESSION = "REGRESSION"
    DIVERGED = "DIVERGED"
    UNAVAILABLE = "UNAVAILABLE"
    ERROR = "ERROR"


class EvidenceCategory(StrEnum):
    MANAGED_INTERACTIONS = "managed_interactions"
    AGENT_OUTPUT = "agent_output"
    ASSERTIONS = "assertions"
    FINAL_STATE = "final_state"


class EvidenceStatus(StrEnum):
    MATCH = "MATCH"
    DIFFERENT = "DIFFERENT"
    UNAVAILABLE = "UNAVAILABLE"
    NOT_REQUESTED = "NOT_REQUESTED"


class RegressionModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False
    )


class EvidenceComparison(RegressionModel):
    category: EvidenceCategory
    status: EvidenceStatus
    required: bool
    provenance: str = Field(min_length=1, max_length=512)


class RegressionDifference(RegressionModel):
    category: EvidenceCategory
    code: str = Field(min_length=1, max_length=64)
    path: str | None = Field(default=None, max_length=512)
    message: str = Field(min_length=1, max_length=512)


class RegressionDiagnostic(RegressionModel):
    code: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=512)


class RegressionResult(RegressionModel):
    regression_id: str
    source_recording_id: str | None
    source_run_id: str | None
    replay_id: str | None
    agent_identifier: str | None
    status: ComparisonStatus
    evidence: tuple[EvidenceComparison, ...]
    differences: tuple[RegressionDifference, ...] = ()
    unavailable_evidence: tuple[EvidenceCategory, ...] = ()
    started_at: datetime
    ended_at: datetime
    diagnostics: tuple[RegressionDiagnostic, ...] = ()

    def evidence_for(self, category: EvidenceCategory) -> EvidenceComparison:
        for item in self.evidence:
            if item.category is category:
                return item
        raise KeyError(category)
