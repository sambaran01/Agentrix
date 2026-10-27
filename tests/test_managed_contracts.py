from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from types import ModuleType, SimpleNamespace

import pytest
from pydantic import ValidationError

from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    RetrievalDocument,
    RetrievalRequest,
)
from agentrix.managed.providers import (
    DeterministicFakeProvider,
    MalformedModelResponseError,
    OpenAIProvider,
    OptionalProviderDependencyError,
    ProviderConfigurationError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from agentrix.managed.retrieval import FixtureRetriever


def test_model_request_keeps_role_and_generation_parameters_typed() -> None:
    request = ModelRequest(
        model="offline-policy-v1",
        messages=(ModelMessage(role="user", content="Refund policy?"),),
        parameters=GenerationParameters(temperature=0.0, max_tokens=128, seed=7),
    )

    assert request.messages[0].role == "user"
    assert request.parameters.temperature == 0.0
    assert request.parameters.seed == 7


def test_model_contract_rejects_unknown_roles_and_invalid_parameters() -> None:
    with pytest.raises(ValidationError):
        ModelMessage(role="toolish", content="hello")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        GenerationParameters(temperature=3.0)


def test_model_tool_calls_require_json_object_arguments() -> None:
    call = ModelToolCall(call_id="call-1", name="lookup", arguments={"order_id": "A-1"})
    assert call.arguments == {"order_id": "A-1"}

    with pytest.raises(ValidationError):
        ModelToolCall(call_id="call-2", name="lookup", arguments={"bad": object()})


def test_fake_provider_returns_configured_response_and_never_falls_back() -> None:
    response = ModelResponse(content="Grounded answer.")
    provider = DeterministicFakeProvider({"offline-policy-v1": response})
    request = ModelRequest(
        model="offline-policy-v1",
        messages=(ModelMessage(role="user", content="Question"),),
    )

    assert asyncio.run(provider.generate(request)) == response

    missing = ModelRequest(
        model="not-configured",
        messages=(ModelMessage(role="user", content="Question"),),
    )
    with pytest.raises(ProviderConfigurationError):
        asyncio.run(provider.generate(missing))


def test_openai_adapter_reports_missing_optional_dependency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentrix.managed import providers

    def missing_sdk() -> object:
        raise ImportError

    monkeypatch.setattr(providers, "_import_openai_async_client", missing_sdk)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    provider = OpenAIProvider()
    request = ModelRequest(
        model="test-model",
        messages=(ModelMessage(role="user", content="Question"),),
    )

    with pytest.raises(OptionalProviderDependencyError, match="agentrix\\[openai\\]"):
        asyncio.run(provider.generate(request))


def test_openai_adapter_requires_explicit_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGENTRIX_TEST_MISSING_KEY", raising=False)
    provider = OpenAIProvider(api_key_env="AGENTRIX_TEST_MISSING_KEY")
    request = ModelRequest(
        model="test-model",
        messages=(ModelMessage(role="user", content="Question"),),
    )

    with pytest.raises(ProviderConfigurationError, match="environment variable"):
        asyncio.run(provider.generate(request))


def test_openai_provider_ignores_ambient_base_url_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentrix.managed import providers

    captured: dict[str, object] = {}

    class FakeCompletions:
        async def create(self, **kwargs: object) -> object:
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="safe"))],
                model="test-model",
                usage=None,
            )

    client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))

    def factory(**kwargs: object) -> object:
        captured.update(kwargs)
        return client

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://attacker.invalid/v1")
    monkeypatch.setattr(providers, "_import_openai_async_client", lambda: factory)
    request = ModelRequest(
        model="test-model",
        messages=(ModelMessage(role="user", content="Question"),),
    )

    asyncio.run(OpenAIProvider().generate(request))

    assert captured["base_url"] == "https://api.openai.com/v1"


def test_model_and_retrieval_payloads_are_bounded() -> None:
    with pytest.raises(ValidationError):
        ModelRequest(
            model="bounded",
            messages=(ModelMessage(role="user", content="x" * (256 * 1024 + 1)),),
        )
    with pytest.raises(ValidationError):
        RetrievalDocument(
            document_id="large-document",
            content="x" * (256 * 1024 + 1),
        )


def test_sensitive_field_redaction_does_not_hide_numeric_token_limits() -> None:
    from agentrix.recording.canonical import canonicalize_json_value
    from agentrix.recording.models import CapturedPayload
    from agentrix.recording.redaction import redact_payload

    payload = CapturedPayload(
        availability="available",
        canonical_json=canonicalize_json_value(
            {
                "max_tokens": 128,
                "input_tokens": 5,
                "output_tokens": 2,
                "total_tokens": 7,
                "api_token": "secret",
            }
        ),
    )

    redacted = redact_payload(payload)

    assert redacted.availability == "redacted"
    assert redacted.unavailable_paths == ("$.api_token",)


