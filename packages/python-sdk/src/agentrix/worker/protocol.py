"""Strict Python models for the authenticated worker-protocol/v1 wire format."""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    RootModel,
    field_validator,
    model_validator,
)

from agentrix.durable.models import ErrorCategory
from agentrix.recording.canonical import canonicalize_json_value
from agentrix.scenarios.models import JsonValue

WORKER_PROTOCOL_V1: Final = "worker-protocol/v1"
MAX_CAPABILITIES = 128
MAX_HANDLER_ID_BYTES = 64
MAX_RUNTIME_VERSION_BYTES = 64
MAX_REMOTE_TASKS_PER_CLAIM = 1
MAX_REMOTE_RESULT_BYTES = 1_048_576
MAX_WORKER_METADATA_BYTES = 16_384
MAX_WORKER_JSON_DEPTH = 32
MAX_DIAGNOSTIC_SPANS_PER_BATCH = 128


def _uuid_value(value: object) -> object:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        raise ValueError("must be a canonical UUID")
    try:
        parsed = UUID(value)
    except ValueError:
        raise ValueError("must be a canonical UUID") from None
    if str(parsed) != value:
        raise ValueError("must be a canonical lowercase hyphenated UUID")
    return parsed


def _aware_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return value


def _parse_datetime(value: object) -> object:
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("timestamp must be ISO 8601") from None
    return value


def _enum_value(enum_type: type[StrEnum]) -> object:
    def parse(value: object) -> object:
        if isinstance(value, enum_type):
            return value
        if isinstance(value, str):
            try:
                return enum_type(value)
            except ValueError:
                raise ValueError("unsupported protocol enum value") from None
        return value

    return parse


def _valid_json(
    value: JsonValue | None,
    *,
    maximum_bytes: int = MAX_REMOTE_RESULT_BYTES,
    maximum_depth: int = MAX_WORKER_JSON_DEPTH,
) -> JsonValue | None:
    if value is None:
        return None
    encoded = canonicalize_json_value(value, max_bytes=maximum_bytes)
    if len(encoded.encode("utf-8")) > maximum_bytes:
        raise ValueError("JSON payload exceeds the protocol size limit")
    if _json_depth(value) > maximum_depth:
        raise ValueError("JSON payload exceeds the protocol nesting limit")
    return value


def _json_depth(value: JsonValue, depth: int = 0) -> int:
    if isinstance(value, dict):
        return max((depth, *(_json_depth(item, depth + 1) for item in value.values())))
    if isinstance(value, list):
        return max((depth, *(_json_depth(item, depth + 1) for item in value)))
    return depth


def _valid_identifier(value: str) -> str:
    try:
        encoded = value.encode("ascii")
    except UnicodeEncodeError:
        raise ValueError("handler identifiers must contain ASCII characters") from None
    if (
        not encoded
        or len(encoded) > MAX_HANDLER_ID_BYTES
        or not (97 <= encoded[0] <= 122 or 48 <= encoded[0] <= 57)
        or any(
            not (97 <= byte <= 122 or 48 <= byte <= 57 or byte in b"._-")
            for byte in encoded
        )
    ):
        raise ValueError("handler identifier is invalid")
    return value


type CanonicalUUID = Annotated[UUID, BeforeValidator(_uuid_value)]
type AwareDateTime = Annotated[
    datetime, BeforeValidator(_parse_datetime), AfterValidator(_aware_datetime)
]


class WorkerRequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class WorkerResponseModel(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)


class WorkerFeature(StrEnum):
    REGISTRATION_V1 = "registration_v1"
    HEARTBEATS_V1 = "heartbeats_v1"
    GRACEFUL_STOP_V1 = "graceful_stop_v1"
    TASK_EXECUTION_V1 = "task_execution_v1"
    PYTHON_EXECUTION_V1 = "python_execution_v1"


class PythonRuntime(StrEnum):
    PYTHON = "python"


class WorkerHeartbeatStatus(StrEnum):
    ACTIVE = "ACTIVE"
    DRAINING = "DRAINING"
    STOPPED = "STOPPED"


class WorkerLifecycleStatus(StrEnum):
    REGISTERED = "REGISTERED"
    ACTIVE = "ACTIVE"
    DRAINING = "DRAINING"
    EXPIRED = "EXPIRED"
    STOPPED = "STOPPED"


