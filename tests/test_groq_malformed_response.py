from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agentrix.managed.errors import MalformedModelResponseError
from agentrix.managed.groq import GroqProvider
from agentrix.managed.models import GenerationParameters, ModelMessage, ModelRequest


class _RawResponse:
    _request_id = "req-offline-fixture"
    status_code = 200
    headers = {"x-ratelimit-limit-requests": "1000"}

    def parse(self) -> object:
        return SimpleNamespace(
            model="openai/gpt-oss-120b",
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="", tool_calls=None, refusal=None),
                    finish_reason="length",
                )
            ],
            usage=SimpleNamespace(
                prompt_tokens=4,
                completion_tokens=8,
                total_tokens=12,
                completion_tokens_details=SimpleNamespace(reasoning_tokens=8),
            ),
        )


class _Client:
    def __init__(self) -> None:
        raw = _RawResponse()
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(
                with_raw_response=SimpleNamespace(create=self._create),
                create=self._create,
            )
        )
        self.raw = raw

    def with_options(self, **_: object) -> _Client:
        return self

    async def _create(self, **_: object) -> _RawResponse:
        return self.raw


def test_empty_visible_completion_preserves_malformed_error_and_request_id() -> None:
    provider = GroqProvider(client=_Client(), max_retries=0)
    request = ModelRequest(
        model="openai/gpt-oss-120b",
        messages=(ModelMessage(role="user", content="test"),),
        parameters=GenerationParameters(max_tokens=128),
    )

    with pytest.raises(MalformedModelResponseError) as raised:
        asyncio.run(provider.generate(request))

    assert raised.value.code == "malformed_model_response"
    assert raised.value.provider_request_id == "req-offline-fixture"
    assert provider.last_call_metrics is not None
    assert provider.last_call_metrics["http_status"] == 200
    assert provider.last_call_metrics["provider_request_id"] == "req-offline-fixture"
    assert provider.last_call_metrics["input_tokens"] == 4
    assert provider.last_call_metrics["output_tokens"] == 8
    assert provider.last_call_metrics["reasoning_tokens"] == 8
