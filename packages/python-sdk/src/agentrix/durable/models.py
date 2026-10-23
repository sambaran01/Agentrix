"""Strict models for the Rust coordinator's versioned `/v1` API."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentrix.scenarios.models import JsonValue


class DurableModel(BaseModel):
    """Response contract; additive server fields are ignored, values stay strict."""

    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)


class WorkflowStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    NEEDS_ATTENTION = "NEEDS_ATTENTION"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    @property
    def is_terminal(self) -> bool:
        return self in {self.COMPLETED, self.FAILED, self.CANCELLED}


class StepStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    RETRY_WAIT = "RETRY_WAIT"
    NEEDS_ATTENTION = "NEEDS_ATTENTION"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class AttemptStatus(StrEnum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    ABANDONED = "ABANDONED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    AMBIGUOUS = "AMBIGUOUS"


class HandlerRetrySafety(StrEnum):
    PURE = "PURE"
    PROVIDER_IDEMPOTENT = "PROVIDER_IDEMPOTENT"
    RECONCILIABLE = "RECONCILIABLE"
    NON_REPEATABLE = "NON_REPEATABLE"


class ErrorCategory(StrEnum):
    TRANSIENT = "TRANSIENT"
    RATE_LIMITED = "RATE_LIMITED"
    TIMEOUT = "TIMEOUT"
    UNAVAILABLE = "UNAVAILABLE"
    PERMANENT = "PERMANENT"
    VALIDATION = "VALIDATION"


class AttemptOutcomeCategory(StrEnum):
    NOT_INVOKED = "NOT_INVOKED"
    KNOWN_NO_EFFECT = "KNOWN_NO_EFFECT"
    AMBIGUOUS = "AMBIGUOUS"
    CONFIRMED_APPLIED = "CONFIRMED_APPLIED"
    CONFIRMED_NOT_APPLIED = "CONFIRMED_NOT_APPLIED"
    LEASE_EXPIRED = "LEASE_EXPIRED"
    DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
    CANCELLED = "CANCELLED"


class RetryDecision(StrEnum):
    NOT_RETRYABLE = "NOT_RETRYABLE"
    SCHEDULED = "SCHEDULED"
    EXHAUSTED = "EXHAUSTED"
    BLOCKED_AMBIGUOUS = "BLOCKED_AMBIGUOUS"
    COMPLETED_FROM_EVIDENCE = "COMPLETED_FROM_EVIDENCE"


class ExternalOperationStatus(StrEnum):
    DECLARED = "DECLARED"
    CONFIRMED_APPLIED = "CONFIRMED_APPLIED"
    CONFIRMED_NOT_APPLIED = "CONFIRMED_NOT_APPLIED"
    UNKNOWN = "UNKNOWN"


class DurableRetryPolicy(DurableModel):
    max_attempts: int = Field(default=3, ge=1, le=10)
    initial_delay_ms: int = Field(default=1000, ge=50, le=300_000)
    max_delay_ms: int = Field(default=60_000, ge=50, le=300_000)
    backoff_multiplier_milli: int = Field(default=2000, ge=1000, le=10_000)
    jitter_percent: int = Field(default=0, ge=0, le=50)
    retryable_error_categories: list[ErrorCategory] = Field(default_factory=list)
    handler_safety: HandlerRetrySafety = HandlerRetrySafety.NON_REPEATABLE

    @model_validator(mode="after")
    def max_delay_covers_initial_delay(self) -> "DurableRetryPolicy":
        if self.max_delay_ms < self.initial_delay_ms:
            raise ValueError(
                "max_delay_ms must be greater than or equal to initial_delay_ms"
            )
        if len(set(self.retryable_error_categories)) != len(
            self.retryable_error_categories
        ):
            raise ValueError("retryable_error_categories must not contain duplicates")
        return self


class DurableStepInput(BaseModel):
    """One Rust-registered handler invocation; this is not a Python callable."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    name: str = Field(min_length=1, max_length=128)
    handler_id: str = Field(min_length=1, max_length=64)
    input: JsonValue | None = None
    id: UUID | None = None
    retry_policy: DurableRetryPolicy = Field(default_factory=DurableRetryPolicy)


class DurableWorkflowInput(BaseModel):
    """Workflow submission contains Rust handler identifiers and JSON only."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    name: str = Field(min_length=1, max_length=128)
    input: JsonValue = Field(default_factory=dict)
    steps: list[DurableStepInput] = Field(min_length=1, max_length=256)


class DurableWorkflow(DurableModel):
    id: UUID
    name: str
    status: WorkflowStatus
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None
    version: int


class DurableStep(DurableModel):
    id: UUID
    workflow_run_id: UUID
    ordinal: int
    name: str
    handler_id: str | None
    status: StepStatus
    retry_policy: DurableRetryPolicy
    next_eligible_at: datetime | None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None
    version: int


class DurableStepResult(DurableModel):
    step_id: UUID
    status: StepStatus
    has_output: bool
    output: JsonValue | None = None

    @model_validator(mode="after")
    def output_presence_matches_flag(self) -> "DurableStepResult":
        if self.has_output != ("output" in self.model_fields_set):
            raise ValueError("has_output must match whether output is present")
        return self


class DurableEvent(DurableModel):
    id: UUID
    workflow_run_id: UUID
    step_id: UUID | None
    sequence: int
    event_type: str
    previous_status: str | None
    new_status: str | None
    occurred_at: datetime
    metadata: JsonValue


class DurableAttempt(DurableModel):
    id: UUID
    workflow_run_id: UUID
    step_id: UUID
    attempt_number: int
    worker_id: UUID
    fencing_token: int
    status: AttemptStatus
    started_at: datetime
    heartbeat_at: datetime
    lease_expires_at: datetime
    completed_at: datetime | None
    error_code: str | None
    outcome_category: AttemptOutcomeCategory | None
    retry_decision: RetryDecision | None
    next_eligible_at: datetime | None
    lease_lost_at: datetime | None
    handler_started_at: datetime | None


class DurableExternalOperation(DurableModel):
    workflow_run_id: UUID
    step_id: UUID
    status: ExternalOperationStatus
    declared_attempt_id: UUID
    last_attempt_id: UUID
    result: JsonValue | None
    evidence: JsonValue
    version: int
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None


class DurableStepResolution(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    expected_version: int = Field(ge=1)
    status: ExternalOperationStatus
    result: JsonValue | None = None
    evidence: dict[str, JsonValue]

    @model_validator(mode="after")
    def resolution_must_confirm_outcome(self) -> "DurableStepResolution":
        if self.status not in {
            ExternalOperationStatus.CONFIRMED_APPLIED,
            ExternalOperationStatus.CONFIRMED_NOT_APPLIED,
        }:
            raise ValueError("resolution status must confirm applied or not applied")
        return self
