from __future__ import annotations

import asyncio
import importlib
import os
from collections.abc import Sequence
from uuid import uuid4

import pytest

from agentrix.integrations.vectordb.base import (
    OptionalVectorDependencyError,
    VectorStoreConfigurationError,
)
from agentrix.integrations.vectordb.chroma import ChromaRetriever
from agentrix.integrations.vectordb.pgvector import PgVectorRetriever
from agentrix.integrations.vectordb.qdrant import QdrantRetriever
from agentrix.managed.models import RetrievalDocument, RetrievalRequest
from agentrix.rag.embeddings import DeterministicFakeEmbeddings


def _documents() -> tuple[RetrievalDocument, ...]:
    return (
        RetrievalDocument(
            document_id="refund-policy",
            content="Unopened items are eligible for refund within thirty days.",
            metadata={"kind": "policy", "version": "v1"},
            version="v1",
        ),
        RetrievalDocument(
            document_id="shipping-policy",
            content="Standard shipping takes five business days.",
            metadata={"kind": "shipping", "version": "v1"},
            version="v1",
        ),
    )


def test_vector_adapter_rejects_unsafe_pgvector_identifiers() -> None:
    with pytest.raises(VectorStoreConfigurationError, match="identifier"):
        PgVectorRetriever(
            "postgresql://unused",
            embedding_provider=DeterministicFakeEmbeddings(),
            table_name="documents;DROP TABLE workflow_runs",
        )


def test_pgvector_rejects_unknown_metric_and_unbounded_query_timeout() -> None:
    with pytest.raises(VectorStoreConfigurationError, match="metric"):
        PgVectorRetriever(
            "postgresql://unused",
            embedding_provider=DeterministicFakeEmbeddings(),
            metric="unknown",  # type: ignore[arg-type]
        )
    with pytest.raises(VectorStoreConfigurationError, match="timeout"):
        PgVectorRetriever(
            "postgresql://unused",
            embedding_provider=DeterministicFakeEmbeddings(),
            query_timeout_ms=60_001,
        )


def test_optional_chroma_dependency_error_is_actionable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_import_module = importlib.import_module

    def import_or_raise(name: str, package: str | None = None):
        if name == "chromadb":
            raise ImportError
        return real_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", import_or_raise)
    with pytest.raises(OptionalVectorDependencyError, match=r"agentrix\[chroma\]"):
        ChromaRetriever.from_documents(
            _documents(), embedding_provider=DeterministicFakeEmbeddings()
        )


def test_chroma_ephemeral_collection_uses_managed_vector_contract() -> None:
    pytest.importorskip("chromadb")
    retriever = ChromaRetriever.from_documents(
        _documents(),
        embedding_provider=DeterministicFakeEmbeddings(dimension=32),
        collection_name=f"agentrix-{uuid4().hex[:24]}",
        distance_metric="cosine",
    )
    try:
        response = asyncio.run(
            retriever.search(
                RetrievalRequest(
                    query="refund policy",
                    top_k=2,
                    metadata_filter={"kind": "policy"},
                )
            )
        )
    finally:
        retriever.close()

    assert response.documents
    assert all(document.metadata["kind"] == "policy" for document in response.documents)
    assert response.documents[0].raw_score is not None
    assert response.documents[0].score_semantics == "cosine_similarity"
    assert response.documents[0].score_higher_is_better is True


def test_chroma_l2_exposes_raw_squared_euclidean_distance() -> None:
    class Collection:
        def query(self, **kwargs: object) -> dict[str, object]:
            del kwargs
            return {
                "ids": [["policy-a"]],
                "documents": [["Refund terms"]],
                "metadatas": [[{}]],
                "distances": [[4.0]],
            }

    retriever = ChromaRetriever(
        Collection(),
        embedding_provider=DeterministicFakeEmbeddings(dimension=4),
        distance_metric="l2",
    )
    response = asyncio.run(retriever.search(RetrievalRequest(query="refund", top_k=1)))

    assert response.documents[0].raw_score == 4.0
    assert response.documents[0].score is None
    assert response.documents[0].score_semantics == "squared_euclidean_distance"
    assert response.documents[0].score_higher_is_better is False


