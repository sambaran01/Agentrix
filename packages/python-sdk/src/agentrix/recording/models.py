"""Strict, versioned contracts for persisted managed-tool recordings."""

import json
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentrix.artifacts import is_canonical_artifact_id


def is_canonical_uuid(value: str) -> bool:
    return is_canonical_artifact_id(value)


class RecordingCompleteness(StrEnum):
    COMPLETE = "COMPLETE"
    INCOMPLETE = "INCOMPLETE"
    FAILED = "FAILED"


class RecordingOutcome(StrEnum):
    SUCCESS_RESPONSE = "success_response"
    TOOL_ERROR = "tool_error"
    TIMEOUT_BEFORE_EXECUTION = "timeout_before_execution"
    TIMEOUT_AFTER_COMMIT = "timeout_after_commit"
    SERVICE_ERROR = "service_error"
    HANDLER_FAILURE = "handler_failure"
    IDEMPOTENT_REPLAY = "idempotent_replay"
    CANCELLED = "cancelled"
    TOOL_CALL_LIMIT = "tool_call_limit"
    MANAGED_CALL_LIMIT = "managed_call_limit"
    PROVIDER_TIMEOUT = "provider_timeout"
    PROVIDER_ERROR = "provider_error"
    RATE_LIMIT = "rate_limit"
    MALFORMED_MODEL_RESPONSE = "malformed_model_response"
    RETRIEVAL_TIMEOUT = "retrieval_timeout"
    RETRIEVAL_ERROR = "retrieval_error"
    MALFORMED_RETRIEVAL_RESPONSE = "malformed_retrieval_response"


class RecordingRunStatus(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    ERROR = "ERROR"
    TIMED_OUT = "TIMED_OUT"


class RecordingInvocationOutcome(StrEnum):
    NOT_STARTED = "not_started"
    SUCCEEDED = "succeeded"
    ERROR = "error"
    TIMED_OUT = "timed_out"


class RecordingModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False
    )


class CapturedPayload(RecordingModel):
    """Canonical JSON payload or an explicit marker for unavailable data."""

    availability: Literal["available", "redacted", "unavailable"]
    canonical_json: str | None = None
    unavailable_reason: (
        Literal[
            "sensitive_field",
            "not_json_compatible",
            "payload_size_limit",
            "unsupported_canonicalization",
        ]
        | None
    ) = None
    unavailable_paths: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_availability(self) -> "CapturedPayload":
        if self.availability == "available":
            if (
                self.canonical_json is None
                or self.unavailable_reason is not None
                or self.unavailable_paths
            ):
                raise ValueError("available payloads require canonical JSON only")
        elif self.canonical_json is not None or self.unavailable_reason is None:
            raise ValueError("unavailable payloads require a reason and no JSON value")
        if self.availability == "redacted" and not self.unavailable_paths:
            raise ValueError("redacted payloads require unavailable paths")
        return self


class RecordingFailure(RecordingModel):
    code: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=256)


class RecordingErrorDetails(RecordingModel):
    code: str = Field(min_length=1, max_length=64)
    exception_type: str | None = Field(default=None, max_length=128)
    provider_request_id: str | None = Field(default=None, min_length=1, max_length=256)
    limit: int | None = Field(default=None, gt=0)
    invocation_number: int | None = Field(default=None, gt=0)


type RecordingFaultBehavior = Literal[
    "timeout_before_execution",
    "timeout_after_commit",
    "error_response",
    "provider_timeout",
    "provider_error",
    "rate_limit",
    "malformed_output",
    "empty_response",
    "retrieval_timeout",
    "empty_results",
    "partial_results",
    "stale_document",
    "malformed_response",
    "backend_error",
    "connection_failure",
    "increased_latency",
    "duplicate_documents",
    "irrelevant_document_injection",
    "contradictory_document_injection",
    "score_perturbation",
    "result_reordering",
    "metadata_omission",
    "missing_citation_identifiers",
    "truncated_document_content",
    "embedding_dimension_mismatch",
    "provider_unavailable",
    "partial_provider_response",
    "retry_exhaustion",
    "context_overflow",
    "invalid_tool_call",
    "invalid_tool_arguments",
]

