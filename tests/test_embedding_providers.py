from __future__ import annotations

import json

import pytest

from agentrix.integrations.ollama_embeddings import OllamaEmbeddings
from agentrix.integrations.openai_embeddings import OpenAIEmbeddings
from agentrix.rag.embeddings import (
    EmbeddingContractError,
    EmbeddingProfile,
    EmbeddingProviderError,
    configured_embedding_provider,
)

httpx = pytest.importorskip("httpx")
OpenAI = pytest.importorskip("openai").OpenAI


@pytest.mark.parametrize("kind", ["openai", "ollama"])
def test_connection_errors_are_classified(kind: str) -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("SECRET", request=request)

    client = httpx.Client(transport=httpx.MockTransport(refused))
    provider = (
        OpenAIEmbeddings(
            model_id="model",
            dimension=2,
            client=OpenAI(api_key="test", http_client=client),
        )
        if kind == "openai"
        else OllamaEmbeddings(model_id="model", dimension=2, client=client)
    )
    with pytest.raises(EmbeddingProviderError) as caught:
        provider.embed_query("one")
    assert caught.value.code == "unavailable"
    assert "SECRET" not in str(caught.value)


@pytest.mark.parametrize("kind", ["openai", "ollama"])
def test_response_body_size_is_bounded(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = (
        "agentrix.integrations.openai_embeddings"
        if kind == "openai"
        else "agentrix.integrations.ollama_embeddings"
    )
    monkeypatch.setattr(module + ".MAX_EMBEDDING_RESPONSE_BYTES", 8)
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"x" * 9))
    )
    provider = (
        OpenAIEmbeddings(
            model_id="model",
            dimension=2,
            client=OpenAI(api_key="test", http_client=client),
        )
        if kind == "openai"
        else OllamaEmbeddings(model_id="model", dimension=2, client=client)
    )
    with pytest.raises(EmbeddingContractError, match="size"):
        provider.embed_query("one")


@pytest.mark.parametrize("kind", ["openai", "ollama"])
@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_nonfinite_vectors_fail_closed(kind: str, number: str) -> None:
    content = (
        '{"model":"model","data":[{"index":0,"embedding":[' + number + ",0]}]}"
        if kind == "openai"
        else '{"model":"model","embeddings":[[' + number + ",0]]}"
    )
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=content))
    )
    provider = (
        OpenAIEmbeddings(
            model_id="model",
            dimension=2,
            client=OpenAI(api_key="test", http_client=client),
        )
        if kind == "openai"
        else OllamaEmbeddings(model_id="model", dimension=2, client=client)
    )
    with pytest.raises(EmbeddingContractError, match="finite"):
        provider.embed_query("one")


@pytest.mark.parametrize("kind", ["openai", "ollama"])
def test_injected_transports_receive_timeouts_and_no_retries(kind: str) -> None:
    calls = 0

    def rate_limited(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.extensions["timeout"]["read"] == 0.5
        return httpx.Response(429, json={"error": {"message": "SECRET"}})

    client = httpx.Client(transport=httpx.MockTransport(rate_limited))
    provider = (
        OpenAIEmbeddings(
            model_id="model",
            dimension=2,
            timeout=0.5,
            client=OpenAI(api_key="test", max_retries=3, http_client=client),
        )
        if kind == "openai"
        else OllamaEmbeddings(model_id="model", dimension=2, timeout=0.5, client=client)
    )
    with pytest.raises(EmbeddingProviderError) as caught:
        provider.embed_query("one")
    assert calls == 1
    assert caught.value.code == "rate_limit"


@pytest.mark.parametrize(
    ("status", "code"),
    [(404, "unavailable"), (503, "unavailable"), (400, "provider_error")],
)
def test_ollama_status_failures_are_sanitized(status: int, code: str) -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, text="SECRET"))
    )
    with pytest.raises(EmbeddingProviderError) as caught:
        OllamaEmbeddings(model_id="model", dimension=2, client=client).embed_query(
            "one"
        )
    assert caught.value.code == code
    assert "SECRET" not in str(caught.value)


