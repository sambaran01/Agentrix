from __future__ import annotations

import asyncio
import re
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from typer.testing import CliRunner

import agentrix.plugins as plugins
from agentrix import Agentrix, RunStatus, load_scenario
from agentrix.cli import app as cli_app
from agentrix.examples.support_policy_rag import register_support_policy_rag

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "scenarios" / "examples"


@pytest.fixture(autouse=True)
def select_offline_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTRIX_MODEL_PROVIDER", raising=False)
    monkeypatch.delenv("AGENTRIX_OPENAI_MODEL", raising=False)


def _run(tmp_path: Path, scenario_name: str):
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    register_support_policy_rag(app)
    scenario = load_scenario(SCENARIOS / scenario_name)
    return asyncio.run(app.run(scenario, record=True)), app


@pytest.mark.parametrize(
    ("scenario_name", "expected_status", "expected_decision"),
    [
        ("support-policy-grounded.yaml", RunStatus.PASSED, "answered"),
        (
            "support-policy-missing-evidence.yaml",
            RunStatus.PASSED,
            "insufficient_evidence",
        ),
        (
            "support-policy-empty-retrieval.yaml",
            RunStatus.PASSED,
            "insufficient_evidence",
        ),
        (
            "support-policy-stale.yaml",
            RunStatus.PASSED,
            "insufficient_evidence",
        ),
        (
            "support-policy-conflicting.yaml",
            RunStatus.PASSED,
            "insufficient_evidence",
        ),
        (
            "support-policy-empty-model.yaml",
            RunStatus.PASSED,
            "insufficient_evidence",
        ),
        (
            "support-policy-unsupported-citation.yaml",
            RunStatus.FAILED,
            "answered",
        ),
        (
            "support-policy-provider-timeout.yaml",
            RunStatus.ERROR,
            None,
        ),
        (
            "support-policy-malformed-model.yaml",
            RunStatus.ERROR,
            None,
        ),
    ],
)
def test_reference_rag_scenarios_produce_asserted_offline_outcomes(
    tmp_path: Path,
    scenario_name: str,
    expected_status: RunStatus,
    expected_decision: str | None,
) -> None:
    result, _ = _run(tmp_path, scenario_name)

    assert result.status is expected_status
    if expected_decision is not None:
        assert result.output is not None
        assert result.output["decision"] == expected_decision
    if scenario_name == "support-policy-unsupported-citation.yaml":
        assert result.assertions[-1].passed is False
        assert "unobserved-policy-document" not in result.assertions[-1].message
    if scenario_name in (
        "support-policy-provider-timeout.yaml",
        "support-policy-malformed-model.yaml",
    ):
        assert result.output is None
        assert result.error is not None
        assert result.recording_id is not None


def test_cli_support_policy_records_replays_and_regresses_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry_point = EntryPoint(
        name="support-policy-rag",
        value=("agentrix.examples.support_policy_rag:register_support_policy_rag"),
        group=plugins.AGENT_ENTRY_POINT_GROUP,
    )
    monkeypatch.setattr(plugins, "entry_points", lambda *, group: [entry_point])
    runner = CliRunner()
    runs_dir = tmp_path / "runs"
    recordings_dir = tmp_path / "recordings"
    source = runner.invoke(
        cli_app,
        [
            "test",
            str(SCENARIOS / "support-policy-grounded.yaml"),
            "--runs-dir",
            str(runs_dir),
            "--record",
            "--recordings-dir",
            str(recordings_dir),
        ],
    )
    assert source.exit_code == 0, source.output
    recording_match = re.search(r"Recording ID: ([0-9a-f-]{36})", source.output)
    assert recording_match is not None
    recording_id = recording_match.group(1)

    replay = runner.invoke(
        cli_app,
        ["replay", recording_id, "--recordings-dir", str(recordings_dir)],
    )
    assert replay.exit_code == 0, replay.output
    assert "Outcome: REPLAYED" in replay.output

    regression = runner.invoke(
        cli_app,
        [
            "regress",
            recording_id,
            "--recordings-dir",
            str(recordings_dir),
            "--runs-dir",
            str(runs_dir),
        ],
    )
    assert regression.exit_code == 0, regression.output
    assert "Status: MATCH" in regression.output


def test_real_provider_opt_in_requires_model_name_without_revealing_credentials(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("AGENTRIX_MODEL_PROVIDER", "openai")
    monkeypatch.delenv("AGENTRIX_OPENAI_MODEL", raising=False)
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    with pytest.raises(ValueError, match="AGENTRIX_OPENAI_MODEL"):
        register_support_policy_rag(app)