type LifecycleStatusValue = Annotated[
    WorkerLifecycleStatus, BeforeValidator(_enum_value(WorkerLifecycleStatus))
]
type HeartbeatStatusValue = Annotated[
    WorkerHeartbeatStatus, BeforeValidator(_enum_value(WorkerHeartbeatStatus))
]
type ErrorCategoryValue = Annotated[
    ErrorCategory, BeforeValidator(_enum_value(ErrorCategory))
]


class WorkerCapabilities(WorkerRequestModel):
    runtime: PythonRuntime
    handler_ids: tuple[str, ...] = Field(max_length=MAX_CAPABILITIES)
    protocol_features: tuple[WorkerFeature, ...] = Field(max_length=MAX_CAPABILITIES)
    max_concurrency: int = Field(ge=1, le=1024)

    @field_validator("handler_ids", "protocol_features", mode="before")
    @classmethod
    def immutable_collections(cls, value: object) -> object:
        if isinstance(value, list):
            return tuple(value)
        return value

    @field_validator("handler_ids")
    @classmethod
    def handler_identifiers_are_unique_and_valid(
        cls, value: tuple[str, ...]
    ) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("handler identifiers must be unique")
        return tuple(_valid_identifier(identifier) for identifier in value)

    @field_validator("protocol_features")
    @classmethod
    def protocol_features_are_unique(
        cls, value: tuple[WorkerFeature, ...]
    ) -> tuple[WorkerFeature, ...]:
        if len(set(value)) != len(value):
            raise ValueError("protocol features must be unique")
        return value


class WorkerRegisterRequest(WorkerRequestModel):
    protocol_version: Literal["worker-protocol/v1"] = "worker-protocol/v1"
    worker_id: CanonicalUUID
    instance_id: CanonicalUUID
    runtime_version: str = Field(min_length=1, max_length=MAX_RUNTIME_VERSION_BYTES)
    capabilities: WorkerCapabilities
    metadata: JsonValue | None = None

    @field_validator("runtime_version")
    @classmethod
    def runtime_version_is_visible(cls, value: str) -> str:
        if not value.strip() or any(ord(character) < 32 for character in value):
            raise ValueError("runtime_version must be visible non-empty text")
        return value

    @field_validator("metadata")
    @classmethod
    def metadata_is_bounded(cls, value: JsonValue | None) -> JsonValue | None:
        return _valid_json(
            value,
            maximum_bytes=MAX_WORKER_METADATA_BYTES,
            maximum_depth=16,
        )


class WorkerRegistrationResponse(WorkerResponseModel):
    protocol_version: Literal["worker-protocol/v1"]
    worker_id: CanonicalUUID
    instance_id: CanonicalUUID
    registration_generation: int = Field(ge=1, le=2**63 - 1)
    heartbeat_interval_ms: int = Field(gt=0, le=600_000)
    lease_duration_ms: int = Field(gt=0, le=600_000)
    server_time: AwareDateTime
    lease_expires_at: AwareDateTime
    status: LifecycleStatusValue


class WorkerHeartbeatRequest(WorkerRequestModel):
    protocol_version: Literal["worker-protocol/v1"] = "worker-protocol/v1"
    instance_id: CanonicalUUID
    registration_generation: int = Field(ge=1, le=2**63 - 1)
    sequence: int = Field(ge=1, le=2**63 - 1)
    status: HeartbeatStatusValue
    health: JsonValue | None = None

    @field_validator("health")
    @classmethod
    def health_metadata_is_bounded(cls, value: JsonValue | None) -> JsonValue | None:
        return _valid_json(
            value, maximum_bytes=MAX_WORKER_METADATA_BYTES, maximum_depth=16
        )


class WorkerHeartbeatResponse(WorkerResponseModel):
    protocol_version: Literal["worker-protocol/v1"]
    worker_id: CanonicalUUID
    instance_id: CanonicalUUID
    registration_generation: int = Field(ge=1, le=2**63 - 1)
    sequence: int = Field(ge=1, le=2**63 - 1)
    duplicate: bool
    status: LifecycleStatusValue
    last_heartbeat_at: AwareDateTime
    lease_expires_at: AwareDateTime
    server_time: AwareDateTime


