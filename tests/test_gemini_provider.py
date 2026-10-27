from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace

import pytest

from agentrix.managed.errors import (
    MalformedModelResponseError,
    OptionalProviderDependencyError,
    ProviderAuthenticationError,
    ProviderCapabilityError,
    ProviderConfigurationError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from agentrix.managed.gemini import GeminiProvider
from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelToolCall,
    ModelToolDefinition,
    StructuredOutputSpec,
    TokenUsage,
)


class FakeType:
    def __init__(self, **values: object) -> None:
        self.values = values
        for name, value in values.items():
            setattr(self, name, value)


class FakePart(FakeType):
    @classmethod
    def from_text(cls, *, text: str) -> FakePart:
        return cls(text=text)

    @classmethod
    def from_function_response(
        cls, *, name: str, response: dict[str, object], id: str | None = None
    ) -> FakePart:
        return cls(function_response=FakeType(name=name, response=response, id=id))


class FakeGenerateContentConfig(FakeType):
    pass


class FakeEmbedContentConfig(FakeType):
    pass


class FakeFunctionCall(FakeType):
    pass


class FakeTypes:
    Part = FakePart
    Content = FakeType
    Tool = FakeType
    FunctionDeclaration = FakeType
    FunctionCall = FakeFunctionCall
    FunctionCallingConfig = FakeType
    ToolConfig = FakeType
    GenerateContentConfig = FakeGenerateContentConfig
    EmbedContentConfig = FakeEmbedContentConfig
    AutomaticFunctionCallingConfig = FakeType
    HttpRetryOptions = FakeType
    HttpOptions = FakeType


class FakeGoogleError(Exception):
    def __init__(self, code: int, message: str = "secret provider detail") -> None:
        super().__init__(message)
        self.code = code