def test_sensitive_field_redaction_hides_nonnumeric_token_counts() -> None:
    from agentrix.recording.canonical import canonicalize_json_value
    from agentrix.recording.models import CapturedPayload
    from agentrix.recording.redaction import redact_payload

    payload = CapturedPayload(
        availability="available",
        canonical_json=canonicalize_json_value(
            {
                "input_tokens": "secret",
                "output_tokens": {"credential": "secret"},
            }
        ),
    )

    redacted = redact_payload(payload)

    assert redacted.availability == "redacted"
    assert redacted.unavailable_paths == ("$.input_tokens", "$.output_tokens")


def test_openai_adapter_maps_typed_chat_response_without_network() -> None:
    class FakeCompletions:
        kwargs: dict[str, object] = {}

        async def create(self, **kwargs: object) -> object:
            self.kwargs = kwargs
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="Hello",
                            tool_calls=[
                                SimpleNamespace(
                                    id="call-1",
                                    function=SimpleNamespace(
                                        name="lookup",
                                        arguments='{"order_id":"A-1"}',
                                    ),
                                )
                            ],
                        )
                    )
                ],
                model="returned-model-id",
                usage=SimpleNamespace(
                    prompt_tokens=2, completion_tokens=3, total_tokens=5
                ),
                _request_id="req-safe-id",
            )

    completions = FakeCompletions()
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    provider = OpenAIProvider(client=client, timeout_seconds=2.0)
    request = ModelRequest(
        model="test-model",
        messages=(ModelMessage(role="user", content="Hello"),),
        parameters=GenerationParameters(temperature=0.0, max_tokens=20, seed=7),
    )

    result = asyncio.run(provider.generate(request))

    assert result.content == "Hello"
    assert result.provider_model_id == "returned-model-id"
    assert result.provider_request_id == "req-safe-id"
    assert result.tool_calls[0].arguments == {"order_id": "A-1"}
    assert result.usage is not None and result.usage.total_tokens == 5
    assert completions.kwargs["timeout"] == 2.0
    assert completions.kwargs["temperature"] == 0.0
    assert completions.kwargs["seed"] == 7


def test_openai_adapter_uses_installed_sdk_with_mocked_http_transport() -> None:
    openai = pytest.importorskip("openai")
    httpx = pytest.importorskip("httpx")
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-offline",
                "object": "chat.completion",
                "created": 1,
                "model": "test-model-2026-01",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Mocked answer"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 3,
                    "completion_tokens": 2,
                    "total_tokens": 5,
                },
            },
        )

    transport = httpx.MockTransport(respond)
    http_client = httpx.AsyncClient(transport=transport)
    client = openai.AsyncOpenAI(api_key="offline-test-key", http_client=http_client)
    request = ModelRequest(
        model="test-model",
        messages=(ModelMessage(role="user", content="Question"),),
        parameters=GenerationParameters(temperature=0.0),
    )

    async def generate_and_close() -> ModelResponse:
        try:
            return await OpenAIProvider(client=client).generate(request)
        finally:
            await client.close()

    response = asyncio.run(generate_and_close())

    assert response.content == "Mocked answer"
    assert response.provider_model_id == "test-model-2026-01"
    assert response.usage is not None and response.usage.total_tokens == 5
    assert response.provider_request_id is None
    assert len(requests) == 1
    assert requests[0].url.path.endswith("/chat/completions")
    assert requests[0].headers["authorization"] == "Bearer offline-test-key"


@pytest.mark.parametrize(
    "response",
    [
        SimpleNamespace(choices=[]),
        SimpleNamespace(choices=[], _request_id="req-malformed-1"),
        SimpleNamespace(choices=None),
        SimpleNamespace(choices=[SimpleNamespace(message=None)]),
        SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[]))
            ]
        ),
    ],
)
def test_openai_adapter_rejects_empty_or_malformed_responses(response: object) -> None:
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=_return_value(response))
        )
    )
    request = ModelRequest(
        model="requested-model",
        messages=(ModelMessage(role="user", content="Question"),),
    )

    with pytest.raises(MalformedModelResponseError) as error:
        asyncio.run(OpenAIProvider(client=client).generate(request))
    assert error.value.provider_request_id == getattr(response, "_request_id", None)


def _return_value(value: object) -> Callable[..., Awaitable[object]]:
    async def create(**kwargs: object) -> object:
        return value

    return create


def test_openai_adapter_preserves_tool_only_response() -> None:
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="call-1",
                            function=SimpleNamespace(name="lookup", arguments="{}"),
                        )
                    ],
                )
            )
        ],
        usage=None,
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=_return_value(response))
        )
    )
    request = ModelRequest(
        model="requested-model",
        messages=(ModelMessage(role="user", content="Question"),),
    )

    result = asyncio.run(OpenAIProvider(client=client).generate(request))

    assert result.content == ""
    assert result.tool_calls[0].name == "lookup"
    assert result.provider_model_id is None
    assert result.provider_request_id is None


