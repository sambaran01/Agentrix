from __future__ import annotations

import asyncio
import io
import json
import selectors
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from agentrix.managed.bedrock import (
    BedrockModelCapabilities,
    BedrockProvider,
    _cached_known_model_capabilities,
    _known_model_capabilities,
    bedrock_model_capabilities,
)
from agentrix.managed.errors import (
    MalformedModelResponseError,
    ModelProviderError,
    OptionalProviderDependencyError,
    ProviderAuthenticationError,
    ProviderCapabilityError,
    ProviderConnectionError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelToolCall,
    ModelToolDefinition,
    StructuredOutputSpec,
    TokenUsage,
)
from agentrix.managed.providers import provider_capabilities


def request(
    *,
    model: str = "amazon.nova-micro-v1:0",
    messages: tuple[ModelMessage, ...] | None = None,
    tools: tuple[ModelToolDefinition, ...] = (),
    response_format: StructuredOutputSpec | None = None,
    parameters: GenerationParameters | None = None,
) -> ModelRequest:
    return ModelRequest(
        model=model,
        messages=messages or (ModelMessage(role="user", content="Say hello."),),
        tools=tools,
        response_format=response_format,
        parameters=parameters or GenerationParameters(),
    )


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


class FakeBody(io.BytesIO):
    def close(self) -> None:
        super().close()


