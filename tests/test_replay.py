import asyncio
import json
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict
from typer.testing import CliRunner

import agentrix.plugins as plugins
from agentrix import (
    Agentrix,
    ExecutionContext,
    RecordingCompleteness,
    ReplayOutcome,
    ReplayUnavailableError,
    read_recording,
)
from agentrix.cli import app as cli_app
from agentrix.examples.refund_agents import unsafe_refund_agent
from agentrix.recording.errors import RecordingReadError
from agentrix.recording.models import (
    CapturedPayload,
    Recording,
    RecordingOutcome,
)
from agentrix.recording.writer import RecordingWriter
from agentrix.scenarios import Scenario, load_scenario
from agentrix.simulation.errors import ToolExecutionError


class EchoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    value: int


def _scenario(
    *, input_value: int = 4, faults: list[dict[str, object]] | None = None
) -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "replay-test",
            "agent": "replay-agent",
            "input": {"value": input_value},
            "simulation": {
                "initial_state": {},
                "faults": [] if faults is None else faults,
            },
            "assertions": [{"type": "max_tool_effects", "tool": "echo", "max": 0}],
            "limits": {"timeout_seconds": 2, "max_tool_calls": 10},
        }
    )


async def _one_echo(input_data: dict[str, Any], context: ExecutionContext):
    return await context.tools.call("echo", value=input_data["value"])


def _record_echo(
    tmp_path: Path,
    *,
    agent=_one_echo,
    input_value: int = 4,
    tool_name: str = "echo",
    handler=None,
) -> tuple[Path, str, Recording, list[str]]:
    recordings_dir = tmp_path / "recordings"
    calls: list[str] = []
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=recordings_dir)
    app.register_agent("replay-agent", agent)
    app.register_tool(
        tool_name,
        EchoArguments,
        handler
        or (
            lambda arguments, context: (
                calls.append("source") or {"value": arguments.value}
            )
        ),
    )
    result = asyncio.run(app.run(_scenario(input_value=input_value), record=True))
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, recordings_dir)
    return recordings_dir, result.recording_id, recording, calls


def _replay_app(
    recordings_dir: Path,
    agent,
    *,
    handler_calls: list[str] | None = None,
) -> Agentrix:
    app = Agentrix(recording_dir=recordings_dir)
    app.register_agent("replay-agent", agent)
    if handler_calls is not None:
        app.register_tool(
            "echo",
            EchoArguments,
            lambda arguments, context: (
                handler_calls.append("replay") or {"value": arguments.value}
            ),
        )
    return app


def _store_variant(recording: Recording, recordings_dir: Path) -> None:
    RecordingWriter(recordings_dir).write(recording)


def test_exact_replay_returns_captured_response_without_invoking_handler(
    tmp_path: Path,
) -> None:
    recordings_dir, recording_id, recording, _ = _record_echo(tmp_path)
    handler_calls: list[str] = []
    app = _replay_app(recordings_dir, _one_echo, handler_calls=handler_calls)

    result = asyncio.run(app.replay(recording_id))

    assert result.outcome is ReplayOutcome.REPLAYED
    assert result.consumed_interaction_count == result.expected_interaction_count == 1
    assert handler_calls == []
    assert result.source_recording_id == recording.recording_id
    assert result.source_run_id == recording.source_run_id
    assert result.newly_committed_effect_ids == ()
    assert result.final_state_reconstructed is False
    assert result.assertions_evaluated is False


def test_sync_agent_replays_through_call_sync(tmp_path: Path) -> None:
    def sync_agent(input_data, context):
        return context.tools.call_sync("echo", value=input_data["value"])

    recordings_dir, recording_id, _, _ = _record_echo(tmp_path, agent=sync_agent)
    result = asyncio.run(_replay_app(recordings_dir, sync_agent).replay(recording_id))

    assert result.outcome is ReplayOutcome.REPLAYED
    assert result.consumed_interaction_count == 1


def test_recorded_agent_input_is_redacted_and_unavailable_input_fails_closed(
    tmp_path: Path,
) -> None:
    recordings_dir = tmp_path / "recordings"
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=recordings_dir)
    app.register_agent("replay-agent", lambda input_data, context: {"ok": True})
    scenario = _scenario().model_copy(update={"input": {"api_key": "secret-value"}})
    result = asyncio.run(app.run(scenario, record=True))
    assert result.recording_id is not None

    recording = read_recording(result.recording_id, recordings_dir)
    artifact = (recordings_dir / result.recording_id / "recording.json").read_text(
        encoding="utf-8"
    )
    assert recording.agent_input is not None
    assert recording.agent_input.availability == "redacted"
    assert "secret-value" not in artifact
    with pytest.raises(ReplayUnavailableError, match="agent input"):
        asyncio.run(app.replay(result.recording_id))