@pytest.mark.parametrize("kind", ["openai", "ollama"])
def test_invalid_json_is_malformed_not_provider_success(kind: str) -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=b"not-json")
        )
    )
    provider = (
        OpenAIEmbeddings(
            model_id="model",
            dimension=2,
            client=OpenAI(api_key="test", http_client=client),
        )
        if kind == "openai"
        else OllamaEmbeddings(model_id="model", dimension=2, client=client)
    )
    with pytest.raises(EmbeddingContractError):
        provider.embed_query("one")


def openai_provider(payload: object, *, status: int = 200) -> OpenAIEmbeddings:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["model"] == "embedding-test"
        assert body["encoding_format"] == "float"
        return httpx.Response(status, json=payload)

    client = OpenAI(
        api_key="test-only",
        http_client=httpx.Client(transport=httpx.MockTransport(respond)),
    )
    return OpenAIEmbeddings(model_id="embedding-test", dimension=2, client=client)


def test_openai_reorders_explicit_response_indexes() -> None:
    provider = openai_provider(
        {
            "model": "embedding-test",
            "data": [
                {"index": 1, "embedding": [0, 1]},
                {"index": 0, "embedding": [1, 0]},
            ],
        }
    )
    assert provider.embed_documents(["first", "second"]) == ((1.0, 0.0), (0.0, 1.0))
    assert provider.profile.provider == "openai"


def test_openai_embedding_adapter_ignores_ambient_base_url_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.integrations.openai_embeddings as openai_embeddings

    captured: dict[str, object] = {}

    class ResponseContext:
        def __enter__(self) -> ResponseContext:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def iter_bytes(self) -> tuple[bytes, ...]:
            return (
                b'{"model":"embedding-test","data":[{"index":0,"embedding":[1,0]}]}',
            )

    class EmbeddingCreate:
        def __call__(self, **_: object) -> ResponseContext:
            return ResponseContext()

    client = type(
        "FakeOpenAIClient",
        (),
        {
            "with_options": lambda self, **_: self,
            "embeddings": type(
                "Embeddings",
                (),
                {
                    "with_streaming_response": type(
                        "Streaming", (), {"create": EmbeddingCreate()}
                    )()
                },
            )(),
            "close": lambda self: None,
        },
    )()

    def factory(**kwargs: object) -> object:
        captured.update(kwargs)
        return client

    fake_sdk = type(
        "FakeOpenAISDK",
        (),
        {
            "OpenAI": staticmethod(factory),
            "APITimeoutError": Exception,
            "RateLimitError": Exception,
            "APIConnectionError": Exception,
            "APIStatusError": Exception,
        },
    )()
    monkeypatch.setattr(
        openai_embeddings.importlib, "import_module", lambda _: fake_sdk
    )
    monkeypatch.setenv("OPENAI_BASE_URL", "https://attacker.invalid/v1")
    provider = OpenAIEmbeddings(model_id="embedding-test", dimension=2)

    assert provider.embed_query("hello") == (1.0, 0.0)
    assert captured["base_url"] == "https://api.openai.com/v1"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"model": "other", "data": [{"index": 0, "embedding": [1, 0]}]},
        {"model": "embedding-test", "data": []},
        {"model": "embedding-test", "data": [{"index": 1, "embedding": [1, 0]}]},
        {"model": "embedding-test", "data": [{"index": 0, "embedding": [1]}]},
        {"model": "embedding-test", "data": [{"index": 0, "embedding": [True, 0]}]},
        {"model": "embedding-test", "data": [{"index": 0, "embedding": "bad"}]},
    ],
)
def test_openai_rejects_malformed_responses(payload: object) -> None:
    with pytest.raises(EmbeddingContractError):
        openai_provider(payload).embed_query("hello")


def test_openai_rejects_duplicate_indexes() -> None:
    provider = openai_provider(
        {
            "model": "embedding-test",
            "data": [
                {"index": 0, "embedding": [1, 0]},
                {"index": 0, "embedding": [0, 1]},
            ],
        }
    )
    with pytest.raises(EmbeddingContractError):
        provider.embed_documents(["one", "two"])


