"""Offline adapter-to-harness recording and strict replay acceptance."""

from __future__ import annotations

import asyncio
import json
import selectors
import time
from pathlib import Path

import pytest

from agentrix import (
    Agentrix,
    ModelMessage,
    ModelRequest,
    ModelToolDefinition,
    read_recording,
)
from agentrix.managed.anthropic import AnthropicProvider
from agentrix.managed.gemini import GeminiProvider
from agentrix.managed.openrouter import OpenRouterProvider
from agentrix.replay.models import ReplayOutcome
from agentrix.runner.models import RunStatus
from agentrix.scenarios.models import Scenario

httpx = pytest.importorskip("httpx")
httpx2 = pytest.importorskip("httpx2")
genai = pytest.importorskip("google.genai")
anthropic_sdk = pytest.importorskip("anthropic")
openai_sdk = pytest.importorskip("openai")


class _SocketFreeSelector(selectors.SelectSelector):
    def select(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
        if not self.get_map():
            if timeout is not None and timeout > 0:
                time.sleep(min(timeout, 0.01))
            return []
        return super().select(timeout)


class _SocketFreeLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        super().__init__(selector=_SocketFreeSelector())

    def _make_self_pipe(self) -> None:
        self._ssock = None
        self._csock = None
        self._internal_fds = 0

    def _write_to_self(self) -> None:
        pass

    def _close_self_pipe(self) -> None:
        pass


def _run(coroutine):  # type: ignore[no-untyped-def]
    with asyncio.Runner(loop_factory=_SocketFreeLoop) as runner:
        return runner.run(coroutine)


def _scenario(provider_id: str, model_id: str) -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": f"multi-provider-replay-{provider_id}",
            "agent": "managed-tool-agent",
            "input": {"policy_id": "P-7"},
            "simulation": {"initial_state": {}, "faults": []},
            "assertions": [
                {
                    "type": "final_output",
                    "path": ["tool_call_id"],
                    "equals": f"call_{provider_id}_1",
                },
                {
                    "type": "final_output",
                    "path": ["policy_id"],
                    "equals": "P-7",
                },
            ],
            "limits": {"max_model_calls": 1},
        }
    )


def _provider_and_transport(
    provider_id: str, requests: list[tuple[str, str, dict[str, object]]]
) -> tuple[object, object, str, str]:
    """Build an official SDK client with an in-memory HTTP transport."""

    model_ids = {
        "gemini": "gemini-3.8-flash",
        "anthropic": "claude-sonnet-5-5",
        "openrouter": "openai/gpt-6.1-terra-pro",
    }
    model_id = model_ids[provider_id]
    fixture_credential = f"fixture-only-{provider_id}-credential"

    if provider_id == "gemini":

        def respond(request) -> object:  # type: ignore[no-untyped-def]
            requests.append(
                (request.url.host, request.url.path, json.loads(request.content))
            )
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "id": "call_gemini_1",
                                            "name": "lookup_policy",
                                            "args": {"policy_id": "P-7"},
                                        },
                                        "thoughtSignature": "Zml4dHVyZS1zaWduYXR1cmU=",
                                    }
                                ],
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "modelVersion": model_id,
                },
            )

        transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        client = genai.Client(
            api_key=fixture_credential,
            http_options=genai.types.HttpOptions(
                base_url="https://generativelanguage.googleapis.com",
                api_version="v1beta",
                httpx_async_client=transport,
                retry_options=genai.types.HttpRetryOptions(attempts=1),
            ),
        )
        provider = GeminiProvider(client=client)
    elif provider_id == "anthropic":

        def respond(request) -> object:  # type: ignore[no-untyped-def]
            requests.append(
                (request.url.host, request.url.path, json.loads(request.content))
            )
            return httpx2.Response(
                200,
                json={
                    "id": "msg_fixture",
                    "type": "message",
                    "role": "assistant",
                    "model": model_id,
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "call_anthropic_1",
                            "name": "lookup_policy",
                            "input": {"policy_id": "P-7"},
                        }
                    ],
                    "stop_reason": "tool_use",
                    "stop_sequence": None,
                    "usage": {"input_tokens": 4, "output_tokens": 2},
                },
            )

        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = anthropic_sdk.AsyncAnthropic(
            api_key=fixture_credential,
            base_url="https://api.anthropic.com",
            http_client=transport,
            max_retries=0,
        )
        provider = AnthropicProvider(
            client=client,
            model_capabilities={model_id: ("tool_calls",)},
        )
    else:

        def respond(request) -> object:  # type: ignore[no-untyped-def]
            requests.append(
                (request.url.host, request.url.path, json.loads(request.content))
            )
            return httpx2.Response(
                200,
                json={
                    "id": "gen_fixture",
                    "object": "chat.completion",
                    "created": 1,
                    "model": model_id,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_openrouter_1",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_policy",
                                            "arguments": '{"policy_id":"P-7"}',
                                        },
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 4,
                        "completion_tokens": 2,
                        "total_tokens": 6,
                    },
                },
            )

        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = openai_sdk.AsyncOpenAI(
            api_key=fixture_credential,
            base_url="https://openrouter.ai/api/v1",
            http_client=transport,
            max_retries=0,
        )
        provider = OpenRouterProvider(
            client=client,
            model_capabilities={model_id: ("tool_calls",)},
        )

    return provider, transport, model_id, fixture_credential


