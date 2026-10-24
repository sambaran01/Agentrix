import re
import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from typer.testing import CliRunner

import agentrix.plugins as plugins
from agentrix.cli import app
from agentrix.reports.models import RunReport

runner = CliRunner()
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _require_optional_dependency() -> None:
    pytest.importorskip("langgraph")


def _entry_point(name: str) -> EntryPoint:
    suffix = "unsafe_refund" if name.endswith("unsafe-refund") else "safe_refund"
    return EntryPoint(
        name=name,
        value=f"agentrix.examples.langgraph_refund:register_langgraph_{suffix}",
        group=plugins.AGENT_ENTRY_POINT_GROUP,
    )


def _install_plugin(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    plugin = _entry_point(name)
    monkeypatch.setattr(plugins, "entry_points", lambda *, group: [plugin])


def _run_cli_demo(
    name: str, scenario_file: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[int, str, RunReport]:
    _install_plugin(monkeypatch, name)
    runs_dir = tmp_path / "runs"
    recordings_dir = tmp_path / "recordings"
    result = runner.invoke(
        app,
        [
            "test",
            str(REPOSITORY_ROOT / "scenarios" / "examples" / scenario_file),
            "--runs-dir",
            str(runs_dir),
            "--record",
            "--recordings-dir",
            str(recordings_dir),
        ],
    )
    match = re.search(r"Run ID: ([0-9a-f-]{36})", result.output)
    assert match is not None, result.output
    report_path = runs_dir / match.group(1) / "report.json"
    report = RunReport.model_validate_json(report_path.read_text(encoding="utf-8"))
    return result.exit_code, result.output, report


def test_langgraph_plugins_are_declared_in_the_optional_sdk_metadata() -> None:
    metadata = tomllib.loads(
        (REPOSITORY_ROOT / "packages/python-sdk/pyproject.toml").read_text(
            encoding="utf-8"
        )
    )

    assert metadata["project"]["optional-dependencies"]["langgraph"] == [
        "langgraph>=1.2,<2",
        "langchain-core>=1.6,<2",
    ]
    entry_points = metadata["project"]["entry-points"][plugins.AGENT_ENTRY_POINT_GROUP]
    assert entry_points["langgraph-unsafe-refund"].endswith(
        ":register_langgraph_unsafe_refund"
    )
    assert entry_points["langgraph-safe-refund"].endswith(
        ":register_langgraph_safe_refund"
    )


def test_unsafe_langgraph_cli_demo_fails_with_two_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exit_code, output, report = _run_cli_demo(
        "langgraph-unsafe-refund",
        "refund-langgraph-unsafe.yaml",
        tmp_path,
        monkeypatch,
    )

    refunds = [
        effect for effect in report.effects if effect.tool_name == "refund_order"
    ]
    assert exit_code == 1, output
    assert report.status == "FAILED"
    assert len(refunds) == 2
    assert [assertion.passed for assertion in report.assertions] == [False, True]
    assert "langgraph-unsafe-refund" in output


def test_safe_langgraph_cli_demo_passes_with_one_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exit_code, output, report = _run_cli_demo(
        "langgraph-safe-refund",
        "refund-langgraph-safe.yaml",
        tmp_path,
        monkeypatch,
    )

    refunds = [
        effect for effect in report.effects if effect.tool_name == "refund_order"
    ]
    assert exit_code == 0, output
    assert report.status == "PASSED"
    assert len(refunds) == 1
    assert all(assertion.passed for assertion in report.assertions)


def test_langgraph_rag_retrieval_timeout_abstains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plugin = EntryPoint(
        name="langgraph-support-policy-rag",
        value=(
            "agentrix.examples.langgraph_support_policy_rag:"
            "register_langgraph_support_policy_rag"
        ),
        group=plugins.AGENT_ENTRY_POINT_GROUP,
    )
    monkeypatch.setattr(plugins, "entry_points", lambda *, group: [plugin])
    runs_dir = tmp_path / "runs"
    result = runner.invoke(
        app,
        [
            "test",
            str(
                REPOSITORY_ROOT
                / "scenarios"
                / "examples"
                / "support-policy-langgraph-retrieval-timeout.yaml"
            ),
            "--runs-dir",
            str(runs_dir),
        ],
    )

    match = re.search(r"Run ID: ([0-9a-f-]{36})", result.output)
    assert result.exit_code == 0, result.output
    assert match is not None, result.output
    report = RunReport.model_validate_json(
        (runs_dir / match.group(1) / "report.json").read_text(encoding="utf-8")
    )
    assert report.status.value == "PASSED"
    assert report.agent_output == {
        "decision": "insufficient_evidence",
        "answer": "I cannot answer safely from the available policy evidence.",
        "citations": [],
        "citation_valid": False,
        "retrieved_document_ids": [],
    }
    assert report.managed_call_counts == {"model": 0, "retriever": 1}