def test_chroma_does_not_close_a_caller_owned_client() -> None:
    class Collection:
        def query(self, **kwargs: object) -> dict[str, object]:
            del kwargs
            return {
                "ids": [[]],
                "documents": [[]],
                "metadatas": [[]],
                "distances": [[]],
            }

    class Client:
        closed = False

        def close(self) -> None:
            self.closed = True

    client = Client()
    retriever = ChromaRetriever(
        Collection(),
        embedding_provider=DeterministicFakeEmbeddings(dimension=4),
        client=client,
    )

    retriever.close()

    assert client.closed is False


def test_qdrant_memory_collection_preserves_cosine_score_contract() -> None:
    pytest.importorskip("qdrant_client")
    retriever = QdrantRetriever.from_documents(
        _documents(),
        embedding_provider=DeterministicFakeEmbeddings(dimension=32),
        collection_name=f"agentrix-{uuid4().hex[:24]}",
    )
    try:
        response = asyncio.run(
            retriever.search(
                RetrievalRequest(
                    query="refund policy",
                    top_k=2,
                    metadata_filter={"kind": "policy"},
                )
            )
        )
    finally:
        retriever.close()

    assert [document.document_id for document in response.documents] == [
        "refund-policy"
    ]
    assert response.documents[0].raw_score == response.documents[0].score
    assert response.documents[0].score_semantics == "cosine_similarity"
    assert response.documents[0].score_higher_is_better is True


def test_qdrant_euclidean_scores_remain_distances_not_similarities() -> None:
    pytest.importorskip("qdrant_client")
    provider = DeterministicFakeEmbeddings(dimension=32)
    retriever = QdrantRetriever.from_documents(
        _documents(),
        embedding_provider=provider,
        collection_name=f"agentrix-{uuid4().hex[:24]}",
        distance="EUCLID",
    )
    try:
        response = asyncio.run(
            retriever.search(RetrievalRequest(query="refund policy", top_k=1))
        )
    finally:
        retriever.close()

    assert response.documents[0].score_semantics == "euclidean_distance"
    assert response.documents[0].score_higher_is_better is False


