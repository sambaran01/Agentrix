import asyncio
import json
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict
from typer.testing import CliRunner

import agentrix.plugins as plugins
import agentrix.recording.canonical as canonical
from agentrix import (
    Agentrix,
    ExecutionContext,
    RecordingCompleteness,
    RecordingOutcome,
    RunStatus,
    ToolExecutionContext,
    ToolExecutionError,
)
from agentrix.cli import app as cli_app
from agentrix.recording.canonical import canonicalize_json_value
from agentrix.recording.errors import RecordingReadError, RecordingWriteError
from agentrix.recording.reader import read_recording
from agentrix.recording.writer import RecordingWriter
from agentrix.scenarios import Scenario
from agentrix.scenarios.models import ExecutionLimits


def make_scenario(
    *,
    faults: list[dict[str, object]] | None = None,
    assertions: list[dict[str, object]] | None = None,
) -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "recording-test",
            "agent": "test-agent",
            "input": {},
            "simulation": {
                "initial_state": {"orders": {"123": {"paid": True, "refunded": False}}},
                "faults": [] if faults is None else faults,
            },
            "assertions": [
                {"type": "max_tool_effects", "tool": "refund_order", "max": 1}
            ]
            if assertions is None
            else assertions,
            "limits": {"timeout_seconds": 1},
        }
    )


def register_refund_agent(
    app: Agentrix,
    *,
    retries: int = 1,
    idempotency_key: str | None = None,
    synchronous: bool = False,
) -> None:
    def call_refund(context: ExecutionContext) -> None:
        for _ in range(retries):
            try:
                context.tools.call_sync(
                    "refund_order",
                    order_id="123",
                    **(
                        {}
                        if idempotency_key is None
                        else {"idempotency_key": idempotency_key}
                    ),
                )
            except ToolExecutionError:
                pass

    if synchronous:

        def agent(input_data: dict[str, object], context: ExecutionContext):
            call_refund(context)
            return {"ok": True}

    else:

        async def agent(input_data: dict[str, object], context: ExecutionContext):
            for _ in range(retries):
                try:
                    await context.tools.call(
                        "refund_order",
                        order_id="123",
                        **(
                            {}
                            if idempotency_key is None
                            else {"idempotency_key": idempotency_key}
                        ),
                    )
                except ToolExecutionError:
                    pass
            return {"ok": True}

    app.register_agent("test-agent", agent)
    app.register_reference_tools(idempotent_refunds=idempotency_key is not None)


