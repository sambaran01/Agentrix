from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from agentrix import (
    Agentrix,
    ManagedCallError,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    PartialProviderResponseError,
    ProviderContextOverflowError,
    ProviderRetryExhaustedError,
    ProviderUnavailableError,
    RetrievalDocument,
    RetrievalRequest,
    RetrievalResponse,
    ToolExecutionError,
)
from agentrix.managed.errors import MalformedRetrievalResponseError
from agentrix.managed.models import managed_model_request_payload
from agentrix.managed.providers import ModelProviderRegistry
from agentrix.managed.retrieval import RetrieverRegistry
from agentrix.managed.session import ManagedServicesSession
from agentrix.recording.canonical import canonicalize_json_value
from agentrix.recording.models import Recording, RecordingCompleteness, RecordingOutcome
from agentrix.recording.reader import read_recording
from agentrix.replay.boundary import ReplayToolBoundary
from agentrix.replay.models import ReplayOutcome
from agentrix.runner.models import RunStatus
from agentrix.scenarios.models import Fault, Scenario
from agentrix.simulation.context import ToolExecutionContext
from agentrix.simulation.effects import ToolOutcome
from agentrix.simulation.tools import SimulationSession, ToolRegistry


class CountingProvider:
    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        return ModelResponse(content="live provider response")


class CountingRetriever:
    def __init__(self) -> None:
        self.calls = 0

    async def search(self, request: RetrievalRequest) -> RetrievalResponse:
        self.calls += 1
        return RetrievalResponse(
            documents=(
                RetrievalDocument(
                    document_id="policy-1", content="Policy evidence", version="v1"
                ),
            )
        )


class _ImmediateLock:
    def locked(self) -> bool:
        return False

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_: object) -> bool:
        return False


class _CaptureProbe:
    def __init__(self) -> None:
        self.interactions: list[dict[str, object]] = []

    def begin_interaction(self, **_: object) -> None:
        pass

    def finish_interaction(self, invocation_id: str, **fields: object) -> None:
        self.interactions.append(fields)


class _DiagnosticProbe:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def record(self, operation: str, target: str | None, **fields: object) -> None:
        self.calls.append({"operation": operation, "target": target, **fields})


def _run_immediate(awaitable: object) -> object:
    coroutine = awaitable.__await__()
    try:
        yielded = coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    raise AssertionError(f"injected boundary unexpectedly suspended on {yielded!r}")


def _fault_scenario(
    *,
    target_type: str,
    target: str,
    behavior: str,
    expected: str,
    boundary: str | None = None,
    assertion_path: list[str] | None = None,
) -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "injected-fault-boundary",
            "agent": "fault-agent",
            "input": {} if boundary is None else {"boundary": boundary},
            "simulation": {
                "initial_state": {},
                "faults": [
                    {
                        "target_type": target_type,
                        "target": target,
                        "occurrence": 1,
                        "behavior": behavior,
                    }
                ],
            },
            "assertions": [
                {
                    "type": "final_output",
                    "path": ["error"] if assertion_path is None else assertion_path,
                    "equals": expected,
                }
            ],
        }
    )


def _managed_app(
    tmp_path: Path,
) -> tuple[Agentrix, CountingProvider, CountingRetriever, list[str]]:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    provider = CountingProvider()
    retriever = CountingRetriever()
    caught_error_types: list[str] = []
    app.register_model_provider("offline", provider)
    app.register_retriever("policies", retriever)

    async def catch_fault(input_data: dict[str, object], context: object):
        try:
            if input_data["boundary"] == "model":
                await context.models.generate(
                    "offline",
                    ModelRequest(
                        model="support-v1",
                        messages=(ModelMessage(role="user", content="question"),),
                    ),
                )
            else:
                await context.retrievers.search(
                    "policies", RetrievalRequest(query="policy", top_k=1)
                )
        except (
            ProviderUnavailableError,
            PartialProviderResponseError,
            ProviderRetryExhaustedError,
            ProviderContextOverflowError,
            MalformedRetrievalResponseError,
        ) as error:
            caught_error_types.append(type(error).__name__)
            return {"error": error.code}
        except ManagedCallError as error:
            caught_error_types.append(type(error).__name__)
            return {"error": error.code}
        return {"error": "unexpected_success"}

    app.register_agent("fault-agent", catch_fault)
    return app, provider, retriever, caught_error_types


