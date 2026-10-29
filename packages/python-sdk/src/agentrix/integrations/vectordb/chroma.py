"""Compatibility import for the disabled Chroma integration."""

from __future__ import annotations

from collections.abc import Sequence

from agentrix.managed.models import RetrievalDocument
from agentrix.rag.embeddings import EmbeddingProvider

from .base import OptionalVectorDependencyError, VectorIndexProfile

_UNAVAILABLE = (
    "Chroma support is unavailable because published chromadb releases have "
    "unpatched security advisories. Use the qdrant or pgvector integration."
)


class ChromaRetriever:
    """Former Chroma adapter retained to provide an explicit migration error."""

    def __init__(
        self,
        collection: object,
        *,
        embedding_provider: EmbeddingProvider,
        distance_metric: str = "cosine",
        client: object | None = None,
        _owns_client: bool = False,
        index_profile: VectorIndexProfile | None = None,
    ) -> None:
        del collection, embedding_provider, distance_metric, client
        del _owns_client, index_profile
        raise OptionalVectorDependencyError(_UNAVAILABLE)

    @classmethod
    def from_documents(
        cls,
        documents: Sequence[RetrievalDocument],
        *,
        embedding_provider: EmbeddingProvider,
        collection_name: str = "agentrix-rag-fixtures",
        distance_metric: str = "cosine",
        client: object | None = None,
    ) -> ChromaRetriever:
        del cls, documents, embedding_provider, collection_name, distance_metric, client
        raise OptionalVectorDependencyError(_UNAVAILABLE)
