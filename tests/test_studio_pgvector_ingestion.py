from __future__ import annotations

import os
from uuid import UUID, uuid4

import pytest

from agentrix.rag.chunking import ChunkingConfig
from agentrix.rag.corpus import SourceDocument, build_corpus
from agentrix.rag.embeddings import DeterministicFakeEmbeddings
from agentrix.studio.lab_contracts import PersistentRagSearchResult
from agentrix.studio.persistent_rag import (
    create_collection,
    ingestion_status,
    recover_interrupted_ingestions,
    retry_ingestion,
    search_collection,
    upload_and_ingest,
)
from agentrix.studio.pgvector_ingestion import (
    PgVectorIngestionError,
    persist_corpus_pgvector,
)


def _corpus(embedder: DeterministicFakeEmbeddings | None = None):
    active_embedder = embedder or DeterministicFakeEmbeddings(dimension=4)
    return build_corpus(
        [
            SourceDocument(
                source_id="returns-guide",
                version="v1",
                content="Eligible items may be returned within thirty days.",
                metadata={"category": "returns"},
            )
        ],
        embedding_provider=active_embedder,
        corpus_version="acceptance-v1",
    ), active_embedder


def test_persist_rejects_invalid_owner_and_embedding_dimensions_before_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus, embedder = _corpus()

    def fail_connect(*args: object, **kwargs: object) -> None:
        del args, kwargs
        pytest.fail("database connection must not be attempted for invalid input")

    monkeypatch.setattr(
        "agentrix.studio.pgvector_ingestion._dependencies", fail_connect
    )
    with pytest.raises(ValueError, match="owner ID"):
        persist_corpus_pgvector(
            corpus,
            owner_id="not-a-uuid",
            dsn="postgresql://unused",
            embedding_provider=embedder,
            embeddings=((1.0, 0.0, 0.0, 0.0),),
        )
    with pytest.raises(ValueError, match="dimension"):
        persist_corpus_pgvector(
            corpus,
            owner_id=uuid4(),
            dsn="postgresql://unused",
            embedding_provider=embedder,
            embeddings=((1.0, 0.0, 0.0),),
        )


def test_persist_rejects_an_embedding_profile_mismatch() -> None:
    corpus, _ = _corpus()
    other_embedder = DeterministicFakeEmbeddings(dimension=8)
    with pytest.raises(ValueError, match="profile"):
        persist_corpus_pgvector(
            corpus,
            owner_id=uuid4(),
            dsn="postgresql://unused",
            embedding_provider=other_embedder,
            embeddings=((1.0,) * 8,),
        )


def test_persist_revalidates_nested_mutable_corpus_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus, embedder = _corpus()
    corpus.chunks[0].metadata["category"] = "tampered"

    def fail_dependencies() -> None:
        pytest.fail("corpus integrity must be checked before database dependencies")

    monkeypatch.setattr(
        "agentrix.studio.pgvector_ingestion._dependencies", fail_dependencies
    )
    with pytest.raises(ValueError, match="provenance"):
        persist_corpus_pgvector(
            corpus,
            owner_id=uuid4(),
            dsn="postgresql://unused",
            embedding_provider=embedder,
            embeddings=((1.0, 0.0, 0.0, 0.0),),
        )


def test_persist_rejects_oversized_transaction_before_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    embedder = DeterministicFakeEmbeddings(dimension=4)
    corpus = build_corpus(
        [SourceDocument(source_id="s", version="v1", content="small corpus")],
        embedding_provider=embedder,
        corpus_version="bounded-v1",
        chunking=ChunkingConfig(chunk_size_chars=16_384, overlap_chars=0),
    )

    def fail_connect(*args: object, **kwargs: object) -> None:
        del args, kwargs
        pytest.fail("database connection must not be attempted for oversized input")

    monkeypatch.setattr(
        "agentrix.studio.pgvector_ingestion._dependencies", fail_connect
    )
    monkeypatch.setattr("agentrix.studio.pgvector_ingestion._MAX_TRANSACTION_BYTES", 1)
    with pytest.raises(ValueError, match="transaction size"):
        persist_corpus_pgvector(
            corpus,
            owner_id=uuid4(),
            dsn="postgresql://unused",
            embedding_provider=embedder,
            embeddings=((1.0, 0.0, 0.0, 0.0),),
        )


