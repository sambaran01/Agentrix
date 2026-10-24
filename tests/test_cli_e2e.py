import json
import re
import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path

from typer.testing import CliRunner

import agentrix.plugins as plugins
from agentrix import Agentrix
from agentrix.cli import app
from agentrix.reports.models import RunReport

runner = CliRunner()
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
RUN_ID_PATTERN = re.compile(r"Run ID: ([0-9a-f-]{36})")


def _entry_points_for(name: str) -> list[EntryPoint]:
    return [
        EntryPoint(
            name=name,
            value=f"agentrix.examples.refund_agents:register_{name.replace('-', '_')}",
            group=plugins.AGENT_ENTRY_POINT_GROUP,
        )
    ]


def _install_entry_points(monkeypatch, *names: str) -> None:
    available = [
        entry_point for name in names for entry_point in _entry_points_for(name)
    ]
    monkeypatch.setattr(plugins, "entry_points", lambda *, group: available)


def _report_path(output: str, runs_dir: Path) -> Path:
    match = RUN_ID_PATTERN.search(output)
    assert match is not None
    return runs_dir / match.group(1) / "report.json"


def test_reference_agents_are_declared_as_installable_entry_points() -> None:
    sdk_metadata = tomllib.loads(
        (REPOSITORY_ROOT / "packages/python-sdk/pyproject.toml").read_text(
            encoding="utf-8"
        )
    )

    entry_points = sdk_metadata["project"]["entry-points"]
    assert entry_points[plugins.AGENT_ENTRY_POINT_GROUP] == {
        "unsafe-refund": "agentrix.examples.refund_agents:register_unsafe_refund",
        "safe-refund": "agentrix.examples.refund_agents:register_safe_refund",
        "langgraph-unsafe-refund": (
            "agentrix.examples.langgraph_refund:register_langgraph_unsafe_refund"
        ),
        "langgraph-safe-refund": (
            "agentrix.examples.langgraph_refund:register_langgraph_safe_refund"
        ),
        "support-policy-rag": (
            "agentrix.examples.support_policy_rag:register_support_policy_rag"
        ),
        "langgraph-support-policy-rag": (
            "agentrix.examples.langgraph_support_policy_rag:"
            "register_langgraph_support_policy_rag"
        ),
    }


def test_unsafe_refund_demo_fails_with_two_committed_effects(
    tmp_path: Path, monkeypatch
) -> None:
    _install_entry_points(monkeypatch, "unsafe-refund")
    scenario_path = REPOSITORY_ROOT / "scenarios/examples/refund-unsafe.yaml"

    result = runner.invoke(
        app,
        ["test", str(scenario_path), "--runs-dir", str(tmp_path)],
    )

    assert result.exit_code == 1, result.output
    assert "FAILED" in result.output
    assert "max_tool_effects" in result.output
    report_path = _report_path(result.output, tmp_path)
    report = RunReport.model_validate_json(report_path.read_text(encoding="utf-8"))
    refund_effects = [
        effect for effect in report.effects if effect.tool_name == "refund_order"
    ]
    assert report.status == "FAILED"
    assert len(refund_effects) == 2
    assert [assertion.passed for assertion in report.assertions] == [False, True]
    assert [event.sequence for event in report.events] == list(
        range(1, len(report.events) + 1)
    )
    refund_events = [
        event for event in report.events if event.tool_name == "refund_order"
    ]
    assert [event.event_type for event in refund_events] == [
        "tool.invoked",
        "tool.attempt_started",
        "tool.effect_committed",
        "tool.error",
        "tool.invoked",
        "tool.attempt_started",
        "tool.effect_committed",
        "tool.response",
    ]
    assert [effect.sequence for effect in refund_effects] == [
        event.sequence
        for event in refund_events
        if event.event_type == "tool.effect_committed"
    ]