_SCHEMA_V5_FAULT_BEHAVIORS = frozenset(
    {
        "provider_unavailable",
        "partial_provider_response",
        "retry_exhaustion",
        "context_overflow",
        "invalid_tool_call",
        "invalid_tool_arguments",
    }
)

type RecordingFaultMetadata = Literal[
    "empty_results",
    "partial_results",
    "connection_failure",
    "increased_latency",
    "duplicate_documents",
    "irrelevant_document_injection",
    "contradictory_document_injection",
    "score_perturbation",
    "result_reordering",
    "metadata_omission",
    "missing_citation_identifiers",
    "truncated_document_content",
    "embedding_dimension_mismatch",
]


class RecordingInteraction(RecordingModel):
    sequence: int = Field(gt=0)
    interaction_id: str
    tool_identifier: str = Field(min_length=1, max_length=256)
    boundary_type: Literal["tool", "model", "retriever"] | None = None
    operation: Literal["call", "generate", "search"] | None = None
    fault_behavior: RecordingFaultBehavior | None = None
    fault_metadata: tuple[RecordingFaultMetadata, ...] | None = None
    fault_seed: int | None = Field(default=None, ge=-(2**63), le=2**63 - 1)
    fault_latency_ms: int | None = Field(default=None, ge=0, le=30_000)
    invocation_id: str
    invocation_event_id: str
    attempt_ids: tuple[str, ...] = ()
    event_ids: tuple[str, ...] = ()
    request_arguments: CapturedPayload
    idempotency_key: CapturedPayload | None = None
    response: CapturedPayload | None = None
    error: RecordingErrorDetails | None = None
    outcome: RecordingOutcome
    effect_ids: tuple[str, ...] = ()
    started_at: datetime
    ended_at: datetime
    duration_seconds: float = Field(ge=0)

    @model_validator(mode="after")
    def validate_interaction(self) -> "RecordingInteraction":
        if not is_canonical_uuid(self.interaction_id):
            raise ValueError("interaction_id must be a canonical UUID")
        if not is_canonical_uuid(self.invocation_id):
            raise ValueError("invocation_id must be a canonical UUID")
        if not is_canonical_uuid(self.invocation_event_id):
            raise ValueError("invocation_event_id must be a canonical UUID")
        if any(not is_canonical_uuid(value) for value in self.attempt_ids):
            raise ValueError("attempt_ids must contain canonical UUIDs")
        if any(not is_canonical_uuid(value) for value in self.event_ids):
            raise ValueError("event_ids must contain canonical UUIDs")
        if any(not is_canonical_uuid(value) for value in self.effect_ids):
            raise ValueError("effect_ids must contain canonical UUIDs")
        if self.started_at.tzinfo is None or self.ended_at.tzinfo is None:
            raise ValueError("interaction timestamps must include a timezone")
        if self.ended_at < self.started_at:
            raise ValueError("interaction end must not precede its start")
        success = self.outcome in (
            RecordingOutcome.SUCCESS_RESPONSE,
            RecordingOutcome.IDEMPOTENT_REPLAY,
        )
        if success and (self.response is None or self.error is not None):
            raise ValueError("successful interactions require a response only")
        if not success and (self.response is not None or self.error is None):
            raise ValueError(
                "interaction outcome must have exactly a response or error"
            )
        return self


class RecordingCompletenessMetadata(RecordingModel):
    status: RecordingCompleteness
    scope: Literal[
        "agentrix_registered_tool_boundary", "agentrix_managed_boundaries"
    ] = "agentrix_registered_tool_boundary"
    observed_interactions: int = Field(ge=0)
    captured_interactions: int = Field(ge=0)
    unfinished_interactions: int = Field(ge=0)
    omitted_interactions: int = Field(ge=0)


