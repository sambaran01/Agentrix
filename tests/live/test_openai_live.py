"""Explicitly gated live evidence. Guard checks are offline unit tests."""

import asyncio
import os
from collections.abc import Callable, Mapping
from types import ModuleType

import pytest


def _openai_transport_module() -> ModuleType:
    return pytest.importorskip("httpx2", reason="BLOCKED: install agentrix[openai].")


def test_openai_extra_transport_is_accepted_by_sdk_without_network() -> None:
    httpx2 = pytest.importorskip("httpx2", reason="BLOCKED: install agentrix[openai].")
    pytest.importorskip("openai", reason="BLOCKED: install agentrix[openai].")
    from openai import AsyncOpenAI

    async def run() -> None:
        http = _openai_transport_module()
        async with http.AsyncClient(
            transport=http.MockTransport(
                lambda _: http.Response(
                    200,
                    json={
                        "id": "offline-completion",
                        "object": "chat.completion",
                        "created": 0,
                        "model": "offline-model",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "OK"},
                                "finish_reason": "stop",
                            }
                        ],
                    },
                )
            ),
            trust_env=False,
        ) as http_client:
            assert isinstance(http_client, httpx2.AsyncClient)
            async with AsyncOpenAI(
                api_key="offline-credential", http_client=http_client, max_retries=0
            ) as client:
                response = await client.chat.completions.create(
                    model="offline-model",
                    messages=[{"role": "user", "content": "Reply with OK."}],
                    max_tokens=16,
                )
                assert response.choices[0].message.content == "OK"

    asyncio.run(run())


def _blocked_reason(environment: Mapping[str, str]) -> str | None:
    if environment.get("AGENTRIX_RUN_LIVE_OPENAI") != "1":
        return "BLOCKED: explicit AGENTRIX_RUN_LIVE_OPENAI=1 opt-in is required."
    if not environment.get("OPENAI_API_KEY", "").strip():
        return "BLOCKED: an existing OPENAI_API_KEY credential is required."
    if not environment.get("AGENTRIX_OPENAI_MODEL", "").strip():
        return "BLOCKED: an explicit AGENTRIX_OPENAI_MODEL is required."
    return None


@pytest.mark.parametrize(
    "environment,expected",
    [
        ({}, "opt-in"),
        ({"AGENTRIX_RUN_LIVE_OPENAI": "true"}, "opt-in"),
        ({"AGENTRIX_RUN_LIVE_OPENAI": "1"}, "credential"),
        (
            {"AGENTRIX_RUN_LIVE_OPENAI": "1", "OPENAI_API_KEY": "guard-only-secret"},
            "MODEL",
        ),
    ],
)
def test_live_guard_fails_closed(environment: dict[str, str], expected: str) -> None:
    reason = _blocked_reason(environment)
    assert reason is not None and reason.startswith("BLOCKED:")
    assert expected in reason
    assert "guard-only-secret" not in reason


@pytest.mark.live
def test_openai_live_one_bounded_request(
    record_property: Callable[[str, object], None],
) -> None:
    """One fixed prompt, one HTTP request, <=16 requested output tokens, no retry."""
    reason = _blocked_reason(os.environ)
    if reason is not None:
        record_property("evidence", "BLOCKED")
        pytest.skip(reason)

    # Imports and transport construction occur only after all explicit guards.
    httpx2 = _openai_transport_module()
    pytest.importorskip("openai", reason="BLOCKED: install agentrix[openai].")
    from openai import AsyncOpenAI

    from agentrix.managed.models import GenerationParameters, ModelMessage, ModelRequest
    from agentrix.managed.providers import OpenAIProvider

    class OneCallTransport(httpx2.AsyncBaseTransport):
        def __init__(self) -> None:
            self.calls = 0
            self.delegate = httpx2.AsyncHTTPTransport(retries=0)

        async def handle_async_request(
            self, request: httpx2.Request
        ) -> httpx2.Response:
            if self.calls >= 1:
                raise RuntimeError("The live harness one-call limit was reached.")
            self.calls += 1
            return await self.delegate.handle_async_request(request)

        async def aclose(self) -> None:
            await self.delegate.aclose()

    async def run() -> None:
        transport = OneCallTransport()
        async with httpx2.AsyncClient(
            transport=transport, timeout=20.0, follow_redirects=False, trust_env=False
        ) as http_client:
            async with AsyncOpenAI(
                api_key=os.environ["OPENAI_API_KEY"],
                base_url="https://api.openai.com/v1",
                timeout=20.0,
                max_retries=0,
                http_client=http_client,
            ) as client:
                response = await OpenAIProvider(
                    client=client, timeout_seconds=20.0, max_retries=0
                ).generate(
                    ModelRequest(
                        model=os.environ["AGENTRIX_OPENAI_MODEL"],
                        messages=(ModelMessage(role="user", content="Reply with OK."),),
                        parameters=GenerationParameters(max_tokens=16),
                    )
                )
                assert response.content.strip()
                if response.usage is not None:
                    assert response.usage.output_tokens <= 16
        assert transport.calls == 1

    asyncio.run(run())
    record_property("evidence", "live-success")
