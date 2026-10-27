from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import ValidationError

from agentrix.managed.anthropic import AnthropicProvider
from agentrix.managed.errors import (
    MalformedModelResponseError,
    ProviderAuthenticationError,
    ProviderCapabilityError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelToolDefinition,
)


def run_async(coroutine: object) -> object:
    """Drive the fake transport coroutine without creating a Windows event loop."""
    try:
        cast(Any, coroutine).send(None)
    except StopIteration as completed:
        return completed.value
    raise AssertionError("A fake provider transport unexpectedly suspended.")


def configured_anthropic_provider(
    client: object | None = None,
    *,
    timeout_seconds: float = 30.0,
    max_retries: int = 0,
) -> AnthropicProvider:
    return AnthropicProvider(
        client=client,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        model_capabilities={"claude-sonnet-5-5": ("tool_calls", "structured_outputs")},
    )


def request() -> ModelRequest:
    return ModelRequest(
        model="claude-sonnet-5-5",
        messages=(
            ModelMessage(role="system", content="Be concise."),
            ModelMessage(role="user", content="What is 1 + 2?"),
        ),
        parameters=GenerationParameters(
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


class FakeMessages:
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
        self.messages = FakeMessages(response)
        self.options: list[dict[str, object]] = []

    def with_options(self, **kwargs: object) -> FakeClient:
        self.options.append(kwargs)
        return self


def response(
    blocks: list[object] | None = None,
    *,
    stop_reason: str | None = "end_turn",
) -> object:
    return SimpleNamespace(
        content=blocks
        if blocks is not None
        else [SimpleNamespace(type="text", text="The answer is 3.")],
        model="claude-sonnet-5-5",
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=17, output_tokens=4),
        _request_id="req_anthropic_safe_01",
    )


def test_anthropic_maps_messages_tools_and_normalizes_tool_use() -> None:
    client = FakeClient(
        response(
            [
                SimpleNamespace(type="text", text="Adding now."),
                SimpleNamespace(
                    type="tool_use",
                    id="toolu_original_01",
                    name="add",
                    input={"left": 1},
                ),
            ],
            stop_reason="tool_use",
        )
    )

    result = run_async(configured_anthropic_provider(client).generate(request()))

    assert client.messages.kwargs["system"] == "Be concise."
    assert client.messages.kwargs["messages"] == [
        {"role": "user", "content": "What is 1 + 2?"}
    ]
    assert client.messages.kwargs["tools"] == [
        {
            "name": "add",
            "description": "Add two integers.",
            "input_schema": {
                "type": "object",
                "properties": {"left": {"type": "integer"}},
                "required": ["left"],
            },
        }
    ]
    assert client.messages.kwargs["max_tokens"] == 64
    assert client.messages.kwargs["timeout"] == 30.0
    assert "temperature" not in client.messages.kwargs
    assert "top_p" not in client.messages.kwargs
    assert client.messages.kwargs["stop_sequences"] == ["END"]
    assert result.content == "Adding now."
    assert result.tool_calls[0].call_id == "toolu_original_01"
    assert result.tool_calls[0].arguments == {"left": 1}
    assert result.usage is not None
    assert (result.usage.input_tokens, result.usage.output_tokens) == (17, 4)
    assert result.usage.total_tokens == 21
    assert result.provider_model_id == "claude-sonnet-5-5"
    assert result.provider_request_id == "req_anthropic_safe_01"
    assert client.options == [{"timeout": 30.0, "max_retries": 0}]


def test_anthropic_rejects_unresolved_model_capabilities_before_provider_call() -> None:
    client = FakeClient(response())

    with pytest.raises(ProviderCapabilityError, match="model-specific"):
        run_async(AnthropicProvider(client=client).generate(request()))

    assert client.messages.calls == 0


def test_anthropic_maps_tool_result_messages_without_inventing_ids() -> None:
    conversation = ModelRequest(
        model="claude-sonnet-5-5",
        messages=(
            ModelMessage(role="user", content="Add 1 and 2."),
            ModelMessage(
                role="assistant",
                content="",
                tool_calls=(
                    {
                        "call_id": "toolu-original",
                        "name": "add",
                        "arguments": {"left": 1, "right": 2},
                    },
                ),
            ),
            ModelMessage(
                role="tool",
                tool_call_id="toolu-original",
                content='{"result":3}',
            ),
            ModelMessage(role="assistant", content="3"),
            ModelMessage(role="user", content="Thanks."),
        ),
    )
    client = FakeClient(response())

    run_async(configured_anthropic_provider(client).generate(conversation))

    assert client.messages.kwargs["messages"] == [
        {"role": "user", "content": "Add 1 and 2."},
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "toolu-original",
                    "name": "add",
                    "input": {"left": 1, "right": 2},
                }
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu-original",
                    "content": '{"result":3}',
                }
            ],
        },
        {"role": "assistant", "content": "3"},
        {"role": "user", "content": "Thanks."},
    ]


