"""Strict models for the Rust coordinator's versioned `/v1` API."""

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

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
    WAITING_APPROVAL = "WAITING_APPROVAL"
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


class DurablePolicyDecision(StrEnum):
    ALLOW = "ALLOW"
    DENY = "DENY"
    REQUIRE_APPROVAL = "REQUIRE_APPROVAL"


class DurablePolicyRule(BaseModel):
    """One exact registered handler match; policy expressions are not supported."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    handler_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$",
    )
    decision: DurablePolicyDecision


class DurableWorkflowPolicy(BaseModel):
    """Immutable versioned data policy for a submitted Rust-handler workflow."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: Literal[1] = 1
    policy_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$",
    )
    version: int = Field(ge=1, le=2_147_483_647)
    default_decision: DurablePolicyDecision
    rules: list[DurablePolicyRule] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def rules_have_unique_handlers(self) -> "DurableWorkflowPolicy":
        handler_ids = [rule.handler_id for rule in self.rules]
        if len(handler_ids) != len(set(handler_ids)):
            raise ValueError("policy rules must not contain duplicate handler IDs")
        return self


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
    depends_on: list[UUID] = Field(default_factory=list, max_length=255)

    @model_serializer(mode="wrap")
    def serialize_dependency_presence(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if "depends_on" not in self.model_fields_set:
            data.pop("depends_on", None)
        return data


class DurableWorkflowInput(BaseModel):
    """Workflow submission contains Rust handler identifiers and JSON only."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    name: str = Field(min_length=1, max_length=128)
    input: JsonValue = Field(default_factory=dict)
    steps: list[DurableStepInput] = Field(min_length=1, max_length=256)
    policy: DurableWorkflowPolicy | None = None

    @model_serializer(mode="wrap")
    def serialize_optional_policy(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if "policy" not in self.model_fields_set:
            data.pop("policy", None)
        return data

    @model_validator(mode="after")
    def validate_dependencies(self) -> "DurableWorkflowInput":
        graph_mode = any("depends_on" in step.model_fields_set for step in self.steps)
        if graph_mode and any(
            "depends_on" not in step.model_fields_set or step.id is None
            for step in self.steps
        ):
            raise ValueError("graph mode requires depends_on and id on every step")
        ids = [step.id for step in self.steps if step.id is not None]
        if len(ids) != len(set(ids)):
            raise ValueError("step IDs must not contain duplicates")
        if not graph_mode:
            return self

        dependencies = {step.id: set(step.depends_on) for step in self.steps}
        for step in self.steps:
            if len(step.depends_on) != len(set(step.depends_on)):
                raise ValueError("depends_on must not contain duplicate edges")
            if step.id in step.depends_on:
                raise ValueError("steps must not depend on themselves")
            if any(dependency not in dependencies for dependency in step.depends_on):
                raise ValueError("dependencies must reference steps in this workflow")
        while dependencies:
            ready = {
                step_id for step_id, parents in dependencies.items() if not parents
            }
            if not ready:
                raise ValueError("workflow dependencies must not contain a cycle")
            dependencies = {
                step_id: parents - ready
                for step_id, parents in dependencies.items()
                if step_id not in ready
            }
        return self


class DurableWorkflow(DurableModel):
    id: UUID
    name: str
    status: WorkflowStatus
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None
    version: int


class DurableWorkflowGraphNode(DurableModel):
    step_id: UUID
    name: str
    ordinal: int
    depends_on: list[UUID]


class DurableWorkflowGraph(DurableModel):
    workflow_id: UUID
    nodes: list[DurableWorkflowGraphNode]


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
        output_field_present = "output" in self.model_fields_set
        if self.has_output and not output_field_present:
            raise ValueError("has_output requires an output field")
        if not self.has_output and self.output is not None:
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


class DurableTimelineEntry(DurableModel):
    event_id: UUID | None
    sort_id: UUID
    occurred_at: datetime | None
    recorded_at: datetime
    event_type: str
    step_id: UUID | None
    attempt_id: UUID | None
    operation_ref: str | None
    worker_id: UUID | None
    sequence: int | None
    status: str | None
    source: Literal["workflow_event", "attempt_record", "diagnostic_span"]
    trace_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    span_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{16}$")
    parent_span_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{16}$")
    duration_ms: int | None
    error_category: str | None
    fault_injected: bool | None
    result_count: int | None
    top_k: int | None
    span_sequence: int | None


TraceCompletenessReason = Literal[
    "no_attempts",
    "no_diagnostic_spans_available",
    "diagnostic_evidence_missing_for_attempts",
    "diagnostic_attempt_count_mismatch",
    "attempt_root_missing",
    "worker_reported_incomplete_capture",
    "capture_completeness_unknown",
    "worker_reported_dropped_events",
]

TraceCoverageLimitation = Literal[
    "worker_process_death_not_proven_by_lease_expiry",
    "otel_exporter_health_not_persisted",
    "unmanaged_operations_not_observed_by_contract",
    "distributed_recording_not_linked",
    "diagnostic_timestamps_are_database_receipt_times",
]


class DurableTimelinePage(DurableModel):
    workflow_id: UUID
    trace_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    entries: list[DurableTimelineEntry]
    limit: int
    offset: int
    diagnostic_status: Literal["complete", "partial", "unavailable"]
    diagnostic_reason_codes: list[TraceCompletenessReason] = Field(default_factory=list)
    diagnostic_known_limitations: list[TraceCoverageLimitation] = Field(
        default_factory=list
    )


class DurableTraceSpan(DurableModel):
    event_id: UUID
    workflow_run_id: UUID
    step_id: UUID
    attempt_id: UUID
    operation_ref: str
    worker_id: UUID
    registration_generation: int
    fencing_token: int
    trace_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    span_id: str = Field(pattern=r"^[0-9a-f]{16}$")
    parent_span_id: str | None
    span_sequence: int
    operation: str
    target: str | None
    status: str
    duration_ms: int | None
    error_category: str | None
    fault_injected: bool
    result_count: int | None
    top_k: int | None
    dropped_count: int
    capture_complete: bool = False
    recorded_at: datetime


class DurableTracePage(DurableModel):
    workflow_id: UUID
    trace_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    spans: list[DurableTraceSpan]
    limit: int
    offset: int
    status: Literal["complete", "partial", "unavailable"]
    reason_codes: list[TraceCompletenessReason] = Field(default_factory=list)
    known_limitations: list[TraceCoverageLimitation] = Field(default_factory=list)


class DurableWorkerCapabilities(DurableModel):
    runtime: Literal["rust", "python"]
    handler_ids: list[str]
    protocol_features: list[str]
    max_concurrency: int


class DurableWorker(DurableModel):
    worker_id: UUID
    instance_id: UUID
    protocol_version: Literal["worker-protocol/v1"]
    runtime_version: str
    capabilities: DurableWorkerCapabilities
    registration_generation: int
    heartbeat_sequence: int
    active_attempt_count: int | None = None
    status: Literal["REGISTERED", "ACTIVE", "DRAINING", "EXPIRED", "STOPPED"]
    available: bool
    registered_at: datetime
    last_heartbeat_at: datetime | None
    lease_expires_at: datetime


class DurableWorkerPage(DurableModel):
    items: list[DurableWorker]
    limit: int
    offset: int


class DurableWorkflowMetrics(DurableModel):
    workflow_status: str
    attempt_count: int
    scheduled_retry_count: int
    mean_attempt_duration_ms: float | None
    mean_claim_latency_ms: float | None = None
    mean_step_execution_duration_ms: float | None = None
    worker_lease_expiration_count: int | None = None
    mean_queue_wait_ms: float | None = None
    mean_result_submission_latency_ms: float | None = None
    tool_count: int
    model_count: int
    retrieval_count: int
    mean_tool_duration_ms: float | None
    mean_model_duration_ms: float | None
    mean_retrieval_duration_ms: float | None
    retrieval_failure_count: int
    evaluation_failure_count: int


class DurableWorkflowMetricsResponse(DurableModel):
    workflow_id: UUID
    aggregation_scope: Literal["one_workflow"]
    definitions: str
    metrics: DurableWorkflowMetrics


class DurableWorkflowExplanation(DurableModel):
    workflow_id: UUID
    status: str
    reason_code: str
    message: str
    evidence_status: Literal["sufficient", "insufficient"]
    evidence_ids: list[UUID]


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
