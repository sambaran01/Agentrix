"""Bounded owner-scoped persistence for an already-built RAG corpus.

This module deliberately accepts precomputed vectors so persisting a corpus
never causes hidden embedding-provider calls. The caller must obtain
``owner_id`` from trusted, authenticated server context; it must not come from
an untrusted browser field.
"""

from __future__ import annotations

import hashlib
import importlib
import math
import struct
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from agentrix.integrations.vectordb.base import embedding_profile
from agentrix.rag.corpus import CorpusBuild
from agentrix.rag.embeddings import EmbeddingProvider, validate_embedding_batch
from agentrix.recording.canonical import canonicalize_json_value

_TABLE = "public.agentrix_rag_chunks"
_MAX_PGVECTOR_DIMENSION = 16_000
_MAX_CORPUS_CHUNKS = 128
_MAX_TRANSACTION_BYTES = 8 * 1024 * 1024
_MAX_EMBEDDING_BYTES = 16 * 1024 * 1024


class PgVectorIngestionError(RuntimeError):
    """Sanitized database or persisted-corpus conflict during ingestion."""


@dataclass(frozen=True, slots=True)
class PgVectorIngestionResult:
    owner_id: UUID
    corpus_id: str
    inserted_chunks: int
    duplicate_chunks: int


@dataclass(frozen=True, slots=True)
class _ChunkRow:
    owner_id: UUID
    collection_id: UUID | None
    document_id: UUID | None
    corpus_id: str
    corpus_version: str
    source_id: str
    source_version: str
    chunk_id: str
    start_char: int
    end_char: int
    content: str
    content_sha256: str
    source_sha256: str
    metadata_sha256: str
    metadata: dict[str, Any]
    embedding_provider: str
    embedding_model_id: str
    embedding_normalization: str
    embedding_dimensions: int
    embedding_sha256: str
    vector: tuple[float, ...]


