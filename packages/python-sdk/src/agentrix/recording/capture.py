"""Per-run capture of Agentrix-managed tool interactions."""

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast
from uuid import uuid4

from agentrix.recording.canonical import (
    CanonicalSizeLimitError,
    canonicalize_json_value,
)
from agentrix.recording.models import (
    CapturedPayload,
    Recording,
    RecordingCompleteness,
    RecordingCompletenessMetadata,
    RecordingErrorDetails,
    RecordingExecutionMetadata,
    RecordingFailure,
    RecordingFaultBehavior,
    RecordingInteraction,
    RecordingInvocationOutcome,
    RecordingOutcome,
    RecordingRunStatus,
)

MAX_CAPTURED_PAYLOAD_BYTES = 256 * 1024
MAX_CAPTURED_TOTAL_BYTES = 4 * 1024 * 1024
MAX_RECORDING_INTERACTIONS = 2048


class EventLike(Protocol):
    @property
    def event_id(self) -> str: ...

    @property
    def invocation_id(self) -> str: ...

    @property
    def attempt_id(self) -> str | None: ...

    @property
    def event_type(self) -> object: ...

    @property
    def metadata(self) -> Mapping[str, object]: ...

    @property
    def error_code(self) -> str | None: ...

    @property
    def exception_type(self) -> str | None: ...


class EffectLike(Protocol):
    @property
    def effect_id(self) -> str: ...

    @property
    def invocation_id(self) -> str: ...


@dataclass(slots=True)
class _ObservedInteraction:
    sequence: int
    interaction_id: str
    tool_identifier: str
    boundary_type: str | None
    operation: str | None
    fault_behavior: str | None
    fault_metadata: tuple[str, ...] | None
    fault_seed: int | None
    fault_latency_ms: int | None
    provider_metadata_present: bool
    model_contract_schema_present: bool
    provider_tool_metadata_schema_present: bool
    invocation_id: str
    invocation_event_id: str
    request_arguments: CapturedPayload
    idempotency_key: CapturedPayload | None
    started_at: datetime
    started_monotonic: float
    response: CapturedPayload | None = None
    error: RecordingErrorDetails | None = None
    outcome: RecordingOutcome | None = None
    attempt_ids: tuple[str, ...] = ()
    event_ids: tuple[str, ...] = ()
    effect_ids: tuple[str, ...] = ()
    ended_at: datetime | None = None
    duration_seconds: float = 0.0