@pytest.mark.parametrize(
    ("behavior", "error_code"),
    [
        ("provider_unavailable", "provider_unavailable"),
        ("partial_provider_response", "partial_provider_response"),
        ("retry_exhaustion", "provider_retry_exhausted"),
        ("context_overflow", "context_overflow"),
    ],
)
def test_model_faults_are_immediate_and_never_call_provider(
    monkeypatch: pytest.MonkeyPatch, behavior: str, error_code: str
) -> None:
    provider = CountingProvider()
    providers = ModelProviderRegistry()
    providers.register("offline", provider)
    capture = _CaptureProbe()
    session = ManagedServicesSession(
        model_providers=providers,
        retrievers=RetrieverRegistry(),
        faults=[
            Fault(
                target_type="model",
                target="offline",
                occurrence=1,
                behavior=behavior,
            )
        ],
        recording=capture,
    )
    session._lock = _ImmediateLock()
    monkeypatch.setattr(asyncio, "current_task", lambda: object())

    with pytest.raises(ManagedCallError) as failure:
        _run_immediate(
            session.generate(
                "offline",
                ModelRequest(
                    model="support-v1",
                    messages=(ModelMessage(role="user", content="question"),),
                ),
            )
        )

    assert failure.value.code == error_code
    assert provider.calls == 0
    interaction = capture.interactions[0]
    assert interaction["fault_behavior"] == behavior
    assert interaction["response"] is None
    assert interaction["error"].code == error_code


def test_missing_citation_fault_preserves_provenance_without_retriever_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retriever = CountingRetriever()
    retrievers = RetrieverRegistry()
    retrievers.register("policies", retriever)
    capture = _CaptureProbe()
    session = ManagedServicesSession(
        model_providers=ModelProviderRegistry(),
        retrievers=retrievers,
        faults=[
            Fault(
                target_type="retriever",
                target="policies",
                occurrence=1,
                behavior="missing_citation_identifiers",
            )
        ],
        recording=capture,
    )
    session._lock = _ImmediateLock()
    monkeypatch.setattr(asyncio, "current_task", lambda: object())

    with pytest.raises(ManagedCallError) as failure:
        _run_immediate(
            session.search("policies", RetrievalRequest(query="policy", top_k=1))
        )

    assert failure.value.code == "malformed_retrieval_response"
    assert retriever.calls == 0
    interaction = capture.interactions[0]
    assert interaction["fault_behavior"] == "missing_citation_identifiers"
    assert interaction["fault_metadata"] == ()
    assert interaction["response"] is None


def test_empty_response_still_returns_an_empty_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = CountingProvider()
    providers = ModelProviderRegistry()
    providers.register("offline", provider)
    capture = _CaptureProbe()
    session = ManagedServicesSession(
        model_providers=providers,
        retrievers=RetrieverRegistry(),
        faults=[
            Fault(
                target_type="model",
                target="offline",
                occurrence=1,
                behavior="empty_response",
            )
        ],
        recording=capture,
    )
    session._lock = _ImmediateLock()
    monkeypatch.setattr(asyncio, "current_task", lambda: object())

    response = _run_immediate(
        session.generate(
            "offline",
            ModelRequest(
                model="support-v1",
                messages=(ModelMessage(role="user", content="question"),),
            ),
        )
    )

    assert response == ModelResponse(content="")
    assert provider.calls == 0
    interaction = capture.interactions[0]
    assert interaction["fault_behavior"] == "empty_response"
    assert interaction["outcome"] is RecordingOutcome.SUCCESS_RESPONSE
    assert interaction["response"] == {"content": "", "tool_calls": []}