@pytest.mark.parametrize(
    ("agent", "expected_code"),
    [
        (lambda input_data, context: {"ok": True}, "missing_interaction"),
        (
            lambda input_data, context: _extra_echo_call(context),
            "extra_interaction",
        ),
        (
            lambda input_data, context: _wrong_tool_call(context),
            "tool_mismatch",
        ),
        (
            lambda input_data, context: _wrong_argument_call(context),
            "argument_mismatch",
        ),
        (
            lambda input_data, context: _wrong_json_type_call(context),
            "argument_mismatch",
        ),
        (
            lambda input_data, context: _wrong_key_call(context),
            "idempotency_key_mismatch",
        ),
    ],
)
def test_replay_divergence_is_typed_and_never_uses_live_tool(
    tmp_path: Path, agent, expected_code: str
) -> None:
    recordings_dir, recording_id, _, _ = _record_echo(tmp_path)
    handler_calls: list[str] = []
    app = _replay_app(recordings_dir, agent, handler_calls=handler_calls)

    result = asyncio.run(app.replay(recording_id))

    assert result.outcome is ReplayOutcome.DIVERGED
    assert result.mismatch is not None
    assert result.mismatch.code == expected_code
    assert "secret" not in result.mismatch.message
    assert handler_calls == []


async def _extra_echo_call(context: ExecutionContext):
    await context.tools.call("echo", value=4)
    await context.tools.call("echo", value=4)
    return {"ok": True}


async def _wrong_tool_call(context: ExecutionContext):
    await context.tools.call("secret-tool-name", value=4)
    return {"ok": True}


async def _wrong_argument_call(context: ExecutionContext):
    await context.tools.call("echo", value=5)
    return {"ok": True}


async def _wrong_json_type_call(context: ExecutionContext):
    await context.tools.call("echo", value=True)
    return {"ok": True}


async def _wrong_key_call(context: ExecutionContext):
    await context.tools.call("echo", value=4, idempotency_key="secret")
    return {"ok": True}


def test_recorded_tool_errors_are_raised_as_their_replay_types(
    tmp_path: Path,
) -> None:
    recordings_dir = tmp_path / "recordings"
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=recordings_dir)
    app.register_agent("replay-agent", _one_echo)

    def broken_handler(arguments, context):
        raise ValueError("sensitive provider detail")

    app.register_tool("echo", EchoArguments, broken_handler)
    result = asyncio.run(app.run(_scenario(), record=True))
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, recordings_dir)
    assert recording.interactions[0].outcome is RecordingOutcome.HANDLER_FAILURE

    async def handles_failure(input_data, context):
        try:
            await context.tools.call("echo", value=input_data["value"])
        except ToolExecutionError as error:
            return {"error": error.code}
        raise AssertionError("recorded handler failure was not raised")

    replay_app = _replay_app(recordings_dir, handles_failure)
    replay_result = asyncio.run(replay_app.replay(result.recording_id))

    assert replay_result.outcome is ReplayOutcome.REPLAYED
    assert "sensitive provider detail" not in replay_result.model_dump_json()


@pytest.mark.parametrize(
    ("behavior", "outcome"),
    [
        ("timeout_before_execution", RecordingOutcome.TIMEOUT_BEFORE_EXECUTION),
        ("error_response", RecordingOutcome.SERVICE_ERROR),
    ],
)
def test_injected_faults_replay_without_running_handlers(
    tmp_path: Path, behavior: str, outcome: RecordingOutcome
) -> None:
    recordings_dir = tmp_path / "recordings"
    source_calls: list[str] = []

    async def catches_tool_error(input_data, context):
        try:
            await context.tools.call("echo", value=input_data["value"])
        except ToolExecutionError:
            return {"failed": True}
        return {"failed": False}

    source = Agentrix(report_dir=tmp_path / "runs", recording_dir=recordings_dir)
    source.register_agent("replay-agent", catches_tool_error)
    source.register_tool(
        "echo",
        EchoArguments,
        lambda arguments, context: (
            source_calls.append("source") or {"value": arguments.value}
        ),
    )
    recorded = asyncio.run(
        source.run(
            _scenario(faults=[{"tool": "echo", "occurrence": 1, "behavior": behavior}]),
            record=True,
        )
    )
    assert recorded.recording_id is not None
    recording = read_recording(recorded.recording_id, recordings_dir)
    assert recording.interactions[0].outcome is outcome
    assert recording.interactions[0].effect_ids == ()
    assert source_calls == []

    replay_calls: list[str] = []
    replay_app = _replay_app(
        recordings_dir, catches_tool_error, handler_calls=replay_calls
    )
    result = asyncio.run(replay_app.replay(recorded.recording_id))
    assert result.outcome is ReplayOutcome.REPLAYED
    assert replay_calls == []


