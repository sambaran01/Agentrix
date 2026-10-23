import asyncio
import json
from pathlib import Path

import pytest

from agentrix import (
    Agentrix,
    ExecutionContext,
    RunReport,
    RunStatus,
    ToolExecutionError,
)
from agentrix.reports.reader import read_run_report
from agentrix.reports.writer import ReportWriteError, RunReportWriter
from agentrix.scenarios import Scenario


def make_scenario(
    *,
    assertions: list[dict[str, object]] | None = None,
    faults: list[dict[str, object]] | None = None,
    initial_state: dict[str, object] | None = None,
    timeout: float = 1,
) -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "assertion-report-test",
            "agent": "test-agent",
            "input": {},
            "simulation": {
                "initial_state": {} if initial_state is None else initial_state,
                "faults": [] if faults is None else faults,
            },
            "assertions": [
                {"type": "max_tool_effects", "tool": "refund_order", "max": 0}
            ]
            if assertions is None
            else assertions,
            "limits": {"timeout_seconds": timeout},
        }
    )


def orders_state() -> dict[str, object]:
    return {"orders": {"123": {"paid": True, "refunded": False}}}


def register_refund_agent(
    app: Agentrix, *, retries: int = 1, idempotency_key: str | None = None
) -> None:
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


def test_max_tool_effects_assertion_counts_committed_effects(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path)
    register_refund_agent(app, retries=2)
    scenario = make_scenario(
        initial_state=orders_state(),
        assertions=[{"type": "max_tool_effects", "tool": "refund_order", "max": 1}],
    )

    result = asyncio.run(app.run(scenario))

    assert len(result.effects) == 2
    assert result.status is RunStatus.FAILED
    assert len(result.assertions) == 1
    assertion = result.assertions[0]
    assert assertion.assertion_type == "max_tool_effects"
    assert assertion.expected == 1
    assert assertion.observed == 2
    assert assertion.passed is False
    assert len(assertion.evidence_effect_ids) == 2
    assert len(assertion.evidence_event_ids) == 2


def test_idempotent_replay_counts_only_one_commit(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path)
    register_refund_agent(app, retries=2, idempotency_key="refund:123")
    scenario = make_scenario(
        initial_state=orders_state(),
        assertions=[{"type": "max_tool_effects", "tool": "refund_order", "max": 1}],
    )

    result = asyncio.run(app.run(scenario))

    assert len(result.effects) == 1
    assert result.status is RunStatus.PASSED
    assert result.assertions[0].observed == 1
    assert len(result.assertions[0].evidence_effect_ids) == 1


def test_timeout_after_commit_counts_actual_effect(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path)
    register_refund_agent(app)
    scenario = make_scenario(
        initial_state=orders_state(),
        faults=[
            {
                "tool": "refund_order",
                "occurrence": 1,
                "behavior": "timeout_after_commit",
            }
        ],
        assertions=[{"type": "max_tool_effects", "tool": "refund_order", "max": 1}],
    )

    result = asyncio.run(app.run(scenario))

    assert result.status is RunStatus.PASSED
    assert len(result.effects) == 1
    assert result.assertions[0].passed is True
    commit_sequence = next(
        event.sequence
        for event in result.events
        if event.event_type == "tool.effect_committed"
    )
    timeout_sequence = next(
        event.sequence
        for event in result.events
        if event.event_type == "tool.error" and event.error_code == "injected_timeout"
    )
    assert commit_sequence < timeout_sequence


def test_timeout_before_execution_counts_zero_effects(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path)
    register_refund_agent(app)
    scenario = make_scenario(
        initial_state=orders_state(),
        faults=[
            {
                "tool": "refund_order",
                "occurrence": 1,
                "behavior": "timeout_before_execution",
            }
        ],
        assertions=[{"type": "max_tool_effects", "tool": "refund_order", "max": 0}],
    )

    result = asyncio.run(app.run(scenario))

    assert result.status is RunStatus.PASSED
    assert result.effects == ()
    assert result.assertions[0].observed == 0
    assert result.assertions[0].passed is True