@pytest.mark.parametrize(
    ("boundary_type", "behavior", "error_code", "expected_error", "outcome"),
    [
        (
            "model",
            "provider_unavailable",
            "provider_unavailable",
            ProviderUnavailableError,
            RecordingOutcome.PROVIDER_ERROR,
        ),
        (
            "model",
            "partial_provider_response",
            "partial_provider_response",
            PartialProviderResponseError,
            RecordingOutcome.PROVIDER_ERROR,
        ),
        (
            "model",
            "retry_exhaustion",
            "provider_retry_exhausted",
            ProviderRetryExhaustedError,
            RecordingOutcome.PROVIDER_ERROR,
        ),
        (
            "model",
            "context_overflow",
            "context_overflow",
            ProviderContextOverflowError,
            RecordingOutcome.PROVIDER_ERROR,
        ),
        (
            "retriever",
            "missing_citation_identifiers",
            "malformed_retrieval_response",
            MalformedRetrievalResponseError,
            RecordingOutcome.MALFORMED_RETRIEVAL_RESPONSE,
        ),
    ],
)
def test_replay_boundary_reconstructs_v5_fault_without_live_boundary(
    boundary_type: str,
    behavior: str,
    error_code: str,
    expected_error: type[ManagedCallError],
    outcome: RecordingOutcome,
) -> None:
    if boundary_type == "model":
        request: ModelRequest | RetrievalRequest = ModelRequest(
            model="support-v1",
            messages=(ModelMessage(role="user", content="question"),),
        )
        identifier = "offline"
        operation = "generate"
    else:
        request = RetrievalRequest(query="policy", top_k=1)
        identifier = "policies"
        operation = "search"

    payload = _recording_envelope(schema_version=5, fault_behavior=behavior)
    interaction = payload["interactions"][0]
    interaction.update(
        {
            "tool_identifier": identifier,
            "boundary_type": boundary_type,
            "operation": operation,
            "request_arguments": {
                "availability": "available",
                "canonical_json": canonicalize_json_value(
                    managed_model_request_payload(request)
                    if boundary_type == "model"
                    else request.model_dump(mode="json", exclude_none=True)
                ),
            },
            "error": {"code": error_code},
            "outcome": outcome,
        }
    )
    recording = Recording.model_validate(payload, strict=True)
    replay = ReplayToolBoundary(recording)

    with pytest.raises(expected_error) as failure:
        if boundary_type == "model":
            _run_immediate(replay.generate(identifier, request))
        else:
            _run_immediate(replay.search(identifier, request))

    assert failure.value.code == error_code
    assert type(failure.value) is expected_error
    assert replay.consumed_count == 1
    assert replay.finish() is None


@pytest.mark.parametrize(
    ("behavior", "error_code"),
    [
        ("provider_unavailable", "provider_unavailable"),
        ("partial_provider_response", "partial_provider_response"),
        ("retry_exhaustion", "provider_retry_exhausted"),
        ("context_overflow", "context_overflow"),
    ],
)
def test_model_fault_matrix_records_sanitized_failures_without_response(
    tmp_path: Path, behavior: str, error_code: str
) -> None:
    app, provider, _, caught_error_types = _managed_app(tmp_path)
    scenario = _fault_scenario(
        target_type="model",
        target="offline",
        behavior=behavior,
        expected=error_code,
        boundary="model",
    )

    result = asyncio.run(app.run(scenario, record=True))

    assert result.status is RunStatus.PASSED
    assert caught_error_types == [
        {
            "provider_unavailable": "ProviderUnavailableError",
            "partial_provider_response": "PartialProviderResponseError",
            "retry_exhaustion": "ProviderRetryExhaustedError",
            "context_overflow": "ProviderContextOverflowError",
        }[behavior]
    ]
    assert provider.calls == 0
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    interaction = recording.interactions[0]
    assert recording.recording_schema_version == 5
    assert interaction.fault_behavior == behavior
    assert interaction.response is None
    assert interaction.error is not None
    assert interaction.error.code == error_code