def test_replay_preserves_timeout_subclass_and_historical_effect_evidence(
    tmp_path: Path,
) -> None:
    scenario_path = (
        Path(__file__).resolve().parents[1] / "scenarios/examples/refund-unsafe.yaml"
    )
    scenario = load_scenario(scenario_path)
    recordings_dir = tmp_path / "recordings"
    source = Agentrix(report_dir=tmp_path / "runs", recording_dir=recordings_dir)
    source.register_agent("unsafe-refund", unsafe_refund_agent)
    source.register_reference_tools()
    recorded = asyncio.run(source.run(scenario, record=True))
    assert recorded.recording_id is not None
    recording = read_recording(recorded.recording_id, recordings_dir)
    assert len(recording.interactions[1].effect_ids) == 1
    assert recording.interactions[1].outcome is RecordingOutcome.TIMEOUT_AFTER_COMMIT

    calls: list[str] = []
    replay_app = Agentrix(recording_dir=recordings_dir)
    replay_app.register_agent("unsafe-refund", unsafe_refund_agent)
    replay_app.register_reference_tools()
    result = asyncio.run(replay_app.replay(recorded.recording_id))

    assert result.outcome is ReplayOutcome.REPLAYED
    assert result.historical_effect_ids == tuple(
        effect_id for item in recording.interactions for effect_id in item.effect_ids
    )
    assert result.newly_committed_effect_ids == ()
    assert calls == []


def test_idempotent_replay_response_is_returned_without_effect_recreation(
    tmp_path: Path,
) -> None:
    scenario_path = (
        Path(__file__).resolve().parents[1] / "scenarios/examples/refund-safe.yaml"
    )
    scenario = load_scenario(scenario_path)
    recordings_dir = tmp_path / "recordings"
    source = Agentrix(report_dir=tmp_path / "runs", recording_dir=recordings_dir)
    from agentrix.examples.refund_agents import safe_refund_agent

    source.register_agent("safe-refund", safe_refund_agent)
    source.register_reference_tools(idempotent_refunds=True)
    result = asyncio.run(source.run(scenario, record=True))
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, recordings_dir)
    interaction = recording.interactions[-1]
    assert interaction.outcome is RecordingOutcome.IDEMPOTENT_REPLAY
    assert interaction.effect_ids == ()

    available_key = CapturedPayload(
        availability="available", canonical_json='"refund:123"'
    )
    from agentrix.replay.boundary import ReplayToolBoundary

    replay_interaction = interaction.model_copy(
        update={"idempotency_key": available_key}
    )
    replay_recording = recording.model_copy(
        update={"interactions": (replay_interaction,)}
    )
    boundary = ReplayToolBoundary(replay_recording)
    response = asyncio.run(
        boundary.call("refund_order", order_id="123", idempotency_key="refund:123")
    )
    assert response["refunded"] is True
    assert replay_interaction.effect_ids == ()


def test_reordered_calls_diverge_at_the_first_recorded_sequence(tmp_path: Path) -> None:
    recordings_dir = tmp_path / "recordings"

    async def first_then_second(input_data, context):
        await context.tools.call("first", value=input_data["value"])
        await context.tools.call("second", value=input_data["value"])
        return {"ok": True}

    async def second_then_first(input_data, context):
        await context.tools.call("second", value=input_data["value"])
        await context.tools.call("first", value=input_data["value"])
        return {"ok": True}

    source = Agentrix(report_dir=tmp_path / "runs", recording_dir=recordings_dir)
    source.register_agent("replay-agent", first_then_second)
    for name in ("first", "second"):
        source.register_tool(
            name,
            EchoArguments,
            lambda arguments, context: {"value": arguments.value},
        )
    recorded = asyncio.run(source.run(_scenario(), record=True))
    assert recorded.recording_id is not None

    replay_app = Agentrix(recording_dir=recordings_dir)
    replay_app.register_agent("replay-agent", second_then_first)
    result = asyncio.run(replay_app.replay(recorded.recording_id))
    assert result.outcome is ReplayOutcome.DIVERGED
    assert result.mismatch is not None
    assert result.mismatch.code == "tool_mismatch"
    assert result.mismatch.sequence == 1


