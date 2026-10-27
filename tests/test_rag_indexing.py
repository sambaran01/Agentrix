from __future__ import annotations

import asyncio

import pytest

from agentrix.integrations.vectordb.base import (
    OptionalVectorDependencyError,
    VectorStoreConfigurationError,
)
from agentrix.managed.models import RetrievalRequest
from agentrix.rag.corpus import SourceDocument, build_corpus
from agentrix.rag.embeddings import DeterministicFakeEmbeddings
from agentrix.rag.indexing import (
    CorpusEmbeddingError,
    CorpusIndexingError,
    index_corpus_qdrant,
)


class CountingEmbeddings(DeterministicFakeEmbeddings):
    def __init__(self, *, model_id: str = "fixture-v1") -> None:
        super().__init__(dimension=8, model_id=model_id)
        self.calls = 0

    def embed_documents(self, texts, /):
        self.calls += 1
        return super().embed_documents(texts)


def _build(provider: CountingEmbeddings):
    return build_corpus(
        [
            SourceDocument(
                source_id="support/returns",
                version="2026-01",
                content="Customers may return eligible items within thirty days.",
                metadata={"category": "returns"},
            )
        ],
        embedding_provider=provider,
        corpus_version="support-v1",
    )


def test_indexing_is_explicit_and_search_returns_source_provenance() -> None:
    pytest.importorskip("qdrant_client")
    provider = CountingEmbeddings()
    corpus = _build(provider)
    assert provider.calls == 0

    indexed = index_corpus_qdrant(
        corpus,
        embedding_provider=provider,
        collection_name="agentrix-task5-fixture",
    )
    try:
        assert provider.calls == 1
        response = asyncio.run(
            indexed.retriever.search(RetrievalRequest(query="return eligible items"))
        )
        assert response.documents[0].document_id == corpus.chunks[0].chunk_id
        assert response.documents[0].metadata["agentrix_source_id"] == "support/returns"
        assert response.documents[0].metadata["agentrix_corpus_version"] == "support-v1"
        assert indexed.indexed_chunks == 1
        assert indexed.embedding_duration_seconds >= 0
        assert indexed.qdrant_index_duration_seconds >= 0
        assert indexed.index_duration_seconds >= 0
        assert indexed.index_duration_seconds == (
            indexed.embedding_duration_seconds + indexed.qdrant_index_duration_seconds
        )
    finally:
        indexed.retriever.close()


def test_indexing_rejects_profile_mismatch_before_embedding_or_store_use() -> None:
    provider = CountingEmbeddings(model_id="different-model")
    corpus = _build(CountingEmbeddings())

    with pytest.raises(ValueError, match="profile"):
        index_corpus_qdrant(
            corpus,
            embedding_provider=provider,
            collection_name="must-not-be-created",
        )
    assert provider.calls == 0


def test_indexing_revalidates_mutable_metadata_before_store_use() -> None:
    provider = CountingEmbeddings()
    corpus = _build(provider)
    corpus.chunks[0].metadata["category"] = "tampered"

    with pytest.raises(ValueError, match="provenance"):
        index_corpus_qdrant(
            corpus,
            embedding_provider=provider,
            collection_name="must-not-be-created",
        )
    assert provider.calls == 0


@pytest.mark.parametrize(
    ("collection_name", "distance"),
    [(" ", "COSINE"), ("valid", "MANHATTAN")],
)
def test_indexing_rejects_invalid_qdrant_configuration_before_calls(
    collection_name: str, distance: str
) -> None:
    provider = CountingEmbeddings()
    corpus = _build(provider)

    with pytest.raises(VectorStoreConfigurationError):
        index_corpus_qdrant(
            corpus,
            embedding_provider=provider,
            collection_name=collection_name,
            distance=distance,
        )
    assert provider.calls == 0


def test_partial_index_failure_is_sanitized_and_has_no_success_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip(
        "qdrant_client", reason="partial index test requires agentrix[qdrant]"
    )
    import agentrix.rag.indexing as indexing

    provider = CountingEmbeddings()
    corpus = _build(provider)

    def fail(*args, **kwargs):
        raise RuntimeError("raw provider response with sensitive data")

    monkeypatch.setattr(indexing.QdrantRetriever, "from_embeddings", fail)
    with pytest.raises(CorpusIndexingError) as raised:
        index_corpus_qdrant(
            corpus,
            embedding_provider=provider,
            collection_name="broken",
        )
    assert "sensitive" not in str(raised.value)
    assert "raw provider" not in str(raised.value)


def test_missing_qdrant_dependency_fails_before_embedding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.rag.indexing as indexing

    provider = CountingEmbeddings()
    corpus = _build(provider)

    def missing_dependency() -> None:
        raise OptionalVectorDependencyError("Qdrant is unavailable")

    monkeypatch.setattr(indexing, "ensure_qdrant_available", missing_dependency)
    with pytest.raises(OptionalVectorDependencyError):
        index_corpus_qdrant(
            corpus,
            embedding_provider=provider,
            collection_name="missing-dependency",
        )
    assert provider.calls == 0


def test_unexpected_embedding_failure_is_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.rag.indexing as indexing

    class SecretFailingEmbeddings(CountingEmbeddings):
        def embed_documents(self, texts, /):
            raise RuntimeError("provider response leaked-secret-value")

    provider = SecretFailingEmbeddings()
    corpus = _build(provider)
    monkeypatch.setattr(indexing, "ensure_qdrant_available", lambda: None)

    with pytest.raises(CorpusEmbeddingError) as raised:
        index_corpus_qdrant(
            corpus,
            embedding_provider=provider,
            collection_name="embedding-failure",
        )
    assert "leaked-secret-value" not in str(raised.value)
    assert "provider response" not in str(raised.value)
