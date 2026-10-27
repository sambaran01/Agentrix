"""Explicit Qdrant indexing for a previously built versioned corpus."""

from __future__ import annotations

import time
from dataclasses import dataclass

from agentrix.integrations.vectordb.base import (
    OptionalVectorDependencyError,
    VectorIndexProfile,
    VectorStoreConfigurationError,
    embed_seed_documents,
    embedding_profile,
)
from agentrix.integrations.vectordb.qdrant import (
    QdrantRetriever,
    ensure_qdrant_available,
)
from agentrix.rag.corpus import CorpusBuild, CorpusManifest
from agentrix.rag.embeddings import EmbeddingProvider


class CorpusIndexingError(RuntimeError):
    """Sanitized failure while creating the explicit corpus index."""

    stage = "qdrant_index"

    def __init__(self) -> None:
        super().__init__(
            "Corpus indexing failed during qdrant_index; "
            "underlying details were omitted."
        )


class CorpusEmbeddingError(RuntimeError):
    """Sanitized failure while embedding a corpus for indexing."""

    stage = "embedding"

    def __init__(self) -> None:
        super().__init__(
            "Corpus indexing failed during embedding; underlying details were omitted."
        )


@dataclass(frozen=True, slots=True)
class IndexedCorpus:
    manifest: CorpusManifest
    retriever: QdrantRetriever
    index_profile: VectorIndexProfile
    indexed_chunks: int
    embedding_duration_seconds: float
    qdrant_index_duration_seconds: float

    @property
    def index_duration_seconds(self) -> float:
        """Total measured embedding and Qdrant index time for compatibility."""
        return self.embedding_duration_seconds + self.qdrant_index_duration_seconds


def index_corpus_qdrant(
    corpus: CorpusBuild,
    *,
    embedding_provider: EmbeddingProvider,
    collection_name: str,
    distance: str = "COSINE",
    client: object | None = None,
) -> IndexedCorpus:
    """Create a Qdrant index from explicit corpus content and return its retriever.

    Embedding and Qdrant storage are timed independently. The optional Qdrant
    dependency is checked before sending corpus text to the embedding provider.
    """
    if not isinstance(corpus, CorpusBuild):
        raise ValueError("corpus must be a CorpusBuild value")
    # Pydantic freezes models shallowly; recheck nested metadata before persisting it.
    CorpusBuild(manifest=corpus.manifest, chunks=corpus.chunks)
    if (
        not isinstance(collection_name, str)
        or not collection_name.strip()
        or len(collection_name) > 255
    ):
        raise VectorStoreConfigurationError("Qdrant collection name is invalid")
    if not isinstance(distance, str) or distance not in {"COSINE", "DOT", "EUCLID"}:
        raise VectorStoreConfigurationError("unsupported Qdrant distance setting")
    if embedding_profile(embedding_provider) != corpus.manifest.embedding:
        raise VectorStoreConfigurationError(
            "embedding provider profile does not match the corpus manifest"
        )
    ensure_qdrant_available()
    documents = corpus.retrieval_documents
    embedding_started = time.perf_counter()
    try:
        vectors = embed_seed_documents(embedding_provider, documents)
    except VectorStoreConfigurationError:
        raise
    except Exception:
        raise CorpusEmbeddingError() from None
    embedding_duration = time.perf_counter() - embedding_started

    index_started = time.perf_counter()
    try:
        retriever = QdrantRetriever.from_embeddings(
            documents,
            embeddings=vectors,
            embedding_provider=embedding_provider,
            collection_name=collection_name,
            distance=distance,
            client=client,
        )
    except (OptionalVectorDependencyError, VectorStoreConfigurationError):
        raise
    except Exception:
        raise CorpusIndexingError() from None
    index_duration = time.perf_counter() - index_started
    profile = retriever.index_profile
    if profile is None:
        retriever.close()
        raise CorpusIndexingError()
    return IndexedCorpus(
        manifest=corpus.manifest,
        retriever=retriever,
        index_profile=profile,
        indexed_chunks=len(documents),
        embedding_duration_seconds=embedding_duration,
        qdrant_index_duration_seconds=index_duration,
    )