class FakeRuntimeClient:
    def __init__(self, response: object | Exception) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, object]]] = []

    def converse(self, **kwargs: object) -> object:
        self.calls.append(("converse", kwargs))
        return self._response()

    def converse_stream(self, **kwargs: object) -> object:
        self.calls.append(("converse_stream", kwargs))
        return self._response()

    def invoke_model(self, **kwargs: object) -> object:
        self.calls.append(("invoke_model", kwargs))
        return self._response()

    def _response(self) -> object:
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeControlClient:
    def __init__(self, response: object | Exception) -> None:
        self.response = response
        self.calls: list[dict[str, object]] = []

    def get_foundation_model_availability(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    def get_inference_profile(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def converse_response(
    content: list[dict[str, object]] | None = None,
    *,
    stop_reason: str = "end_turn",
    usage: dict[str, object] | None = None,
    request_id: str = "request-123",
) -> dict[str, object]:
    return {
        "output": {
            "message": {
                "role": "assistant",
                "content": content or [{"text": "Hello."}],
            }
        },
        "stopReason": stop_reason,
        "usage": usage or {"inputTokens": 4, "outputTokens": 2, "totalTokens": 6},
        "ResponseMetadata": {"RequestId": request_id},
    }


def test_converse_normalizes_text_usage_and_request_metadata() -> None:
    client = FakeRuntimeClient(converse_response())
    provider = BedrockProvider(client=client, region_name="us-east-1")

    result = _run(provider.generate(request()))

    assert result.content == "Hello."
    assert result.provider_request_id == "request-123"
    assert result.provider_model_id is None
    assert result.finish_reason == "end_turn"
    assert result.usage == TokenUsage(input_tokens=4, output_tokens=2, total_tokens=6)
    assert client.calls[0][0] == "converse"
    assert client.calls[0][1]["modelId"] == "amazon.nova-micro-v1:0"


def test_converse_maps_system_messages_tools_history_and_tool_results() -> None:
    tool = ModelToolDefinition(
        name="lookup", description="Lookup an item", parameters={"type": "object"}
    )
    prior_call = ModelToolCall(
        call_id="tool-use-1", name="lookup", arguments={"key": "x"}
    )
    query = request(
        messages=(
            ModelMessage(role="system", content="Be concise."),
            ModelMessage(role="user", content="Find x."),
            ModelMessage(role="assistant", content="", tool_calls=(prior_call,)),
            ModelMessage(
                role="tool", tool_call_id="tool-use-1", content='{"value": 1}'
            ),
        ),
        tools=(tool,),
    )
    client = FakeRuntimeClient(converse_response())

    _run(BedrockProvider(client=client).generate(query))

    payload = client.calls[0][1]
    assert payload["system"] == [{"text": "Be concise."}]
    assert payload["messages"] == [
        {"role": "user", "content": [{"text": "Find x."}]},
        {
            "role": "assistant",
            "content": [
                {
                    "toolUse": {
                        "toolUseId": "tool-use-1",
                        "name": "lookup",
                        "input": {"key": "x"},
                    }
                }
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "toolResult": {
                        "toolUseId": "tool-use-1",
                        "content": [{"text": '{"value": 1}'}],
                        "status": "success",
                    }
                }
            ],
        },
    ]
    assert payload["toolConfig"] == {
        "tools": [
            {
                "toolSpec": {
                    "name": "lookup",
                    "description": "Lookup an item",
                    "inputSchema": {"json": {"type": "object"}},
                }
            }
        ]
    }


def test_converse_maps_tool_use_response_without_inventing_call_id() -> None:
    tool = ModelToolDefinition(name="lookup", parameters={"type": "object"})
    response = converse_response(
        [{"toolUse": {"toolUseId": "call-2", "name": "lookup", "input": {"q": "x"}}}],
        stop_reason="tool_use",
    )
    client = FakeRuntimeClient(response)

    result = _run(BedrockProvider(client=client).generate(request(tools=(tool,))))

    assert result.tool_calls == (
        ModelToolCall(call_id="call-2", name="lookup", arguments={"q": "x"}),
    )
    assert result.finish_reason == "tool_use"


def test_converse_maps_json_schema_and_sampling_parameters() -> None:
    query = request(
        response_format=StructuredOutputSpec(
            type="json_schema",
            name="answer",
            schema={"type": "object", "required": ["answer"]},
        ),
        parameters=GenerationParameters(
            max_tokens=20, temperature=0.2, top_p=0.8, stop=("END",)
        ),
    )
    client = FakeRuntimeClient(converse_response())

    _run(
        BedrockProvider(
            client=client,
            model_capabilities={
                "amazon.nova-micro-v1:0": BedrockModelCapabilities(
                    api="converse", structured_outputs=True
                )
            },
        ).generate(query)
    )

    payload = client.calls[0][1]
    assert payload["inferenceConfig"] == {
        "maxTokens": 20,
        "temperature": 0.2,
        "topP": 0.8,
        "stopSequences": ["END"],
    }
    schema = payload["outputConfig"]["textFormat"]["structure"]["jsonSchema"]
    assert schema["name"] == "answer"
    assert json.loads(schema["schema"]) == {"type": "object", "required": ["answer"]}


@pytest.mark.parametrize(
    "content",
    [
        None,
        [],
        [{"text": 5}],
        [{"toolUse": {"toolUseId": "x", "name": "t", "input": []}}],
    ],
)
def test_malformed_converse_output_fails_closed(content: Any) -> None:
    raw = converse_response()
    raw["output"]["message"]["content"] = content
    client = FakeRuntimeClient(raw)

    with pytest.raises(MalformedModelResponseError):
        _run(BedrockProvider(client=client).generate(request()))


def test_invoke_model_uses_explicit_titan_text_schema() -> None:
    response = {
        "body": FakeBody(
            json.dumps(
                {
                    "inputTextTokenCount": 7,
                    "results": [{"outputText": "Hello.", "completionReason": "FINISH"}],
                }
            ).encode()
        ),
        "ResponseMetadata": {"RequestId": "invoke-1"},
    }
    client = FakeRuntimeClient(response)
    profile = BedrockModelCapabilities(api="invoke", invoke_family="amazon_titan_text")
    query = request(
        model="amazon.titan-text-express-v1",
        messages=(
            ModelMessage(role="system", content="Be concise."),
            ModelMessage(role="user", content="Say hello."),
        ),
        parameters=GenerationParameters(max_tokens=12, temperature=0.3),
    )

    result = _run(
        BedrockProvider(
            client=client,
            model_capabilities={"amazon.titan-text-express-v1": profile},
        ).generate(query)
    )

    assert result.content == "Hello."
    assert result.provider_request_id == "invoke-1"
    assert result.usage is None  # Titan response has no provider-reported total.
    method, payload = client.calls[0]
    assert method == "invoke_model"
    assert payload["contentType"] == "application/json"
    body = json.loads(payload["body"])
    assert body == {
        "inputText": "System: Be concise.\nUser: Say hello.\nAssistant:",
        "textGenerationConfig": {"maxTokenCount": 12, "temperature": 0.3},
    }


def test_invoke_model_supports_explicit_anthropic_messages_family() -> None:
    response_body = {
        "id": "msg-1",
        "model": "anthropic.claude-example-v1",
        "content": [
            {"type": "text", "text": "Looking that up."},
            {"type": "tool_use", "id": "tool-2", "name": "lookup", "input": {"q": "x"}},
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 9, "output_tokens": 4},
    }
    client = FakeRuntimeClient(
        {
            "body": FakeBody(json.dumps(response_body).encode()),
            "ResponseMetadata": {"RequestId": "anthropic-invoke-rid"},
        }
    )
    tool = ModelToolDefinition(name="lookup", parameters={"type": "object"})
    prior_call = ModelToolCall(call_id="tool-1", name="lookup", arguments={"q": "x"})
    query = request(
        model="anthropic.claude-example-v1",
        messages=(
            ModelMessage(role="system", content="Be helpful."),
            ModelMessage(role="user", content="Find x."),
            ModelMessage(role="assistant", content="", tool_calls=(prior_call,)),
            ModelMessage(role="tool", tool_call_id="tool-1", content="found"),
        ),
        tools=(tool,),
    )
    profile = BedrockModelCapabilities(
        api="invoke", tool_calls=True, invoke_family="anthropic_messages"
    )

    result = _run(
        BedrockProvider(
            client=client,
            model_capabilities={"anthropic.claude-example-v1": profile},
        ).generate(query)
    )

    assert result.content == "Looking that up."
    assert result.tool_calls == (
        ModelToolCall(call_id="tool-2", name="lookup", arguments={"q": "x"}),
    )
    assert result.usage is None  # Anthropic Invoke response omits a provider total.
    assert result.provider_request_id == "anthropic-invoke-rid"
    body = json.loads(client.calls[0][1]["body"])
    assert body["anthropic_version"] == "bedrock-2023-05-31"
    assert body["system"] == "Be helpful."
    assert body["messages"][-1]["content"][0]["tool_use_id"] == "tool-1"


def test_unknown_model_and_unsupported_capability_are_rejected_before_call() -> None:
    client = FakeRuntimeClient(converse_response())
    provider = BedrockProvider(client=client)

    with pytest.raises(ProviderCapabilityError, match="model-specific"):
        _run(provider.generate(request(model="private.custom-model")))

    with pytest.raises(ProviderCapabilityError, match="structured outputs"):
        _run(
            provider.generate(
                request(response_format=StructuredOutputSpec(type="json_object"))
            )
        )
    assert client.calls == []


def test_invocation_failure_does_not_fallback_to_another_api() -> None:
    class UnsupportedOperation(Exception):
        pass

    client = FakeRuntimeClient(UnsupportedOperation("unsupported API"))

    with pytest.raises(ModelProviderError):
        _run(BedrockProvider(client=client).generate(request()))

    assert [method for method, _ in client.calls] == ["converse"]


def test_bedrock_error_codes_are_sanitized_and_classified() -> None:
    cases = (
        ("AccessDeniedException", 403, ProviderAuthenticationError),
        ("ThrottlingException", 429, ProviderRateLimitError),
        ("ResourceNotFoundException", 404, ProviderModelNotFoundError),
        ("ModelTimeoutException", 408, ProviderTimeoutError),
        ("ServiceUnavailableException", 503, ProviderConnectionError),
    )
    for code, status, error_type in cases:

        class ClientError(Exception):
            response = {
                "Error": {"Code": code, "Message": "secret provider response"},
                "ResponseMetadata": {"HTTPStatusCode": status, "RequestId": "aws-rid"},
            }

        with pytest.raises(error_type) as caught:
            _run(
                BedrockProvider(
                    client=FakeRuntimeClient(ClientError("secret"))
                ).generate(request())
            )
        assert "secret" not in str(caught.value)
        if code != "ResourceNotFoundException":
            assert caught.value.provider_request_id == "aws-rid"


def test_rate_limit_retries_are_explicitly_bounded() -> None:
    class ThrottledThenOk:
        def __init__(self) -> None:
            self.calls = 0

        def converse(self, **_: object) -> object:
            self.calls += 1
            if self.calls == 1:
                error = RuntimeError("sensitive throttle text")
                error.response = {
                    "Error": {"Code": "ThrottlingException"},
                    "ResponseMetadata": {"HTTPStatusCode": 429},
                }
                raise error
            return converse_response()

    client = ThrottledThenOk()
    result = _run(BedrockProvider(client=client, max_retries=1).generate(request()))

    assert result.content == "Hello."
    assert client.calls == 2


def test_timeout_does_not_block_event_loop_and_cancellation_propagates() -> None:
    entered = threading.Event()
    release = threading.Event()

    class BlockingClient:
        def converse(self, **_: object) -> object:
            entered.set()
            release.wait(timeout=2)
            return converse_response()

    async def check() -> None:
        provider = BedrockProvider(client=BlockingClient(), timeout_seconds=0.1)
        pending = asyncio.create_task(provider.generate(request()))
        while not entered.is_set():
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        with pytest.raises(ProviderTimeoutError):
            await pending

        entered.clear()
        cancelled = asyncio.create_task(provider.generate(request()))
        while not entered.is_set():
            await asyncio.sleep(0)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled

    try:
        _run(check())
    finally:
        release.set()


def test_converse_stream_normalizes_text_tool_deltas_and_usage() -> None:
    events = [
        {"messageStart": {"role": "assistant"}},
        {
            "contentBlockStart": {
                "contentBlockIndex": 1,
                "start": {"toolUse": {"toolUseId": "tool-1", "name": "lookup"}},
            }
        },
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Hi"}}},
        {
            "contentBlockDelta": {
                "contentBlockIndex": 1,
                "delta": {"toolUse": {"input": '{"q":'}},
            }
        },
        {"messageStop": {"stopReason": "tool_use"}},
        {
            "metadata": {
                "usage": {"inputTokens": 3, "outputTokens": 1, "totalTokens": 4}
            }
        },
    ]
    client = FakeRuntimeClient({"stream": iter(events)})
    profile = BedrockModelCapabilities(api="converse", streaming=True, tool_calls=True)

    async def collect() -> list[object]:
        provider = BedrockProvider(
            client=client,
            model_capabilities={"amazon.nova-micro-v1:0": profile},
        )
        return [event async for event in provider.stream(request())]

    result = _run(collect())

    assert [event.kind for event in result] == [
        "tool_use_start",
        "text_delta",
        "tool_use_delta",
        "message_stop",
        "metadata",
    ]
    assert result[0].tool_call_id == "tool-1"
    assert result[1].text == "Hi"
    assert result[2].arguments_delta == '{"q":'
    assert result[-2].stop_reason == "tool_use"
    assert result[-1].usage == TokenUsage(
        input_tokens=3, output_tokens=1, total_tokens=4
    )
    assert [method for method, _ in client.calls] == ["converse_stream"]


def test_streaming_is_rejected_for_models_without_explicit_stream_support() -> None:
    client = FakeRuntimeClient({"stream": iter([])})
    provider = BedrockProvider(
        client=client,
        model_capabilities={
            "private.model": BedrockModelCapabilities(api="converse", streaming=False)
        },
    )

    with pytest.raises(ProviderCapabilityError, match="streaming"):
        _run(_collect_stream(provider, request(model="private.model")))
    assert client.calls == []


def test_stream_cancellation_closes_the_event_stream() -> None:
    started = threading.Event()
    closed = threading.Event()

    class BlockingEvents:
        def __iter__(self) -> BlockingEvents:
            return self

        def __next__(self) -> object:
            started.set()
            closed.wait(timeout=2)
            raise StopIteration

        def close(self) -> None:
            closed.set()

    client = FakeRuntimeClient({"stream": BlockingEvents()})
    provider = BedrockProvider(
        client=client,
        model_capabilities={
            "amazon.nova-micro-v1:0": BedrockModelCapabilities(
                api="converse", streaming=True
            )
        },
    )

    async def check() -> None:
        async def consume() -> None:
            async for _ in provider.stream(request()):
                pass

        task = asyncio.create_task(consume())
        while not started.is_set():
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _run(check())
    assert closed.is_set()


async def _collect_stream(
    provider: BedrockProvider, query: ModelRequest
) -> list[object]:
    return [event async for event in provider.stream(query)]


def test_model_availability_is_explicit_and_reports_all_aws_signals() -> None:
    control = FakeControlClient(
        {
            "modelId": "amazon.nova-micro-v1:0",
            "regionAvailability": "AVAILABLE",
            "entitlementAvailability": "AVAILABLE",
            "authorizationStatus": "AUTHORIZED",
            "agreementAvailability": {"status": "AVAILABLE"},
        }
    )
    provider = BedrockProvider(control_client=control, region_name="us-east-1")
    assert control.calls == []

    result = _run(provider.check_model_availability("amazon.nova-micro-v1:0"))

    assert control.calls == [{"modelId": "amazon.nova-micro-v1:0"}]
    assert result.region_available is True
    assert result.entitlement_available is True
    assert result.authorized is True
    assert result.agreement_status == "AVAILABLE"


def test_inference_profile_probe_reports_status_without_overclaiming_entitlement() -> (
    None
):
    control = FakeControlClient(
        {
            "inferenceProfileId": "us.amazon.nova-micro-v1:0",
            "status": "ACTIVE",
            "type": "SYSTEM_DEFINED",
            "models": [{"modelArn": "arn:aws:bedrock:us-east-1::foundation-model/x"}],
        }
    )
    provider = BedrockProvider(control_client=control, region_name="us-east-1")

    result = _run(provider.check_model_availability("us.amazon.nova-micro-v1:0"))

    assert control.calls == [
        {"inferenceProfileIdentifier": "us.amazon.nova-micro-v1:0"}
    ]
    assert result.profile_status == "ACTIVE"
    assert result.region_available is None
    assert result.entitlement_available is None
    assert result.authorized is None


def test_boto3_import_is_lazy_and_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = BedrockProvider()
    assert not provider_capabilities(provider, "private.custom").tool_calls

    def fail_import(name: str) -> object:
        if name == "boto3" or name.startswith("botocore"):
            raise ImportError
        raise AssertionError(name)

    monkeypatch.setattr("agentrix.managed.bedrock.importlib.import_module", fail_import)

    with pytest.raises(OptionalProviderDependencyError, match=r"agentrix\[bedrock\]"):
        _run(provider.generate(request()))


def test_boto3_clients_ignore_ambient_endpoint_url_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.managed.bedrock as module

    captured: dict[str, object] = {}

    class FakeConfig:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

    class FakeSession:
        def __init__(self, **kwargs: object) -> None:
            pass

        def client(self, service_name: str, **kwargs: object) -> object:
            captured[service_name] = kwargs
            return object()

    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://untrusted.invalid")
    monkeypatch.setenv(
        "AWS_ENDPOINT_URL_BEDROCK_RUNTIME", "http://also-untrusted.invalid"
    )
    monkeypatch.setattr(
        module.importlib,
        "import_module",
        lambda name: (
            SimpleNamespace(Session=FakeSession)
            if name == "boto3"
            else SimpleNamespace(Config=FakeConfig)
        ),
    )

    provider = BedrockProvider(region_name="us-west-2")
    provider._build_client("bedrock-runtime")
    provider._build_client("bedrock")

    assert set(captured) == {"bedrock-runtime", "bedrock"}
    for client in captured.values():
        config = client["config"]  # type: ignore[index]
        assert config.kwargs["ignore_configured_endpoint_urls"] is True


def test_capability_discovery_and_inference_profile_metadata_are_non_networked() -> (
    None
):
    provider = BedrockProvider(
        model_capabilities={
            "us.amazon.nova-micro-v1:0": BedrockModelCapabilities(
                api="converse", streaming=True, tool_calls=True
            )
        }
    )

    assert provider.api_for_model("us.amazon.nova-micro-v1:0") == "converse"
    assert (
        provider.api_for_model("us.amazon.nova-micro-v1:0", streaming=True)
        == "converse_stream"
    )
    assert provider.api_for_model("unknown.model") is None
    assert provider.is_inference_profile("us.amazon.nova-micro-v1:0") is True
    assert provider.is_inference_profile("amazon.nova-micro-v1:0") is False
    assert provider.configured_invocation_strategies == {
        "us.amazon.nova-micro-v1:0": "converse"
    }


def test_builtin_capability_catalog_avoids_nonconverse_multimodal_false_positives() -> (
    None
):
    assert bedrock_model_capabilities("amazon.nova-micro-v1:0") is not None
    assert bedrock_model_capabilities("cohere.command-r-v1:0") is not None
    assert bedrock_model_capabilities("amazon.nova-canvas-v1:0") is None
    assert bedrock_model_capabilities("anthropic.claude-mythos-5-v1:0") is None


@pytest.mark.parametrize(
    "model_id,expected_api",
    [
        ("amazon.nova-micro-v1:0", "converse"),
        ("us.amazon.nova-micro-v1:0", "converse"),
        ("eu.anthropic.claude-3-sonnet-20240229-v1:0", "converse"),
        ("apac.amazon.nova-lite-v1:0", "converse"),
        ("global.amazon.nova-pro-v1:0", "converse"),
        (
            "arn:aws:bedrock:us-east-1::foundation-model/amazon.nova-micro-v1:0",
            "converse",
        ),
        (
            "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.amazon.nova-micro-v1:0",
            "converse",
        ),
        (
            "arn:aws:bedrock:us-east-1::inference-profile/us.amazon.nova-micro-v1:0",
            "converse",
        ),
        ("amazon.titan-text-express-v1", "invoke"),
    ],
)
def test_builtin_capability_catalog_accepts_supported_identifier_forms(
    model_id: str, expected_api: str
) -> None:
    profile = bedrock_model_capabilities(model_id)

    assert profile is not None
    assert profile.api == expected_api


@pytest.mark.parametrize(
    "model_id",
    [
        "private.amazon.nova-pro-evil",
        "private.anthropic.claude-3-sonnet-20240229-v1:0",
        "custom.us.amazon.nova-micro-v1:0",
        "fake/amazon.nova-micro-v1:0",
        "arn:aws:s3:us-east-1:123456789012:inference-profile/us.amazon.nova-micro-v1:0",
        "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/my-amazon.nova-micro-v1:0",
        "arn:aws:bedrock:us-east-1:123456789012:provisioned-model/amazon.nova-micro-v1:0",
        "arn:aws:bedrock:us-east-1::foundation-model/private.amazon.nova-micro-v1:0",
        "arn:aws:bedrock:us-east-1::foundation-model/us.amazon.nova-micro-v1:0",
    ],
)
def test_builtin_capability_catalog_rejects_custom_lookalikes(model_id: str) -> None:
    client = FakeRuntimeClient(converse_response())
    provider = BedrockProvider(client=client)

    assert bedrock_model_capabilities(model_id) is None
    assert provider.api_for_model(model_id) is None
    with pytest.raises(ProviderCapabilityError):
        _run(provider.generate(request(model=model_id)))
    assert client.calls == []


def test_custom_model_still_accepts_an_exact_explicit_descriptor() -> None:
    model_id = "private.amazon.nova-pro-evil"
    declared = BedrockModelCapabilities(api="converse", streaming=False)
    provider = BedrockProvider(model_capabilities={model_id: declared})

    assert provider._resolve_profile(model_id, fail_closed=True) is declared


def test_builtin_capability_resolution_is_cached_with_a_fixed_bound() -> None:
    model_id = "amazon.nova-micro-v1:0"
    first = _known_model_capabilities(model_id)
    assert first is not None
    assert _known_model_capabilities(model_id) is first

    for index in range(300):
        _known_model_capabilities(f"private.unknown-{index}")
    cache_info = _cached_known_model_capabilities.cache_info()
    assert cache_info.maxsize == 256
    assert cache_info.currsize <= 256

    entries_before_invalid_input = cache_info.currsize
    assert _known_model_capabilities("x" * 257) is None
    assert (
        _cached_known_model_capabilities.cache_info().currsize
        == entries_before_invalid_input
    )


def test_cached_builtin_capabilities_do_not_override_instance_descriptors() -> None:
    override = BedrockModelCapabilities(api="converse", streaming=False)
    provider = BedrockProvider(model_capabilities={"amazon.nova-micro-v1:0": override})

    assert (
        provider._resolve_profile("amazon.nova-micro-v1:0", fail_closed=True)
        is override
    )


def test_credential_presence_is_local_tristate_and_never_reads_key_value(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    monkeypatch.delenv("AWS_WEB_IDENTITY_TOKEN_FILE", raising=False)
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", raising=False)
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_FULL_URI", raising=False)
    monkeypatch.setenv(
        "AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "empty-credentials")
    )
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "empty-config"))
    provider = BedrockProvider()

    assert provider.credentials_configured is None
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "never-print-this")
    assert provider.credentials_configured is False
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "also-never-print-this")
    assert provider.credentials_configured is True


def test_constructor_rejects_unbounded_retry_timeout_and_unknown_invoke_family() -> (
    None
):
    with pytest.raises(ValueError):
        BedrockProvider(timeout_seconds=float("inf"))
    with pytest.raises(ValueError):
        BedrockProvider(max_retries=6)
    with pytest.raises(ValueError):
        BedrockModelCapabilities(api="invoke", invoke_family="unknown")  # type: ignore[arg-type]