@pytest.mark.parametrize(
    ("boundary", "target_type", "target", "behavior", "error_code"),
    [
        (
            "model",
            "model",
            "offline",
            "provider_unavailable",
            "provider_unavailable",
        ),
        (
            "retriever",
            "retriever",
            "policies",
            "missing_citation_identifiers",
            "malformed_retrieval_response",
        ),
    ],
)
def test_injected_managed_failure_replays_without_live_calls(
    tmp_path: Path,
    boundary: str,
    target_type: str,
    target: str,
    behavior: str,
    error_code: str,
) -> None:
    app, provider, retriever, caught_error_types = _managed_app(tmp_path)
    scenario = _fault_scenario(
        target_type=target_type,
        target=target,
        behavior=behavior,
        expected=error_code,
        boundary=boundary,
    )

    result = asyncio.run(app.run(scenario, record=True))
    assert result.status is RunStatus.PASSED
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    interaction = recording.interactions[0]
    assert interaction.fault_behavior == behavior
    assert interaction.response is None
    assert interaction.error is not None
    assert interaction.error.code == error_code
    assert interaction.fault_metadata is None
    assert recording.recording_schema_version == (
        5 if behavior == "provider_unavailable" else 3
    )
    assert provider.calls == retriever.calls == 0
    assert caught_error_types == [
        "ProviderUnavailableError"
        if behavior == "provider_unavailable"
        else "MalformedRetrievalResponseError"
    ]

    replay = asyncio.run(app.replay(result.recording_id))

    assert replay.outcome is ReplayOutcome.REPLAYED
    assert caught_error_types[-1] == caught_error_types[0]
    assert len(caught_error_types) == 2
    assert provider.calls == retriever.calls == 0


