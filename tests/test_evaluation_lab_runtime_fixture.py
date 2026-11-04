from __future__ import annotations

import json
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

from agentrix.managed.models import ModelMessage, ModelRequest

_RUNTIME_PATH = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "acceptance"
    / "evaluation_lab_runtime.py"
)
_RUNTIME_SPEC = spec_from_file_location("evaluation_lab_runtime", _RUNTIME_PATH)
if _RUNTIME_SPEC is None or _RUNTIME_SPEC.loader is None:
    raise ImportError("could not load Evaluation Lab acceptance runtime")
_RUNTIME = module_from_spec(_RUNTIME_SPEC)
_RUNTIME_SPEC.loader.exec_module(_RUNTIME)
LocalEvaluationProvider = _RUNTIME.LocalEvaluationProvider


@pytest.mark.parametrize(
    "prefix",
    [
        "Return JSON with exact keys scores, reasoning, evidence.",
        "Return JSON with exact keys scores, reasoning.",
    ],
)
def test_local_fixture_handles_rubric_prompts_with_optional_evidence(
    prefix: str,
) -> None:
    payload = {
        "rubric": [{"id": "quality", "max_score": 5}],
        "output": "A grounded answer.",
    }
    request = ModelRequest(
        model="fixture-v1",
        messages=(
            ModelMessage(
                role="user",
                content=f"{prefix}\n{json.dumps(payload)}",
            ),
        ),
    )

    coroutine = LocalEvaluationProvider("alpha").generate(request)
    with pytest.raises(StopIteration) as result:
        coroutine.send(None)
    response = result.value.value

    assert json.loads(response.content) == {
        "scores": {"quality": 5},
        "reasoning": "Deterministic local acceptance judgment.",
        "evidence": ["A grounded answer."],
    }
