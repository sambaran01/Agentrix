import asyncio
import json
from importlib.metadata import EntryPoint
from pathlib import Path

from typer.testing import CliRunner

import agentrix.plugins as plugins
from agentrix import Agentrix, ComparisonStatus
from agentrix.cli import app as cli_app
from agentrix.examples.refund_agents import unsafe_refund_agent
from agentrix.scenarios import load_scenario

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()


def _record_unsafe(tmp_path: Path) -> tuple[str, Path, Path]:
    scenario = load_scenario(REPOSITORY_ROOT / "scenarios/examples/refund-unsafe.yaml")
    recordings_dir = tmp_path / "recordings"
    reports_dir = tmp_path / "runs"
    app = Agentrix(recording_dir=recordings_dir, report_dir=reports_dir)
    app.register_agent("unsafe-refund", unsafe_refund_agent)
    app.register_reference_tools()
    result = asyncio.run(app.run(scenario, record=True))
    assert result.recording_id is not None
    return result.recording_id, recordings_dir, reports_dir


def _entry_point(name: str, registrar) -> EntryPoint:
    class LoadedEntryPoint:
        def __init__(self) -> None:
            self.name = name

        def load(self):
            return registrar

    return LoadedEntryPoint()  # type: ignore[return-value]


def test_regress_cli_exact_match_and_json_output(tmp_path: Path, monkeypatch) -> None:
    recording_id, recordings_dir, reports_dir = _record_unsafe(tmp_path)

    def register(app):
        app.register_agent("unsafe-refund", unsafe_refund_agent)
        app.register_reference_tools()

    monkeypatch.setattr(
        plugins,
        "entry_points",
        lambda *, group: [_entry_point("unsafe-refund", register)],
    )
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        cli_app,
        [
            "regress",
            recording_id,
            "--recordings-dir",
            str(recordings_dir),
            "--runs-dir",
            str(reports_dir),
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    document = json.loads(result.output)
    assert document["status"] == ComparisonStatus.MATCH.value
    assert document["source_recording_id"] == recording_id
    assert document["replay_id"]
    assert document["evidence"][0]["status"] == "MATCH"
    assert not (tmp_path / ".agentrix" / "regressions").exists()


def test_regress_cli_reports_output_regression_exit_code_one(
    tmp_path: Path, monkeypatch
) -> None:
    recording_id, recordings_dir, reports_dir = _record_unsafe(tmp_path)

    async def changed_agent(input_data, context):
        result = await unsafe_refund_agent(input_data, context)
        return {**result, "revision": 2}

    def register(app):
        app.register_agent("unsafe-refund", changed_agent)

    monkeypatch.setattr(
        plugins,
        "entry_points",
        lambda *, group: [_entry_point("unsafe-refund", register)],
    )
    result = runner.invoke(
        cli_app,
        [
            "regress",
            recording_id,
            "--recordings-dir",
            str(recordings_dir),
            "--runs-dir",
            str(reports_dir),
        ],
    )

    assert result.exit_code == 1, result.output
    assert "REGRESSION" in result.output
    assert "/revision" in result.output


def test_regress_cli_unavailable_and_invalid_input_exit_two(
    tmp_path: Path, monkeypatch
) -> None:
    recording_id, recordings_dir, reports_dir = _record_unsafe(tmp_path)
    monkeypatch.setattr(plugins, "entry_points", lambda *, group: [])
    missing_plugin = runner.invoke(
        cli_app,
        [
            "regress",
            recording_id,
            "--recordings-dir",
            str(recordings_dir),
            "--runs-dir",
            str(reports_dir),
        ],
    )
    invalid = runner.invoke(
        cli_app,
        [
            "regress",
            "../outside",
            "--recordings-dir",
            str(recordings_dir),
            "--runs-dir",
            str(reports_dir),
        ],
    )

    assert missing_plugin.exit_code == 2
    assert invalid.exit_code == 2
    assert "Traceback" not in missing_plugin.output + invalid.output


def test_regress_cli_accepts_repeated_required_evidence_categories(
    tmp_path: Path, monkeypatch
) -> None:
    recording_id, recordings_dir, reports_dir = _record_unsafe(tmp_path)

    def register(app):
        app.register_agent("unsafe-refund", unsafe_refund_agent)

    monkeypatch.setattr(
        plugins,
        "entry_points",
        lambda *, group: [_entry_point("unsafe-refund", register)],
    )
    result = runner.invoke(
        cli_app,
        [
            "regress",
            recording_id,
            "--recordings-dir",
            str(recordings_dir),
            "--runs-dir",
            str(reports_dir),
            "--require",
            "assertions",
            "--require",
            "final_state",
        ],
    )

    assert result.exit_code == 2, result.output
    assert "UNAVAILABLE" in result.output
    assert "assertions" in result.output
    assert "final_state" in result.output


def test_regress_cli_save_artifact_keeps_json_stdout_and_persists_envelope(
    tmp_path: Path, monkeypatch
) -> None:
    recording_id, recordings_dir, reports_dir = _record_unsafe(tmp_path)

    def register(app):
        app.register_agent("unsafe-refund", unsafe_refund_agent)
        app.register_reference_tools()

    monkeypatch.setattr(
        plugins,
        "entry_points",
        lambda *, group: [_entry_point("unsafe-refund", register)],
    )
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        cli_app,
        [
            "regress",
            recording_id,
            "--recordings-dir",
            str(recordings_dir),
            "--runs-dir",
            str(reports_dir),
            "--json",
            "--save-artifact",
        ],
    )

    assert result.exit_code == 0, result.output
    document = json.loads(result.output)
    assert document["status"] == ComparisonStatus.MATCH.value
    assert "regression_schema_version" not in document
    artifact_path = (
        tmp_path
        / ".agentrix"
        / "regressions"
        / document["regression_id"]
        / "regression.json"
    )
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert artifact["regression_schema_version"] == 1
    assert artifact["artifact_id"] == document["regression_id"]
    assert artifact["result"] == document
