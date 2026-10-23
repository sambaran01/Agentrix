from pathlib import Path

from typer.testing import CliRunner

from agentrix.cli import app


def test_validate_cli_succeeds(tmp_path: Path) -> None:
    scenario_path = tmp_path / "valid.yaml"
    scenario_path.write_text(
        "schema_version: 1\n"
        "id: cli-valid\n"
        "agent: support-agent\n"
        "input: {}\n"
        "simulation:\n  initial_state: {}\n"
        "assertions:\n  - type: max_tool_effects\n"
        "    tool: refund_order\n    max: 0\n",
        encoding="utf-8",
    )

    result = CliRunner().invoke(app, ["validate", str(scenario_path)])

    assert result.exit_code == 0
    assert "Valid scenario" in result.output


def test_validate_cli_reports_invalid_input_without_traceback(tmp_path: Path) -> None:
    scenario_path = tmp_path / "invalid.yaml"
    scenario_path.write_text("schema_version: 2\n", encoding="utf-8")

    result = CliRunner().invoke(app, ["validate", str(scenario_path)])

    assert result.exit_code != 0
    assert "schema_version" in result.output
    assert "Traceback" not in result.output


def test_validate_cli_reports_missing_file_without_traceback(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["validate", str(tmp_path / "missing.yaml")])

    assert result.exit_code != 0
    assert "Traceback" not in result.output