def persist_corpus_pgvector(
    corpus: CorpusBuild,
    *,
    owner_id: UUID | str,
    collection_id: UUID | str | None = None,
    document_id: UUID | str | None = None,
    dsn: str,
    embedding_provider: EmbeddingProvider,
    embeddings: object,
    connect_timeout_seconds: float = 5.0,
    statement_timeout_ms: int = 10_000,
    lock_timeout_ms: int = 2_000,
) -> PgVectorIngestionResult:
    """Persist one corpus in a single bounded PostgreSQL transaction.

    Re-ingesting an identical corpus/profile/vector set is idempotent. A
    conflicting row under the same owner/corpus/chunk identity aborts and rolls
    back the whole batch. No SQL identifier or owner value is interpolated.
    """
    active_owner = _owner_uuid(owner_id)
    active_collection = None if collection_id is None else _owner_uuid(collection_id)
    active_document = None if document_id is None else _owner_uuid(document_id)
    if (active_collection is None) != (active_document is None):
        raise ValueError("collection and document IDs must be supplied together")
    if not isinstance(corpus, CorpusBuild):
        raise ValueError("corpus must be a validated CorpusBuild")
    # CorpusBuild is frozen, but chunk metadata values are nested mutable JSON.
    # Re-run its integrity checks immediately before materializing SQL rows.
    CorpusBuild(manifest=corpus.manifest, chunks=corpus.chunks)
    if not isinstance(dsn, str) or not dsn.strip() or len(dsn) > 4096:
        raise ValueError("a bounded PostgreSQL DSN is required")
    if (
        type(connect_timeout_seconds) not in (int, float)
        or not math.isfinite(connect_timeout_seconds)
        or not 0.1 <= connect_timeout_seconds <= 60
    ):
        raise ValueError("connection timeout must be between 0.1 and 60 seconds")
    if (
        type(statement_timeout_ms) is not int
        or not 100 <= statement_timeout_ms <= 60_000
    ):
        raise ValueError("statement timeout must be between 100 and 60000 ms")
    if type(lock_timeout_ms) is not int or not 1 <= lock_timeout_ms <= 10_000:
        raise ValueError("lock timeout must be between 1 and 10000 ms")
    if not 1 <= len(corpus.chunks) <= _MAX_CORPUS_CHUNKS:
        raise ValueError("corpus chunk count is outside the persistence limit")

    profile = embedding_profile(embedding_provider)
    if profile != corpus.manifest.embedding:
        raise ValueError("embedding provider profile does not match corpus profile")
    if profile.dimension > _MAX_PGVECTOR_DIMENSION:
        raise ValueError("embedding dimension exceeds the pgvector limit")
    try:
        vectors = validate_embedding_batch(
            embeddings, count=len(corpus.chunks), dimension=profile.dimension
        )
    except ValueError as error:
        raise ValueError(str(error)) from None
    if len(vectors) * profile.dimension * 4 > _MAX_EMBEDDING_BYTES:
        raise ValueError("embedding batch exceeds the PostgreSQL persistence limit")

    source_by_id = {source.source_id: source for source in corpus.manifest.sources}
    rows: list[_ChunkRow] = []
    estimated_bytes = 0
    for chunk, vector in zip(corpus.chunks, vectors, strict=True):
        source = source_by_id.get(chunk.source_id)
        if source is None:
            raise ValueError("corpus chunk has no declared source")
        metadata = cast(dict[str, Any], chunk.metadata)
        metadata_bytes = canonicalize_json_value(metadata, max_bytes=262_144).encode(
            "utf-8"
        )
        try:
            packed_vector = struct.pack(f"!{profile.dimension}f", *vector)
        except (OverflowError, struct.error):
            raise ValueError(
                "embedding contains values outside pgvector float bounds"
            ) from None
        if any(not math.isfinite(value) for value in vector):
            raise ValueError("embedding contains a non-finite value")
        content_bytes = chunk.content.encode("utf-8")
        row_size = (
            len(content_bytes)
            + len(metadata_bytes)
            + len(chunk.chunk_id)
            + len(chunk.source_id)
            + len(chunk.document_version)
            + len(packed_vector)
            + 1024
        )
        estimated_bytes += row_size
        if estimated_bytes > _MAX_TRANSACTION_BYTES:
            raise ValueError("corpus exceeds the bounded transaction size")
        rows.append(
            _ChunkRow(
                owner_id=active_owner,
                collection_id=active_collection,
                document_id=active_document,
                corpus_id=corpus.manifest.corpus_id,
                corpus_version=corpus.manifest.corpus_version,
                source_id=chunk.source_id,
                source_version=chunk.document_version,
                chunk_id=chunk.chunk_id,
                start_char=chunk.start_char,
                end_char=chunk.end_char,
                content=chunk.content,
                content_sha256=chunk.content_sha256,
                source_sha256=chunk.source_sha256,
                metadata_sha256=source.metadata_sha256,
                metadata=metadata,
                embedding_provider=profile.provider,
                embedding_model_id=profile.model_id,
                embedding_normalization=profile.normalization,
                embedding_dimensions=profile.dimension,
                embedding_sha256=hashlib.sha256(packed_vector).hexdigest(),
                vector=vector,
            )
        )

    psycopg, pgvector, pgvector_psycopg, json_adapters = _dependencies()
    inserted = 0
    duplicates = 0
    try:
        with psycopg.connect(
            dsn, connect_timeout=float(connect_timeout_seconds)
        ) as connection:
            extension = connection.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
            ).fetchone()
            if extension is None or extension[0] is not True:
                raise PgVectorIngestionError("pgvector extension is not installed")
            table = connection.execute("SELECT to_regclass(%s)", (_TABLE,)).fetchone()
            if table is None or table[0] is None:
                raise PgVectorIngestionError(
                    "owner-scoped RAG schema is not installed; apply migration 0020"
                )
            connection.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                (f"{statement_timeout_ms}ms",),
            )
            connection.execute(
                "SELECT set_config('lock_timeout', %s, true)",
                (f"{lock_timeout_ms}ms",),
            )
            pgvector_psycopg.register_vector(connection)
            for row in rows:
                result = connection.execute(
                    _INSERT_SQL,
                    _parameters(row, pgvector, json_adapters),
                ).fetchone()
                if result is not None:
                    inserted += 1
                    continue
                existing = connection.execute(
                    _MATCHING_ROW_SQL,
                    (row.owner_id, row.corpus_id, row.chunk_id),
                ).fetchone()
                if existing is None or tuple(existing) != _identity_fingerprints(row):
                    raise PgVectorIngestionError(
                        "persisted RAG chunk conflicts with the requested corpus"
                    )
                duplicates += 1
    except PgVectorIngestionError:
        raise
    except Exception:
        # DSNs and driver exceptions can include credentials or raw SQL context.
        raise PgVectorIngestionError("pgvector corpus ingestion failed") from None

    return PgVectorIngestionResult(
        owner_id=active_owner,
        corpus_id=corpus.manifest.corpus_id,
        inserted_chunks=inserted,
        duplicate_chunks=duplicates,
    )