class FakeModels:
    def __init__(self, response: object | Exception) -> None:
        self.response = response
        self.calls: list[dict[str, object]] = []

    async def generate_content(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def response(
    *,
    parts: list[object] | None = None,
    usage: object | None = None,
    finish_reason: object = "STOP",
    model_version: str = "gemini-test-model",
    request_id: str | None = "req-gemini-1",
    prompt_feedback: object | None = None,
) -> object:
    candidates = (
        []
        if parts is None and prompt_feedback is not None
        else [
            SimpleNamespace(
                content=SimpleNamespace(parts=parts or []),
                finish_reason=finish_reason,
            )
        ]
    )
    return SimpleNamespace(
        candidates=candidates,
        usage_metadata=usage,
        model_version=model_version,
        _request_id=request_id,
        prompt_feedback=prompt_feedback,
    )


def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    import agentrix.managed.gemini as gemini

    sdk = SimpleNamespace(types=FakeTypes)
    monkeypatch.setattr(gemini.importlib, "import_module", lambda _: sdk)
    return sdk


def make_provider(
    monkeypatch: pytest.MonkeyPatch,
    raw_response: object | Exception,
    *,
    timeout_seconds: float = 2,
    max_retries: int = 0,
) -> tuple[GeminiProvider, FakeModels]:
    fake_sdk(monkeypatch)
    models = FakeModels(raw_response)
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return (
        GeminiProvider(
            client=client,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        ),
        models,
    )


def test_gemini_maps_text_usage_finish_reason_and_safe_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    usage = SimpleNamespace(
        prompt_token_count=11,
        candidates_token_count=4,
        total_token_count=15,
        thoughts_token_count=2,
    )
    raw = response(
        parts=[SimpleNamespace(text="Hello from Gemini", function_call=None)],
        usage=usage,
        finish_reason="STOP",
    )
    provider, models = make_provider(monkeypatch, raw)

    result = asyncio.run(
        provider.generate(
            ModelRequest(
                model="gemini-test-model",
                messages=(ModelMessage(role="user", content="Say hello"),),
            )
        )
    )

    assert result.content == "Hello from Gemini"
    assert result.provider_model_id == "gemini-test-model"
    assert result.provider_request_id == "req-gemini-1"
    assert result.finish_reason == "STOP"
    assert result.safety_blocked is False
    assert result.usage == TokenUsage(input_tokens=11, output_tokens=4, total_tokens=15)
    assert result.provider_metadata == {"model_version": "gemini-test-model"}
    assert models.calls[0]["model"] == "gemini-test-model"


def test_gemini_merges_system_instructions_and_maps_multi_turn_roles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, models = make_provider(
        monkeypatch,
        response(parts=[SimpleNamespace(text="done", function_call=None)]),
    )
    request = ModelRequest(
        model="gemini-test-model",
        messages=(
            ModelMessage(role="system", content="Be concise."),
            ModelMessage(role="developer", content="Use plain words."),
            ModelMessage(role="user", content="Question one"),
            ModelMessage(role="assistant", content="Answer one"),
            ModelMessage(role="user", content="Question two"),
        ),
    )

    asyncio.run(provider.generate(request))

    call = models.calls[0]
    assert call["contents"][0].role == "user"
    assert call["contents"][1].role == "model"
    assert call["config"].system_instruction == "Be concise.\n\nUse plain words."


def test_gemini_maps_function_calls_without_inventing_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = response(
        parts=[
            SimpleNamespace(
                text=None,
                function_call=SimpleNamespace(
                    name="lookup_policy", args={"region": "west"}, id=None
                ),
            )
        ],
        finish_reason="STOP",
    )
    provider, models = make_provider(monkeypatch, raw)
    request = ModelRequest(
        model="gemini-test-model",
        messages=(ModelMessage(role="user", content="Find the policy"),),
        tools=(
            ModelToolDefinition(
                name="lookup_policy",
                description="Look up a policy",
                parameters={
                    "type": "object",
                    "properties": {"region": {"type": "string"}},
                },
            ),
        ),
    )

    result = asyncio.run(provider.generate(request))

    assert result.content == ""
    assert result.tool_calls == (
        ModelToolCall(call_id=None, name="lookup_policy", arguments={"region": "west"}),
    )
    config = models.calls[0]["config"]
    assert config.automatic_function_calling.disable is True


def test_gemini_sends_tool_history_with_original_call_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, models = make_provider(
        monkeypatch,
        response(parts=[SimpleNamespace(text="finished", function_call=None)]),
    )
    request = ModelRequest(
        model="gemini-test-model",
        messages=(
            ModelMessage(role="user", content="Look it up"),
            ModelMessage(
                role="assistant",
                content="",
                tool_calls=(
                    ModelToolCall(
                        call_id="function-call-7",
                        name="lookup_policy",
                        arguments={"region": "west"},
                    ),
                ),
            ),
            ModelMessage(
                role="tool",
                name="lookup_policy",
                tool_call_id="function-call-7",
                content='{"allowed":true}',
            ),
        ),
    )

    asyncio.run(provider.generate(request))

    contents = models.calls[0]["contents"]
    call_part = contents[1].parts[0]
    result_part = contents[2].parts[0]
    assert contents[2].role == "user"
    assert call_part.function_call.id == "function-call-7"
    assert result_part.function_response.id == "function-call-7"
    assert result_part.function_response.response == {"allowed": True}


def test_gemini_preserves_thought_signature_across_tool_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signature = "b3BhcXVlLWdlbWluaS1jb250aW51YXRpb24tc2lnbmF0dXJl"
    provider, models = make_provider(
        monkeypatch,
        response(
            parts=[
                SimpleNamespace(
                    text=None,
                    function_call=SimpleNamespace(
                        name="lookup_policy", args={"region": "west"}, id="call-7"
                    ),
                    thought_signature=base64.b64decode(signature),
                )
            ]
        ),
    )
    first = asyncio.run(
        provider.generate(
            ModelRequest(
                model="gemini-3.8-flash",
                messages=(ModelMessage(role="user", content="Look it up"),),
            )
        )
    )
    assert first.tool_calls[0].provider_metadata == {
        "gemini_thought_signature": signature
    }

    provider, models = make_provider(
        monkeypatch,
        response(parts=[SimpleNamespace(text="finished", function_call=None)]),
    )
    asyncio.run(
        provider.generate(
            ModelRequest(
                model="gemini-3.8-flash",
                messages=(
                    ModelMessage(role="user", content="Look it up"),
                    ModelMessage(
                        role="assistant", content="", tool_calls=first.tool_calls
                    ),
                    ModelMessage(
                        role="tool",
                        name="lookup_policy",
                        tool_call_id="call-7",
                        content='{"allowed":true}',
                    ),
                ),
            )
        )
    )

    function_part = models.calls[0]["contents"][1].parts[0]
    assert function_part.thought_signature == signature


def test_gemini_3_rejects_tool_history_without_signature_before_provider_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, models = make_provider(
        monkeypatch,
        response(parts=[SimpleNamespace(text="unused", function_call=None)]),
    )
    request = ModelRequest(
        model="gemini-3.8-flash",
        messages=(
            ModelMessage(role="user", content="Look it up"),
            ModelMessage(
                role="assistant",
                content="",
                tool_calls=(
                    ModelToolCall(
                        call_id="call-7",
                        name="lookup_policy",
                        arguments={"region": "west"},
                    ),
                ),
            ),
        ),
    )

    with pytest.raises(ProviderCapabilityError, match="thought signatures"):
        asyncio.run(provider.generate(request))

    assert models.calls == []


def test_gemini_3_rejects_function_call_response_without_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, models = make_provider(
        monkeypatch,
        response(
            parts=[
                SimpleNamespace(
                    text=None,
                    function_call=SimpleNamespace(
                        name="lookup_policy", args={"region": "west"}, id="call-7"
                    ),
                    thought_signature=None,
                )
            ]
        ),
    )

    with pytest.raises(MalformedModelResponseError):
        asyncio.run(
            provider.generate(
                ModelRequest(
                    model="gemini-3.8-flash",
                    messages=(ModelMessage(role="user", content="Look it up"),),
                )
            )
        )

    assert len(models.calls) == 1


def test_gemini_3_parallel_function_calls_need_signature_on_first_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signature = "b3BhcXVlLWdlbWluaS1jb250aW51YXRpb24tc2lnbmF0dXJl"
    provider, _ = make_provider(
        monkeypatch,
        response(
            parts=[
                SimpleNamespace(
                    text=None,
                    function_call=SimpleNamespace(name="first", args={}, id="call-1"),
                    thought_signature=base64.b64decode(signature),
                ),
                SimpleNamespace(
                    text=None,
                    function_call=SimpleNamespace(name="second", args={}, id="call-2"),
                    thought_signature=None,
                ),
            ]
        ),
    )

    result = asyncio.run(
        provider.generate(
            ModelRequest(
                model="gemini-3.8-flash",
                messages=(ModelMessage(role="user", content="Do both"),),
            )
        )
    )

    assert len(result.tool_calls) == 2
    assert result.tool_calls[0].provider_metadata == {
        "gemini_thought_signature": signature
    }
    assert result.tool_calls[1].provider_metadata == {}


@pytest.mark.parametrize("parameter", ["temperature", "top_p"])
def test_gemini_3_rejects_unsupported_sampling_parameters_before_network(
    monkeypatch: pytest.MonkeyPatch, parameter: str
) -> None:
    provider, models = make_provider(
        monkeypatch,
        response(parts=[SimpleNamespace(text="unused", function_call=None)]),
    )
    values = {parameter: 0.0 if parameter == "temperature" else 0.9}
    request = ModelRequest(
        model="gemini-3.8-flash",
        messages=(ModelMessage(role="user", content="Say hello."),),
        parameters=GenerationParameters(**values),
    )

    with pytest.raises(ProviderCapabilityError):
        asyncio.run(provider.generate(request))
    assert models.calls == []


def test_gemini_structured_json_configuration_is_forwarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, models = make_provider(
        monkeypatch,
        response(parts=[SimpleNamespace(text='{"answer":"yes"}', function_call=None)]),
    )
    request = ModelRequest(
        model="gemini-test-model",
        messages=(ModelMessage(role="user", content="Return JSON"),),
        parameters=GenerationParameters(seed=42),
        response_format=StructuredOutputSpec(
            type="json_schema",
            name="answer",
            schema={
                "type": "object",
                "properties": {"answer": {"type": "string"}},
                "required": ["answer"],
                "additionalProperties": False,
            },
            strict=True,
        ),
    )

    asyncio.run(provider.generate(request))

    config = models.calls[0]["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema["properties"]["answer"]["type"] == "string"
    assert config.seed == 42


def test_gemini_json_object_response_format_is_forwarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, models = make_provider(
        monkeypatch,
        response(parts=[SimpleNamespace(text='{"ok":true}', function_call=None)]),
    )
    request = ModelRequest(
        model="gemini-test-model",
        messages=(ModelMessage(role="user", content="Return JSON"),),
        response_format=StructuredOutputSpec(type="json_object"),
    )

    asyncio.run(provider.generate(request))

    config = models.calls[0]["config"]
    assert config.response_mime_type == "application/json"
    assert not hasattr(config, "response_json_schema")


def test_gemini_rejects_combined_tool_and_json_modes_before_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, models = make_provider(
        monkeypatch,
        response(parts=[SimpleNamespace(text="unused", function_call=None)]),
    )
    request = ModelRequest(
        model="gemini-test-model",
        messages=(ModelMessage(role="user", content="Do both"),),
        tools=(ModelToolDefinition(name="lookup", parameters={"type": "object"}),),
        response_format=StructuredOutputSpec(type="json_object"),
    )

    with pytest.raises(ProviderCapabilityError, match="combining"):
        asyncio.run(provider.generate(request))

    assert models.calls == []


def test_gemini_missing_usage_is_not_fabricated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, _ = make_provider(
        monkeypatch,
        response(parts=[SimpleNamespace(text="ok", function_call=None)], usage=None),
    )

    result = asyncio.run(
        provider.generate(
            ModelRequest(
                model="gemini-test-model",
                messages=(ModelMessage(role="user", content="Hello"),),
            )
        )
    )

    assert result.usage is None


def test_gemini_returns_safety_block_as_explicit_non_success_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = response(
        parts=None,
        finish_reason="SAFETY",
        prompt_feedback=SimpleNamespace(block_reason="SAFETY"),
    )
    provider, _ = make_provider(monkeypatch, raw)

    result = asyncio.run(
        provider.generate(
            ModelRequest(
                model="gemini-test-model",
                messages=(ModelMessage(role="user", content="Blocked prompt"),),
            )
        )
    )

    assert result.content == ""
    assert result.safety_blocked is True
    assert result.finish_reason == "SAFETY"
    assert "Blocked prompt" not in str(result.provider_metadata)


def test_gemini_malformed_function_arguments_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, _ = make_provider(
        monkeypatch,
        response(
            parts=[
                SimpleNamespace(
                    text=None,
                    function_call=SimpleNamespace(
                        name="lookup", args=["not", "an", "object"], id="call-1"
                    ),
                )
            ]
        ),
    )

    with pytest.raises(MalformedModelResponseError):
        asyncio.run(
            provider.generate(
                ModelRequest(
                    model="gemini-test-model",
                    messages=(ModelMessage(role="user", content="Call lookup"),),
                )
            )
        )


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (FakeGoogleError(401), ProviderAuthenticationError),
        (FakeGoogleError(404), ProviderModelNotFoundError),
        (FakeGoogleError(429), ProviderRateLimitError),
        (TimeoutError("private detail"), ProviderTimeoutError),
    ],
)
def test_gemini_provider_errors_are_classified_without_details(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected: type[Exception],
) -> None:
    provider, _ = make_provider(monkeypatch, error)

    with pytest.raises(expected) as caught:
        asyncio.run(
            provider.generate(
                ModelRequest(
                    model="gemini-test-model",
                    messages=(ModelMessage(role="user", content="Hello"),),
                )
            )
        )

    assert "secret provider detail" not in str(caught.value)
    assert "private detail" not in str(caught.value)