class RetryPolicy(WorkerResponseModel):
    max_attempts: int = Field(ge=1, le=10)
    initial_delay_ms: int = Field(ge=50, le=300_000)
    max_delay_ms: int = Field(ge=50, le=300_000)
    backoff_multiplier_milli: int = Field(ge=1000, le=10_000)
    jitter_percent: int = Field(ge=0, le=50)
    retryable_error_categories: tuple[ErrorCategoryValue, ...]
    handler_safety: Literal[
        "NON_REPEATABLE", "PURE", "PROVIDER_IDEMPOTENT", "RECONCILIABLE"
    ]

    @model_validator(mode="after")
    def validate_policy(self) -> RetryPolicy:
        if self.max_delay_ms < self.initial_delay_ms:
            raise ValueError("max_delay_ms must cover initial_delay_ms")
        if len(set(self.retryable_error_categories)) != len(
            self.retryable_error_categories
        ):
            raise ValueError("retryable_error_categories must be unique")
        return self

    @field_validator("retryable_error_categories", mode="before")
    @classmethod
    def immutable_error_categories(cls, value: object) -> object:
        if isinstance(value, list):
            return tuple(value)
        return value


class TaskClaimRequest(WorkerRequestModel):
    protocol_version: Literal["worker-protocol/v1"] = "worker-protocol/v1"
    registration_generation: int = Field(ge=1, le=2**63 - 1)
    max_tasks: int = Field(ge=1, le=MAX_REMOTE_TASKS_PER_CLAIM)