def test_pgvector_read_only_query_against_disposable_database() -> None:
    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip("set AGENTRIX_PGVECTOR_TEST_DSN to an isolated pgvector database")
    psycopg = pytest.importorskip("psycopg")
    pgvector = pytest.importorskip("pgvector")
    pgvector_psycopg = pytest.importorskip("pgvector.psycopg")
    sql = importlib.import_module("psycopg.sql")
    json_types = importlib.import_module("psycopg.types.json")
    conninfo = importlib.import_module("psycopg.conninfo")
    table_name = f"agentrix_rag_test_{uuid4().hex}"

    class FixedEmbeddings:
        dimension = 4
        model_id = "fixed-test-vector-v1"

        def embed_query(self, text: str, /) -> tuple[float, ...]:
            del text
            return (1.0, 0.0, 0.0, 0.0)

        def embed_documents(
            self, texts: Sequence[str], /
        ) -> tuple[tuple[float, ...], ...]:
            return tuple(self.embed_query(text) for text in texts)

    identifier = sql.Identifier("public", table_name)
    try:
        with psycopg.connect(dsn) as connection:
            connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
            extension = connection.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
            ).fetchone()
            if extension is None or extension[0] is not True:
                pytest.fail(
                    "the configured isolated PostgreSQL database lacks pgvector"
                )
            pgvector_psycopg.register_vector(connection)
            connection.execute(
                sql.SQL(
                    "CREATE TABLE {} (document_id text PRIMARY KEY, "
                    "content text NOT NULL, metadata jsonb NOT NULL, version text, "
                    "embedding vector(4) NOT NULL)"
                ).format(identifier)
            )
            with connection.cursor() as cursor:
                cursor.executemany(
                    sql.SQL(
                        "INSERT INTO {} (document_id, content, metadata, version, "
                        "embedding) VALUES (%s, %s, %s, %s, %s)"
                    ).format(identifier),
                    (
                        (
                            document_id,
                            content,
                            json_types.Jsonb(metadata),
                            version,
                            pgvector.Vector(vector),
                        )
                        for document_id, content, metadata, version, vector in (
                            (
                                "refund-current",
                                "Current refund policy",
                                {"kind": "policy", "label": "current"},
                                "v2",
                                [1.0, 0.0, 0.0, 0.0],
                            ),
                            (
                                "shipping",
                                "Shipping policy",
                                {"kind": "shipping", "label": "other"},
                                "v1",
                                [0.0, 1.0, 0.0, 0.0],
                            ),
                            (
                                "refund-legacy",
                                "Legacy refund policy",
                                {"kind": "policy", "label": "legacy"},
                                "v1",
                                [-1.0, 0.0, 0.0, 0.0],
                            ),
                        )
                    ),
                )
            connection.commit()

        read_only_dsn = conninfo.make_conninfo(
            dsn, options="-c default_transaction_read_only=on"
        )

        def search(
            metric: str = "cosine", metadata_filter: dict[str, object] | None = None
        ):
            retriever = PgVectorRetriever(
                read_only_dsn,
                embedding_provider=FixedEmbeddings(),
                table_name=f"public.{table_name}",
                metric=metric,  # type: ignore[arg-type]
            )
            return asyncio.run(
                retriever.search(
                    RetrievalRequest(
                        query="refund",
                        query_embedding=(1.0, 0.0, 0.0, 0.0),
                        embedding_model="fixed-test-vector-v1",
                        metadata_filter=metadata_filter,
                        top_k=3,
                    )
                )
            )

        with psycopg.connect(dsn) as connection:
            before = connection.execute(
                sql.SQL(
                    "SELECT document_id, content, metadata, version FROM {} "
                    "ORDER BY document_id"
                ).format(identifier)
            ).fetchall()

        cosine = search()
        assert [document.document_id for document in cosine.documents] == [
            "refund-current",
            "shipping",
            "refund-legacy",
        ]
        assert [document.score for document in cosine.documents] == pytest.approx(
            [1.0, 0.0, -1.0]
        )
        assert [document.raw_score for document in cosine.documents] == pytest.approx(
            [0.0, 1.0, 2.0]
        )
        assert cosine.documents[0].version == "v2"
        assert cosine.documents[0].metadata["label"] == "current"
        assert all(
            document.score_semantics == "cosine_similarity"
            and document.score_higher_is_better is True
            for document in cosine.documents
        )

        filtered = search(metadata_filter={"kind": "policy"})
        assert [document.document_id for document in filtered.documents] == [
            "refund-current",
            "refund-legacy",
        ]
        injection_filter = search(metadata_filter={"kind": "' OR true --"})
        assert injection_filter.documents == ()

        euclidean = search(metric="euclidean")
        assert [document.document_id for document in euclidean.documents] == [
            "refund-current",
            "shipping",
            "refund-legacy",
        ]
        euclidean_scores = [document.raw_score for document in euclidean.documents]
        assert euclidean_scores == pytest.approx([0.0, 2**0.5, 2.0])
        assert all(
            document.score is None
            and document.score_semantics == "euclidean_distance"
            and document.score_higher_is_better is False
            for document in euclidean.documents
        )

        dot_product = search(metric="dot_product")
        assert [document.score for document in dot_product.documents] == pytest.approx(
            [1.0, 0.0, -1.0]
        )
        dot_product_scores = [document.raw_score for document in dot_product.documents]
        assert dot_product_scores == pytest.approx([-1.0, 0.0, 1.0])
        assert all(
            document.score_semantics == "dot_product"
            and document.score_higher_is_better is True
            for document in dot_product.documents
        )

        with pytest.raises(VectorStoreConfigurationError, match="dimension"):
            retriever = PgVectorRetriever(
                read_only_dsn,
                embedding_provider=FixedEmbeddings(),
                table_name=f"public.{table_name}",
            )
            asyncio.run(
                retriever.search(
                    RetrievalRequest(
                        query="refund",
                        query_embedding=(1.0, 0.0, 0.0),
                        embedding_model="fixed-test-vector-v1",
                        top_k=1,
                    )
                )
            )

        with pytest.raises(VectorStoreConfigurationError, match="identifier"):
            PgVectorRetriever(
                read_only_dsn,
                embedding_provider=FixedEmbeddings(),
                table_name=f"public.{table_name};DROP TABLE workflow_runs",
            )

        with psycopg.connect(dsn) as connection:
            after = connection.execute(
                sql.SQL(
                    "SELECT document_id, content, metadata, version FROM {} "
                    "ORDER BY document_id"
                ).format(identifier)
            ).fetchall()
        assert after == before
        assert len(after) == 3
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(identifier))
            connection.commit()
