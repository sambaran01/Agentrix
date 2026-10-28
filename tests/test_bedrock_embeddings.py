from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agentrix.integrations.bedrock_embeddings import (
    BedrockEmbeddingDependencyError,
    BedrockEmbeddings,
)
from agentrix.rag.embeddings import (
    EmbeddingContractError,
    EmbeddingProviderError,
)


def dimensions(value: float, count: int = 1024) -> list[float]:
    return [value] * count


class Body:
    def __init__(self, value: object) -> None:
        self.value = value
        self.position = 0

    def read(self, amount: int = -1) -> bytes:
        payload = json.dumps(self.value).encode()
        start = self.position
        end = len(payload) if amount < 0 else min(len(payload), start + amount)
        self.position = end
        return payload[start:end]

    def close(self) -> None:
        pass


class FakeBedrockRuntime:
    def __init__(self, *results: object | Exception) -> None:
        self.results = list(results)
        self.calls: list[dict[str, object]] = []

    def invoke_model(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(kwargs)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return {"body": Body(result)}


def adapter(
    client: FakeBedrockRuntime,
    *,
    model_id: str = "amazon.titan-embed-text-v2:0",
    dimension: int = 1024,
    **kwargs: object,
) -> BedrockEmbeddings:
    return BedrockEmbeddings(
        model_id=model_id, dimension=dimension, client=client, **kwargs
    )


def test_titan_v2_profile_and_request_are_explicit() -> None:
    client = FakeBedrockRuntime({"embedding": dimensions(0.25)})
    provider = BedrockEmbeddings(client=client)

    vector = provider.embed_query("known document")

    assert len(vector) == 1024 and vector[0] == 0.25
    assert provider.profile.provider == "bedrock"
    assert provider.profile.model_id == "amazon.titan-embed-text-v2:0"
    assert provider.profile.dimension == 1024
    assert provider.dimension == 1024
    assert provider.region_name is None
    call = client.calls[0]
    assert call["modelId"] == "amazon.titan-embed-text-v2:0"
    assert call["contentType"] == "application/json"
    assert call["accept"] == "application/json"
    assert json.loads(call["body"]) == {
        "inputText": "known document",
        "dimensions": 1024,
        "normalize": True,
    }


def test_document_batch_uses_single_input_api_without_reordering() -> None:
    client = FakeBedrockRuntime(
        {"embedding": dimensions(0.1)},
        {"embedding": dimensions(0.2)},
        {"embedding": dimensions(0.3)},
    )
    provider = adapter(client)

    vectors = provider.embed_documents(["first", "second", "third"])

    assert [vector[0] for vector in vectors] == [0.1, 0.2, 0.3]
    assert [json.loads(call["body"])["inputText"] for call in client.calls] == [
        "first",
        "second",
        "third",
    ]


@pytest.mark.parametrize("dimension", [256, 512, 1024])
def test_titan_v2_supported_dimensions_are_requested(dimension: int) -> None:
    client = FakeBedrockRuntime({"embedding": dimensions(0.5, dimension)})
    provider = adapter(client, dimension=dimension)

    assert len(provider.embed_query("text")) == dimension
    assert json.loads(client.calls[0]["body"])["dimensions"] == dimension


@pytest.mark.parametrize("dimension", [0, 128, 1536, True])
def test_titan_v2_rejects_unsupported_dimensions(dimension: int) -> None:
    with pytest.raises(EmbeddingContractError, match="256, 512, or 1024"):
        BedrockEmbeddings(dimension=dimension, client=FakeBedrockRuntime())


@pytest.mark.parametrize(
    "response",
    [
        {},
        {"embedding": [0.1]},
        {"embedding": [0.1] * 1023},
        {"embedding": [True] + [0.1] * 1023},
        {"embedding": ["0.1"] + [0.1] * 1023},
        {"embedding": [float("nan")] + [0.1] * 1023},
    ],
)
def test_malformed_or_dimension_mismatched_response_fails_closed(
    response: object,
) -> None:
    provider = adapter(FakeBedrockRuntime(response))

    with pytest.raises(EmbeddingContractError):
        provider.embed_query("text")


def test_wrong_model_family_fails_before_client_call() -> None:
    client = FakeBedrockRuntime()
    with pytest.raises(EmbeddingContractError, match="Titan Text Embeddings V2"):
        adapter(client, model_id="cohere.embed-english-v3:0")

    assert client.calls == []


@pytest.mark.parametrize(
    ("code", "status", "expected"),
    [
        ("ThrottlingException", 429, "rate_limit"),
        ("TooManyRequestsException", 429, "rate_limit"),
        ("ServiceUnavailableException", 503, "unavailable"),
        ("AccessDeniedException", 403, "authentication"),
        ("UnrecognizedClientException", 403, "authentication"),
        ("ExpiredTokenException", 403, "authentication"),
        ("InvalidSignatureException", 403, "authentication"),
        ("ValidationException", 400, "provider_error"),
    ],
)
def test_aws_errors_are_classified_without_leaking_details(
    code: str, status: int, expected: str
) -> None:
    error = Exception("private-key-and-prompt-secret")
    error.response = {  # type: ignore[attr-defined]
        "Error": {"Code": code, "Message": "private-key-and-prompt-secret"},
        "ResponseMetadata": {"HTTPStatusCode": status},
    }
    provider = adapter(FakeBedrockRuntime(error))

    with pytest.raises(EmbeddingProviderError) as caught:
        provider.embed_query("text")

    assert caught.value.code == expected
    assert "private-key-and-prompt-secret" not in str(caught.value)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (TimeoutError("secret timeout"), "timeout"),
        (ConnectionError("secret endpoint"), "unavailable"),
    ],
)
def test_transport_errors_are_sanitized(error: Exception, expected: str) -> None:
    provider = adapter(FakeBedrockRuntime(error))

    with pytest.raises(EmbeddingProviderError) as caught:
        provider.embed_query("text")

    assert caught.value.code == expected
    assert "secret" not in str(caught.value)