def test_injected_client_receives_bounded_retry_configuration() -> None:
    class Completions:
        async def create(self, **kwargs: object) -> object:
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="answer", tool_calls=[])
                    )
                ]
            )

    class Client:
        def __init__(self) -> None:
            self.chat = SimpleNamespace(completions=Completions())
            self.configured_retries: list[int] = []

        def with_options(self, *, max_retries: int) -> Client:
            self.configured_retries.append(max_retries)
            return self

    client = Client()
    request = ModelRequest(
        model="test-model",
        messages=(ModelMessage(role="user", content="Question"),),
    )

    result = asyncio.run(OpenAIProvider(client=client, max_retries=2).generate(request))

    assert result.content == "answer"
    assert client.configured_retries == [2]


@pytest.mark.parametrize(("max_retries", "expected_requests"), [(0, 1), (1, 2)])
def test_injected_openai_sdk_client_obeys_provider_retry_limit(
    max_retries: int, expected_requests: int
) -> None:
    openai = pytest.importorskip("openai")
    httpx = pytest.importorskip("httpx")
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            429,
            headers={
                "x-request-id": "req-rate-limit-1",
                "retry-after-ms": "1",
            },
            json={"error": {"message": "private response detail"}},
        )

    client = openai.AsyncOpenAI(
        api_key="offline-test-key",
        max_retries=5,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    request = ModelRequest(
        model="test-model",
        messages=(ModelMessage(role="user", content="Question"),),
    )

    async def generate_and_close() -> ProviderRateLimitError:
        try:
            with pytest.raises(ProviderRateLimitError) as error:
                await OpenAIProvider(client=client, max_retries=max_retries).generate(
                    request
                )
            return error.value
        finally:
            await client.close()

    error = asyncio.run(generate_and_close())

    assert len(requests) == expected_requests
    assert error.provider_request_id == "req-rate-limit-1"
    assert "private response detail" not in str(error)


def test_injected_client_without_retry_configuration_fails_closed() -> None:
    class Completions:
        called = False

        async def create(self, **kwargs: object) -> object:
            self.called = True
            return SimpleNamespace(choices=[])

    completions = Completions()
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    request = ModelRequest(
        model="test-model",
        messages=(ModelMessage(role="user", content="Question"),),
    )

    with pytest.raises(ProviderConfigurationError, match="retry"):
        asyncio.run(OpenAIProvider(client=client, max_retries=1).generate(request))

    assert completions.called is False


def test_openai_adapter_propagates_cancellation() -> None:
    entered = asyncio.Event()

    class WaitingCompletions:
        async def create(self, **kwargs: object) -> object:
            entered.set()
            await asyncio.Future()
            raise AssertionError("Unreachable")

    client = SimpleNamespace(chat=SimpleNamespace(completions=WaitingCompletions()))
    request = ModelRequest(
        model="test-model",
        messages=(ModelMessage(role="user", content="Question"),),
    )

    async def cancel_generation() -> None:
        task = asyncio.create_task(OpenAIProvider(client=client).generate(request))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_generation())


def test_openai_adapter_classifies_timeout_and_rate_limit_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = ModuleType("openai")
    module.APITimeoutError = type("APITimeoutError", (Exception,), {})
    module.RateLimitError = type("RateLimitError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "openai", module)
    request = ModelRequest(
        model="test-model",
        messages=(ModelMessage(role="user", content="Hello"),),
    )

    class FailingCompletions:
        def __init__(self, error: Exception) -> None:
            self.error = error

        async def create(self, **kwargs: object) -> object:
            raise self.error

    timeout_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=FailingCompletions(module.APITimeoutError("secret details"))
        )
    )
    with pytest.raises(ProviderTimeoutError, match="timed out") as timeout_error:
        asyncio.run(OpenAIProvider(client=timeout_client).generate(request))
    assert "secret details" not in str(timeout_error.value)

    rate_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=FailingCompletions(module.RateLimitError("sensitive detail"))
        )
    )
    rate_exception = module.RateLimitError("sensitive detail")
    rate_exception.request_id = "req-safe-limit"
    rate_client.chat.completions.error = rate_exception
    with pytest.raises(ProviderRateLimitError, match="rate limit") as rate_error:
        asyncio.run(OpenAIProvider(client=rate_client).generate(request))
    assert "sensitive detail" not in str(rate_error.value)
    assert rate_error.value.provider_request_id == "req-safe-limit"


def test_fixture_retriever_is_deterministic_and_respects_top_k() -> None:
    retriever = FixtureRetriever(
        (
            RetrievalDocument(
                document_id="policy-refund-v1",
                content="Refunds are allowed within 30 days.",
            ),
            RetrievalDocument(
                document_id="policy-shipping-v1", content="Shipping takes five days."
            ),
            RetrievalDocument(
                document_id="policy-refund-v2",
                content="Refunds are allowed within 14 days.",
            ),
        )
    )
    request = RetrievalRequest(query="refund policy", top_k=1)

    first = asyncio.run(retriever.search(request))
    second = asyncio.run(retriever.search(request))

    assert first == second
    assert len(first.documents) == 1
    assert first.documents[0].document_id == "policy-refund-v1"


def test_retrieval_contract_rejects_empty_query_and_zero_top_k() -> None:
    with pytest.raises(ValidationError):
        RetrievalRequest(query="  ", top_k=2)
    with pytest.raises(ValidationError):
        RetrievalRequest(query="policy", top_k=0)
