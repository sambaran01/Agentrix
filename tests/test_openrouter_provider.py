from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agentrix.managed.errors import (
    MalformedModelResponseError,
    ModelProviderError,
    ProviderAuthenticationError,
    ProviderCapabilityError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelToolDefinition,
)
from agentrix.managed.openrouter import OpenRouterProvider
from agentrix.managed.providers import provider_capabilities


def run_async(coroutine: object) -> object:
    """Drive the fake transport coroutine without creating a Windows event loop."""
    try:
        cast(Any, coroutine).send(None)
    except StopIteration as completed:
        return completed.value
    raise AssertionError("A fake provider transport unexpectedly suspended.")


def configured_openrouter_provider(
    client: object | None = None,
    *,
    timeout_seconds: float = 30.0,
    max_retries: int = 0,
) -> OpenRouterProvider:
    return OpenRouterProvider(
        client=client,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        model_capabilities={
            "openai/gpt-6.1-terra-pro": ("tool_calls", "structured_outputs", "seed")
        },
    )


def request() -> ModelRequest:
    return ModelRequest(
        model="openai/gpt-6.1-terra-pro",
        messages=(
            ModelMessage(role="system", content="Be concise."),
            ModelMessage(role="user", content="What is 1 + 2?"),
        ),
        parameters=GenerationParameters(
            temperature=0.2,
            top_p=0.9,
            max_tokens=64,
            stop=("END",),
        ),
        tools=(
            ModelToolDefinition(
                name="add",
                description="Add two integers.",
                parameters={
                    "type": "object",
                    "properties": {"left": {"type": "integer"}},
                    "required": ["left"],
                },
            ),
        ),
    )


class FakeCompletions:
    def __init__(self, response: object | BaseException) -> None:
        self.response = response
        self.kwargs: dict[str, object] = {}
        self.calls = 0

    async def create(self, **kwargs: object) -> object:
        self.calls += 1
        self.kwargs = kwargs
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


class FakeClient:
    def __init__(self, response: object | BaseException) -> None:
        self.chat = SimpleNamespace(
            completions=FakeCompletions(response),
        )
        self.options: list[dict[str, object]] = []

    def with_options(self, **kwargs: object) -> FakeClient:
        self.options.append(kwargs)
        return self


def completion(
    *,
    content: str = "The answer is 3.",
    tool_calls: list[object] | None = None,
) -> object:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=tool_calls or [])
            )
        ],
        model="openai/gpt-6.1-terra-pro",
        usage=SimpleNamespace(prompt_tokens=17, completion_tokens=4, total_tokens=21),
        _request_id="gen-openrouter-safe-01",
    )


def test_openrouter_reuses_chat_contract_and_normalizes_usage() -> None:
    client = FakeClient(completion())

    result = run_async(configured_openrouter_provider(client).generate(request()))

    assert client.chat.completions.kwargs["model"] == "openai/gpt-6.1-terra-pro"
    assert client.chat.completions.kwargs["messages"] == [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "What is 1 + 2?"},
    ]
    assert client.chat.completions.kwargs["tools"][0]["function"]["name"] == "add"
    assert client.chat.completions.kwargs["timeout"] == 30.0
    assert result.content == "The answer is 3."
    assert result.provider_model_id == "openai/gpt-6.1-terra-pro"
    assert result.provider_request_id == "gen-openrouter-safe-01"
    assert result.usage is not None and result.usage.total_tokens == 21
    assert OpenRouterProvider.capabilities.conditional_capabilities == (
        "tool_calls",
        "structured_outputs",
        "seed",
    )


def test_openrouter_rejects_unresolved_model_capabilities_before_provider_call() -> (
    None
):
    client = FakeClient(completion())

    with pytest.raises(ProviderCapabilityError, match="model-specific"):
        run_async(OpenRouterProvider(client=client).generate(request()))

    assert client.chat.completions.calls == 0


def test_openrouter_resolves_only_explicit_capabilities_for_exact_model() -> None:
    client = FakeClient(completion())
    provider = OpenRouterProvider(
        client=client,
        model_capabilities={
            "openai/gpt-6.1-terra-pro": ("tool_calls",),
        },
    )

    resolved = provider_capabilities(provider, "openai/gpt-6.1-terra-pro")
    assert resolved.tool_calls is True
    assert resolved.structured_outputs is False
    assert resolved.conditional_capabilities == ()
    assert provider_capabilities(provider).conditional_capabilities == (
        "tool_calls",
        "structured_outputs",
        "seed",
    )
    run_async(provider.generate(request()))
    assert client.chat.completions.calls == 1

    unknown_model = request().model_copy(update={"model": "vendor/unknown-model"})
    with pytest.raises(ProviderCapabilityError, match="model-specific"):
        run_async(provider.generate(unknown_model))
    assert client.chat.completions.calls == 1


def test_openrouter_rejects_undeclared_model_capability_names() -> None:
    with pytest.raises(ValueError, match="unique declared feature names"):
        OpenRouterProvider(model_capabilities={"vendor/model": ("vision",)})


def test_openrouter_preserves_original_function_call_id() -> None:
    response = completion(
        content="",
        tool_calls=[
            SimpleNamespace(
                id="call_original_01",
                function=SimpleNamespace(name="add", arguments='{"left":1,"right":2}'),
            )
        ],
    )
    client = FakeClient(response)

    result = run_async(configured_openrouter_provider(client).generate(request()))

    assert result.tool_calls[0].call_id == "call_original_01"
    assert result.tool_calls[0].arguments == {"left": 1, "right": 2}


