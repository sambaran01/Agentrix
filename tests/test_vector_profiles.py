from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agentrix.integrations.vectordb.base import (
    VectorIndexProfile,
    VectorStoreConfigurationError,
    embedding_profile,
)
from agentrix.integrations.vectordb.chroma import ChromaRetriever
from agentrix.integrations.vectordb.pgvector import PgVectorRetriever
from agentrix.integrations.vectordb.qdrant import QdrantRetriever
from agentrix.managed.models import RetrievalDocument, RetrievalRequest
from agentrix.rag.embeddings import DeterministicFakeEmbeddings, EmbeddingProfile


def test_index_profile_roundtrips() -> None:
    profile = VectorIndexProfile(
        index_id="collection", embedding=DeterministicFakeEmbeddings().profile
    )
    assert VectorIndexProfile.model_validate_json(profile.model_dump_json()) == profile


@pytest.mark.parametrize(
    "change",
    [
        {"provider": "other"},
        {"model_id": "other"},
        {"dimension": 4},
        {"normalization": "none"},
    ],
)
def test_chroma_rejects_incompatible_profiles_before_embedding(
    change: dict[str, object],
) -> None:
    provider = DeterministicFakeEmbeddings(dimension=2)
    expected = provider.profile.model_dump() | change
    profile = VectorIndexProfile(
        index_id="collection", embedding=EmbeddingProfile.model_validate(expected)
    )
    collection = SimpleNamespace(
        name="collection",
        metadata={"agentrix_index_profile": profile.model_dump_json()},
        query=lambda **_: pytest.fail("query must not run"),
    )
    retriever = ChromaRetriever(collection, embedding_provider=provider)
    with pytest.raises(VectorStoreConfigurationError, match="profile"):
        asyncio.run(retriever.search(RetrievalRequest(query="one")))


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


def test_chroma_rejects_existing_unprofiled_index_before_seeding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.integrations.vectordb.chroma as module

    collection = SimpleNamespace(name="existing", metadata={}, count=lambda: 1)
    client = SimpleNamespace(get_or_create_collection=lambda **_: collection)
    monkeypatch.setattr(module, "_chromadb", lambda: SimpleNamespace())
    with pytest.raises(VectorStoreConfigurationError, match="profile"):
        ChromaRetriever.from_documents(
            [RetrievalDocument(document_id="one", content="one")],
            collection_name="existing",
            embedding_provider=DeterministicFakeEmbeddings(),
            client=client,
        )


@pytest.mark.parametrize("stored", ["not-json", '{"schema_version":2}', [1, 2]])
def test_malformed_collection_profile_fails_closed(stored: object) -> None:
    collection = SimpleNamespace(
        name="collection",
        metadata={"agentrix_index_profile": stored},
        query=lambda **_: pytest.fail("query must not run"),
    )
    retriever = ChromaRetriever(
        collection, embedding_provider=DeterministicFakeEmbeddings()
    )
    with pytest.raises(VectorStoreConfigurationError, match="profile"):
        asyncio.run(retriever.search(RetrievalRequest(query="one")))


def test_chroma_seed_records_profile_without_real_chroma(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.integrations.vectordb.chroma as module

    provider = DeterministicFakeEmbeddings(dimension=2)
    created: dict[str, object] = {}

    def create(**kwargs: object):
        created.update(kwargs)
        return SimpleNamespace(
            name="new", metadata=kwargs["metadata"], query=lambda **_: {}
        )

    client = SimpleNamespace(get_or_create_collection=create)
    monkeypatch.setattr(module, "_chromadb", lambda: SimpleNamespace())
    retriever = ChromaRetriever.from_documents(
        [], collection_name="new", embedding_provider=provider, client=client
    )
    metadata = created["metadata"]
    assert isinstance(metadata, dict)
    assert (
        VectorIndexProfile.model_validate_json(metadata["agentrix_index_profile"])
        == retriever.index_profile
    )


@pytest.mark.parametrize("store", ["chroma", "qdrant"])
def test_missing_persisted_profile_does_not_fall_back_to_cached_profile(
    store: str,
) -> None:
    from agentrix.integrations.ollama_embeddings import OllamaEmbeddings

    provider = OllamaEmbeddings(model_id="installed-model", dimension=2)
    profile = VectorIndexProfile(index_id="collection", embedding=provider.profile)
    metadata = {"agentrix_index_profile": profile.model_dump(mode="json")}
    if store == "chroma":
        collection = SimpleNamespace(
            name="collection",
            metadata=metadata,
            query=lambda **_: pytest.fail("unprofiled store must not be queried"),
        )
        retriever = ChromaRetriever(
            collection,
            embedding_provider=provider,
            index_profile=profile,
        )
        collection.metadata = {}
    else:
        client = SimpleNamespace(
            get_collection=lambda _: SimpleNamespace(
                config=SimpleNamespace(metadata=metadata)
            ),
            query_points=lambda **_: pytest.fail(
                "unprofiled store must not be queried"
            ),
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
    collection = SimpleNamespace(
        name="collection",
        metadata={"agentrix_index_profile": profile.model_dump_json()},
        query=lambda **_: pytest.fail(
            "a vector with missing or wrong identity must fail"
        ),
    )
    retriever = ChromaRetriever(
        collection,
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
