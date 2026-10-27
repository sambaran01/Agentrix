from __future__ import annotations

from types import SimpleNamespace

import pytest

from agentrix.integrations.gemini_embeddings import GeminiEmbeddings
from agentrix.rag.embeddings import (
    EmbeddingContractError,
    EmbeddingProviderError,
)


class FakeType:
    def __init__(self, **values: object) -> None:
        for name, value in values.items():
            setattr(self, name, value)


class FakeEmbedContentConfig(FakeType):
    pass


class FakeTypes:
    EmbedContentConfig = FakeEmbedContentConfig
    HttpRetryOptions = FakeType
    HttpOptions = FakeType


class FakeGoogleError(Exception):
    def __init__(self, code: int, message: str = "sensitive provider detail") -> None:
        super().__init__(message)
        self.code = code


class FakeModels:
    def __init__(self, result: object | Exception) -> None:
        self.result = result
        self.calls: list[dict[str, object]] = []

    def embed_content(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    import agentrix.integrations.gemini_embeddings as module

    sdk = SimpleNamespace(types=FakeTypes)
    monkeypatch.setattr(module.importlib, "import_module", lambda _: sdk)
    return sdk


def make_adapter(
    monkeypatch: pytest.MonkeyPatch,
    result: object | Exception,
    *,
    dimension: int = 128,
) -> tuple[GeminiEmbeddings, FakeModels]:
    fake_sdk(monkeypatch)
    models = FakeModels(result)
    client = SimpleNamespace(models=models)
    return (
        GeminiEmbeddings(
            model_id="gemini-embedding-001", dimension=dimension, client=client
        ),
        models,
    )


def result(*vectors: list[float]) -> object:
    return SimpleNamespace(
        embeddings=[SimpleNamespace(values=vector) for vector in vectors]
    )


def vector(value: float, *, dimension: int = 128) -> list[float]:
    return [value] * dimension


def test_gemini_embeddings_send_distinct_query_and_document_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, models = make_adapter(monkeypatch, result(vector(0.1)))

    query = adapter.embed_query("question")
    models.result = result(vector(0.1), vector(0.4))
    documents = adapter.embed_documents(["first document", "second document"])

    assert len(query) == 128 and query[0] == 0.1
    assert len(documents) == 2 and documents[0][0] == 0.1 and documents[1][0] == 0.4
    assert models.calls[0]["contents"] == ["question"]
    assert models.calls[0]["config"].task_type == "RETRIEVAL_QUERY"
    assert models.calls[1]["contents"] == ["first document", "second document"]
    assert models.calls[1]["config"].task_type == "RETRIEVAL_DOCUMENT"
    assert models.calls[0]["config"].output_dimensionality == 128
    assert adapter.profile.provider == "gemini"
    assert adapter.profile.model_id == "gemini-embedding-001"
    assert adapter.profile.dimension == 128


def test_gemini_embeddings_reject_dimension_and_count_mismatches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wrong_dimension, _ = make_adapter(monkeypatch, result(vector(0.1, dimension=127)))
    with pytest.raises(EmbeddingContractError, match="dimension"):
        wrong_dimension.embed_query("question")

    wrong_count, _ = make_adapter(monkeypatch, result(vector(0.1)))
    with pytest.raises(EmbeddingContractError, match="count"):
        wrong_count.embed_documents(["one", "two"])


@pytest.mark.parametrize("dimension", [0, 127, 3073, True])
def test_gemini_embeddings_reject_dimensions_outside_documented_range(
    dimension: int,
) -> None:
    with pytest.raises(EmbeddingContractError, match="128 and 3072"):
        GeminiEmbeddings(model_id="gemini-embedding-001", dimension=dimension)


def test_gemini_embeddings_accept_documented_dimension_boundaries() -> None:
    minimum = GeminiEmbeddings(model_id="gemini-embedding-001", dimension=128)
    maximum = GeminiEmbeddings(model_id="gemini-embedding-001", dimension=3072)

    assert minimum.dimension == 128
    assert maximum.dimension == 3072


def test_gemini_embeddings_reject_malformed_provider_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, _ = make_adapter(monkeypatch, SimpleNamespace(embeddings=None))

    with pytest.raises(EmbeddingContractError):
        adapter.embed_query("question")


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (FakeGoogleError(429), "rate_limit"),
        (TimeoutError("private timeout detail"), "timeout"),
        (FakeGoogleError(503), "unavailable"),
        (FakeGoogleError(400), "provider_error"),
    ],
)
def test_gemini_embeddings_sanitize_and_classify_provider_errors(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    code: str,
) -> None:
    adapter, _ = make_adapter(monkeypatch, error)

    with pytest.raises(EmbeddingProviderError) as caught:
        adapter.embed_query("question")

    assert caught.value.code == code
    assert "sensitive provider detail" not in str(caught.value)
    assert "private timeout detail" not in str(caught.value)


def test_gemini_embeddings_require_key_and_optional_sdk_lazily(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sdk(monkeypatch)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    adapter = GeminiEmbeddings(model_id="gemini-embedding-001", dimension=128)

    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        adapter.embed_query("question")

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    import agentrix.integrations.gemini_embeddings as module

    monkeypatch.setattr(
        module.importlib,
        "import_module",
        lambda _: (_ for _ in ()).throw(ImportError()),
    )
    with pytest.raises(ImportError, match=r"agentrix\[gemini\]"):
        adapter.embed_query("question")


def test_gemini_embeddings_pin_google_endpoint_and_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = fake_sdk(monkeypatch)
    monkeypatch.setenv("AGENTRIX_GEMINI_TEST_KEY", "secret-embedding-key")
    models = FakeModels(result(vector(0.5)))

    class Client:
        def __init__(self, *, api_key: str, http_options: object) -> None:
            self.api_key = api_key
            self.http_options = http_options
            self.models = models

    sdk.Client = Client
    adapter = GeminiEmbeddings(
        model_id="gemini-embedding-001",
        dimension=128,
        api_key_env="AGENTRIX_GEMINI_TEST_KEY",
    )

    embedding = adapter.embed_query("question")

    assert len(embedding) == 128
    assert adapter._client.api_key == "secret-embedding-key"
    assert (
        adapter._client.http_options.base_url
        == "https://generativelanguage.googleapis.com"
    )
    assert adapter._client.http_options.api_version == "v1beta"
    assert adapter._client.http_options.timeout == 30_000
    assert adapter._client.http_options.retry_options.attempts == 1
    assert "secret-embedding-key" not in repr(models.calls)


def test_gemini_embeddings_empty_batch_does_not_call_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, models = make_adapter(monkeypatch, result())

    assert adapter.embed_documents([]) == ()
    assert models.calls == []


def test_gemini_embeddings_do_not_close_caller_owned_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sdk(monkeypatch)

    class OwnedClient:
        def __init__(self) -> None:
            self.models = FakeModels(result(vector(0.1)))
            self.closed = False

        def close(self) -> None:
            self.closed = True

    client = OwnedClient()
    adapter = GeminiEmbeddings(
        model_id="gemini-embedding-001", dimension=128, client=client
    )

    adapter.close()

    assert client.closed is False