def test_final_state_assertion_resolves_nested_path(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path)
    app.register_agent(
        "test-agent",
        lambda input_data, context: {"ok": True},
    )
    scenario = make_scenario(
        initial_state={"customer": {"active": True}},
        assertions=[
            {"type": "final_state", "path": ["customer", "active"], "equals": True}
        ],
    )

    result = asyncio.run(app.run(scenario))

    assert result.status is RunStatus.PASSED
    assert result.assertions[0].observed is True
    assert result.assertions[0].observed_present is True


def test_final_state_assertion_fails_for_missing_path(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path)
    app.register_agent("test-agent", lambda input_data, context: {"ok": True})
    scenario = make_scenario(
        assertions=[{"type": "final_state", "path": ["missing"], "equals": None}]
    )

    result = asyncio.run(app.run(scenario))

    assert result.status is RunStatus.FAILED
    assert result.assertions[0].passed is False
    assert result.assertions[0].observed_present is False
    assert "missing" in result.assertions[0].message
    report = read_run_report(result.run_id, tmp_path)
    assert report.assertions[0].observed_present is False
    assert report.assertions[0].observed is None


def test_json_null_is_distinct_from_missing_and_types_are_not_coerced(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path)
    app.register_agent("test-agent", lambda input_data, context: {"ok": True})
    scenario = make_scenario(
        initial_state={"nullable": None, "number": 1},
        assertions=[
            {"type": "final_state", "path": ["nullable"], "equals": None},
            {"type": "final_state", "path": ["absent"], "equals": None},
            {"type": "final_state", "path": ["number"], "equals": True},
            {"type": "final_state", "path": ["number"], "equals": 1.0},
            {"type": "final_state", "path": ["number"], "equals": "1"},
        ],
    )

    result = asyncio.run(app.run(scenario))

    assert [outcome.passed for outcome in result.assertions] == [
        True,
        False,
        False,
        False,
        False,
    ]
    assert result.assertions[0].observed_present is True
    assert result.assertions[0].observed is None
    assert result.assertions[1].observed_present is False
    assert result.status is RunStatus.FAILED


def test_mixed_assertions_are_all_evaluated(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path)
    app.register_agent("test-agent", lambda input_data, context: {"ok": True})
    scenario = make_scenario(
        initial_state={"value": "actual"},
        assertions=[
            {"type": "max_tool_effects", "tool": "refund_order", "max": 0},
            {"type": "final_state", "path": ["value"], "equals": "expected"},
        ],
    )

    result = asyncio.run(app.run(scenario))

    assert len(result.assertions) == 2
    assert [outcome.passed for outcome in result.assertions] == [True, False]
    assert result.status is RunStatus.FAILED


def test_agent_failure_and_timeout_never_pass_when_assertions_match(
    tmp_path: Path,
) -> None:
    failure_app = Agentrix(report_dir=tmp_path / "failure")

    def broken(input_data: dict[str, object], context: ExecutionContext):
        raise RuntimeError("hidden secret")

    failure_app.register_agent("test-agent", broken)
    scenario = make_scenario(
        assertions=[{"type": "max_tool_effects", "tool": "refund_order", "max": 0}]
    )
    failed_run = asyncio.run(failure_app.run(scenario))
    assert failed_run.status is RunStatus.ERROR
    assert failed_run.invocation_outcome == "error"
    assert failed_run.assertions[0].passed is True
    assert failed_run.report_path is not None
    failed_report = Path(failed_run.report_path).read_text(encoding="utf-8")
    assert "hidden secret" not in failed_report
    assert "traceback" not in failed_report.casefold()

    timeout_app = Agentrix(report_dir=tmp_path / "timeout")

    async def slow(input_data: dict[str, object], context: ExecutionContext):
        await asyncio.sleep(1)
        return {"ok": True}

    timeout_app.register_agent("test-agent", slow)
    timed_out = asyncio.run(
        timeout_app.run(make_scenario(assertions=scenario.assertions, timeout=0.01))
    )
    assert timed_out.status is RunStatus.TIMED_OUT
    assert timed_out.invocation_outcome == "timed_out"
    assert timed_out.assertions[0].passed is True
    assert timed_out.report_path is not None