def test_empty_response_remains_a_successful_injected_model_response(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    provider = CountingProvider()
    app.register_model_provider("offline", provider)

    async def catch_empty(input_data: dict[str, object], context: object):
        response = await context.models.generate(
            "offline",
            ModelRequest(
                model="support-v1",
                messages=(ModelMessage(role="user", content="question"),),
            ),
        )
        return {"content": response.content}

    app.register_agent("fault-agent", catch_empty)
    scenario = _fault_scenario(
        target_type="model",
        target="offline",
        behavior="empty_response",
        expected="",
        assertion_path=["content"],
    )

    result = asyncio.run(app.run(scenario, record=True))

    assert result.status is RunStatus.PASSED
    assert result.output == {"content": ""}
    assert provider.calls == 0
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    interaction = recording.interactions[0]
    assert interaction.fault_behavior == "empty_response"
    assert recording.recording_schema_version == 2
    assert interaction.outcome.value == "success_response"
    assert interaction.response is not None


class MessageArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    text: str


@pytest.mark.parametrize(
    ("behavior", "error_code"),
    [
        ("invalid_tool_call", "tool_rejected"),
        ("invalid_tool_arguments", "invalid_arguments"),
    ],
)
def test_invalid_tool_faults_stop_before_handler_and_effect(
    tmp_path: Path, behavior: str, error_code: str
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    handler_calls = 0

    def send_message(
        arguments: MessageArguments, context: ToolExecutionContext
    ) -> ToolOutcome:
        nonlocal handler_calls
        handler_calls += 1
        return ToolOutcome(output={"sent": True})

    app.register_tool("send_message", MessageArguments, send_message)

    async def agent(input_data: dict[str, object], context: object):
        try:
            await context.tools.call("send_message", text="hello")
        except ToolExecutionError as error:
            return {"error": error.code}
        return {"error": "unexpected_success"}

    app.register_agent("fault-agent", agent)
    scenario = _fault_scenario(
        target_type="tool",
        target="send_message",
        behavior=behavior,
        expected=error_code,
    )

    result = asyncio.run(app.run(scenario, record=True))

    assert result.status is RunStatus.PASSED
    assert result.effects == ()
    assert handler_calls == 0
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    interaction = recording.interactions[0]
    assert interaction.fault_behavior == behavior
    assert interaction.response is None
    assert interaction.error is not None
    assert interaction.error.code == error_code
    assert recording.recording_schema_version == 5

    replay = asyncio.run(app.replay(result.recording_id))

    assert replay.outcome is ReplayOutcome.REPLAYED
    assert handler_calls == 0


@pytest.mark.parametrize(
    ("behavior", "error_code"),
    [
        ("invalid_tool_call", "tool_rejected"),
        ("invalid_tool_arguments", "invalid_arguments"),
    ],
)
def test_invalid_tool_fault_sync_boundary_skips_handler_and_effect(
    monkeypatch: pytest.MonkeyPatch, behavior: str, error_code: str
) -> None:
    calls = 0

    def handler(
        arguments: MessageArguments, context: ToolExecutionContext
    ) -> ToolOutcome:
        nonlocal calls
        calls += 1
        return ToolOutcome(output={"sent": True})

    tools = ToolRegistry()
    tools.register("send_message", MessageArguments, handler)
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: object())
    monkeypatch.setattr(asyncio, "current_task", lambda: object())
    monkeypatch.setattr(asyncio, "Lock", _ImmediateLock)
    diagnostics = _DiagnosticProbe()
    session = SimulationSession(
        "fault-sync-run",
        {},
        tools,
        faults=[
            Fault(
                target_type="tool",
                target="send_message",
                occurrence=1,
                behavior=behavior,
            )
        ],
        diagnostic_sink=diagnostics,
    )

    with pytest.raises(ToolExecutionError) as failure:
        session.client.call_sync("send_message", text="hello")

    assert failure.value.code == error_code
    assert calls == 0
    assert session.snapshot_effects() == ()
    assert session.snapshot_events()[-1].metadata == {"fault_behavior": behavior}
    assert diagnostics.calls[0]["fault_injected"] is True


def _recording_envelope(
    *, schema_version: int, fault_behavior: str | None = None
) -> dict[str, object]:
    now = datetime.now(UTC)
    interaction: dict[str, object] = {
        "sequence": 1,
        "interaction_id": str(uuid4()),
        "tool_identifier": "offline",
        "boundary_type": "model",
        "operation": "generate",
        "invocation_id": str(uuid4()),
        "invocation_event_id": str(uuid4()),
        "request_arguments": {"availability": "available", "canonical_json": "{}"},
        "error": {"code": "provider_unavailable"},
        "outcome": RecordingOutcome.PROVIDER_ERROR,
        "started_at": now,
        "ended_at": now,
        "duration_seconds": 0.0,
    }
    if fault_behavior is not None:
        interaction["fault_behavior"] = fault_behavior
    return {
        "recording_schema_version": schema_version,
        "recording_id": str(uuid4()),
        "source_run_id": str(uuid4()),
        "scenario_identifier": "compatibility-test",
        "scenario_schema_version": 1,
        "agent_identifier": "fault-agent",
        "created_at": now,
        "completeness": {
            "status": RecordingCompleteness.COMPLETE,
            "scope": "agentrix_managed_boundaries",
            "observed_interactions": 1,
            "captured_interactions": 1,
            "unfinished_interactions": 0,
            "omitted_interactions": 0,
        },
        "interactions": (interaction,),
    }


def test_recording_v5_adds_fault_tags_without_changing_v4_contract() -> None:
    old_v4 = Recording.model_validate(
        _recording_envelope(schema_version=4), strict=True
    )
    assert old_v4.recording_schema_version == 4

    with pytest.raises(ValueError, match="new provider and tool faults require"):
        Recording.model_validate(
            _recording_envelope(
                schema_version=4, fault_behavior="provider_unavailable"
            ),
            strict=True,
        )

    new_v5 = Recording.model_validate(
        _recording_envelope(schema_version=5, fault_behavior="provider_unavailable"),
        strict=True,
    )
    assert new_v5.recording_schema_version == 5
    assert new_v5.interactions[0].fault_behavior == "provider_unavailable"