def test_invalid_json_response_is_not_accepted() -> None:
    class InvalidBody:
        def __init__(self) -> None:
            self.read_done = False

        def read(self, amount: int = -1) -> bytes:
            if self.read_done:
                return b""
            self.read_done = True
            return b"not-json"

        def close(self) -> None:
            pass

    class InvalidClient:
        def invoke_model(self, **_: object) -> dict[str, object]:
            return {"body": InvalidBody()}

    provider = BedrockEmbeddings(client=InvalidClient())
    with pytest.raises(EmbeddingContractError, match="valid JSON"):
        provider.embed_query("text")


def test_response_body_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    import agentrix.integrations.bedrock_embeddings as module

    monkeypatch.setattr(module, "MAX_EMBEDDING_RESPONSE_BYTES", 8)

    class OversizedBody:
        def __init__(self) -> None:
            self.requested: list[int] = []

        def read(self, amount: int = -1) -> bytes:
            self.requested.append(amount)
            return b"x" * amount

        def close(self) -> None:
            pass

    body = OversizedBody()

    class OversizedClient:
        def invoke_model(self, **_: object) -> dict[str, object]:
            return {"body": body}

    with pytest.raises(EmbeddingContractError, match="size limit"):
        BedrockEmbeddings(client=OversizedClient()).embed_query("text")

    assert body.requested == [9]


def test_empty_batch_and_invalid_inputs_do_not_call_aws() -> None:
    client = FakeBedrockRuntime()
    provider = adapter(client)

    assert provider.embed_documents([]) == ()
    assert client.calls == []
    for texts in [[""], ["text"] * 129, ["x" * (256 * 1024 + 1)]]:
        with pytest.raises(EmbeddingContractError):
            provider.embed_documents(texts)
    assert client.calls == []


def test_boto3_is_lazy_and_uses_profile_region_and_bounded_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.integrations.bedrock_embeddings as module

    captured: dict[str, object] = {}

    class FakeConfig:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

    class FakeSession:
        def __init__(self, **kwargs: object) -> None:
            captured["session"] = kwargs

        def client(self, service_name: str, **kwargs: object) -> FakeBedrockRuntime:
            captured["service_name"] = service_name
            captured["client"] = kwargs
            return FakeBedrockRuntime({"embedding": dimensions(0.1)})

    monkeypatch.setattr(
        module.importlib,
        "import_module",
        lambda name: (
            SimpleNamespace(Session=FakeSession)
            if name == "boto3"
            else SimpleNamespace(Config=FakeConfig)
        ),
    )
    provider = BedrockEmbeddings(
        region_name="us-west-2", profile_name="local-test", max_retries=2
    )
    assert captured == {}  # construction does not resolve credentials or clients

    assert provider.embed_query("text")[0] == 0.1
    assert captured["session"] == {
        "profile_name": "local-test",
        "region_name": "us-west-2",
    }
    assert captured["service_name"] == "bedrock-runtime"
    config = captured["client"]["config"]  # type: ignore[index]
    assert config.kwargs == {
        "connect_timeout": 30.0,
        "read_timeout": 30.0,
        "retries": {"mode": "standard", "total_max_attempts": 3},
        "ignore_configured_endpoint_urls": True,
    }


def test_boto3_client_ignores_global_and_bedrock_endpoint_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.integrations.bedrock_embeddings as module

    captured: dict[str, object] = {}

    class FakeConfig:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

    class FakeSession:
        def __init__(self, **kwargs: object) -> None:
            pass

        def client(self, service_name: str, **kwargs: object) -> FakeBedrockRuntime:
            captured["service_name"] = service_name
            captured["client"] = kwargs
            return FakeBedrockRuntime({"embedding": dimensions(0.1)})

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

    BedrockEmbeddings().embed_query("text")

    assert captured["service_name"] == "bedrock-runtime"
    config = captured["client"]["config"]  # type: ignore[index]
    assert config.kwargs["ignore_configured_endpoint_urls"] is True


def test_missing_optional_dependency_fails_only_on_explicit_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.integrations.bedrock_embeddings as module

    monkeypatch.setattr(
        module.importlib,
        "import_module",
        lambda _: (_ for _ in ()).throw(ImportError()),
    )
    provider = BedrockEmbeddings()

    with pytest.raises(BedrockEmbeddingDependencyError, match=r"agentrix\[bedrock\]"):
        provider.embed_query("text")


def test_owned_client_is_closed_but_injected_client_is_not() -> None:
    class OwnedRuntime(FakeBedrockRuntime):
        closed = False

        def close(self) -> None:
            self.closed = True

    owned_runtime = OwnedRuntime({"embedding": dimensions(0.1)})

    import agentrix.integrations.bedrock_embeddings as module

    original_import = module.importlib.import_module
    module.importlib.import_module = lambda name: (  # type: ignore[method-assign]
        SimpleNamespace(
            Session=lambda **_: SimpleNamespace(
                client=lambda *_args, **_kwargs: owned_runtime
            )
        )
        if name == "boto3"
        else SimpleNamespace(Config=lambda **kwargs: kwargs)
    )
    try:
        owned = BedrockEmbeddings()
        assert len(owned.embed_query("text")) == 1024
        owned.close()
        assert owned_runtime.closed is True
    finally:
        module.importlib.import_module = original_import  # type: ignore[method-assign]

    injected_runtime = FakeBedrockRuntime()
    injected = BedrockEmbeddings(client=injected_runtime)
    injected.close()
    assert not hasattr(injected_runtime, "closed")