class CredentialEnvelope(WorkerResponseModel):
    """Attempt-bound ciphertext; the decrypted secret is never on the wire."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    credential_id: CanonicalUUID
    provider_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    model_id: str = Field(
        min_length=1,
        max_length=200,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$",
    )
    nonce_hex: str = Field(pattern=r"^[0-9a-f]{24}$")
    # AES-GCM appends its 16-byte authentication tag to the ciphertext.
    ciphertext_hex: str = Field(
        min_length=34, max_length=8224, pattern=r"^(?:[0-9a-f]{2})+$"
    )
    associated_data: str = Field(min_length=1, max_length=512)


class WorkerCredentialRequest(WorkerRequestModel):
    registration_generation: int = Field(ge=1, le=2**63 - 1)
    workflow_id: CanonicalUUID
    step_id: CanonicalUUID
    attempt_id: CanonicalUUID
    fencing_token: int = Field(ge=1, le=2**63 - 1)
    credential_id: CanonicalUUID
    provider_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    model_id: str = Field(
        min_length=1,
        max_length=200,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$",
    )


class WorkerCredentialResponse(WorkerResponseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    credential_id: CanonicalUUID
    provider_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    model_id: str = Field(
        min_length=1,
        max_length=200,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$",
    )
    nonce_hex: str = Field(pattern=r"^[0-9a-f]{24}$")
    ciphertext_hex: str = Field(
        min_length=34,
        max_length=8224,
        pattern=r"^(?:[0-9a-f]{2})+$",
    )
    associated_data: str = Field(min_length=1, max_length=512)
    inference_attempt_id: CanonicalUUID

    def envelope(self) -> CredentialEnvelope:
        return CredentialEnvelope(
            credential_id=self.credential_id,
            provider_id=self.provider_id,
            model_id=self.model_id,
            nonce_hex=self.nonce_hex,
            ciphertext_hex=self.ciphertext_hex,
            associated_data=self.associated_data,
        )


class InferenceLifecycleRequest(WorkerRequestModel):
    registration_generation: int = Field(ge=1, le=2**63 - 1)
    workflow_id: CanonicalUUID
    step_id: CanonicalUUID
    attempt_id: CanonicalUUID
    fencing_token: int = Field(ge=1, le=2**63 - 1)
    inference_attempt_id: CanonicalUUID


class InferenceCompletionRequest(InferenceLifecycleRequest):
    request_id: str | None = Field(default=None, max_length=256)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    latency_ms: int = Field(ge=0, le=3_600_000)
    finish_reason: str | None = Field(default=None, max_length=64)
    result: JsonValue


class TaskAssignment(WorkerResponseModel):
    protocol_version: Literal["worker-protocol/v1"]
    worker_id: CanonicalUUID
    registration_generation: int = Field(ge=1, le=2**63 - 1)
    workflow_id: CanonicalUUID
    step_id: CanonicalUUID
    attempt_id: CanonicalUUID
    attempt_number: int = Field(ge=1, le=2**63 - 1)
    handler_id: str
    input: JsonValue | None = None
    operation_id: CanonicalUUID
    fencing_token: int = Field(ge=1, le=2**63 - 1)
    lease_expires_at: AwareDateTime
    lease_heartbeat_interval_ms: int = Field(default=1000, gt=0, le=600_000)
    execution_deadline_at: AwareDateTime
    execution_timeout_ms: int = Field(gt=0, le=3_600_000)
    retry_policy: RetryPolicy
    trace_id: str | None = None
    traceparent: str | None = None

    @field_validator("handler_id")
    @classmethod
    def assignment_handler_is_valid(cls, value: str) -> str:
        return _valid_identifier(value)

    @field_validator("input")
    @classmethod
    def assignment_input_is_bounded(cls, value: JsonValue | None) -> JsonValue | None:
        return _valid_json(value)

    @model_validator(mode="after")
    def trace_context_matches_workflow(self) -> TaskAssignment:
        if self.trace_id is not None and self.trace_id != self.workflow_id.hex:
            raise ValueError("trace_id must match workflow identity")
        if self.traceparent is not None:
            match = re.fullmatch(
                r"00-([0-9a-f]{32})-([0-9a-f]{16})-01", self.traceparent
            )
            if (
                match is None
                or match.group(1) != self.effective_trace_id
                or match.group(2) != self.attempt_id.hex[:16]
                or int(match.group(1), 16) == 0
                or int(match.group(2), 16) == 0
            ):
                raise ValueError("traceparent must identify this workflow and attempt")
        return self

    @property
    def has_input(self) -> bool:
        return "input" in self.model_fields_set

    @property
    def effective_trace_id(self) -> str:
        return self.trace_id or self.workflow_id.hex

    @property
    def effective_attempt_span_id(self) -> str:
        if self.traceparent is not None:
            return self.traceparent.split("-")[2]
        return self.attempt_id.hex[:16]


class DiagnosticOperation(StrEnum):
    ATTEMPT = "attempt"
    TOOL = "tool"
    MODEL = "model"
    RETRIEVAL = "retrieval"
    GRAPH = "graph"
    GRAPH_NODE = "graph_node"
    CHAIN = "chain"
    EVALUATION = "evaluation"


class DiagnosticStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    CANCELLED = "cancelled"


_TRACE_ID = re.compile(r"^[0-9a-f]{32}$")
_SPAN_ID = re.compile(r"^[0-9a-f]{16}$")


class DiagnosticSpan(WorkerRequestModel):
    event_id: CanonicalUUID
    workflow_id: CanonicalUUID
    step_id: CanonicalUUID
    attempt_id: CanonicalUUID
    operation_id: CanonicalUUID
    registration_generation: int = Field(ge=1, le=2**63 - 1)
    fencing_token: int = Field(ge=1, le=2**63 - 1)
    trace_id: str = Field(pattern=_TRACE_ID)
    span_id: str = Field(pattern=_SPAN_ID)
    sequence: int = Field(ge=1, le=MAX_DIAGNOSTIC_SPANS_PER_BATCH)
    parent_span_id: str | None = Field(default=None, pattern=_SPAN_ID)
    operation: DiagnosticOperation
    target: str | None = Field(default=None, min_length=1, max_length=64)
    status: DiagnosticStatus
    duration_ms: int | None = Field(default=None, ge=0, le=3_600_000)
    error_category: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,63}$")
    fault_injected: bool = False
    result_count: int | None = Field(default=None, ge=0, le=100_000)
    top_k: int | None = Field(default=None, ge=0, le=100_000)

    @model_validator(mode="after")
    def identity_and_span_ids_are_valid(self) -> DiagnosticSpan:
        if self.trace_id != self.workflow_id.hex:
            raise ValueError("trace_id must match workflow identity")
        if int(self.span_id, 16) == 0 or (
            self.parent_span_id is not None and int(self.parent_span_id, 16) == 0
        ):
            raise ValueError("span identifiers cannot be all zero")
        if self.target is not None:
            _valid_identifier(self.target)
        return self


class DiagnosticSpanBatch(WorkerRequestModel):
    protocol_version: Literal["worker-protocol/v1"] = "worker-protocol/v1"
    registration_generation: int = Field(ge=1, le=2**63 - 1)
    dropped_count: int = Field(default=0, ge=0, le=10_000)
    capture_complete: bool = False
    spans: tuple[DiagnosticSpan, ...] = Field(
        min_length=1, max_length=MAX_DIAGNOSTIC_SPANS_PER_BATCH
    )

    @field_validator("spans", mode="before")
    @classmethod
    def immutable_spans(cls, value: object) -> object:
        return tuple(value) if isinstance(value, list) else value

    @model_validator(mode="after")
    def batch_identities_are_consistent(self) -> DiagnosticSpanBatch:
        if self.capture_complete and self.dropped_count > 0:
            raise ValueError("complete diagnostic capture cannot report dropped spans")
        event_ids = [span.event_id for span in self.spans]
        if len(set(event_ids)) != len(event_ids):
            raise ValueError("diagnostic event identifiers must be unique")
        if any(
            span.registration_generation != self.registration_generation
            for span in self.spans
        ):
            raise ValueError("diagnostic registration generation does not match batch")
        return self


class AssignedTask(WorkerResponseModel):
    status: Literal["assigned"]
    task: TaskAssignment


class NoWorkAvailable(WorkerResponseModel):
    status: Literal["no_work_available"]
    retry_after_ms: int = Field(ge=0, le=60_000)


class TaskClaimResponse(
    RootModel[Annotated[AssignedTask | NoWorkAvailable, Field(discriminator="status")]]
):
    @property
    def status(self) -> str:
        return self.root.status

    @property
    def task(self) -> TaskAssignment | None:
        return self.root.task if isinstance(self.root, AssignedTask) else None


class StepLeaseHeartbeatRequest(WorkerRequestModel):
    protocol_version: Literal["worker-protocol/v1"] = "worker-protocol/v1"
    registration_generation: int = Field(ge=1, le=2**63 - 1)
    attempt_id: CanonicalUUID
    fencing_token: int = Field(ge=1, le=2**63 - 1)


class RenewedLease(WorkerResponseModel):
    status: Literal["renewed"]
    lease_expires_at: AwareDateTime


class LostLease(WorkerResponseModel):
    status: Literal["lease_lost"]


class StepLeaseHeartbeatResponse(
    RootModel[Annotated[RenewedLease | LostLease, Field(discriminator="status")]]
):
    pass


class SucceededOutcome(WorkerRequestModel):
    outcome: Literal["succeeded"]
    output: JsonValue

    @field_validator("output")
    @classmethod
    def result_is_bounded(cls, value: JsonValue) -> JsonValue:
        _valid_json(value)
        return value


class FailedOutcome(WorkerRequestModel):
    outcome: Literal["failed"]
    error_code: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    category: ErrorCategoryValue


type TaskResultOutcome = Annotated[
    SucceededOutcome | FailedOutcome, Field(discriminator="outcome")
]


class TaskResultSubmission(WorkerRequestModel):
    protocol_version: Literal["worker-protocol/v1"] = "worker-protocol/v1"
    registration_generation: int = Field(ge=1, le=2**63 - 1)
    attempt_id: CanonicalUUID
    fencing_token: int = Field(ge=1, le=2**63 - 1)
    outcome: TaskResultOutcome

    @model_validator(mode="after")
    def submission_is_bounded(self) -> TaskResultSubmission:
        payload = self.model_dump(mode="json", exclude_none=False)
        canonical = canonicalize_json_value(payload, max_bytes=MAX_REMOTE_RESULT_BYTES)
        if len(canonical.encode()) > MAX_REMOTE_RESULT_BYTES:
            raise ValueError("result submission exceeds the protocol size limit")
        return self


class TaskResultAcknowledgement(WorkerResponseModel):
    protocol_version: Literal["worker-protocol/v1"]
    attempt_id: CanonicalUUID
    accepted: bool
    duplicate: bool
    retry_decision: str | None


class CoordinatorErrorDetail(WorkerResponseModel):
    code: str
    message: str


class CoordinatorErrorEnvelope(WorkerResponseModel):
    error: CoordinatorErrorDetail
