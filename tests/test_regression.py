import asyncio
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from agentrix import Agentrix, ExecutionContext, Recording
from agentrix.recording.models import CapturedPayload, RecordingCompleteness
from agentrix.recording.writer import RecordingWriter
from agentrix.regression.models import (
    ComparisonStatus,
    EvidenceCategory,
    EvidenceStatus,
)
from agentrix.scenarios import Scenario


def _scenario() -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "regression-test",
            "agent": "regression-agent",
            "input": {"value": 4},
            "simulation": {"initial_state": {}},
            "assertions": [{"type": "max_tool_effects", "tool": "echo", "max": 0}],
        }
    )


async def _echo_agent(input_data: dict[str, Any], context: ExecutionContext):
    response = await context.tools.call("echo", value=input_data["value"])
    return {"nested": {"value": response["value"]}}


def _make_source(
    tmp_path: Path,
    *,
    agent=_echo_agent,
    output: object | None = None,
) -> tuple[str, str, Path, Path]:
    recordings_dir = tmp_path / "recordings"
    reports_dir = tmp_path / "runs"
    app = Agentrix(report_dir=reports_dir, recording_dir=recordings_dir)
    if output is None:
        app.register_agent("regression-agent", agent)
    else:

        async def return_output(input_data, context):
            await context.tools.call("echo", value=input_data["value"])
            return output

        app.register_agent("regression-agent", return_output)

    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        value: int

    app.register_tool(
        "echo", Arguments, lambda arguments, _context: {"value": arguments.value}
    )
    result = asyncio.run(app.run(_scenario(), record=True))
    assert result.recording_id is not None
    assert result.report_path is not None
    return result.recording_id, result.run_id, recordings_dir, reports_dir


def _regress(
    recording_id: str,
    recordings_dir: Path,
    reports_dir: Path,
    *,
    agent=_echo_agent,
    required_categories=None,
):
    app = Agentrix(recording_dir=recordings_dir, report_dir=reports_dir)
    app.register_agent("regression-agent", agent)
    return asyncio.run(
        app.regress(recording_id, required_categories=required_categories)
    )


def test_exact_interaction_and_agent_output_match(tmp_path: Path) -> None:
    recording_id, source_run_id, recordings_dir, reports_dir = _make_source(tmp_path)
    handler_calls: list[str] = []
    app = Agentrix(recording_dir=recordings_dir, report_dir=reports_dir)
    app.register_agent("regression-agent", _echo_agent)

    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        value: int

    app.register_tool(
        "echo",
        Arguments,
        lambda _arguments, _context: handler_calls.append("called") or {"value": -1},
    )

    result = asyncio.run(app.regress(recording_id))

    assert result.status is ComparisonStatus.MATCH
    assert result.source_run_id == source_run_id
    assert result.replay_id is not None
    interactions = result.evidence_for(EvidenceCategory.MANAGED_INTERACTIONS)
    output = result.evidence_for(EvidenceCategory.AGENT_OUTPUT)
    assert interactions.status is EvidenceStatus.MATCH
    assert output.status is EvidenceStatus.MATCH
    assert result.differences == ()
    assert handler_calls == []