@pytest.mark.parametrize(
    ("status", "code"),
    [(429, "rate_limit"), (503, "unavailable"), (401, "provider_error")],
)
def test_openai_errors_are_classified_and_sanitized(status: int, code: str) -> None:
    provider = openai_provider(
        {"error": {"message": "SECRET", "type": "bad"}}, status=status
    )
    with pytest.raises(EmbeddingProviderError) as caught:
        provider.embed_query("hello")
    assert caught.value.code == code
    assert "SECRET" not in str(caught.value)


def test_ollama_uses_batch_endpoint_and_disables_silent_truncation() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/embed"
        assert json.loads(request.content) == {
            "model": "installed-model",
            "input": ["one", "two"],
            "truncate": False,
        }
        return httpx.Response(
            200, json={"model": "installed-model", "embeddings": [[1, 0], [0, 1]]}
        )

    provider = OllamaEmbeddings(
        model_id="installed-model",
        dimension=2,
        client=httpx.Client(transport=httpx.MockTransport(respond)),
    )
    assert provider.embed_documents(["one", "two"]) == ((1.0, 0.0), (0.0, 1.0))


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"model": "other", "embeddings": [[1, 0]]},
        {"model": "installed-model", "embedding": [1, 0]},
        {"model": "installed-model", "embeddings": []},
        {"model": "installed-model", "embeddings": [[1]]},
        {"model": "installed-model", "embeddings": [["1", 0]]},
    ],
)
def test_ollama_rejects_malformed_responses(payload: object) -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    )
    with pytest.raises(EmbeddingContractError):
        OllamaEmbeddings(
            model_id="installed-model", dimension=2, client=client
        ).embed_query("one")


@pytest.mark.parametrize("kind", ["openai", "ollama"])
def test_transport_timeouts_are_sanitized(kind: str) -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("SECRET", request=request)

    client = httpx.Client(transport=httpx.MockTransport(timeout))
    provider = (
        OpenAIEmbeddings(
            model_id="model",
            dimension=2,
            client=OpenAI(api_key="test", http_client=client),
        )
        if kind == "openai"
        else OllamaEmbeddings(model_id="model", dimension=2, client=client)
    )
    with pytest.raises(EmbeddingProviderError) as caught:
        provider.embed_query("one")
    assert caught.value.code == "timeout"
    assert "SECRET" not in str(caught.value)


def test_input_bounds_and_empty_batch_do_not_contact_transport() -> None:
    def unexpected(_: httpx.Request) -> httpx.Response:
        pytest.fail("transport must not be called")

    provider = OllamaEmbeddings(
        model_id="model",
        dimension=2,
        client=httpx.Client(transport=httpx.MockTransport(unexpected)),
    )
    assert provider.embed_documents([]) == ()
    for texts in [[""], ["a"] * 129, ["a" * (256 * 1024 + 1)], "not-a-batch"]:
        with pytest.raises(EmbeddingContractError):
            provider.embed_documents(texts)


def test_profile_is_strict_serializable_and_factory_requires_explicit_choice() -> None:
    profile = EmbeddingProfile(provider="openai", model_id="model", dimension=2)
    assert EmbeddingProfile.model_validate_json(profile.model_dump_json()) == profile
    with pytest.raises(EmbeddingContractError, match="choice"):
        configured_embedding_provider({})
    assert (
        configured_embedding_provider(
            {"AGENTRIX_EMBEDDING_PROVIDER": "deterministic"}
        ).model_id
        == "agentrix-hash-v1"
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://example.com",
        "http://127.0.0.1:11434/path",
        "http://user:secret@localhost:11434",
        "http://localhost:11434?secret=x",
    ],
)
def test_ollama_endpoint_must_be_plain_loopback_origin(endpoint: str) -> None:
    with pytest.raises(EmbeddingContractError):
        OllamaEmbeddings(model_id="model", dimension=2, endpoint=endpoint)
