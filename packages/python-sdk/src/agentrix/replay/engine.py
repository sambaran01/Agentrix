"""Orchestration and replayability preflight for strict offline replay."""

import asyncio
import copy
import inspect
import time
from collections.abc import Awaitable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from pydantic import ConfigDict, TypeAdapter, ValidationError

from agentrix.adapters.context import AgentOutput, ExecutionContext
from agentrix.adapters.registry import AgentNotFoundError, AgentRegistry
from agentrix.managed.models import (
    ModelRequest,
    ModelResponse,
    RetrievalRequest,
    RetrievalResponse,
)
from agentrix.recording.canonical import parse_canonical_json
from agentrix.recording.models import (
    CapturedPayload,
    Recording,
    RecordingCompleteness,
    RecordingInteraction,
    RecordingOutcome,
)
from agentrix.recording.reader import read_recording
from agentrix.replay.boundary import ReplayToolBoundary
from agentrix.replay.errors import (
    ReplayIncompleteError,
    ReplayMismatchError,
    ReplayUnavailableError,
)
from agentrix.replay.models import (
    ReplayFailure,
    ReplayOutcome,
    ReplayResult,
)
from agentrix.scenarios.models import JsonObject

_OUTPUT_ADAPTER: TypeAdapter[AgentOutput] = TypeAdapter(
    cast(Any, AgentOutput), config=ConfigDict(strict=True, allow_inf_nan=False)
)
_SUPPORTED_CANONICALIZATION = "agentrix-json-v1"
_REPLAYABLE_OUTCOMES = frozenset(
    {
        RecordingOutcome.SUCCESS_RESPONSE,
        RecordingOutcome.TOOL_ERROR,
        RecordingOutcome.TIMEOUT_BEFORE_EXECUTION,
        RecordingOutcome.TIMEOUT_AFTER_COMMIT,
        RecordingOutcome.SERVICE_ERROR,
        RecordingOutcome.HANDLER_FAILURE,
        RecordingOutcome.IDEMPOTENT_REPLAY,
        RecordingOutcome.TOOL_CALL_LIMIT,
        RecordingOutcome.MANAGED_CALL_LIMIT,
        RecordingOutcome.PROVIDER_TIMEOUT,
        RecordingOutcome.PROVIDER_ERROR,
        RecordingOutcome.RATE_LIMIT,
        RecordingOutcome.MALFORMED_MODEL_RESPONSE,
        RecordingOutcome.RETRIEVAL_TIMEOUT,
        RecordingOutcome.RETRIEVAL_ERROR,
        RecordingOutcome.MALFORMED_RETRIEVAL_RESPONSE,
    }
)