class RecordingCapture:
    """Collect managed boundary observations for a single run."""

    def __init__(
        self,
        *,
        recording_id: str,
        source_run_id: str,
        scenario_identifier: str,
        scenario_schema_version: int,
        agent_identifier: str,
        agent_input: object,
    ) -> None:
        self.recording_id = recording_id
        self.source_run_id = source_run_id
        self.scenario_identifier = scenario_identifier
        self.scenario_schema_version = scenario_schema_version
        self.agent_identifier = agent_identifier
        self.created_at = datetime.now(UTC)
        self._interactions: dict[str, _ObservedInteraction] = {}
        self._observed_interactions = 0
        self._omitted_interactions = 0
        self._unfinished_interactions = 0
        self._captured_payload_bytes = 0
        self._failure: RecordingFailure | None = None
        self.agent_input = self._capture_payload(agent_input)

    @property
    def failure(self) -> RecordingFailure | None:
        return self._failure

    def begin_interaction(
        self,
        *,
        tool_identifier: str,
        invocation_id: str,
        invocation_event_id: str,
        arguments: object,
        idempotency_key: str | None,
        boundary_type: str | None = None,
        operation: str | None = None,
    ) -> None:
        self._observed_interactions += 1
        if self._observed_interactions > MAX_RECORDING_INTERACTIONS:
            self._omitted_interactions += 1
            return
        try:
            request = self._capture_payload(arguments)
            key = (
                None
                if idempotency_key is None
                else self._capture_payload(idempotency_key)
            )
            sequence = len(self._interactions) + 1
            self._interactions[invocation_id] = _ObservedInteraction(
                sequence=sequence,
                interaction_id=str(uuid4()),
                tool_identifier=tool_identifier,
                boundary_type=boundary_type,
                operation=operation,
                fault_behavior=None,
                fault_metadata=None,
                fault_seed=None,
                fault_latency_ms=None,
                provider_metadata_present=False,
                model_contract_schema_present=(
                    boundary_type == "model" and _has_extended_model_contract(arguments)
                ),
                provider_tool_metadata_schema_present=(
                    boundary_type == "model" and _has_provider_tool_metadata(arguments)
                ),
                invocation_id=invocation_id,
                invocation_event_id=invocation_event_id,
                request_arguments=request,
                idempotency_key=key,
                started_at=datetime.now(UTC),
                started_monotonic=time.monotonic(),
            )
        except Exception:
            self._omitted_interactions += 1
            self._set_failure()

    def finish_interaction(
        self,
        invocation_id: str,
        *,
        response: object | None,
        error: object | None,
        events: Sequence[EventLike],
        effects: Sequence[EffectLike],
        unfinished: bool = False,
        outcome: RecordingOutcome | None = None,
        fault_behavior: str | None = None,
        fault_metadata: Sequence[str] = (),
        fault_seed: int | None = None,
        fault_latency_ms: int | None = None,
    ) -> None:
        interaction = self._interactions.get(invocation_id)
        if interaction is None or interaction.outcome is not None:
            return
        try:
            matching_events = tuple(
                event for event in events if event.invocation_id == invocation_id
            )
            matching_effects = tuple(
                effect for effect in effects if effect.invocation_id == invocation_id
            )
            event_error = next(
                (
                    event
                    for event in reversed(matching_events)
                    if _event_type(event) == "tool.error"
                ),
                None,
            )
            event_fault_behavior = (
                None
                if event_error is None
                else event_error.metadata.get("fault_behavior")
            )
            if fault_behavior is None:
                fault_behavior = (
                    event_fault_behavior
                    if isinstance(event_fault_behavior, str)
                    else None
                )
            replayed = any(
                _event_type(event) == "tool.response"
                and event.metadata.get("idempotent_replay") is True
                for event in matching_events
            )
            code = (
                event_error.error_code
                if event_error is not None
                else None
                if error is None
                else getattr(error, "code", None)
            )
            provider_request_id = (
                self._safe_provider_request_id(
                    getattr(error, "provider_request_id", None)
                )
                if interaction.boundary_type == "model"
                else None
            )
            interaction.provider_metadata_present = (
                interaction.boundary_type == "model"
                and (
                    (
                        isinstance(response, Mapping)
                        and response.get("provider_model_id") is not None
                    )
                    or provider_request_id is not None
                )
            )
            if interaction.boundary_type == "model" and _has_extended_model_contract(
                response
            ):
                interaction.model_contract_schema_present = True
            if interaction.boundary_type == "model" and _has_provider_tool_metadata(
                response
            ):
                interaction.provider_tool_metadata_schema_present = True
            if outcome is None:
                if fault_behavior == "timeout_before_execution":
                    outcome = RecordingOutcome.TIMEOUT_BEFORE_EXECUTION
                elif fault_behavior == "timeout_after_commit":
                    outcome = RecordingOutcome.TIMEOUT_AFTER_COMMIT
                elif fault_behavior == "error_response":
                    outcome = RecordingOutcome.SERVICE_ERROR
                elif replayed and error is None:
                    outcome = RecordingOutcome.IDEMPOTENT_REPLAY
                elif code == "simulated_service_error":
                    outcome = RecordingOutcome.SERVICE_ERROR
                elif code == "handler_error":
                    outcome = RecordingOutcome.HANDLER_FAILURE
                elif code in ("cancelled", "session_closed"):
                    outcome = RecordingOutcome.CANCELLED
                elif code == "tool_call_limit_exceeded":
                    outcome = RecordingOutcome.TOOL_CALL_LIMIT
                elif error is None and event_error is None:
                    outcome = RecordingOutcome.SUCCESS_RESPONSE
                else:
                    outcome = RecordingOutcome.TOOL_ERROR

            successful = outcome in (
                RecordingOutcome.SUCCESS_RESPONSE,
                RecordingOutcome.IDEMPOTENT_REPLAY,
            )
            if successful:
                interaction.response = self._capture_payload(response)
            else:
                error_code = code or "tool_error"
                exception_type = (
                    event_error.exception_type
                    if event_error is not None
                    else None
                    if error is None
                    else getattr(error, "exception_type", None)
                )
                interaction.error = RecordingErrorDetails(
                    code=error_code,
                    exception_type=exception_type,
                    limit=(None if error is None else getattr(error, "limit", None)),
                    invocation_number=(
                        None
                        if error is None
                        else getattr(error, "invocation_number", None)
                    ),
                    provider_request_id=provider_request_id,
                )
            interaction.outcome = outcome
            interaction.fault_behavior = fault_behavior
            interaction.fault_metadata = tuple(fault_metadata) or None
            interaction.fault_seed = fault_seed
            interaction.fault_latency_ms = fault_latency_ms
            interaction.attempt_ids = tuple(
                dict.fromkeys(
                    event.attempt_id
                    for event in matching_events
                    if event.attempt_id is not None
                )
            )
            interaction.event_ids = tuple(event.event_id for event in matching_events)
            interaction.effect_ids = tuple(
                effect.effect_id for effect in matching_effects
            )
            interaction.ended_at = datetime.now(UTC)
            interaction.duration_seconds = max(
                0.0, time.monotonic() - interaction.started_monotonic
            )
            if unfinished:
                self._unfinished_interactions += 1
        except Exception:
            self._set_failure()

    def build_recording(
        self,
        *,
        run_status: str,
        invocation_outcome: str,
        started_at: datetime,
        ended_at: datetime,
        duration_seconds: float,
    ) -> Recording:
        uses_extended_boundaries = self._uses_extended_boundaries()
        uses_retrieval_fault_schema = any(
            interaction.fault_metadata is not None
            or interaction.fault_seed is not None
            or interaction.fault_latency_ms is not None
            for interaction in self._interactions.values()
        )
        uses_provider_metadata_schema = any(
            interaction.provider_metadata_present
            for interaction in self._interactions.values()
        )
        uses_fault_schema_v5 = any(
            interaction.fault_behavior
            in {
                "provider_unavailable",
                "partial_provider_response",
                "retry_exhaustion",
                "context_overflow",
                "invalid_tool_call",
                "invalid_tool_arguments",
            }
            for interaction in self._interactions.values()
        )
        uses_model_contract_schema_v6 = any(
            interaction.model_contract_schema_present
            for interaction in self._interactions.values()
        )
        uses_provider_tool_metadata_schema_v7 = any(
            interaction.provider_tool_metadata_schema_present
            for interaction in self._interactions.values()
        )
        uses_extended_boundaries = uses_extended_boundaries or uses_fault_schema_v5
        records: list[RecordingInteraction] = []
        ordered_interactions = sorted(
            self._interactions.values(), key=lambda item: item.sequence
        )
        for observed in ordered_interactions:
            if observed.outcome is None:
                self._unfinished_interactions += 1
                observed.outcome = RecordingOutcome.CANCELLED
                observed.error = RecordingErrorDetails(code="unfinished_interaction")
                observed.ended_at = datetime.now(UTC)
                observed.duration_seconds = max(
                    0.0, time.monotonic() - observed.started_monotonic
                )
            records.append(
                RecordingInteraction(
                    sequence=observed.sequence,
                    interaction_id=observed.interaction_id,
                    tool_identifier=observed.tool_identifier,
                    boundary_type=(
                        cast(
                            Literal["tool", "model", "retriever"],
                            observed.boundary_type or "tool",
                        )
                        if uses_extended_boundaries
                        else None
                    ),
                    operation=(
                        cast(
                            Literal["call", "generate", "search"],
                            observed.operation or "call",
                        )
                        if uses_extended_boundaries
                        else None
                    ),
                    fault_behavior=(
                        cast(RecordingFaultBehavior, observed.fault_behavior)
                        if uses_extended_boundaries
                        and observed.fault_behavior is not None
                        else None
                    ),
                    fault_metadata=(
                        cast(Any, observed.fault_metadata)
                        if uses_retrieval_fault_schema
                        else None
                    ),
                    fault_seed=(
                        observed.fault_seed if uses_retrieval_fault_schema else None
                    ),
                    fault_latency_ms=(
                        observed.fault_latency_ms
                        if uses_retrieval_fault_schema
                        else None
                    ),
                    invocation_id=observed.invocation_id,
                    invocation_event_id=observed.invocation_event_id,
                    attempt_ids=observed.attempt_ids,
                    event_ids=observed.event_ids,
                    request_arguments=observed.request_arguments,
                    idempotency_key=observed.idempotency_key,
                    response=observed.response,
                    error=observed.error,
                    outcome=observed.outcome,
                    effect_ids=observed.effect_ids,
                    started_at=observed.started_at,
                    ended_at=observed.ended_at or datetime.now(UTC),
                    duration_seconds=observed.duration_seconds,
                )
            )
        status = (
            RecordingCompleteness.FAILED
            if self._failure is not None
            else RecordingCompleteness.INCOMPLETE
            if self._unfinished_interactions or self._omitted_interactions
            else RecordingCompleteness.COMPLETE
        )
        return Recording(
            recording_schema_version=(
                7
                if uses_provider_tool_metadata_schema_v7
                else 6
                if uses_model_contract_schema_v6
                else 5
                if uses_fault_schema_v5
                else 4
                if uses_provider_metadata_schema
                else 3
                if uses_retrieval_fault_schema
                else 2
                if uses_extended_boundaries
                else 1
            ),
            recording_id=self.recording_id,
            source_run_id=self.source_run_id,
            scenario_identifier=self.scenario_identifier,
            scenario_schema_version=self.scenario_schema_version,
            agent_identifier=self.agent_identifier,
            agent_input=self.agent_input,
            created_at=self.created_at,
            completeness=RecordingCompletenessMetadata(
                status=status,
                scope=(
                    "agentrix_managed_boundaries"
                    if uses_extended_boundaries
                    else "agentrix_registered_tool_boundary"
                ),
                observed_interactions=self._observed_interactions,
                captured_interactions=len(records),
                unfinished_interactions=self._unfinished_interactions,
                omitted_interactions=self._omitted_interactions,
            ),
            interactions=tuple(records),
            execution_metadata=RecordingExecutionMetadata(
                run_status=RecordingRunStatus(run_status),
                invocation_outcome=RecordingInvocationOutcome(invocation_outcome),
                started_at=started_at,
                ended_at=ended_at,
                duration_seconds=duration_seconds,
            ),
        )

    def _uses_extended_boundaries(self) -> bool:
        return any(
            interaction.boundary_type not in (None, "tool")
            or interaction.operation not in (None, "call")
            for interaction in self._interactions.values()
        )

    @staticmethod
    def _safe_provider_request_id(value: object) -> str | None:
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > 256
            or any(ord(character) < 32 for character in value)
        ):
            return None
        return value

    def _capture_payload(self, value: object) -> CapturedPayload:
        byte_limit = min(
            MAX_CAPTURED_PAYLOAD_BYTES,
            MAX_CAPTURED_TOTAL_BYTES - self._captured_payload_bytes,
        )
        try:
            serialized = canonicalize_json_value(value, max_bytes=byte_limit)
        except CanonicalSizeLimitError:
            return CapturedPayload(
                availability="unavailable",
                unavailable_reason="payload_size_limit",
            )
        except ValueError:
            return CapturedPayload(
                availability="unavailable",
                unavailable_reason="not_json_compatible",
            )
        size = len(serialized.encode("utf-8"))
        self._captured_payload_bytes += size
        return CapturedPayload(availability="available", canonical_json=serialized)

    def _set_failure(self) -> None:
        self._failure = RecordingFailure(
            code="capture_failed",
            message="One or more managed interactions could not be captured.",
        )


