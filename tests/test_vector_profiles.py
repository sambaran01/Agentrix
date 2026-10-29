from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agentrix.integrations.vectordb.base import (
    VectorIndexProfile,
    VectorStoreConfigurationError,
    embedding_profile,
)
from agentrix.integrations.vectordb.pgvector import PgVectorRetriever
from agentrix.integrations.vectordb.qdrant import QdrantRetriever
from agentrix.managed.models import RetrievalDocument, RetrievalRequest
from agentrix.rag.embeddings import DeterministicFakeEmbeddings, EmbeddingProfile


def test_index_profile_roundtrips() -> None:
    profile = VectorIndexProfile(
        index_id="collection", embedding=DeterministicFakeEmbeddings().profile
    )
    assert VectorIndexProfile.model_validate_json(profile.model_dump_json()) == profile


def test_qdrant_reopen_checks_persisted_profile() -> None:
    pytest.importorskip("qdrant_client")
    provider = DeterministicFakeEmbeddings(dimension=2)
    retriever = QdrantRetriever.from_documents(
        [RetrievalDocument(document_id="one", content="one")],
        embedding_provider=provider,
    )
    try:
        reopened = QdrantRetriever(
            retriever._client,
            retriever._collection_name,
            embedding_provider=DeterministicFakeEmbeddings(
                dimension=2, model_id="different-model"
            ),
        )
        with pytest.raises(VectorStoreConfigurationError, match="profile"):
            asyncio.run(reopened.search(RetrievalRequest(query="one")))
    finally:
        retriever.close()


def test_pgvector_explicit_profile_is_bound_to_table_and_provider() -> None:
    provider = DeterministicFakeEmbeddings(dimension=2)
    for profile in [
        VectorIndexProfile(index_id="public.other", embedding=provider.profile),
        VectorIndexProfile(
            index_id="public.docs",
            embedding=provider.profile.model_copy(update={"provider": "other"}),
        ),
    ]:
        with pytest.raises(VectorStoreConfigurationError, match="profile"):
            PgVectorRetriever(
                "postgresql://unused",
                table_name="public.docs",
                embedding_provider=provider,
                index_profile=profile,
            )


def test_real_embeddings_fail_closed_for_unprofiled_index_without_calls() -> None:
    from agentrix.integrations.ollama_embeddings import OllamaEmbeddings

    retriever = PgVectorRetriever(
        "postgresql://unused",
        embedding_provider=OllamaEmbeddings(model_id="installed", dimension=2),
    )
    with pytest.raises(VectorStoreConfigurationError, match="profile"):
        asyncio.run(retriever.search(RetrievalRequest(query="sensitive")))


def test_missing_persisted_profile_does_not_fall_back_to_cached_profile() -> None:
    from agentrix.integrations.ollama_embeddings import OllamaEmbeddings

    provider = OllamaEmbeddings(model_id="installed-model", dimension=2)
    profile = VectorIndexProfile(index_id="collection", embedding=provider.profile)
    metadata = {"agentrix_index_profile": profile.model_dump(mode="json")}
    client = SimpleNamespace(
        get_collection=lambda _: SimpleNamespace(
            config=SimpleNamespace(metadata=metadata)
        ),
        query_points=lambda **_: pytest.fail("unprofiled store must not be queried"),
    )
    retriever = QdrantRetriever(
        client,
        "collection",
        embedding_provider=provider,
        index_profile=profile,
    )
    client.get_collection = lambda _: SimpleNamespace(
        config=SimpleNamespace(metadata={})
    )

    with pytest.raises(VectorStoreConfigurationError, match="profile"):
        asyncio.run(retriever.search(RetrievalRequest(query="private query")))


@pytest.mark.parametrize("model", [None, "different-model"])
def test_remote_caller_vector_requires_matching_model_identity(
    model: str | None,
) -> None:
    from agentrix.integrations.ollama_embeddings import OllamaEmbeddings

    provider = OllamaEmbeddings(model_id="installed-model", dimension=2)
    profile = VectorIndexProfile(index_id="collection", embedding=provider.profile)
    client = SimpleNamespace(
        get_collection=lambda _: SimpleNamespace(
            config=SimpleNamespace(
                metadata={"agentrix_index_profile": profile.model_dump(mode="json")}
            )
        ),
        query_points=lambda **_: pytest.fail(
            "a vector with missing or wrong identity must fail"
        ),
    )
    retriever = QdrantRetriever(
        client,
        "collection",
        embedding_provider=provider,
        index_profile=profile,
    )
    with pytest.raises(VectorStoreConfigurationError, match="model"):
        asyncio.run(
            retriever.search(
                RetrievalRequest(
                    query="query",
                    query_embedding=(0.25, 0.75),
                    embedding_model=model,
                )
            )
        )


@pytest.mark.parametrize(
    ("model_id", "dimension"),
    [("other-model", 2), ("declared-model", 3)],
)
def test_provider_profile_must_match_declared_model_contract(
    model_id: str, dimension: int
) -> None:
    class InconsistentProvider:
        profile = EmbeddingProfile(
            provider="custom", model_id="profile-model", dimension=2
        )

        def __init__(self) -> None:
            self.model_id = model_id
            self.dimension = dimension

        def embed_query(self, text: str, /) -> tuple[float, ...]:
            return (0.0, 0.0)

        def embed_documents(
            self, texts: tuple[str, ...], /
        ) -> tuple[tuple[float, ...], ...]:
            return tuple(self.embed_query(text) for text in texts)

    with pytest.raises(VectorStoreConfigurationError, match="profile"):
        embedding_profile(InconsistentProvider())