def test_pgvector_persistence_is_owner_scoped_and_idempotent() -> None:
    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip(
            "set AGENTRIX_PGVECTOR_TEST_DSN to an isolated migrated pgvector database"
        )
    psycopg = pytest.importorskip("psycopg")
    pgvector_psycopg = pytest.importorskip("pgvector.psycopg")

    corpus, embedder = _corpus()
    owner_id = uuid4()
    other_owner_id = uuid4()
    vectors = ((1.0, 0.0, 0.0, 0.0),)

    with psycopg.connect(dsn) as connection:
        extension = connection.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
        ).fetchone()
        table = connection.execute(
            "SELECT to_regclass('public.agentrix_rag_chunks') IS NOT NULL"
        ).fetchone()
        assert extension is not None and extension[0] is True
        assert table is not None and table[0] is True, "apply migration 0020 first"

    first = persist_corpus_pgvector(
        corpus,
        owner_id=owner_id,
        dsn=dsn,
        embedding_provider=embedder,
        embeddings=vectors,
    )
    duplicate = persist_corpus_pgvector(
        corpus,
        owner_id=owner_id,
        dsn=dsn,
        embedding_provider=embedder,
        embeddings=vectors,
    )
    assert first.inserted_chunks == 1
    assert first.duplicate_chunks == 0
    assert duplicate.inserted_chunks == 0
    assert duplicate.duplicate_chunks == 1

    try:
        with psycopg.connect(dsn) as connection:
            pgvector_psycopg.register_vector(connection)
            rows = connection.execute(
                "SELECT owner_id, corpus_id, source_id, chunk_id, content, "
                "embedding_dimensions, embedding FROM public.agentrix_rag_chunks "
                "WHERE owner_id = %s AND corpus_id = %s",
                (owner_id, corpus.manifest.corpus_id),
            ).fetchall()
            other_owner_rows = connection.execute(
                "SELECT count(*) FROM public.agentrix_rag_chunks WHERE owner_id = %s",
                (other_owner_id,),
            ).fetchone()
        assert len(rows) == 1
        row = rows[0]
        assert row[0] == owner_id
        assert row[1] == corpus.manifest.corpus_id
        assert row[2] == "returns-guide"
        assert row[3] == corpus.chunks[0].chunk_id
        assert row[4] == corpus.chunks[0].content
        assert row[5] == 4
        assert tuple(row[6].to_list()) == vectors[0]
        assert other_owner_rows is not None and other_owner_rows[0] == 0
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "DELETE FROM public.agentrix_rag_chunks WHERE owner_id = %s",
                (owner_id,),
            )


def test_pgvector_conflicting_duplicate_rolls_back() -> None:
    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip(
            "set AGENTRIX_PGVECTOR_TEST_DSN to an isolated migrated pgvector database"
        )
    psycopg = pytest.importorskip("psycopg")

    corpus, embedder = _corpus()
    owner_id = uuid4()
    persist_corpus_pgvector(
        corpus,
        owner_id=owner_id,
        dsn=dsn,
        embedding_provider=embedder,
        embeddings=((1.0, 0.0, 0.0, 0.0),),
    )
    try:
        with pytest.raises(
            PgVectorIngestionError,
            match="persisted RAG chunk conflicts with the requested corpus",
        ):
            persist_corpus_pgvector(
                corpus,
                owner_id=owner_id,
                dsn=dsn,
                embedding_provider=embedder,
                embeddings=((0.0, 1.0, 0.0, 0.0),),
            )
        with psycopg.connect(dsn) as connection:
            rows = connection.execute(
                "SELECT embedding_sha256 FROM public.agentrix_rag_chunks "
                "WHERE owner_id = %s AND corpus_id = %s",
                (owner_id, corpus.manifest.corpus_id),
            ).fetchall()
        assert len(rows) == 1
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "DELETE FROM public.agentrix_rag_chunks WHERE owner_id = %s",
                (owner_id,),
            )