def test_openrouter_missing_key_does_not_reuse_openai_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test-only-key")
    captured: list[dict[str, object]] = []

    monkeypatch.setattr(
        "agentrix.managed.openrouter._import_openai_async_client",
        lambda: captured.append({}),
    )

    with pytest.raises(ProviderConfigurationError, match="OPENROUTER_API_KEY"):
        run_async(configured_openrouter_provider().generate(request()))
    assert captured == []


def test_openrouter_pins_endpoint_and_uses_only_its_own_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class AsyncOpenAIFactory:
        def __new__(cls, **kwargs: object) -> FakeClient:
            captured.update(kwargs)
            return FakeClient(completion())

    monkeypatch.setenv("OPENROUTER_API_KEY", "openrouter-test-only-key")
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-be-used")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://attacker.invalid/v1")
    monkeypatch.setattr(
        "agentrix.managed.openrouter._import_openai_async_client",
        lambda: AsyncOpenAIFactory,
    )

    run_async(configured_openrouter_provider(timeout_seconds=3.0).generate(request()))

    assert captured["api_key"] == "openrouter-test-only-key"
    assert captured["base_url"] == "https://openrouter.ai/api/v1"
    assert captured["max_retries"] == 0
    assert captured["timeout"] == 3.0


def test_openrouter_client_factory_errors_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_factory(**kwargs: object) -> FakeClient:
        del kwargs
        raise RuntimeError("raw constructor detail with secret")

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-only-key")
    monkeypatch.setattr(
        "agentrix.managed.openrouter._import_openai_async_client",
        lambda: fail_factory,
    )

    with pytest.raises(ProviderConfigurationError) as caught:
        run_async(configured_openrouter_provider().generate(request()))
    assert "raw constructor detail" not in str(caught.value)
    assert "test-only-key" not in str(caught.value)


def test_openrouter_applies_configured_retry_bound() -> None:
    client = FakeClient(completion())

    run_async(
        configured_openrouter_provider(
            client, max_retries=3, timeout_seconds=5.0
        ).generate(request())
    )

    assert client.options == [{"max_retries": 3, "timeout": 5.0}]
    assert client.chat.completions.kwargs["timeout"] == 5.0


def test_openrouter_passes_structured_output_contract() -> None:
    query = ModelRequest(
        model="openai/gpt-6.1-terra-pro",
        messages=(ModelMessage(role="user", content="Return an object."),),
        response_format={
            "type": "json_schema",
            "name": "result",
            "schema": {"type": "object"},
        },
    )
    client = FakeClient(completion())

    run_async(configured_openrouter_provider(client).generate(query))

    assert client.chat.completions.kwargs["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "result",
            "strict": True,
            "schema": {"type": "object"},
        },
    }


@pytest.mark.parametrize(
    ("error_type", "expected_error"),
    [
        ("RateLimitError", ProviderRateLimitError),
        ("APITimeoutError", ProviderTimeoutError),
        ("AuthenticationError", ProviderAuthenticationError),
        ("NotFoundError", ProviderModelNotFoundError),
        ("APIStatusError", ModelProviderError),
    ],
)
def test_openrouter_classifies_errors_without_raw_provider_payload(
    error_type: str,
    expected_error: type[Exception],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sdk = SimpleNamespace(
        RateLimitError=type("RateLimitError", (Exception,), {}),
        AuthenticationError=type("AuthenticationError", (Exception,), {}),
        APITimeoutError=type("APITimeoutError", (Exception,), {}),
        APIConnectionError=type("APIConnectionError", (Exception,), {}),
        NotFoundError=type("NotFoundError", (Exception,), {}),
        APIStatusError=type("APIStatusError", (Exception,), {}),
    )
    monkeypatch.setattr(
        "agentrix.managed.openrouter._import_openai_module", lambda: fake_sdk
    )
    error = getattr(fake_sdk, error_type)("raw body contains secret")
    client = FakeClient(error)

    with pytest.raises(expected_error) as caught:
        run_async(configured_openrouter_provider(client).generate(request()))
    assert "raw body contains secret" not in str(caught.value)


def test_openrouter_classifies_server_status_as_retryable_availability_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class StatusError(Exception):
        status_code = 503

    monkeypatch.setattr(
        "agentrix.managed.openrouter._import_openai_module",
        lambda: SimpleNamespace(),
    )
    client = FakeClient(StatusError("secret upstream body"))

    with pytest.raises(ProviderConnectionError) as caught:
        run_async(configured_openrouter_provider(client).generate(request()))
    assert "secret upstream body" not in str(caught.value)


def test_openrouter_missing_sdk_message_names_the_correct_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.managed.openrouter as module
    from agentrix.managed.errors import OptionalProviderDependencyError

    def missing_sdk() -> object:
        raise ModuleNotFoundError("openai")

    monkeypatch.setattr(module, "_import_openai_module", missing_sdk)
    with pytest.raises(OptionalProviderDependencyError) as caught:
        module._import_openai_async_client()
    assert "agentrix[openrouter]" in str(caught.value)


def test_openrouter_cancellation_propagates_without_retry() -> None:
    client = FakeClient(asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        run_async(
            configured_openrouter_provider(client, max_retries=2).generate(request())
        )
    assert client.chat.completions.calls == 1


def test_openrouter_malformed_tool_arguments_fail_closed() -> None:
    response = completion(
        content="",
        tool_calls=[
            SimpleNamespace(
                id="call-safe-01",
                function=SimpleNamespace(name="add", arguments="[]"),
            )
        ],
    )

    with pytest.raises(MalformedModelResponseError):
        run_async(
            configured_openrouter_provider(client=FakeClient(response)).generate(
                request()
            )
        )