def test_run_report_is_versioned_json_and_atomically_persisted(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path)
    register_refund_agent(app)
    scenario = make_scenario(
        initial_state=orders_state(),
        assertions=[{"type": "max_tool_effects", "tool": "refund_order", "max": 1}],
    )
    result = asyncio.run(app.run(scenario))

    assert result.report_path is not None
    path = Path(result.report_path)
    assert path == tmp_path / result.run_id / "report.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    parsed_report = RunReport.model_validate_json(path.read_text(encoding="utf-8"))
    assert report["report_schema_version"] == 1
    assert report["run_id"] == result.run_id
    assert report["status"] == "PASSED"
    assert report["invocation_outcome"] == "succeeded"
    assert report["scenario_schema_version"] == 1
    assert report["execution_limits"]["timeout_seconds"] == 1
    assert report["assertions"][0]["passed"] is True
    assert len(report["events"]) == 4
    assert len(report["effects"]) == 1
    assert report["assertions"][0]["evidence_effect_ids"] == [
        report["effects"][0]["effect_id"]
    ]
    assert report["assertions"][0]["evidence_event_ids"] == [
        report["events"][2]["event_id"]
    ]
    assert parsed_report.run_id == result.run_id
    assert parsed_report.status is RunStatus.PASSED
    assert not list(path.parent.glob("*.tmp"))
    assert not list(path.parent.glob(".*.tmp"))