def test_safe_refund_recording_is_unavailable_when_idempotency_key_is_redacted(
    tmp_path: Path,
) -> None:
    scenario_path = (
        Path(__file__).resolve().parents[1] / "scenarios/examples/refund-safe.yaml"
    )
    scenario = load_scenario(scenario_path)
    recordings_dir = tmp_path / "recordings"
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=recordings_dir)
    from agentrix.examples.refund_agents import safe_refund_agent

    app.register_agent("safe-refund", safe_refund_agent)
    app.register_reference_tools(idempotent_refunds=True)
    result = asyncio.run(app.run(scenario, record=True))
    assert result.recording_id is not None
    replay_app = Agentrix(recording_dir=recordings_dir)
    replay_app.register_agent("safe-refund", safe_refund_agent)

    with pytest.raises(ReplayUnavailableError, match="idempotency key"):
        asyncio.run(replay_app.replay(result.recording_id))


@pytest.mark.parametrize("location", ["agent_input", "request", "response", "key"])
def test_unavailable_redacted_payloads_fail_closed(
    tmp_path: Path, location: str
) -> None:
    recordings_dir, recording_id, recording, _ = _record_echo(tmp_path)
    unavailable = CapturedPayload(
        availability="redacted",
        unavailable_reason="sensitive_field",
        unavailable_paths=("$.credential",),
    )
    interactions = list(recording.interactions)
    updates: dict[str, object] = {}
    if location == "agent_input":
        updates["agent_input"] = unavailable
    else:
        interaction = interactions[0]
        field_name = {
            "request": "request_arguments",
            "response": "response",
            "key": "idempotency_key",
        }[location]
        changed = interaction.model_copy(update={field_name: unavailable})
        interactions[0] = changed
        updates["interactions"] = tuple(interactions)
    _store_variant(recording.model_copy(update=updates), recordings_dir)

    app = _replay_app(recordings_dir, _one_echo)
    with pytest.raises(ReplayUnavailableError, match="unavailable"):
        asyncio.run(app.replay(recording_id))


def test_old_recording_without_agent_input_is_unavailable(tmp_path: Path) -> None:
    recordings_dir, recording_id, recording, _ = _record_echo(tmp_path)
    _store_variant(recording.model_copy(update={"agent_input": None}), recordings_dir)

    with pytest.raises(ReplayUnavailableError, match="agent input"):
        asyncio.run(_replay_app(recordings_dir, _one_echo).replay(recording_id))


def test_incomplete_and_incompatible_recordings_are_rejected(tmp_path: Path) -> None:
    recordings_dir, recording_id, recording, _ = _record_echo(tmp_path)
    incomplete = recording.model_copy(
        update={
            "completeness": recording.completeness.model_copy(
                update={"status": RecordingCompleteness.INCOMPLETE}
            )
        }
    )
    _store_variant(incomplete, recordings_dir)
    with pytest.raises(ReplayUnavailableError, match="COMPLETE"):
        asyncio.run(_replay_app(recordings_dir, _one_echo).replay(recording_id))

    incompatible_interaction = recording.interactions[0].model_copy(
        update={
            "request_arguments": CapturedPayload(
                availability="available", canonical_json="not-json"
            )
        }
    )
    _store_variant(
        recording.model_copy(
            update={
                "canonicalization_version": "future-json-v2",
                "interactions": (incompatible_interaction,),
            }
        ),
        recordings_dir,
    )
    with pytest.raises(ReplayUnavailableError, match="canonicalization"):
        asyncio.run(_replay_app(recordings_dir, _one_echo).replay(recording_id))


def test_agent_exception_and_cancellation_are_not_misreported_as_replay_success(
    tmp_path: Path,
) -> None:
    recordings_dir, recording_id, _, _ = _record_echo(tmp_path)

    async def raises_agent_error(input_data, context):
        await context.tools.call("echo", value=input_data["value"])
        raise RuntimeError("private detail")

    result = asyncio.run(
        _replay_app(recordings_dir, raises_agent_error).replay(recording_id)
    )
    assert result.outcome is ReplayOutcome.AGENT_ERROR
    assert result.error is not None
    assert "private detail" not in result.model_dump_json()

    async def test_external_cancellation() -> None:
        started = asyncio.Event()

        async def cancelled_agent(input_data, context):
            started.set()
            await asyncio.Future()

        replay_task = asyncio.create_task(
            _replay_app(recordings_dir, cancelled_agent).replay(recording_id)
        )
        await started.wait()
        replay_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await replay_task

    asyncio.run(test_external_cancellation())