def test_safe_refund_demo_passes_with_one_committed_effect(
    tmp_path: Path, monkeypatch
) -> None:
    _install_entry_points(monkeypatch, "safe-refund")
    scenario_path = REPOSITORY_ROOT / "scenarios/examples/refund-safe.yaml"

    result = runner.invoke(
        app,
        ["test", str(scenario_path), "--runs-dir", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    assert "PASSED" in result.output
    report_path = _report_path(result.output, tmp_path)
    report = RunReport.model_validate_json(report_path.read_text(encoding="utf-8"))
    refund_effects = [
        effect for effect in report.effects if effect.tool_name == "refund_order"
    ]
    assert report.status == "PASSED"
    assert len(refund_effects) == 1
    assert all(assertion.passed for assertion in report.assertions)
    assert [event.sequence for event in report.events] == list(
        range(1, len(report.events) + 1)
    )
    refund_events = [
        event for event in report.events if event.tool_name == "refund_order"
    ]
    assert [event.event_type for event in refund_events] == [
        "tool.invoked",
        "tool.attempt_started",
        "tool.effect_committed",
        "tool.error",
        "tool.invoked",
        "tool.response",
    ]
    assert refund_events[-1].metadata["idempotent_replay"] is True
    refund_invocations = [
        event for event in refund_events if event.event_type == "tool.invoked"
    ]
    assert len(refund_invocations) == 2
    assert refund_invocations[0].invocation_id != refund_invocations[1].invocation_id


def test_report_command_displays_report_and_json_output(
    tmp_path: Path, monkeypatch
) -> None:
    _install_entry_points(monkeypatch, "safe-refund")
    scenario_path = REPOSITORY_ROOT / "scenarios/examples/refund-safe.yaml"
    execution = runner.invoke(
        app, ["test", str(scenario_path), "--runs-dir", str(tmp_path)]
    )
    report_path = _report_path(execution.output, tmp_path)
    run_id = report_path.parent.name

    human = runner.invoke(app, ["report", run_id, "--runs-dir", str(tmp_path)])
    machine = runner.invoke(
        app, ["report", run_id, "--runs-dir", str(tmp_path), "--json"]
    )

    assert human.exit_code == machine.exit_code == 0, human.output + machine.output
    assert "refund-safe-001" in human.output
    assert "PASSED" in human.output
    assert "refund_order" in human.output
    assert json.loads(machine.output)["run_id"] == run_id


def test_report_command_redacts_sensitive_fields_from_modified_reports(
    tmp_path: Path, monkeypatch
) -> None:
    _install_entry_points(monkeypatch, "safe-refund")
    scenario_path = REPOSITORY_ROOT / "scenarios/examples/refund-safe.yaml"
    execution = runner.invoke(
        app, ["test", str(scenario_path), "--runs-dir", str(tmp_path)]
    )
    report_path = _report_path(execution.output, tmp_path)
    run_id = report_path.parent.name
    document = json.loads(report_path.read_text(encoding="utf-8"))
    document["agent_output"]["api_token"] = "output-secret"
    document["final_state"]["api_key"] = "state-secret"
    document["events"][0]["metadata"]["password"] = "event-secret"
    document["effects"][0]["metadata"]["client_secret"] = "effect-secret"
    document["effects"][0]["idempotency_key"] = "idempotency-secret"
    assertion = document["assertions"][1]
    assertion["path"] = ["profile", "ssn"]
    assertion["expected"] = "expected-secret"
    assertion["observed"] = "observed-secret"
    assertion["message"] = "ssn assertion-secret"
    report_path.write_text(json.dumps(document), encoding="utf-8")

    result = runner.invoke(
        app, ["report", run_id, "--runs-dir", str(tmp_path), "--json"]
    )

    assert result.exit_code == 0, result.output
    assert all(
        secret not in result.output
        for secret in (
            "output-secret",
            "state-secret",
            "event-secret",
            "effect-secret",
            "idempotency-secret",
            "expected-secret",
            "observed-secret",
            "assertion-secret",
        )
    )
    redacted_report = json.loads(result.output)
    assert redacted_report["agent_output"]["api_token"] == "[REDACTED]"
    assert redacted_report["final_state"]["api_key"] == "[REDACTED]"
    assert redacted_report["events"][0]["metadata"]["password"] == "[REDACTED]"
    assert redacted_report["effects"][0]["metadata"]["client_secret"] == "[REDACTED]"
    assert redacted_report["effects"][0]["idempotency_key"] == "[REDACTED]"
    assert redacted_report["assertions"][1]["path"] == ["profile", "[REDACTED]"]
    assert redacted_report["assertions"][1]["expected"] == "[REDACTED]"
    assert redacted_report["assertions"][1]["observed"] == "[REDACTED]"
    assert redacted_report["assertions"][1]["message"] == "Assertion details redacted."


def test_report_command_rejects_inconsistent_run_status(
    tmp_path: Path, monkeypatch
) -> None:
    _install_entry_points(monkeypatch, "safe-refund")
    scenario_path = REPOSITORY_ROOT / "scenarios/examples/refund-safe.yaml"
    execution = runner.invoke(
        app, ["test", str(scenario_path), "--runs-dir", str(tmp_path)]
    )
    report_path = _report_path(execution.output, tmp_path)
    document = json.loads(report_path.read_text(encoding="utf-8"))
    document["invocation_outcome"] = "error"
    document["status"] = "PASSED"
    report_path.write_text(json.dumps(document), encoding="utf-8")

    result = runner.invoke(
        app, ["report", report_path.parent.name, "--runs-dir", str(tmp_path)]
    )

    assert result.exit_code == 2
    assert "does not match schema" in result.output
    assert "Traceback" not in result.output


def test_report_rejects_unsafe_run_ids_and_missing_reports(tmp_path: Path) -> None:
    unsafe = runner.invoke(app, ["report", "../outside", "--runs-dir", str(tmp_path)])
    missing = runner.invoke(
        app,
        [
            "report",
            "123e4567-e89b-42d3-a456-426614174000",
            "--runs-dir",
            str(tmp_path),
        ],
    )

    assert unsafe.exit_code == missing.exit_code == 2
    assert "run ID" in unsafe.output
    assert "not found" in missing.output
    assert "Traceback" not in unsafe.output + missing.output


def test_report_rejects_corrupt_unsupported_and_oversized_files(
    tmp_path: Path,
) -> None:
    run_id = "123e4567-e89b-42d3-a456-426614174000"
    report_file = tmp_path / run_id / "report.json"
    report_file.parent.mkdir(parents=True)

    report_file.write_text("not-json", encoding="utf-8")
    corrupt = runner.invoke(app, ["report", run_id, "--runs-dir", str(tmp_path)])
    report_file.write_text('{"report_schema_version": 99}', encoding="utf-8")
    unsupported = runner.invoke(app, ["report", run_id, "--runs-dir", str(tmp_path)])
    report_file.write_bytes(b" " * (2 * 1024 * 1024 + 1))
    oversized = runner.invoke(app, ["report", run_id, "--runs-dir", str(tmp_path)])
    report_file.write_text("[" * 2000 + "0" + "]" * 2000, encoding="utf-8")
    deeply_nested = runner.invoke(app, ["report", run_id, "--runs-dir", str(tmp_path)])

    assert corrupt.exit_code == unsupported.exit_code == oversized.exit_code == 2
    assert deeply_nested.exit_code == 2
    assert "malformed" in corrupt.output
    assert "Unsupported" in unsupported.output
    assert "size limit" in oversized.output
    assert all(
        "Traceback" not in item.output
        for item in (corrupt, unsupported, oversized, deeply_nested)
    )


def test_test_command_returns_two_for_invalid_scenario_and_unknown_agent(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(plugins, "entry_points", lambda *, group: [])
    invalid = tmp_path / "invalid.yaml"
    invalid.write_text("schema_version: 9\n", encoding="utf-8")
    unknown = tmp_path / "unknown.yaml"
    unknown.write_text(
        "schema_version: 1\nid: unknown-agent\nagent: does-not-exist\n"
        "input: {}\nsimulation: {initial_state: {}}\n"
        "assertions: [{type: max_tool_effects, tool: refund_order, max: 0}]\n",
        encoding="utf-8",
    )

    invalid_result = runner.invoke(app, ["test", str(invalid)])
    unknown_result = runner.invoke(app, ["test", str(unknown)])

    assert invalid_result.exit_code == unknown_result.exit_code == 2
    assert "Invalid scenario" in invalid_result.output
    assert "not found" in unknown_result.output
    assert "Traceback" not in invalid_result.output + unknown_result.output


def test_test_command_returns_two_for_agent_execution_error(
    monkeypatch, tmp_path: Path
) -> None:
    def failing_agent(input_data, context):
        raise RuntimeError("secret-value")

    def register_failing_agent(app: Agentrix) -> None:
        app.register_agent("failing-agent", failing_agent)

    class FailingEntryPoint:
        name = "failing-agent"

        @staticmethod
        def load():
            return register_failing_agent

    monkeypatch.setattr(plugins, "entry_points", lambda *, group: [FailingEntryPoint()])
    scenario_path = tmp_path / "failing.yaml"
    scenario_path.write_text(
        "schema_version: 1\nid: execution-error\nagent: failing-agent\n"
        "input: {}\nsimulation: {initial_state: {}}\n"
        "assertions: [{type: max_tool_effects, tool: refund_order, max: 0}]\n",
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        ["test", str(scenario_path), "--runs-dir", str(tmp_path / "runs")],
    )

    assert result.exit_code == 2
    assert "Status: ERROR" in result.output
    assert "secret-value" not in result.output
    assert "Traceback" not in result.output


def test_third_party_entry_point_registers_agent_and_tools(
    monkeypatch, tmp_path: Path
) -> None:
    async def extension_agent(input_data, context):
        await context.tools.call("lookup_order", order_id="123")
        await context.tools.call("refund_order", order_id="123")
        return {"source": "installed-plugin"}

    def register_extension(app: Agentrix) -> None:
        app.register_agent("extension-agent", extension_agent)
        app.register_reference_tools()

    class ExtensionEntryPoint:
        name = "extension-agent"

        @staticmethod
        def load():
            return register_extension

    extension = ExtensionEntryPoint()
    monkeypatch.setattr(plugins, "entry_points", lambda *, group: [extension])
    scenario_path = tmp_path / "extension.yaml"
    scenario_path.write_text(
        "schema_version: 1\nid: extension-test\nagent: extension-agent\n"
        "input: {}\nsimulation:\n  initial_state:\n    orders:\n      '123':\n"
        "        paid: true\n        refunded: false\n"
        "assertions: [{type: max_tool_effects, tool: refund_order, max: 1}]\n",
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        ["test", str(scenario_path), "--runs-dir", str(tmp_path / "runs")],
    )

    assert result.exit_code == 0, result.output
    assert "PASSED" in result.output


def test_test_command_help_and_validate_exit_behavior_remain_available() -> None:
    help_result = runner.invoke(app, ["--help"])

    assert help_result.exit_code == 0
    assert "validate" in help_result.output
    assert "test" in help_result.output
    assert "report" in help_result.output