def test_gemini_propagates_cancellation_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sdk(monkeypatch)

    class BlockingModels:
        calls = 0

        async def generate_content(self, **_: object) -> object:
            self.calls += 1
            raise asyncio.CancelledError

    models = BlockingModels()
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    provider = GeminiProvider(client=client, max_retries=3)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            provider.generate(
                ModelRequest(
                    model="gemini-test-model",
                    messages=(ModelMessage(role="user", content="Hello"),),
                )
            )
        )
    assert models.calls == 1


def test_gemini_missing_sdk_is_reported_as_optional_dependency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.managed.gemini as gemini

    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(
        gemini.importlib,
        "import_module",
        lambda _: (_ for _ in ()).throw(ImportError()),
    )
    provider = GeminiProvider()

    with pytest.raises(OptionalProviderDependencyError, match=r"agentrix\[gemini\]"):
        asyncio.run(
            provider.generate(
                ModelRequest(
                    model="gemini-test-model",
                    messages=(ModelMessage(role="user", content="Hello"),),
                )
            )
        )


def test_gemini_requires_key_only_when_creating_its_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sdk(monkeypatch)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    provider = GeminiProvider()

    with pytest.raises(ProviderConfigurationError, match="GEMINI_API_KEY"):
        asyncio.run(
            provider.generate(
                ModelRequest(
                    model="gemini-test-model",
                    messages=(ModelMessage(role="user", content="Hello"),),
                )
            )
        )