def test_changed_nested_output_is_a_regression_without_values(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(tmp_path)

    async def changed_agent(input_data, context):
        await context.tools.call("echo", value=input_data["value"])
        return {"nested": {"value": "private-current-value"}}

    result = _regress(recording_id, recordings_dir, reports_dir, agent=changed_agent)

    assert result.status is ComparisonStatus.REGRESSION
    assert result.differences[0].path == "/nested/value"
    assert "private-current-value" not in result.model_dump_json()
    assert "4" not in result.differences[0].message


def test_json_type_change_is_not_coerced(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(
        tmp_path, output={"nested": {"value": 1}}
    )

    async def boolean_output(input_data, context):
        await context.tools.call("echo", value=input_data["value"])
        return {"nested": {"value": True}}

    result = _regress(recording_id, recordings_dir, reports_dir, agent=boolean_output)

    assert result.status is ComparisonStatus.REGRESSION
    assert result.differences[0].path == "/nested/value"
    assert result.differences[0].code == "type_changed"


def test_missing_output_key_is_distinct_from_json_null(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(
        tmp_path, output={"nullable": None}
    )

    async def missing_key_agent(input_data, context):
        await context.tools.call("echo", value=input_data["value"])
        return {}

    result = _regress(
        recording_id, recordings_dir, reports_dir, agent=missing_key_agent
    )

    assert result.status is ComparisonStatus.REGRESSION
    assert result.differences[0].path == "/nullable"
    assert result.differences[0].code == "missing_key"


def test_nested_array_output_difference_uses_leaf_path(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(
        tmp_path, output={"items": [1, {"value": "old-output-secret-17"}]}
    )

    async def changed_array_agent(input_data, context):
        await context.tools.call("echo", value=input_data["value"])
        return {"items": [1, {"value": "new-output-secret-23"}]}

    result = _regress(
        recording_id, recordings_dir, reports_dir, agent=changed_array_agent
    )

    assert result.status is ComparisonStatus.REGRESSION
    assert result.differences[0].path == "/items/1/value"
    assert "old-output-secret-17" not in result.model_dump_json()
    assert "new-output-secret-23" not in result.model_dump_json()


def test_missing_source_output_is_unavailable_not_null(tmp_path: Path) -> None:
    async def source_raises(input_data, context):
        await context.tools.call("echo", value=input_data["value"])
        raise RuntimeError("source failure")

    recording_id, _, recordings_dir, reports_dir = _make_source(
        tmp_path, agent=source_raises
    )

    result = _regress(recording_id, recordings_dir, reports_dir)

    assert result.status is ComparisonStatus.UNAVAILABLE
    output = result.evidence_for(EvidenceCategory.AGENT_OUTPUT)
    assert output.status is EvidenceStatus.UNAVAILABLE
    assert EvidenceCategory.AGENT_OUTPUT in result.unavailable_evidence


def test_redacted_source_output_is_unavailable_without_leaking_secret(
    tmp_path: Path,
) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(
        tmp_path, output={"api_key": "source-secret-value"}
    )

    result = _regress(recording_id, recordings_dir, reports_dir)

    assert result.status is ComparisonStatus.UNAVAILABLE
    assert "source-secret-value" not in result.model_dump_json()


def test_assertions_and_state_are_optional_unavailable_evidence(
    tmp_path: Path,
) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(tmp_path)

    result = _regress(
        recording_id,
        recordings_dir,
        reports_dir,
        required_categories={
            EvidenceCategory.MANAGED_INTERACTIONS,
            EvidenceCategory.AGENT_OUTPUT,
        },
    )

    assert result.status is ComparisonStatus.MATCH
    assertions = result.evidence_for(EvidenceCategory.ASSERTIONS)
    final_state = result.evidence_for(EvidenceCategory.FINAL_STATE)
    assert assertions.status is EvidenceStatus.UNAVAILABLE
    assert final_state.status is EvidenceStatus.UNAVAILABLE
    assert "historical only" in assertions.provenance


def test_required_unavailable_assertions_prevent_match(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(tmp_path)

    result = _regress(
        recording_id,
        recordings_dir,
        reports_dir,
        required_categories={EvidenceCategory.ASSERTIONS},
    )

    assert result.status is ComparisonStatus.UNAVAILABLE
    assert result.evidence_for(EvidenceCategory.ASSERTIONS).required


def test_interaction_divergence_reuses_strict_replay(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(tmp_path)

    async def wrong_arguments(input_data, context):
        await context.tools.call("echo", value=99)
        return {"nested": {"value": 99}}

    result = _regress(recording_id, recordings_dir, reports_dir, agent=wrong_arguments)

    assert result.status is ComparisonStatus.DIVERGED
    interactions = result.evidence_for(EvidenceCategory.MANAGED_INTERACTIONS)
    assert interactions.status is EvidenceStatus.DIFFERENT
    assert result.differences[0].code == "argument_mismatch"
    assert "value=99" not in result.model_dump_json()
    assert "/99" not in result.model_dump_json()


def test_extra_and_missing_interactions_are_divergences(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(tmp_path)

    async def missing_call(_input_data, _context):
        return {"nested": {"value": 4}}

    missing = _regress(recording_id, recordings_dir, reports_dir, agent=missing_call)

    async def extra_call(input_data, context):
        await context.tools.call("echo", value=input_data["value"])
        await context.tools.call("echo", value=input_data["value"])
        return {"nested": {"value": 4}}

    extra = _regress(recording_id, recordings_dir, reports_dir, agent=extra_call)

    assert missing.status is ComparisonStatus.DIVERGED
    assert missing.differences[0].code == "missing_interaction"
    assert extra.status is ComparisonStatus.DIVERGED
    assert extra.differences[0].code == "extra_interaction"


def test_reordered_interactions_are_reported_as_divergence(tmp_path: Path) -> None:
    recordings_dir = tmp_path / "recordings"
    reports_dir = tmp_path / "runs"
    source = Agentrix(recording_dir=recordings_dir, report_dir=reports_dir)

    async def ordered_agent(_input_data, context):
        first = await context.tools.call("first", value=1)
        second = await context.tools.call("second", value=2)
        return {"values": [first["value"], second["value"]]}

    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        value: int

    source.register_agent("regression-agent", ordered_agent)
    source.register_tool(
        "first", Arguments, lambda args, _context: {"value": args.value}
    )
    source.register_tool(
        "second", Arguments, lambda args, _context: {"value": args.value}
    )
    source_result = asyncio.run(source.run(_scenario(), record=True))
    assert source_result.recording_id is not None

    async def reordered_agent(_input_data, context):
        first = await context.tools.call("second", value=2)
        second = await context.tools.call("first", value=1)
        return {"values": [first["value"], second["value"]]}

    replay = Agentrix(recording_dir=recordings_dir, report_dir=reports_dir)
    replay.register_agent("regression-agent", reordered_agent)
    result = asyncio.run(replay.regress(source_result.recording_id))

    assert result.status is ComparisonStatus.DIVERGED
    assert result.differences[0].code == "tool_mismatch"
    assert "first" not in result.differences[0].message
    assert "second" not in result.differences[0].message


def test_concurrent_order_follows_the_captured_boundary_sequence(
    tmp_path: Path,
) -> None:
    recordings_dir = tmp_path / "recordings"
    reports_dir = tmp_path / "runs"
    source = Agentrix(recording_dir=recordings_dir, report_dir=reports_dir)

    async def source_agent(_input_data, context):
        first = asyncio.create_task(context.tools.call("echo", value=1))
        second = asyncio.create_task(context.tools.call("echo", value=2))
        results = await asyncio.gather(first, second)
        return {"values": [item["value"] for item in results]}

    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        value: int

    source.register_agent("regression-agent", source_agent)
    source.register_tool(
        "echo", Arguments, lambda args, _context: {"value": args.value}
    )
    source_result = asyncio.run(source.run(_scenario(), record=True))
    assert source_result.recording_id is not None

    async def reordered_concurrent_agent(_input_data, context):
        second = asyncio.create_task(context.tools.call("echo", value=2))
        first = asyncio.create_task(context.tools.call("echo", value=1))
        results = await asyncio.gather(second, first)
        return {"values": [item["value"] for item in results]}

    replay = Agentrix(recording_dir=recordings_dir, report_dir=reports_dir)
    replay.register_agent("regression-agent", reordered_concurrent_agent)
    result = asyncio.run(replay.regress(source_result.recording_id))

    assert result.status is ComparisonStatus.DIVERGED
    assert result.differences[0].code == "argument_mismatch"


def test_replay_agent_error_never_becomes_a_match(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(tmp_path)

    async def failing_agent(input_data, context):
        await context.tools.call("echo", value=input_data["value"])
        raise RuntimeError("private agent error")

    result = _regress(recording_id, recordings_dir, reports_dir, agent=failing_agent)

    assert result.status is ComparisonStatus.ERROR
    assert "private agent error" not in result.model_dump_json()


def test_corrupt_recording_returns_error_without_echoing_artifact_data(
    tmp_path: Path,
) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(tmp_path)
    recording_path = recordings_dir / recording_id / "recording.json"
    recording_path.write_text('{"recording_schema_version":99}', encoding="utf-8")
    app = Agentrix(recording_dir=recordings_dir, report_dir=reports_dir)
    app.register_agent("regression-agent", _echo_agent)

    result = asyncio.run(app.regress(recording_id))

    assert result.status is ComparisonStatus.ERROR
    assert "99" not in result.diagnostics[0].message


def test_unavailable_recording_payload_fails_closed(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(tmp_path)
    recording = Recording.model_validate_json(
        (recordings_dir / recording_id / "recording.json").read_text(encoding="utf-8")
    )
    interaction = recording.interactions[0].model_copy(
        update={
            "request_arguments": CapturedPayload(
                availability="redacted",
                unavailable_reason="sensitive_field",
                unavailable_paths=("/token",),
            )
        }
    )
    RecordingWriter(recordings_dir).write(
        recording.model_copy(update={"interactions": (interaction,)})
    )

    result = _regress(recording_id, recordings_dir, reports_dir)

    assert result.status is ComparisonStatus.UNAVAILABLE
    interactions = result.evidence_for(EvidenceCategory.MANAGED_INTERACTIONS)
    assert interactions.status is EvidenceStatus.UNAVAILABLE


def test_incomplete_recording_is_unavailable(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(tmp_path)
    recording = Recording.model_validate_json(
        (recordings_dir / recording_id / "recording.json").read_text(encoding="utf-8")
    )
    RecordingWriter(recordings_dir).write(
        recording.model_copy(
            update={
                "completeness": recording.completeness.model_copy(
                    update={"status": RecordingCompleteness.INCOMPLETE}
                )
            }
        )
    )

    result = _regress(recording_id, recordings_dir, reports_dir)

    assert result.status is ComparisonStatus.UNAVAILABLE


def test_canonicalization_mismatch_is_unavailable(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(tmp_path)
    recording = Recording.model_validate_json(
        (recordings_dir / recording_id / "recording.json").read_text(encoding="utf-8")
    )
    RecordingWriter(recordings_dir).write(
        recording.model_copy(update={"canonicalization_version": "future-json"})
    )

    result = _regress(recording_id, recordings_dir, reports_dir)

    assert result.status is ComparisonStatus.UNAVAILABLE
    assert "canonicalization" in result.diagnostics[0].message


def test_invalid_linked_source_report_makes_output_unavailable(
    tmp_path: Path,
) -> None:
    recording_id, source_run_id, recordings_dir, reports_dir = _make_source(tmp_path)
    (reports_dir / source_run_id / "report.json").write_text(
        "invalid", encoding="utf-8"
    )

    result = _regress(recording_id, recordings_dir, reports_dir)

    assert result.status is ComparisonStatus.UNAVAILABLE
    output = result.evidence_for(EvidenceCategory.AGENT_OUTPUT)
    assert output.status is EvidenceStatus.UNAVAILABLE
    assert "malformed" not in result.model_dump_json()


def test_comparison_size_limit_marks_output_unavailable(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(
        tmp_path, output={"blob": "x" * (300 * 1024)}
    )

    result = _regress(recording_id, recordings_dir, reports_dir)

    assert result.status is ComparisonStatus.UNAVAILABLE
    output = result.evidence_for(EvidenceCategory.AGENT_OUTPUT)
    assert output.status is EvidenceStatus.UNAVAILABLE
    assert "size limit" in result.diagnostics[-1].message.lower()


def test_comparison_node_limit_marks_output_unavailable(tmp_path: Path) -> None:
    recording_id, _, recordings_dir, reports_dir = _make_source(
        tmp_path, output={"values": [0] * 20_001}
    )

    async def differing_large_output(input_data, context):
        await context.tools.call("echo", value=input_data["value"])
        return {"values": [0] * 20_000 + [1]}

    result = _regress(
        recording_id,
        recordings_dir,
        reports_dir,
        agent=differing_large_output,
    )

    assert result.status is ComparisonStatus.UNAVAILABLE
    output = result.evidence_for(EvidenceCategory.AGENT_OUTPUT)
    assert output.status is EvidenceStatus.UNAVAILABLE
    assert "node" in result.diagnostics[-1].message.lower()


def test_comparison_depth_limit_marks_output_unavailable(tmp_path: Path) -> None:
    source_output: dict[str, object] = {"value": 1}
    current_output: dict[str, object] = {"value": 2}
    for _ in range(65):
        source_output = {"nested": source_output}
        current_output = {"nested": current_output}
    recording_id, _, recordings_dir, reports_dir = _make_source(
        tmp_path, output=source_output
    )

    async def deep_output_agent(input_data, context):
        await context.tools.call("echo", value=input_data["value"])
        return current_output

    result = _regress(
        recording_id, recordings_dir, reports_dir, agent=deep_output_agent
    )

    assert result.status is ComparisonStatus.UNAVAILABLE
    output = result.evidence_for(EvidenceCategory.AGENT_OUTPUT)
    assert output.status is EvidenceStatus.UNAVAILABLE
    assert "depth" in result.diagnostics[-1].message.lower()