def test_recording_is_disabled_by_default(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    def agent(input_data: dict[str, object], context: ExecutionContext):
        return {"ok": True}

    app.register_agent("test-agent", agent)
    result = asyncio.run(app.run(make_scenario()))

    assert result.status is RunStatus.PASSED
    assert result.recording_id is None
    assert result.recording_path is None
    assert result.recording_completeness is None
    assert result.recording_error is None
    assert not (tmp_path / "recordings").exists()


def test_successful_recording_captures_read_only_tool_request_and_response(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        order = await context.tools.call("lookup_order", order_id="123")
        return {"order": order["order"]}

    app.register_agent("test-agent", agent)
    result = asyncio.run(app.run(make_scenario(), record=True))

    assert result.recording_completeness is RecordingCompleteness.COMPLETE
    assert result.recording_path is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    interaction = recording.interactions[0]
    assert interaction.tool_identifier == "lookup_order"
    assert interaction.request_arguments.canonical_json == '{"order_id":"123"}'
    assert interaction.response is not None
    assert interaction.response.canonical_json == (
        '{"order":{"paid":true,"refunded":false}}'
    )
    assert interaction.outcome is RecordingOutcome.SUCCESS_RESPONSE
    assert interaction.effect_ids == ()


def test_tool_response_field_does_not_trigger_provider_metadata_schema(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        return await context.tools.call("lookup_order", order_id="123")

    app.register_agent("test-agent", agent)
    result = asyncio.run(app.run(make_scenario(), record=True))
    assert result.recording_path is not None
    recording_path = Path(result.recording_path)
    payload = json.loads(recording_path.read_text(encoding="utf-8"))
    assert payload["recording_schema_version"] == 1
    payload["interactions"][0]["response"]["canonical_json"] = (
        '{"provider_model_id":"tool-output"}'
    )
    recording_path.write_text(json.dumps(payload), encoding="utf-8")

    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert recording.recording_schema_version == 1
    assert recording.interactions[0].response is not None
    assert recording.interactions[0].response.canonical_json == (
        '{"provider_model_id":"tool-output"}'
    )


@pytest.mark.parametrize(
    ("behavior", "expected_outcome", "expected_effect_count"),
    [
        (
            "timeout_before_execution",
            RecordingOutcome.TIMEOUT_BEFORE_EXECUTION,
            0,
        ),
        ("timeout_after_commit", RecordingOutcome.TIMEOUT_AFTER_COMMIT, 1),
        ("error_response", RecordingOutcome.SERVICE_ERROR, 0),
    ],
)
def test_recording_classifies_injected_faults_and_actual_effects(
    tmp_path: Path,
    behavior: str,
    expected_outcome: RecordingOutcome,
    expected_effect_count: int,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    register_refund_agent(app)
    scenario = make_scenario(
        faults=[{"tool": "refund_order", "occurrence": 1, "behavior": behavior}]
    )

    result = asyncio.run(app.run(scenario, record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert len(recording.interactions) == 1
    interaction = recording.interactions[0]
    assert interaction.outcome is expected_outcome
    assert len(interaction.effect_ids) == expected_effect_count
    assert len(result.effects) == expected_effect_count
    if behavior == "timeout_after_commit":
        assert interaction.effect_ids == (result.effects[0].effect_id,)
        events = [
            event
            for event in result.events
            if event.invocation_id == interaction.invocation_id
        ]
        assert [event.event_type.value for event in events][-2:] == [
            "tool.effect_committed",
            "tool.error",
        ]
        event_sequences = {event.event_id: event.sequence for event in result.events}
        observed_sequences = [
            event_sequences[event_id] for event_id in interaction.event_ids
        ]
        assert observed_sequences == sorted(observed_sequences)


def test_idempotent_retry_is_recorded_without_fabricating_a_second_effect(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    register_refund_agent(app, retries=2, idempotency_key="refund:123")
    scenario = make_scenario(
        faults=[
            {
                "tool": "refund_order",
                "occurrence": 1,
                "behavior": "timeout_after_commit",
            }
        ]
    )

    result = asyncio.run(app.run(scenario, record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert len(recording.interactions) == 2
    assert [item.outcome for item in recording.interactions] == [
        RecordingOutcome.TIMEOUT_AFTER_COMMIT,
        RecordingOutcome.IDEMPOTENT_REPLAY,
    ]
    assert len(result.effects) == 1
    assert recording.interactions[0].effect_ids == (result.effects[0].effect_id,)
    assert recording.interactions[1].effect_ids == ()
    assert recording.interactions[1].idempotency_key is not None
    assert recording.interactions[1].idempotency_key.availability == "redacted"


def test_non_idempotent_retry_records_two_distinct_committed_effects(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    register_refund_agent(app, retries=2)
    scenario = make_scenario(
        faults=[
            {
                "tool": "refund_order",
                "occurrence": 1,
                "behavior": "timeout_after_commit",
            }
        ]
    )

    result = asyncio.run(app.run(scenario, record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert len(result.effects) == 2
    assert [item.outcome for item in recording.interactions] == [
        RecordingOutcome.TIMEOUT_AFTER_COMMIT,
        RecordingOutcome.SUCCESS_RESPONSE,
    ]
    assert recording.interactions[0].effect_ids == (result.effects[0].effect_id,)
    assert recording.interactions[1].effect_ids == (result.effects[1].effect_id,)


def test_sync_tool_interaction_is_recorded(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    register_refund_agent(app, synchronous=True)

    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert recording.interactions[0].outcome is RecordingOutcome.SUCCESS_RESPONSE
    assert recording.interactions[0].attempt_ids


def test_read_only_timeout_after_execution_has_no_effect_evidence(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("lookup_order", order_id="123")
        except ToolExecutionError:
            pass
        return {"ok": True}

    app.register_agent("test-agent", agent)
    scenario = make_scenario(
        faults=[
            {
                "tool": "lookup_order",
                "occurrence": 1,
                "behavior": "timeout_after_commit",
            }
        ]
    )
    result = asyncio.run(app.run(scenario, record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert recording.interactions[0].outcome is RecordingOutcome.TIMEOUT_AFTER_COMMIT
    assert recording.interactions[0].effect_ids == ()
    assert result.effects == ()


def test_unknown_tool_and_call_limit_errors_are_captured(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        for tool_name in ("missing_tool", "lookup_order", "lookup_order"):
            try:
                await context.tools.call(tool_name, order_id="123")
            except ToolExecutionError:
                pass
        return {"ok": True}

    app.register_agent("test-agent", agent)
    scenario = make_scenario().model_copy(
        update={"limits": ExecutionLimits(max_tool_calls=2, timeout_seconds=1)}
    )
    result = asyncio.run(app.run(scenario, record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert [item.outcome for item in recording.interactions] == [
        RecordingOutcome.TOOL_ERROR,
        RecordingOutcome.SUCCESS_RESPONSE,
        RecordingOutcome.TOOL_CALL_LIMIT,
    ]
    assert recording.completeness.observed_interactions == 3


def test_non_json_arguments_are_marked_unavailable_without_serializing_objects(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    app.register_reference_tools()
    untrusted_object = object()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("lookup_order", order_id=untrusted_object)
        except ToolExecutionError:
            pass
        return {"ok": True}

    app.register_agent("test-agent", agent)
    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    request = recording.interactions[0].request_arguments
    assert request.availability == "unavailable"
    assert request.unavailable_reason == "not_json_compatible"
    assert "object at" not in Path(result.recording_path).read_text(encoding="utf-8")


def test_run_timeout_records_cancelled_tool_interaction(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    class Arguments(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")

        value: str

    async def slow_tool(arguments: Arguments, context: ToolExecutionContext):
        await asyncio.sleep(1)
        return {"ok": True}

    app.register_tool("slow", Arguments, slow_tool)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        await context.tools.call("slow", value="work")
        return {"ok": True}

    app.register_agent("test-agent", agent)
    scenario = make_scenario().model_copy(
        update={"limits": ExecutionLimits(timeout_seconds=0.01)}
    )
    result = asyncio.run(app.run(scenario, record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert result.status is RunStatus.TIMED_OUT
    assert recording.completeness.status is RecordingCompleteness.COMPLETE
    assert recording.interactions[0].outcome is RecordingOutcome.CANCELLED


def test_capture_interaction_limit_persists_explicitly_incomplete_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agentrix.recording.capture as capture_module

    monkeypatch.setattr(capture_module, "MAX_RECORDING_INTERACTIONS", 1)
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        await context.tools.call("lookup_order", order_id="123")
        await context.tools.call("lookup_order", order_id="123")
        return {"ok": True}

    app.register_agent("test-agent", agent)
    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert result.status is RunStatus.PASSED
    assert recording.completeness.status is RecordingCompleteness.INCOMPLETE
    assert recording.completeness.observed_interactions == 2
    assert recording.completeness.captured_interactions == 1
    assert recording.completeness.omitted_interactions == 1


def test_handler_failure_is_captured_as_structured_error_without_effect(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    class Arguments(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")

        value: str

    def broken(arguments: Arguments, context: ToolExecutionContext):
        raise RuntimeError("internal secret must not persist")

    app.register_tool("broken", Arguments, broken)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("broken", value="hello")
        except ToolExecutionError:
            pass
        return {"ok": True}

    app.register_agent("test-agent", agent)
    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    interaction = recording.interactions[0]
    assert interaction.outcome is RecordingOutcome.HANDLER_FAILURE
    assert interaction.error is not None
    assert interaction.error.code == "handler_error"
    assert interaction.response is None
    assert result.effects == ()
    assert "internal secret" not in Path(result.recording_path).read_text()


def test_assertion_failure_does_not_make_complete_capture_incomplete(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    register_refund_agent(app)
    scenario = make_scenario(
        assertions=[{"type": "max_tool_effects", "tool": "refund_order", "max": 0}]
    )

    result = asyncio.run(app.run(scenario, record=True))

    assert result.status is RunStatus.FAILED
    assert result.recording_completeness is RecordingCompleteness.COMPLETE


def test_agent_exception_can_have_complete_recording(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        raise RuntimeError("private failure detail")

    app.register_agent("test-agent", agent)
    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert result.status is RunStatus.ERROR
    assert recording.completeness.status is RecordingCompleteness.COMPLETE
    assert recording.execution_metadata is not None
    assert recording.execution_metadata.invocation_outcome == "error"
    assert not recording.interactions


def test_unfinished_interaction_is_explicitly_incomplete(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    class Arguments(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")

        value: str

    async def wait_forever(arguments: Arguments, context: ToolExecutionContext):
        await asyncio.Event().wait()
        return {"ok": True}

    app.register_tool("wait_forever", Arguments, wait_forever)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        asyncio.create_task(context.tools.call("wait_forever", value="x"))
        await asyncio.sleep(0)
        return {"ok": True}

    app.register_agent("test-agent", agent)
    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert result.status is RunStatus.ERROR
    assert recording.completeness.status is RecordingCompleteness.INCOMPLETE
    assert recording.completeness.unfinished_interactions == 1
    assert recording.interactions[0].outcome is RecordingOutcome.CANCELLED


def test_concurrent_interactions_follow_observed_invocation_order(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        await asyncio.gather(
            *(context.tools.call("lookup_order", order_id="123") for _ in range(5))
        )
        return {"ok": True}

    app.register_agent("test-agent", agent)
    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    invocation_order = {
        event.event_id: event.sequence
        for event in result.events
        if event.event_type.value == "tool.invoked"
    }

    assert len(recording.interactions) == 5
    assert [interaction.sequence for interaction in recording.interactions] == [
        1,
        2,
        3,
        4,
        5,
    ]
    observed_order = [
        invocation_order[item.invocation_event_id] for item in recording.interactions
    ]
    assert observed_order == sorted(observed_order)


def test_canonicalization_sorts_nested_object_keys_and_preserves_types() -> None:
    assert (
        canonicalize_json_value({"z": [True, 1, 1.0], "a": {"b": -0.0, "a": "é"}})
        == '{"a":{"a":"é","b":-0.0},"z":[true,1,1.0]}'
    )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_canonicalization_rejects_non_finite_numbers(value: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        canonicalize_json_value({"value": value})


def test_bounded_canonicalization_rejects_oversized_values_before_serializing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_serialization(*args: object, **kwargs: object) -> str:
        raise AssertionError("oversized data reached JSON serialization")

    monkeypatch.setattr(canonical.json, "dumps", unexpected_serialization)

    with pytest.raises(ValueError, match="maximum canonical JSON size"):
        canonical.canonicalize_json_value({"payload": "x" * 300_000}, max_bytes=1024)


@pytest.mark.parametrize(
    "value",
    [
        {"é": [None, True, 1, 1.0, -0.0, "line\nfeed"]},
        ["\u2028", {'quote"and\\slash': "💡"}],
    ],
)
def test_bounded_canonicalization_uses_utf8_output_size(value: object) -> None:
    canonical_json = canonicalize_json_value(value)
    exact_size = len(canonical_json.encode("utf-8"))

    assert canonicalize_json_value(value, max_bytes=exact_size) == canonical_json
    with pytest.raises(ValueError, match="maximum canonical JSON size"):
        canonicalize_json_value(value, max_bytes=exact_size - 1)


def test_canonicalization_rejects_unpaired_surrogates() -> None:
    with pytest.raises(ValueError, match="valid Unicode"):
        canonicalize_json_value({"key": "\ud800"})
    with pytest.raises(ValueError, match="valid Unicode"):
        canonicalize_json_value({"\udfff": "value"})


def test_oversized_tool_payloads_are_marked_unavailable(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    class Arguments(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")

        payload: str

    def echo(arguments: Arguments, context: ToolExecutionContext):
        return {"payload": arguments.payload}

    app.register_tool("echo_payload", Arguments, echo)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        await context.tools.call("echo_payload", payload="x" * 300_000)
        return {"ok": True}

    app.register_agent("test-agent", agent)
    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    interaction = recording.interactions[0]

    assert interaction.request_arguments.availability == "unavailable"
    assert interaction.request_arguments.unavailable_reason == "payload_size_limit"
    assert interaction.response is not None
    assert interaction.response.availability == "unavailable"
    assert interaction.response.unavailable_reason == "payload_size_limit"


def test_sensitive_payload_is_marked_unavailable_and_not_persisted(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    class Arguments(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")

        password: str

    def echo(arguments: Arguments, context: ToolExecutionContext):
        return {"access_token": arguments.password, "ok": True}

    app.register_tool("echo_secret", Arguments, echo)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        return await context.tools.call("echo_secret", password="very-secret-value")

    app.register_agent("test-agent", agent)
    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    interaction = recording.interactions[0]
    payload = Path(result.recording_path).read_text(encoding="utf-8")

    assert interaction.request_arguments.availability == "redacted"
    assert interaction.request_arguments.canonical_json is None
    assert interaction.request_arguments.unavailable_paths == ("$.password",)
    assert interaction.response is not None
    assert interaction.response.availability == "redacted"
    assert interaction.response.canonical_json is None
    assert "very-secret-value" not in payload


def test_recording_writer_and_reader_enforce_schema_and_size_bounds(
    tmp_path: Path,
) -> None:
    writer = RecordingWriter(tmp_path / "recordings", max_recording_bytes=1)
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    register_refund_agent(app)
    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    recording_path = Path(result.recording_path)
    data = json.loads(recording_path.read_text(encoding="utf-8"))
    data["recording_schema_version"] = 999
    recording_path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(RecordingReadError, match="Unsupported"):
        read_recording(result.recording_id, tmp_path / "recordings")

    data["recording_schema_version"] = 1
    recording_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(RecordingReadError, match="size limit"):
        read_recording(
            result.recording_id, tmp_path / "recordings", max_recording_bytes=1
        )
    with pytest.raises(RecordingWriteError, match="size limit"):
        writer.write(recording)


def test_recording_reader_rejects_invalid_ids_malformed_and_duplicate_json(
    tmp_path: Path,
) -> None:
    for recording_id in ("../escape", "not-a-uuid"):
        with pytest.raises(RecordingReadError, match="recording ID"):
            read_recording(recording_id, tmp_path)

    recording_id = "00000000-0000-4000-8000-000000000001"
    directory = tmp_path / recording_id
    directory.mkdir()
    path = directory / "recording.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(RecordingReadError, match="malformed JSON"):
        read_recording(recording_id, tmp_path)
    path.write_text(
        '{"recording_schema_version":1,"recording_schema_version":1}',
        encoding="utf-8",
    )
    with pytest.raises(RecordingReadError, match="malformed JSON"):
        read_recording(recording_id, tmp_path)


def test_reader_reapplies_redaction_to_untrusted_recording_content(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    register_refund_agent(app)
    result = asyncio.run(app.run(make_scenario(), record=True))
    path = Path(result.recording_path)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["interactions"][0]["request_arguments"] = {
        "availability": "available",
        "canonical_json": '{"password":"do-not-display"}',
        "unavailable_reason": None,
        "unavailable_paths": [],
    }
    path.write_text(json.dumps(document), encoding="utf-8")

    recording = read_recording(result.recording_id, tmp_path / "recordings")

    assert recording.interactions[0].request_arguments.availability == "redacted"
    assert recording.interactions[0].request_arguments.canonical_json is None
    assert "do-not-display" not in recording.model_dump_json()


def test_recording_write_failure_is_separate_from_scenario_status(
    tmp_path: Path,
) -> None:
    blocked_root = tmp_path / "not-a-directory"
    blocked_root.write_text("file", encoding="utf-8")
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=blocked_root)
    register_refund_agent(app)

    result = asyncio.run(app.run(make_scenario(), record=True))

    assert result.status is RunStatus.PASSED
    assert result.recording_id is not None
    assert result.recording_path is None
    assert result.recording_completeness is RecordingCompleteness.FAILED
    assert result.recording_error is not None


def test_recording_writer_uses_atomic_replace_and_cleans_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    register_refund_agent(app)
    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")

    def fail_replace(source: str | Path, destination: str | Path) -> None:
        raise OSError("write denied")

    monkeypatch.setattr("agentrix.artifacts.os.replace", fail_replace)
    target = tmp_path / "atomic"
    with pytest.raises(RecordingWriteError):
        RecordingWriter(target).write(recording)
    recording_directory = target / recording.recording_id
    assert not (recording_directory / "recording.json").exists()
    assert not list(recording_directory.glob("*.tmp"))


def test_recording_reader_and_writer_reject_symlink_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    register_refund_agent(app)
    result = asyncio.run(app.run(make_scenario(), record=True))
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    linked_directory = tmp_path / "linked-recording"
    linked_directory.mkdir()
    original_is_symlink = Path.is_symlink

    def is_symlink(path: Path) -> bool:
        return path == linked_directory or original_is_symlink(path)

    monkeypatch.setattr(Path, "is_symlink", is_symlink)

    with pytest.raises(RecordingReadError, match="symbolic link"):
        read_recording(result.recording_id, linked_directory)
    with pytest.raises(RecordingWriteError, match="symbolic link"):
        RecordingWriter(linked_directory).write(recording)


def test_cli_test_supports_opt_in_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    available = [
        EntryPoint(
            name="safe-refund",
            value="agentrix.examples.refund_agents:register_safe_refund",
            group=plugins.AGENT_ENTRY_POINT_GROUP,
        )
    ]
    monkeypatch.setattr(plugins, "entry_points", lambda *, group: available)
    scenario_path = (
        Path(__file__).resolve().parents[1] / "scenarios/examples/refund-safe.yaml"
    )
    cli_result = CliRunner().invoke(
        cli_app,
        [
            "test",
            str(scenario_path),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--record",
            "--recordings-dir",
            str(tmp_path / "recordings"),
        ],
    )

    assert cli_result.exit_code == 0, cli_result.output
    assert "Recording:" in cli_result.output
    recordings = list((tmp_path / "recordings").glob("*/recording.json"))
    assert len(recordings) == 1


def test_cli_returns_infrastructure_exit_code_when_requested_recording_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    available = [
        EntryPoint(
            name="safe-refund",
            value="agentrix.examples.refund_agents:register_safe_refund",
            group=plugins.AGENT_ENTRY_POINT_GROUP,
        )
    ]
    monkeypatch.setattr(plugins, "entry_points", lambda *, group: available)
    blocked_root = tmp_path / "recordings-file"
    blocked_root.write_text("not a directory", encoding="utf-8")
    scenario_path = (
        Path(__file__).resolve().parents[1] / "scenarios/examples/refund-safe.yaml"
    )

    result = CliRunner().invoke(
        cli_app,
        [
            "test",
            str(scenario_path),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--record",
            "--recordings-dir",
            str(blocked_root),
        ],
    )

    assert result.exit_code == 2, result.output
    assert "Recording completeness: FAILED" in result.output
    assert "Recording error: write_failed" in result.output