class ReplayRunner:
    """Run a registered agent against captured calls, never tool handlers."""

    def __init__(
        self,
        registry: AgentRegistry,
        recording_dir: str | Path = Path(".agentrix/recordings"),
    ) -> None:
        self._registry = registry
        self._recording_dir = Path(recording_dir)

    async def replay(self, recording_id: str) -> ReplayResult:
        recording = read_recording(recording_id, self._recording_dir)
        result, _ = await self._replay_recording(recording)
        return result

    async def _replay_recording(
        self, recording: Recording
    ) -> tuple[ReplayResult, AgentOutput | None]:
        agent_input = _preflight(recording)
        try:
            agent = self._registry.get(recording.agent_identifier)
        except AgentNotFoundError:
            raise ReplayUnavailableError(
                "The recording's agent is not registered in this application."
            ) from None

        replay_id = str(uuid4())
        started = time.monotonic()
        started_at = datetime.now(UTC)
        boundary = ReplayToolBoundary(recording)
        context = ExecutionContext(
            run_id=replay_id,
            agent_name=recording.agent_identifier,
            tools=boundary,
            models=boundary.models,
            retrievers=boundary.retrievers,
        )
        agent_failure: ReplayFailure | None = None
        agent_output: AgentOutput | None = None
        try:
            returned = agent(copy.deepcopy(agent_input), context)
            raw_output = (
                await cast(Awaitable[object], returned)
                if inspect.isawaitable(returned)
                else returned
            )
            try:
                agent_output = _OUTPUT_ADAPTER.validate_python(raw_output, strict=True)
            except ValidationError:
                agent_failure = ReplayFailure(
                    code="invalid_output",
                    message="Agent output was not a JSON-compatible object.",
                )
        except ReplayMismatchError:
            if boundary.mismatch is None:
                agent_failure = ReplayFailure(
                    code="agent_error",
                    message=(
                        "Agent raised an exception during replay; details are omitted."
                    ),
                    exception_type="ReplayMismatchError",
                )
        except asyncio.CancelledError:
            raise
        except (KeyboardInterrupt, SystemExit, GeneratorExit):
            raise
        except Exception as error:
            agent_failure = ReplayFailure(
                code="agent_error",
                message="Agent raised an exception during replay; details are omitted.",
                exception_type=type(error).__name__,
            )

        mismatch = boundary.finish()
        outcome = (
            ReplayOutcome.DIVERGED
            if mismatch is not None
            else ReplayOutcome.AGENT_ERROR
            if agent_failure is not None
            else ReplayOutcome.REPLAYED
        )
        ended_at = datetime.now(UTC)
        result = ReplayResult(
            replay_id=replay_id,
            source_recording_id=recording.recording_id,
            source_run_id=recording.source_run_id,
            scenario_identifier=recording.scenario_identifier,
            agent_identifier=recording.agent_identifier,
            outcome=outcome,
            consumed_interaction_count=boundary.consumed_count,
            expected_interaction_count=boundary.expected_count,
            mismatch=mismatch,
            error=agent_failure,
            started_at=started_at,
            ended_at=ended_at,
            duration_seconds=max(0.0, time.monotonic() - started),
            historical_effect_ids=tuple(
                effect_id
                for interaction in recording.interactions
                for effect_id in interaction.effect_ids
            ),
            newly_committed_effect_ids=(),
        )
        return result, agent_output


