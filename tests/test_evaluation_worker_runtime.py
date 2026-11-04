from __future__ import annotations

from pathlib import Path
from runpy import run_path

_RUNTIME = run_path(
    str(
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "acceptance"
        / "evaluation_worker_runtime.py"
    )
)


def test_acceptance_worker_registers_only_pure_workflow_nodes() -> None:
    registry = _RUNTIME["build_registry"]()

    assert registry.identifiers() == (
        "python.agentrix.prompt_template",
        "python.agentrix.workflow_input",
        "python.agentrix.workflow_output",
    )
    assert registry.pure_identifiers() == registry.identifiers()
    assert "python.agentrix.llm_model_call" not in registry.identifiers()