def _event_type(event: EventLike) -> str:
    value = event.event_type
    return str(getattr(value, "value", value))


def _has_extended_model_contract(value: object) -> bool:
    if not isinstance(value, Mapping):
        return False
    if value.get("response_format") is not None:
        return True
    if value.get("finish_reason") is not None or value.get("safety_blocked") is True:
        return True
    if value.get("provider_metadata"):
        return True
    messages = value.get("messages")
    if isinstance(messages, (list, tuple)) and any(
        isinstance(message, Mapping) and message.get("tool_calls")
        for message in messages
    ):
        return True
    calls = value.get("tool_calls")
    return isinstance(calls, (list, tuple)) and any(
        isinstance(call, Mapping) and "call_id" not in call for call in calls
    )


def _has_provider_tool_metadata(value: object) -> bool:
    if not isinstance(value, Mapping):
        return False
    candidates: list[object] = []
    messages = value.get("messages")
    if isinstance(messages, (list, tuple)):
        for message in messages:
            if isinstance(message, Mapping) and isinstance(
                message.get("tool_calls"), (list, tuple)
            ):
                candidates.extend(message["tool_calls"])
    calls = value.get("tool_calls")
    if isinstance(calls, (list, tuple)):
        candidates.extend(calls)
    return any(
        isinstance(call, Mapping)
        and isinstance(call.get("provider_metadata"), Mapping)
        and call["provider_metadata"].get("gemini_thought_signature")
        for call in candidates
    )
