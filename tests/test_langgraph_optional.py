import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentrix.integrations import langgraph as langgraph_integration
from agentrix.integrations.langgraph import (
    LangGraphAgent,
    LangGraphDependencyError,
)


class StubCompiledGraph:
    checkpointer = None

    async def ainvoke(self, input_state, *, config=None, context=None):
        return input_state


def test_langgraph_dependency_is_optional_until_adapter_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing_dependencies() -> tuple[object, object]:
        raise LangGraphDependencyError(
            "install agentrix[langgraph] to use this adapter"
        )

    monkeypatch.setattr(langgraph_integration, "_load_framework", missing_dependencies)

    with pytest.raises(LangGraphDependencyError, match=r"agentrix\[langgraph\]"):
        LangGraphAgent(name="optional", graph=StubCompiledGraph())


def test_core_package_import_does_not_import_langgraph() -> None:
    package_source = Path(__file__).parents[1] / "packages" / "python-sdk" / "src"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(package_source)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "\n".join(
                (
                    "import agentrix, sys",
                    "assert 'langgraph' not in sys.modules",
                    "assert 'google.genai' not in sys.modules",
                    "assert 'anthropic' not in sys.modules",
                    "assert 'openai' not in sys.modules",
                )
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )

    assert result.returncode == 0, result.stderr