def test_gemini_reads_only_configured_key_and_keeps_it_out_of_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = fake_sdk(monkeypatch)
    monkeypatch.setenv("AGENTRIX_GEMINI_TEST_KEY", "secret-test-key")
    raw = response(parts=[SimpleNamespace(text="ok", function_call=None)])
    models = FakeModels(raw)

    class Client:
        def __init__(self, *, api_key: str, http_options: object) -> None:
            self.api_key = api_key
            self.http_options = http_options
            self.aio = SimpleNamespace(models=models)

    sdk.Client = Client
    provider = GeminiProvider(api_key_env="AGENTRIX_GEMINI_TEST_KEY")

    result = asyncio.run(
        provider.generate(
            ModelRequest(
                model="gemini-test-model",
                messages=(ModelMessage(role="user", content="Hello"),),
            )
        )
    )

    assert provider._client.api_key == "secret-test-key"
    assert provider._client.http_options.timeout == 30_000
    assert (
        provider._client.http_options.base_url
        == "https://generativelanguage.googleapis.com"
    )
    assert provider._client.http_options.api_version == "v1beta"
    assert provider._client.http_options.retry_options.attempts == 1
    assert "secret-test-key" not in repr(models.calls)
    assert result.content == "ok"


def test_gemini_retries_only_with_the_explicit_bounded_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sdk(monkeypatch)
    import agentrix.managed.gemini as gemini

    async def immediate_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(gemini.asyncio, "sleep", immediate_sleep)

    class RateLimitOnce:
        calls = 0

        async def generate_content(self, **_: object) -> object:
            self.calls += 1
            if self.calls == 1:
                raise FakeGoogleError(429)
            return response(parts=[SimpleNamespace(text="ok", function_call=None)])

    models = RateLimitOnce()
    provider = GeminiProvider(
        client=SimpleNamespace(aio=SimpleNamespace(models=models)), max_retries=1
    )

    result = asyncio.run(
        provider.generate(
            ModelRequest(
                model="gemini-test-model",
                messages=(ModelMessage(role="user", content="Hello"),),
            )
        )
    )

    assert result.content == "ok"
    assert models.calls == 2
