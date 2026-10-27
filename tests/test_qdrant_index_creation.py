from __future__ import annotations

from types import SimpleNamespace

import pytest

from agentrix.integrations.vectordb.qdrant import QdrantRetriever
from agentrix.managed.models import RetrievalDocument
from agentrix.rag.embeddings import DeterministicFakeEmbeddings, EmbeddingProviderError


class FakeDistance:
    COSINE = "cosine"


class FakeModels:
    Distance = FakeDistance

    @staticmethod
    def VectorParams(**kwargs: object) -> dict[str, object]:
        return kwargs

    @staticmethod
    def PointStruct(**kwargs: object) -> dict[str, object]:
        return kwargs


def test_embedding_failure_happens_before_qdrant_collection_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.integrations.vectordb.qdrant as module

    class FailingEmbeddings(DeterministicFakeEmbeddings):
        def embed_documents(self, texts, /):
            raise EmbeddingProviderError("unavailable")

    client = SimpleNamespace(
        create_collection=lambda **_: pytest.fail(
            "provider failure must precede collection creation"
        )
    )
    monkeypatch.setattr(module, "_qdrant", lambda: (object, FakeModels))

    with pytest.raises(EmbeddingProviderError):
        QdrantRetriever.from_documents(
            [RetrievalDocument(document_id="one", content="one")],
            embedding_provider=FailingEmbeddings(dimension=2),
            client=client,
        )


def test_failed_qdrant_upsert_deletes_the_collection_it_created(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.integrations.vectordb.qdrant as module

    deleted: list[str] = []
    client = SimpleNamespace(
        create_collection=lambda **_: None,
        upsert=lambda **_: (_ for _ in ()).throw(RuntimeError("temporary failure")),
        delete_collection=lambda collection_name: deleted.append(collection_name),
    )
    monkeypatch.setattr(module, "_qdrant", lambda: (object, FakeModels))

    with pytest.raises(RuntimeError, match="temporary failure"):
        QdrantRetriever.from_documents(
            [RetrievalDocument(document_id="one", content="one")],
            embedding_provider=DeterministicFakeEmbeddings(dimension=2),
            collection_name="new-collection",
            client=client,
        )

    assert deleted == ["new-collection"]