def test_anthropic_structured_output_uses_raw_json_schema() -> None:
    spec = {
        "type": "json_schema",
        "name": "result",
        "schema": {"type": "object"},
    }
    query = ModelRequest(
        model="claude-sonnet-5-5",
        messages=(ModelMessage(role="user", content="Return an object."),),
        response_format=spec,
    )
    client = FakeClient(response())

    run_async(configured_anthropic_provider(client).generate(query))

    assert client.messages.kwargs["output_config"] == {
        "format": {"type": "json_schema", "schema": {"type": "object"}}
    }


def test_anthropic_json_object_mode_uses_object_schema() -> None:
    query = ModelRequest(
        model="claude-sonnet-5-5",
        messages=(ModelMessage(role="user", content="Return an object."),),
        response_format={"type": "json_object"},
    )
    client = FakeClient(response())

    run_async(configured_anthropic_provider(client).generate(query))

    assert client.messages.kwargs["output_config"] == {
        "format": {"type": "json_schema", "schema": {"type": "object"}}
    }


def test_anthropic_rejects_unsupported_seed_before_network() -> None:
    query = request().model_copy(
        update={"parameters": GenerationParameters(max_tokens=64, seed=7)}
    )
    client = FakeClient(response())

    with pytest.raises(ProviderConfigurationError):
        run_async(configured_anthropic_provider(client).generate(query))
    assert client.messages.calls == 0


@pytest.mark.parametrize("parameter", ["temperature", "top_p"])
def test_anthropic_rejects_removed_sampling_parameters_before_network(
    parameter: str,
) -> None:
    query = request().model_copy(
        update={"parameters": GenerationParameters(**{parameter: 0.4})}
    )
    client = FakeClient(response())

    with pytest.raises(ProviderCapabilityError, match="sampling parameter"):
        run_async(configured_anthropic_provider(client).generate(query))

    assert client.messages.calls == 0


def test_anthropic_applies_configured_retry_bound() -> None:
    client = FakeClient(response())

    run_async(
        configured_anthropic_provider(
            client, max_retries=2, timeout_seconds=4.0
        ).generate(request())
    )

    assert client.options == [{"timeout": 4.0, "max_retries": 2}]
    assert client.messages.kwargs["timeout"] == 4.0


def test_anthropic_marks_provider_refusal_as_safety_blocked() -> None:
    client = FakeClient(
        response(
            [SimpleNamespace(type="refusal", text="I cannot help with that request.")],
            stop_reason="refusal",
        )
    )

    result = run_async(configured_anthropic_provider(client).generate(request()))

    assert result.safety_blocked is True
    assert result.finish_reason == "refusal"
    assert result.content == "I cannot help with that request."


def test_anthropic_missing_key_is_explicit_and_does_not_use_other_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "other-provider-test-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "other-provider-test-key")

    with pytest.raises(ProviderConfigurationError, match="ANTHROPIC_API_KEY"):
        run_async(configured_anthropic_provider().generate(request()))


def test_anthropic_ignores_ambient_base_url_and_disables_sdk_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class AsyncAnthropicFactory:
        def __new__(cls, **kwargs: object) -> FakeClient:
            captured.update(kwargs)
            return FakeClient(response())

    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-test-only-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://attacker.invalid")
    monkeypatch.setattr(
        "agentrix.managed.anthropic._import_anthropic_async_client",
        lambda: AsyncAnthropicFactory,
    )

    run_async(configured_anthropic_provider(timeout_seconds=2.0).generate(request()))

    assert captured["api_key"] == "anthropic-test-only-key"
    assert captured["base_url"] == "https://api.anthropic.com"
    assert captured["max_retries"] == 0
    assert captured["timeout"] == 2.0