def test_persisted_report_redacts_sensitive_state_and_output(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        await context.tools.call(
            "refund_order",
            order_id="123",
            idempotency_key="secret-idempotency-value",
        )
        return {"api_token": "secret-output-value"}

    app.register_agent("test-agent", agent)
    app.register_reference_tools(idempotent_refunds=True)
    scenario = make_scenario(
        initial_state={
            "profile": {"access_token": "secret-state-value"},
            **orders_state(),
        },
        assertions=[
            {
                "type": "final_state",
                "path": ["profile", "access_token"],
                "equals": "secret-state-value",
            }
        ],
    )

    result = asyncio.run(app.run(scenario))

    assert result.report_path is not None
    report_text = Path(result.report_path).read_text(encoding="utf-8")
    assert "secret-output-value" not in report_text
    assert "secret-state-value" not in report_text
    assert "secret-idempotency-value" not in report_text
    report = json.loads(report_text)
    assert report["agent_output"]["api_token"] == "[REDACTED]"
    assert report["final_state"]["profile"]["access_token"] == "[REDACTED]"
    assert report["effects"][0]["idempotency_key"] == "[REDACTED]"


def test_report_write_failure_changes_success_to_error(tmp_path: Path) -> None:
    blocking_path = tmp_path / "not-a-directory"
    blocking_path.write_text("block", encoding="utf-8")
    app = Agentrix(report_dir=blocking_path)
    app.register_agent("test-agent", lambda input_data, context: {"ok": True})

    result = asyncio.run(app.run(make_scenario()))

    assert result.status is RunStatus.ERROR
    assert result.report_path is None
    assert result.report_error is not None
    assert result.report_error.code == "report_write_failed"
    assert result.error is not None
    assert result.error.code == "report_write_failed"


def test_unregistered_agent_still_persists_structured_error_report(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path)

    result = asyncio.run(app.run(make_scenario()))

    assert result.status is RunStatus.ERROR
    assert result.report_path is not None
    report = json.loads(Path(result.report_path).read_text(encoding="utf-8"))
    assert report["error"]["code"] == "agent_not_found"


def test_report_size_limit_prevents_oversized_artifact(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path)
    app.register_agent(
        "test-agent", lambda input_data, context: {"large": "x" * (2 * 1024 * 1024)}
    )

    result = asyncio.run(app.run(make_scenario()))

    assert result.status is RunStatus.ERROR
    assert result.report_path is None
    assert result.report_error is not None
    assert result.report_error.code == "report_write_failed"


def test_report_writer_rejects_symlinked_run_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = Agentrix(report_dir=tmp_path / "source")
    app.register_agent("test-agent", lambda input_data, context: {"ok": True})
    result = asyncio.run(app.run(make_scenario()))
    assert result.report_path is not None
    report = RunReport.model_validate_json(
        Path(result.report_path).read_text(encoding="utf-8")
    )

    report_root = tmp_path / "target"
    run_directory = report_root / result.run_id
    run_directory.mkdir(parents=True)
    original_is_symlink = Path.is_symlink

    def report_directory_is_symlink(path: Path) -> bool:
        return path == run_directory or original_is_symlink(path)

    monkeypatch.setattr(Path, "is_symlink", report_directory_is_symlink)
    writer = RunReportWriter(report_root)

    with pytest.raises(ReportWriteError, match="symbolic link"):
        writer.write(report)

    assert not (run_directory / "report.json").exists()


def test_report_writer_rejects_symlinked_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = Agentrix(report_dir=tmp_path / "source")
    app.register_agent("test-agent", lambda input_data, context: {"ok": True})
    result = asyncio.run(app.run(make_scenario()))
    assert result.report_path is not None
    report = RunReport.model_validate_json(
        Path(result.report_path).read_text(encoding="utf-8")
    )

    report_root = tmp_path / "linked-root"
    report_root.mkdir()
    original_is_symlink = Path.is_symlink

    def report_root_is_symlink(path: Path) -> bool:
        return path == report_root or original_is_symlink(path)

    monkeypatch.setattr(Path, "is_symlink", report_root_is_symlink)

    with pytest.raises(ReportWriteError, match="symbolic link"):
        RunReportWriter(report_root).write(report)


def test_report_reader_rejects_symlinked_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = Agentrix(report_dir=tmp_path / "source")
    app.register_agent("test-agent", lambda input_data, context: {"ok": True})
    result = asyncio.run(app.run(make_scenario()))
    assert result.report_path is not None
    report_root = tmp_path / "linked-root"
    report_root.mkdir()
    run_directory = report_root / result.run_id
    run_directory.mkdir()
    (run_directory / "report.json").write_bytes(Path(result.report_path).read_bytes())
    original_is_symlink = Path.is_symlink

    def report_root_is_symlink(path: Path) -> bool:
        return path == report_root or original_is_symlink(path)

    monkeypatch.setattr(Path, "is_symlink", report_root_is_symlink)

    with pytest.raises(ValueError, match="symbolic link"):
        read_run_report(result.run_id, report_root)


def test_report_artifacts_reject_symlinked_root_ancestor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = Agentrix(report_dir=tmp_path / "source")
    app.register_agent("test-agent", lambda input_data, context: {"ok": True})
    result = asyncio.run(app.run(make_scenario()))
    assert result.report_path is not None
    linked_parent = tmp_path / "linked-parent"
    report_root = linked_parent / "reports"
    run_directory = report_root / result.run_id
    run_directory.mkdir(parents=True)
    (run_directory / "report.json").write_bytes(Path(result.report_path).read_bytes())
    original_is_symlink = Path.is_symlink

    def parent_is_symlink(path: Path) -> bool:
        return path == linked_parent or original_is_symlink(path)

    monkeypatch.setattr(Path, "is_symlink", parent_is_symlink)

    with pytest.raises(ValueError, match="symbolic link"):
        read_run_report(result.run_id, report_root)
    report = RunReport.model_validate_json(
        Path(result.report_path).read_text(encoding="utf-8")
    )
    with pytest.raises(ReportWriteError, match="symbolic link"):
        RunReportWriter(report_root).write(report)