def _owner_uuid(value: UUID | str) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            pass
    raise ValueError("owner ID must be a UUID from trusted server context")


def _dependencies() -> tuple[Any, Any, Any, Any]:
    try:
        psycopg = importlib.import_module("psycopg")
        pgvector = importlib.import_module("pgvector")
        pgvector_psycopg = importlib.import_module("pgvector.psycopg")
        json_adapters = importlib.import_module("psycopg.types.json")
    except ImportError:
        raise PgVectorIngestionError(
            "pgvector ingestion requires the SDK pgvector extra"
        ) from None
    return psycopg, pgvector, pgvector_psycopg, json_adapters


def _parameters(
    row: _ChunkRow, pgvector: Any, json_adapters: Any
) -> tuple[object, ...]:
    return (
        row.owner_id,
        row.collection_id,
        row.document_id,
        row.corpus_id,
        row.corpus_version,
        row.source_id,
        row.source_version,
        row.chunk_id,
        row.start_char,
        row.end_char,
        row.content,
        row.content_sha256,
        row.source_sha256,
        row.metadata_sha256,
        json_adapters.Jsonb(row.metadata),
        row.embedding_provider,
        row.embedding_model_id,
        row.embedding_normalization,
        row.embedding_dimensions,
        row.embedding_sha256,
        pgvector.Vector(list(row.vector)),
    )


def _identity_fingerprints(row: _ChunkRow) -> tuple[object, ...]:
    return (
        row.collection_id,
        row.document_id,
        row.corpus_version,
        row.source_id,
        row.source_version,
        row.content_sha256,
        row.source_sha256,
        row.metadata_sha256,
        row.embedding_provider,
        row.embedding_model_id,
        row.embedding_normalization,
        row.embedding_dimensions,
        row.embedding_sha256,
    )


_INSERT_SQL = """\
INSERT INTO public.agentrix_rag_chunks (
    owner_id, collection_id, document_id, corpus_id, corpus_version,
    source_id, source_version, chunk_id,
    start_char, end_char, content, content_sha256, source_sha256,
    metadata_sha256, metadata, embedding_provider, embedding_model_id,
    embedding_normalization, embedding_dimensions, embedding_sha256, embedding
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
    %s::vector
) ON CONFLICT (owner_id, corpus_id, chunk_id) DO NOTHING
RETURNING chunk_id
"""

_MATCHING_ROW_SQL = """\
SELECT collection_id, document_id, corpus_version, source_id, source_version,
       content_sha256, source_sha256,
       metadata_sha256, embedding_provider, embedding_model_id,
       embedding_normalization, embedding_dimensions, embedding_sha256
FROM public.agentrix_rag_chunks
WHERE owner_id = %s AND corpus_id = %s AND chunk_id = %s
"""