def test_anthropic_client_factory_errors_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_factory(**kwargs: object) -> FakeClient:
        del kwargs
        raise RuntimeError("raw constructor detail with secret")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only-key")
    monkeypatch.setattr(
        "agentrix.managed.anthropic._import_anthropic_async_client",
        lambda: fail_factory,
    )

    with pytest.raises(ProviderConfigurationError) as caught:
        run_async(configured_anthropic_provider().generate(request()))
    assert "raw constructor detail" not in str(caught.value)
    assert "test-only-key" not in str(caught.value)


@pytest.mark.parametrize(
    ("error_type", "expected_error"),
    [
        ("RateLimitError", ProviderRateLimitError),
        ("APITimeoutError", ProviderTimeoutError),
        ("AuthenticationError", ProviderAuthenticationError),
    ],
)
def test_anthropic_classifies_errors_without_exposing_provider_text(
    error_type: str,
    expected_error: type[Exception],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error_class = type(error_type, (Exception,), {})
    fake_sdk = SimpleNamespace(
        RateLimitError=type("RateLimitError", (Exception,), {}),
        APITimeoutError=type("APITimeoutError", (Exception,), {}),
        AuthenticationError=type("AuthenticationError", (Exception,), {}),
        APIConnectionError=type("APIConnectionError", (Exception,), {}),
        APIStatusError=type("APIStatusError", (Exception,), {}),
        NotFoundError=type("NotFoundError", (Exception,), {}),
    )
    error_class = getattr(fake_sdk, error_type)
    monkeypatch.setattr(
        "agentrix.managed.anthropic._import_anthropic_module", lambda: fake_sdk
    )
    client = FakeClient(error_class("raw provider body and secret"))

    with pytest.raises(expected_error) as caught:
        run_async(configured_anthropic_provider(client).generate(request()))
    assert "raw provider body and secret" not in str(caught.value)


def test_anthropic_classifies_server_status_as_retryable_availability_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class StatusError(Exception):
        status_code = 503

    monkeypatch.setattr(
        "agentrix.managed.anthropic._import_anthropic_module",
        lambda: SimpleNamespace(),
    )
    client = FakeClient(StatusError("secret upstream body"))

    with pytest.raises(ProviderConnectionError) as caught:
        run_async(configured_anthropic_provider(client).generate(request()))
    assert "secret upstream body" not in str(caught.value)


def test_anthropic_cancellation_propagates_without_retry() -> None:
    client = FakeClient(asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        run_async(
            configured_anthropic_provider(client, max_retries=2).generate(request())
        )
    assert client.messages.calls == 1


def test_anthropic_rejects_empty_malformed_content() -> None:
    client = FakeClient(response([]))

    with pytest.raises(MalformedModelResponseError):
        run_async(configured_anthropic_provider(client).generate(request()))


def test_anthropic_rejects_tool_use_without_provider_id() -> None:
    client = FakeClient(
        response(
            [SimpleNamespace(type="tool_use", id=None, name="add", input={"left": 1})],
            stop_reason="tool_use",
        )
    )

    with pytest.raises(MalformedModelResponseError):
        run_async(configured_anthropic_provider(client).generate(request()))


def test_anthropic_uses_bounded_default_tokens_and_does_not_invent_usage() -> None:
    raw = response()
    raw.usage = SimpleNamespace(input_tokens=17)
    query = ModelRequest(
        model="claude-sonnet-5-5",
        messages=(ModelMessage(role="user", content="Say hello."),),
    )
    client = FakeClient(raw)

    result = run_async(configured_anthropic_provider(client).generate(query))

    assert client.messages.kwargs["max_tokens"] == 1024
    assert result.usage is None


def test_anthropic_request_contract_is_validated_before_client_call() -> None:
    with pytest.raises(ValidationError):
        ModelRequest(
            model="claude-sonnet-5-5",
            messages=(ModelMessage(role="user", content="ok"),),
            response_format={"kind": "unknown"},
        )