@pytest.mark.parametrize("provider_id", ("gemini", "anthropic", "openrouter"))
def test_provider_tool_call_records_and_strictly_replays_without_sdk_call(
    provider_id: str, tmp_path: Path
) -> None:
    requests: list[tuple[str, str, dict[str, object]]] = []

    async def run() -> None:
        provider, transport, model_id, fixture_credential = _provider_and_transport(
            provider_id, requests
        )
        try:

            async def agent(
                input_data: dict[str, object], context: object
            ) -> dict[str, object]:
                response = await context.models.generate(
                    provider_id,
                    ModelRequest(
                        model=model_id,
                        messages=(
                            ModelMessage(
                                role="user",
                                content=f"Find policy {input_data['policy_id']}.",
                            ),
                        ),
                        tools=(
                            ModelToolDefinition(
                                name="lookup_policy",
                                description="Look up a policy by ID.",
                                parameters={
                                    "type": "object",
                                    "properties": {"policy_id": {"type": "string"}},
                                    "required": ["policy_id"],
                                },
                            ),
                        ),
                    ),
                )
                assert len(response.tool_calls) == 1
                call = response.tool_calls[0]
                return {
                    "tool_call_id": call.call_id,
                    "tool_call_name": call.name,
                    "policy_id": call.arguments["policy_id"],
                }

            app = Agentrix(
                report_dir=tmp_path / "runs",
                recording_dir=tmp_path / "recordings",
            )
            app.register_model_provider(provider_id, provider)
            app.register_agent("managed-tool-agent", agent)

            result = await app.run(_scenario(provider_id, model_id), record=True)

            assert result.status is RunStatus.PASSED
            assert result.recording_id is not None
            assert len(requests) == 1
            recording = read_recording(result.recording_id, tmp_path / "recordings")
            assert recording.recording_schema_version >= 6
            assert len(recording.interactions) == 1
            interaction = recording.interactions[0]
            assert interaction.boundary_type == "model"
            assert interaction.tool_identifier == provider_id
            response_payload = json.loads(interaction.response.canonical_json or "{}")
            assert response_payload["tool_calls"] == [
                {
                    "call_id": f"call_{provider_id}_1",
                    "name": "lookup_policy",
                    "arguments": {"policy_id": "P-7"},
                    **(
                        {
                            "provider_metadata": {
                                "gemini_thought_signature": "Zml4dHVyZS1zaWduYXR1cmU="
                            }
                        }
                        if provider_id == "gemini"
                        else {}
                    ),
                }
            ]

            artifact_text = Path(result.recording_path).read_text(encoding="utf-8")
            assert fixture_credential not in artifact_text
            assert "authorization" not in artifact_text.casefold()

            first_replay = await app.replay(result.recording_id)
            second_replay = await app.replay(result.recording_id)

            assert first_replay.outcome is ReplayOutcome.REPLAYED
            assert second_replay.outcome is ReplayOutcome.REPLAYED
            assert len(requests) == 1
        finally:
            await transport.aclose()

    _run(run())
