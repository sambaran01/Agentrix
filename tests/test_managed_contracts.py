from __future__ import annotations

import asyncio
import sys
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
            {"max_tokens": 128, "api_token": "secret"}
        ),
    )

    redacted = redact_payload(payload)

    assert redacted.availability == "redacted"
    assert redacted.unavailable_paths == ("$.api_token",)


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
                "model": "test-model",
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
    assert response.usage is not None and response.usage.total_tokens == 5
    assert len(requests) == 1
    assert requests[0].url.path.endswith("/chat/completions")
    assert requests[0].headers["authorization"] == "Bearer offline-test-key"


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
    with pytest.raises(ProviderRateLimitError, match="rate limit") as rate_error:
        asyncio.run(OpenAIProvider(client=rate_client).generate(request))
    assert "sensitive detail" not in str(rate_error.value)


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
