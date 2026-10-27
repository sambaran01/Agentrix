from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from agentrix import Agentrix, ExecutionContext, ModelMessage, ModelRequest
from agentrix.managed.errors import (
    ManagedCallError,
    ProviderConnectionError,
    ProviderModelNotFoundError,
)
from agentrix.managed.ollama import OllamaProvider
from agentrix.recording.reader import read_recording
from agentrix.replay.models import ReplayOutcome
from agentrix.scenarios.models import Scenario


@pytest.mark.parametrize(
    ("status", "expected_error", "expected_decision"),
    [
        (404, ProviderModelNotFoundError, "model_not_found"),
        (503, ProviderConnectionError, "connection_error"),
    ],
)
def test_ollama_typed_provider_errors_survive_strict_replay(
    tmp_path: Path,
    status: int,
    expected_error: type[ManagedCallError],
    expected_decision: str,
) -> None:
    calls = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, text="private provider detail")

    async def agent(_input: object, context: ExecutionContext) -> dict[str, str]:
        try:
            await context.models.generate(
                "ollama",
                ModelRequest(
                    model="local:latest",
                    messages=(ModelMessage(role="user", content="hello"),),
                ),
            )
        except ProviderModelNotFoundError:
            return {"decision": "model_not_found"}
        except ProviderConnectionError:
            return {"decision": "connection_error"}
        except ManagedCallError:
            return {"decision": "generic_error"}
        return {"decision": "unexpected_success"}

    async def run() -> tuple[object, object]:
        app = Agentrix(
            report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings"
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            app.register_model_provider(
                "ollama", OllamaProvider(client=client, max_retries=0)
            )

            app.register_agent("typed-error-agent", agent)
            scenario = Scenario.model_validate(
                {
                    "schema_version": 1,
                    "id": f"ollama-{expected_decision.replace('_', '-')}",
                    "agent": "typed-error-agent",
                    "input": {},
                    "simulation": {"initial_state": {}, "faults": []},
                    "assertions": [
                        {
                            "type": "final_output",
                            "path": ["decision"],
                            "equals": expected_decision,
                        }
                    ],
                }
            )
            first = await app.run(scenario, record=True)
            assert first.recording_id is not None
            recording = read_recording(first.recording_id, tmp_path / "recordings")
            assert recording.interactions[0].error is not None
            assert recording.interactions[0].error.code == expected_error().code
            assert "private provider detail" not in recording.model_dump_json()
            replay = await app.replay(first.recording_id)
            return first, replay

    first, replay = asyncio.run(run())
    assert first.status.value == "PASSED"
    assert replay.outcome is ReplayOutcome.REPLAYED
    assert calls == 1