@pytest.mark.parametrize(
    "interrupted_status", ["QUEUED", "PARSING", "CHUNKING", "EMBEDDING", "INDEXING"]
)
def test_interrupted_ingestion_is_recoverable_and_retry_is_idempotent(
    interrupted_status: str,
) -> None:
    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip(
            "set AGENTRIX_PGVECTOR_TEST_DSN to an isolated migrated pgvector database"
        )
    psycopg = pytest.importorskip("psycopg")
    owner_id = uuid4()
    embedder = DeterministicFakeEmbeddings()
    collection = create_collection(dsn, owner_id, "interrupted ingestion", "", embedder)
    collection_id = UUID(collection["collection_id"])
    document, ingestion = upload_and_ingest(
        dsn,
        owner_id,
        collection_id,
        "retry.md",
        "text/markdown",
        b"The return window is thirty days from delivery.",
        embedder,
    )
    document_id = UUID(document["document_id"])
    job_id = UUID(ingestion["job_id"])

    try:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "UPDATE public.agentrix_rag_documents SET status=%s "
                "WHERE owner_id=%s AND collection_id=%s AND document_id=%s",
                (interrupted_status, owner_id, collection_id, document_id),
            )
            connection.execute(
                "UPDATE public.agentrix_rag_ingestion_jobs SET status=%s, "
                "progress=45, completed_at=NULL "
                "WHERE owner_id=%s AND collection_id=%s AND job_id=%s",
                (interrupted_status, owner_id, collection_id, job_id),
            )

        assert recover_interrupted_ingestions(dsn, owner_id) == 1
        failed = ingestion_status(dsn, owner_id, job_id)
        assert failed["status"] == "FAILED"
        assert failed["error_code"] == "SERVICE_RESTARTED"

        retried_document, retried_job = retry_ingestion(dsn, owner_id, job_id, embedder)
        assert retried_document["status"] == "COMPLETED"
        assert retried_document["chunk_count"] == 1
        assert retried_job["status"] == "COMPLETED"
        with psycopg.connect(dsn) as connection:
            chunk_count = connection.execute(
                "SELECT count(*) FROM public.agentrix_rag_chunks "
                "WHERE owner_id=%s AND collection_id=%s AND document_id=%s",
                (owner_id, collection_id, document_id),
            ).fetchone()
            retry_count = connection.execute(
                "SELECT retry_count FROM public.agentrix_rag_ingestion_jobs "
                "WHERE owner_id=%s AND job_id=%s",
                (owner_id, job_id),
            ).fetchone()
        assert chunk_count == (1,)
        assert retry_count == (1,)
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "DELETE FROM public.agentrix_rag_collections "
                "WHERE owner_id=%s AND collection_id=%s",
                (owner_id, collection_id),
            )


def test_persistent_search_result_matches_studio_api_contract() -> None:
    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip(
            "set AGENTRIX_PGVECTOR_TEST_DSN to an isolated migrated pgvector database"
        )
    psycopg = pytest.importorskip("psycopg")
    owner_id = uuid4()
    embedder = DeterministicFakeEmbeddings()
    collection = create_collection(
        dsn, owner_id, "search response contract", "", embedder
    )
    collection_id = UUID(collection["collection_id"])
    query = "What is the return window?"
    upload_and_ingest(
        dsn,
        owner_id,
        collection_id,
        "return-policy.md",
        "text/markdown",
        b"The return window is thirty days from delivery.",
        embedder,
    )
    try:
        search = search_collection(dsn, owner_id, collection_id, query, 3, embedder)
        assert isinstance(search["items"], list)
        result = PersistentRagSearchResult(
            **{**search, "items": tuple(search["items"])}
        )
        assert result.items
        assert result.items[0].document_id
        assert "thirty days" in result.items[0].content
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "DELETE FROM public.agentrix_rag_collections "
                "WHERE owner_id = %s AND collection_id = %s",
                (owner_id, collection_id),
            )
