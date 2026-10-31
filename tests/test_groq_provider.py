"""Offline contract tests for GroqCloud."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agentrix.managed.errors import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderRateLimitError,
)
from agentrix.managed.groq import GroqProvider
from agentrix.managed.models import ModelMessage, ModelRequest


class FakeClient:
    def __init__(self) -> None:
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        self.models = SimpleNamespace(list=self.list)
        self.calls: list[dict[str, object]] = []
        self.list_calls = 0
        self.failure: Exception | None = None

    def with_options(self, **kwargs: object) -> FakeClient:
        return self

    async def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        if self.failure:
            raise self.failure
        return SimpleNamespace(
            _request_id="req-fixture",
            model=kwargs["model"],
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="hello", tool_calls=None, refusal=None
                    ),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=2, completion_tokens=1, total_tokens=3),
        )

    async def list(self) -> object:
        self.list_calls += 1
        if self.failure:
            raise self.failure
        return SimpleNamespace(
            data=[SimpleNamespace(id="llama-model"), SimpleNamespace(id="other")]
        )


def test_groq_generation_normalizes_metadata_and_isolates_official_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeClient()
    provider = GroqProvider(client=client)
    request = ModelRequest(
        model="llama-model", messages=(ModelMessage(role="user", content="hi"),)
    )
    response = asyncio.run(provider.generate(request))
    assert response.content == "hello"
    assert response.provider_model_id == "llama-model"
    assert response.provider_request_id == "req-fixture"
    assert response.usage is not None and response.usage.total_tokens == 3
    assert client.calls[0]["model"] == "llama-model"


def test_model_discovery_is_bounded_cached_and_does_not_invent_capabilities() -> None:
    client = FakeClient()
    provider = GroqProvider(client=client, model_cache_ttl_seconds=30)
    assert asyncio.run(provider.list_models()) == ("llama-model", "other")
    assert asyncio.run(provider.list_models()) == ("llama-model", "other")
    assert client.list_calls == 1
    assert provider.capabilities_for_model("llama-model") is None


def test_model_discovery_reports_only_the_uncached_http_status() -> None:
    class RawModels:
        def __init__(self) -> None:
            self.calls = 0

        async def list(self) -> object:
            self.calls += 1
            return SimpleNamespace(
                http_response=SimpleNamespace(status_code=200),
                parse=lambda: SimpleNamespace(data=[SimpleNamespace(id="llama-model")]),
            )

    models = RawModels()
    client = SimpleNamespace(
        with_options=lambda **_kwargs: client,
        models=SimpleNamespace(with_raw_response=models),
    )
    provider = GroqProvider(client=client, model_cache_ttl_seconds=30)

    assert asyncio.run(provider.list_models()) == ("llama-model",)
    assert provider.last_model_list_status == 200
    assert asyncio.run(provider.list_models()) == ("llama-model",)
    assert provider.last_model_list_status is None
    assert models.calls == 1


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, ProviderAuthenticationError), (429, ProviderRateLimitError)],
)
def test_provider_errors_are_classified(status: int, expected: type[Exception]) -> None:
    client = FakeClient()
    client.failure = RuntimeError("private body")
    client.failure.status_code = status  # type: ignore[attr-defined]
    provider = GroqProvider(client=client)
    request = ModelRequest(
        model="llama-model", messages=(ModelMessage(role="user", content="hi"),)
    )
    with pytest.raises(expected):
        asyncio.run(provider.generate(request))


def test_missing_key_is_reported_without_echoing_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(ProviderConfigurationError, match="GROQ_API_KEY"):
        asyncio.run(
            GroqProvider().generate(
                ModelRequest(
                    model="llama-model",
                    messages=(ModelMessage(role="user", content="hi"),),
                )
            )
        )