class RecordingExecutionMetadata(RecordingModel):
    run_status: RecordingRunStatus
    invocation_outcome: RecordingInvocationOutcome
    started_at: datetime
    ended_at: datetime
    duration_seconds: float = Field(ge=0)


class Recording(RecordingModel):
    recording_schema_version: Literal[1, 2, 3, 4, 5, 6, 7] = 1
    canonicalization_version: str = Field(
        default="agentrix-json-v1", min_length=1, max_length=64
    )
    recording_id: str
    source_run_id: str
    scenario_identifier: str = Field(min_length=1, max_length=256)
    scenario_schema_version: int = Field(gt=0)
    agent_identifier: str = Field(min_length=1, max_length=256)
    agent_input: CapturedPayload | None = None
    created_at: datetime
    completeness: RecordingCompletenessMetadata
    interactions: tuple[RecordingInteraction, ...] = ()
    execution_metadata: RecordingExecutionMetadata | None = None

    @model_validator(mode="after")
    def validate_recording(self) -> "Recording":
        if not is_canonical_uuid(self.recording_id):
            raise ValueError("recording_id must be a canonical UUID")
        if not is_canonical_uuid(self.source_run_id):
            raise ValueError("source_run_id must be a canonical UUID")
        if self.created_at.tzinfo is None:
            raise ValueError("created_at must include a timezone")
        if self.recording_schema_version == 1:
            if self.completeness.scope != "agentrix_registered_tool_boundary" or any(
                interaction.boundary_type is not None
                or interaction.operation is not None
                or interaction.fault_behavior is not None
                for interaction in self.interactions
            ):
                raise ValueError("schema-v1 recordings only support registered tools")
        elif self.completeness.scope != "agentrix_managed_boundaries" or any(
            interaction.boundary_type is None or interaction.operation is None
            for interaction in self.interactions
        ):
            raise ValueError("schema-v2 recordings require typed managed boundaries")
        if self.recording_schema_version in (2, 3, 4, 5, 6, 7):
            expected_operations = {
                "tool": "call",
                "model": "generate",
                "retriever": "search",
            }
            for interaction in self.interactions:
                if (
                    interaction.operation
                    != expected_operations[interaction.boundary_type or "tool"]
                ):
                    raise ValueError(
                        "interaction operation does not match its boundary type"
                    )
                if interaction.boundary_type != "tool" and interaction.effect_ids:
                    raise ValueError(
                        "model and retrieval interactions cannot contain effects"
                    )
        if self.recording_schema_version in (1, 2) and any(
            interaction.fault_metadata is not None
            or interaction.fault_seed is not None
            or interaction.fault_latency_ms is not None
            or interaction.fault_behavior
            in {
                "connection_failure",
                "increased_latency",
                "duplicate_documents",
                "irrelevant_document_injection",
                "contradictory_document_injection",
                "score_perturbation",
                "result_reordering",
                "metadata_omission",
                "missing_citation_identifiers",
                "truncated_document_content",
                "embedding_dimension_mismatch",
            }
            for interaction in self.interactions
        ):
            raise ValueError("retrieval fault metadata requires schema version 3")
        if self.recording_schema_version < 5 and any(
            interaction.fault_behavior in _SCHEMA_V5_FAULT_BEHAVIORS
            for interaction in self.interactions
        ):
            raise ValueError("new provider and tool faults require schema version 5")
        if _has_provider_metadata(
            self.interactions
        ) and self.recording_schema_version not in (4, 5, 6, 7):
            raise ValueError(
                "provider model and failure request metadata require schema "
                "version 4, 5, 6, or 7"
            )
        if _has_extended_model_contract(
            self.interactions
        ) and self.recording_schema_version not in (6, 7):
            raise ValueError(
                "extended managed model contracts require schema version 6 or 7"
            )
        if (
            _has_gemini_tool_continuation_metadata(self.interactions)
            and self.recording_schema_version != 7
        ):
            raise ValueError(
                "Gemini tool continuation metadata requires schema version 7"
            )
        if any(
            interaction.boundary_type != "retriever"
            and (
                interaction.fault_metadata is not None
                or interaction.fault_seed is not None
                or interaction.fault_latency_ms is not None
            )
            for interaction in self.interactions
        ):
            raise ValueError(
                "retrieval fault metadata requires a retriever interaction"
            )
        if self.execution_metadata is not None and (
            self.execution_metadata.started_at.tzinfo is None
            or self.execution_metadata.ended_at.tzinfo is None
        ):
            raise ValueError("execution metadata timestamps must include a timezone")
        sequences = tuple(item.sequence for item in self.interactions)
        if sequences != tuple(range(1, len(sequences) + 1)):
            raise ValueError("interaction sequences must be contiguous and ordered")
        if len({item.interaction_id for item in self.interactions}) != len(
            self.interactions
        ):
            raise ValueError("interaction identifiers must be unique")
        if self.completeness.captured_interactions != len(self.interactions):
            raise ValueError("captured interaction count does not match records")
        if (
            self.completeness.observed_interactions
            != self.completeness.captured_interactions
            + self.completeness.omitted_interactions
        ):
            raise ValueError("observed interaction count does not match capture counts")
        if self.completeness.status is RecordingCompleteness.COMPLETE and (
            self.completeness.unfinished_interactions
            or self.completeness.omitted_interactions
        ):
            raise ValueError(
                "complete recordings cannot contain unfinished or omitted interactions"
            )
        return self