def _preflight(recording: Recording) -> JsonObject:
    if recording.completeness.status is not RecordingCompleteness.COMPLETE:
        raise ReplayIncompleteError(
            f"Recording {recording.recording_id} is "
            f"{recording.completeness.status.value}; strict replay requires COMPLETE "
            "capture."
        )
    if recording.canonicalization_version != _SUPPORTED_CANONICALIZATION:
        raise ReplayUnavailableError(
            "Recording uses an unsupported canonicalization version."
        )
    if recording.agent_input is None:
        raise ReplayUnavailableError(
            "Recording does not contain agent input required for replay."
        )
    agent_input = _read_available_payload(recording.agent_input, label="agent input")
    if not isinstance(agent_input, dict):
        raise ReplayUnavailableError("Recorded agent input is not a JSON object.")

    for interaction in recording.interactions:
        sequence = interaction.sequence
        if interaction.outcome not in _REPLAYABLE_OUTCOMES:
            raise ReplayUnavailableError(
                f"Interaction {sequence} has an outcome that cannot be replayed."
            )
        boundary_type = interaction.boundary_type or "tool"
        if (
            interaction.outcome is RecordingOutcome.MANAGED_CALL_LIMIT
            and boundary_type in ("model", "retriever")
            and (
                interaction.error is None
                or interaction.error.limit is None
                or interaction.error.invocation_number is None
            )
        ):
            raise ReplayUnavailableError(
                f"Interaction {sequence} is missing managed limit metadata."
            )
        if boundary_type == "tool" and interaction.outcome in {
            RecordingOutcome.MANAGED_CALL_LIMIT,
            RecordingOutcome.PROVIDER_TIMEOUT,
            RecordingOutcome.PROVIDER_ERROR,
            RecordingOutcome.RATE_LIMIT,
            RecordingOutcome.MALFORMED_MODEL_RESPONSE,
            RecordingOutcome.RETRIEVAL_TIMEOUT,
            RecordingOutcome.RETRIEVAL_ERROR,
            RecordingOutcome.MALFORMED_RETRIEVAL_RESPONSE,
        }:
            raise ReplayUnavailableError(
                f"Interaction {sequence} has an outcome incompatible with its boundary."
            )
        if boundary_type in ("model", "retriever") and interaction.outcome in {
            RecordingOutcome.TIMEOUT_BEFORE_EXECUTION,
            RecordingOutcome.TIMEOUT_AFTER_COMMIT,
            RecordingOutcome.SERVICE_ERROR,
            RecordingOutcome.TOOL_ERROR,
            RecordingOutcome.HANDLER_FAILURE,
            RecordingOutcome.IDEMPOTENT_REPLAY,
            RecordingOutcome.TOOL_CALL_LIMIT,
        }:
            raise ReplayUnavailableError(
                f"Interaction {sequence} has an outcome incompatible with its boundary."
            )
        if boundary_type == "model" and interaction.outcome in {
            RecordingOutcome.RETRIEVAL_TIMEOUT,
            RecordingOutcome.RETRIEVAL_ERROR,
            RecordingOutcome.MALFORMED_RETRIEVAL_RESPONSE,
        }:
            raise ReplayUnavailableError(
                f"Interaction {sequence} has an outcome incompatible with its boundary."
            )
        if boundary_type == "retriever" and interaction.outcome in {
            RecordingOutcome.PROVIDER_TIMEOUT,
            RecordingOutcome.PROVIDER_ERROR,
            RecordingOutcome.RATE_LIMIT,
            RecordingOutcome.MALFORMED_MODEL_RESPONSE,
        }:
            raise ReplayUnavailableError(
                f"Interaction {sequence} has an outcome incompatible with its boundary."
            )
        request = _read_available_payload(
            interaction.request_arguments,
            label=f"request arguments for interaction {sequence}",
        )
        if not isinstance(request, dict):
            raise ReplayUnavailableError(
                f"Request arguments for interaction {sequence} are not a JSON object."
            )
        _validate_managed_request(interaction, boundary_type, sequence)
        if interaction.idempotency_key is not None:
            _read_available_payload(
                interaction.idempotency_key,
                label=f"idempotency key for interaction {sequence}",
            )
        if interaction.outcome in (
            RecordingOutcome.SUCCESS_RESPONSE,
            RecordingOutcome.IDEMPOTENT_REPLAY,
        ):
            assert interaction.response is not None
            response = _read_available_payload(
                interaction.response,
                label=f"response for interaction {sequence}",
            )
            if not isinstance(response, dict):
                raise ReplayUnavailableError(
                    f"Response for interaction {sequence} is not a JSON object."
                )
            _validate_managed_response(interaction, boundary_type, sequence)
    return cast(JsonObject, agent_input)


def _validate_managed_request(
    interaction: RecordingInteraction, boundary_type: str, sequence: int
) -> None:
    if boundary_type not in ("model", "retriever"):
        return
    payload = interaction.request_arguments
    if payload.canonical_json is None:
        return
    request_type = ModelRequest if boundary_type == "model" else RetrievalRequest
    try:
        request_type.model_validate_json(payload.canonical_json, strict=True)
    except ValidationError:
        raise ReplayUnavailableError(
            f"Request for managed interaction {sequence} is not valid for its contract."
        ) from None


def _validate_managed_response(
    interaction: RecordingInteraction, boundary_type: str, sequence: int
) -> None:
    if boundary_type not in ("model", "retriever"):
        return
    payload = interaction.response
    if payload is None or payload.canonical_json is None:
        return
    response_type = ModelResponse if boundary_type == "model" else RetrievalResponse
    try:
        response_type.model_validate_json(payload.canonical_json, strict=True)
    except ValidationError:
        raise ReplayUnavailableError(
            f"Response for managed interaction {sequence} is not valid for its "
            "contract."
        ) from None


def _read_available_payload(payload: CapturedPayload, *, label: str) -> object:
    if payload.availability != "available" or payload.canonical_json is None:
        raise ReplayUnavailableError(
            f"Recorded {label} is unavailable "
            f"({payload.unavailable_reason or 'missing'}); exact matching or "
            "response delivery is impossible."
        )
    try:
        return parse_canonical_json(payload.canonical_json)
    except ValueError:
        raise ReplayUnavailableError(
            f"Recorded {label} is not valid canonical JSON."
        ) from None
