"""Optional vector database adapters over Agentrix's managed Retriever contract."""

from agentrix.integrations.vectordb.base import (
    ManagedVectorRetriever,
    OptionalVectorDependencyError,
    VectorHit,
    VectorStoreConfigurationError,
    VectorStoreError,
)

__all__ = [
    "ChromaRetriever",
    "ManagedVectorRetriever",
    "OptionalVectorDependencyError",
    "PgVectorRetriever",
    "QdrantRetriever",
    "VectorHit",
    "VectorStoreConfigurationError",
    "VectorStoreError",
]


def __getattr__(name: str) -> object:
    if name == "ChromaRetriever":
        from agentrix.integrations.vectordb.chroma import ChromaRetriever

        return ChromaRetriever
    if name == "QdrantRetriever":
        from agentrix.integrations.vectordb.qdrant import QdrantRetriever

        return QdrantRetriever
    if name == "PgVectorRetriever":
        from agentrix.integrations.vectordb.pgvector import PgVectorRetriever

        return PgVectorRetriever
    raise AttributeError(name)