def test_invalid_corrupt_and_unsupported_recordings_fail_without_execution(
    tmp_path: Path,
) -> None:
    recordings_dir, recording_id, recording, _ = _record_echo(tmp_path)
    app = _replay_app(recordings_dir, _one_echo)
    with pytest.raises(RecordingReadError, match="Invalid recording ID"):
        asyncio.run(app.replay("../escape"))

    path = recordings_dir / recording_id / "recording.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(RecordingReadError, match="malformed JSON"):
        asyncio.run(app.replay(recording_id))

    payload = json.loads(recording.model_dump_json())
    payload["recording_schema_version"] = 77
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(RecordingReadError, match="Unsupported recording schema"):
        asyncio.run(app.replay(recording_id))


def test_unregistered_agent_and_cli_invalid_recording_fail_explicitly(
    tmp_path: Path,
) -> None:
    recordings_dir, recording_id, _, _ = _record_echo(tmp_path)
    with pytest.raises(ReplayUnavailableError, match="agent is not registered"):
        asyncio.run(Agentrix(recording_dir=recordings_dir).replay(recording_id))

    cli_result = CliRunner().invoke(
        cli_app,
        ["replay", "../unsafe", "--recordings-dir", str(recordings_dir)],
    )
    assert cli_result.exit_code == 2
    assert "Invalid recording ID" in cli_result.output


def test_cli_replay_returns_divergence_exit_code(tmp_path: Path, monkeypatch) -> None:
    recordings_dir, recording_id, _, _ = _record_echo(tmp_path)

    async def divergent_agent(input_data, context):
        await context.tools.call("other", value=input_data["value"])
        return {"ok": True}

    monkeypatch.setattr(
        "agentrix.cli.register_installed_agent",
        lambda app, name: app.register_agent(name, divergent_agent),
    )

    cli_result = CliRunner().invoke(
        cli_app,
        ["replay", recording_id, "--recordings-dir", str(recordings_dir)],
    )

    assert cli_result.exit_code == 1
    assert "Outcome: DIVERGED" in cli_result.output
    assert "different tool identifier" in cli_result.output


def test_concurrent_replay_calls_follow_capture_boundary_order(tmp_path: Path) -> None:
    async def two_calls(input_data, context):
        first = asyncio.create_task(
            context.tools.call("echo", value=input_data["value"])
        )
        second = asyncio.create_task(
            context.tools.call("echo", value=input_data["value"])
        )
        results = await asyncio.gather(first, second)
        return {"count": len(results)}

    recordings_dir, recording_id, _, _ = _record_echo(
        tmp_path,
        agent=two_calls,
        input_value=4,
    )
    result = asyncio.run(_replay_app(recordings_dir, two_calls).replay(recording_id))
    assert result.outcome is ReplayOutcome.REPLAYED
    assert result.consumed_interaction_count == 2


def test_cli_replay_uses_installed_plugin_and_reports_exact_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario_path = (
        Path(__file__).resolve().parents[1] / "scenarios/examples/refund-unsafe.yaml"
    )
    scenario = load_scenario(scenario_path)
    recordings_dir = tmp_path / "recordings"
    source = Agentrix(report_dir=tmp_path / "runs", recording_dir=recordings_dir)
    source.register_agent("unsafe-refund", unsafe_refund_agent)
    source.register_reference_tools()
    result = asyncio.run(source.run(scenario, record=True))
    assert result.recording_id is not None
    entry_point = EntryPoint(
        name="unsafe-refund",
        value="agentrix.examples.refund_agents:register_unsafe_refund",
        group=plugins.AGENT_ENTRY_POINT_GROUP,
    )
    monkeypatch.setattr(plugins, "entry_points", lambda *, group: [entry_point])

    cli_result = CliRunner().invoke(
        cli_app,
        ["replay", result.recording_id, "--recordings-dir", str(recordings_dir)],
    )

    assert cli_result.exit_code == 0, cli_result.output
    assert "Outcome: REPLAYED" in cli_result.output
    json_result = CliRunner().invoke(
        cli_app,
        [
            "replay",
            result.recording_id,
            "--recordings-dir",
            str(recordings_dir),
            "--json",
        ],
    )
    assert json_result.exit_code == 0
    assert '"outcome": "REPLAYED"' in json_result.output