def _has_provider_metadata(interactions: tuple[RecordingInteraction, ...]) -> bool:
    for interaction in interactions:
        if interaction.boundary_type != "model":
            continue
        if (
            interaction.error is not None
            and interaction.error.provider_request_id is not None
        ):
            return True
        response = interaction.response
        if response is None or response.canonical_json is None:
            continue
        try:
            payload = json.loads(response.canonical_json)
        except (json.JSONDecodeError, RecursionError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get("provider_model_id") is not None:
            return True
    return False


def _has_extended_model_contract(
    interactions: tuple[RecordingInteraction, ...],
) -> bool:
    for interaction in interactions:
        if interaction.boundary_type != "model":
            continue
        for captured in (interaction.request_arguments, interaction.response):
            if captured is None or captured.canonical_json is None:
                continue
            try:
                payload = json.loads(captured.canonical_json)
            except (json.JSONDecodeError, RecursionError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            if (
                payload.get("response_format") is not None
                or payload.get("finish_reason") is not None
                or payload.get("safety_blocked") is True
                or payload.get("provider_metadata")
            ):
                return True
            messages = payload.get("messages")
            if isinstance(messages, list) and any(
                isinstance(message, dict) and message.get("tool_calls")
                for message in messages
            ):
                return True
            calls = payload.get("tool_calls")
            if isinstance(calls, list) and any(
                isinstance(call, dict) and "call_id" not in call for call in calls
            ):
                return True
    return False


def _has_gemini_tool_continuation_metadata(
    interactions: tuple[RecordingInteraction, ...],
) -> bool:
    for interaction in interactions:
        if interaction.boundary_type != "model":
            continue
        for captured in (interaction.request_arguments, interaction.response):
            if captured is None or captured.canonical_json is None:
                continue
            try:
                payload = json.loads(captured.canonical_json)
            except (json.JSONDecodeError, RecursionError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            candidates: list[object] = []
            messages = payload.get("messages")
            if isinstance(messages, list):
                for message in messages:
                    if isinstance(message, dict) and isinstance(
                        message.get("tool_calls"), list
                    ):
                        candidates.extend(message["tool_calls"])
            calls = payload.get("tool_calls")
            if isinstance(calls, list):
                candidates.extend(calls)
            if any(
                isinstance(call, dict)
                and isinstance(call.get("provider_metadata"), dict)
                and call["provider_metadata"].get("gemini_thought_signature")
                for call in candidates
            ):
                return True
    return False
