"""Acceptance-only real-embedding pgvector benchmark; never downloads a model itself."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentrix.integrations.vectordb.base import (
    VectorIndexProfile,
    VectorStoreConfigurationError,
)
from agentrix.integrations.vectordb.pgvector import PgVectorRetriever
from agentrix.managed.models import RetrievalRequest
from agentrix.rag.corpus import CorpusBuild, SourceDocument, build_corpus
from agentrix.rag.embeddings import (
    EmbeddingContractError,
    EmbeddingProfile,
    validate_embedding,
)
from agentrix.rag.evaluation import RagDatasetSample, evaluate_rag_dataset

DATASET_PATH = (
    Path(__file__).resolve().parents[1]
    / "scenarios"
    / "rag"
    / "semantic-retrieval-v1.json"
)
MODEL_NAME = "BAAI/bge-small-en-v1.5"
MODEL_REPOSITORY = "Qdrant/bge-small-en-v1.5-onnx-Q"
MODEL_DIMENSION = 384
MAX_DATASET_BYTES = 1 * 1024 * 1024


class SemanticDatasetModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class DatasetDocument(SemanticDatasetModel):
    source_id: str = Field(min_length=1, max_length=256)
    version: str = Field(min_length=1, max_length=256)
    content: str = Field(min_length=1, max_length=256 * 1024)
    metadata: dict[str, object] = Field(default_factory=dict)


class DatasetQuery(SemanticDatasetModel):
    query_id: str = Field(min_length=1, max_length=128)
    kind: Literal["answerable", "ambiguous", "unanswerable"]
    query: str = Field(min_length=1, max_length=4096)
    relevance: dict[str, int] = Field(default_factory=dict, max_length=128)
    negative_sources: tuple[str, ...] = Field(default=(), max_length=128)
    expected_evidence: str = Field(min_length=1, max_length=2048)

    @model_validator(mode="after")
    def relevance_matches_case_kind(self) -> DatasetQuery:
        if self.kind == "unanswerable" and self.relevance:
            raise ValueError("unanswerable queries must not have relevant documents")
        if self.kind == "answerable" and not any(self.relevance.values()):
            raise ValueError("answerable queries require a relevant document")
        if (
            self.kind == "ambiguous"
            and sum(grade > 0 for grade in self.relevance.values()) < 2
        ):
            raise ValueError(
                "ambiguous queries require at least two relevant documents"
            )
        return self


class SemanticRagDataset(SemanticDatasetModel):
    schema_version: Literal[1]
    dataset_id: str = Field(min_length=1, max_length=128)
    dataset_version: str = Field(min_length=1, max_length=128)
    corpus_version: str = Field(min_length=1, max_length=128)
    k: int = Field(ge=1, le=10_000)
    documents: tuple[DatasetDocument, ...] = Field(min_length=1, max_length=128)
    queries: tuple[DatasetQuery, ...] = Field(min_length=1, max_length=1_000)

    @model_validator(mode="after")
    def identities_and_labels_are_valid(self) -> SemanticRagDataset:
        source_ids = [document.source_id for document in self.documents]
        query_ids = [query.query_id for query in self.queries]
        if len(source_ids) != len(set(source_ids)) or len(query_ids) != len(
            set(query_ids)
        ):
            raise ValueError("dataset document and query identifiers must be unique")
        known_sources = set(source_ids)
        source_content = {
            item.source_id: item.content.casefold() for item in self.documents
        }
        for query in self.queries:
            if (set(query.relevance) | set(query.negative_sources)) - known_sources:
                raise ValueError("relevance labels reference an unknown document")
            if set(query.relevance) & set(query.negative_sources):
                raise ValueError("a document cannot be both relevant and negative")
            if len(query.negative_sources) != len(set(query.negative_sources)):
                raise ValueError("negative document identifiers must be unique")
            if any(
                type(grade) is not int or not 0 <= grade <= 5
                for grade in query.relevance.values()
            ):
                raise ValueError("relevance grades must be integers from zero to five")
            if query.kind == "answerable" and not any(
                query.expected_evidence.casefold() in source_content[source_id]
                for source_id, grade in query.relevance.items()
                if grade > 0
            ):
                raise ValueError(
                    "answerable query expected evidence must occur "
                    "in a relevant document"
                )
        return self


def load_dataset(path: Path = DATASET_PATH) -> SemanticRagDataset:
    payload = path.read_bytes()
    if len(payload) > MAX_DATASET_BYTES:
        raise ValueError("semantic RAG dataset exceeds the one MiB limit")
    return SemanticRagDataset.model_validate_json(payload, strict=True)


class FastEmbedOnnxEmbeddings:
    """Small acceptance adapter implementing Agentrix's existing embedding contract."""

    def __init__(self, *, cache_dir: Path) -> None:
        try:
            from fastembed import TextEmbedding
        except ImportError:
            raise RuntimeError(
                "FastEmbed is required in the isolated semantic acceptance environment."
            ) from None
        self._model = TextEmbedding(
            model_name=MODEL_NAME,
            cache_dir=str(cache_dir),
            threads=2,
            cuda=False,
            local_files_only=True,
        )
        self.profile = EmbeddingProfile(
            provider="fastembed",
            model_id=MODEL_NAME,
            dimension=MODEL_DIMENSION,
            normalization="l2",
        )

    @property
    def dimension(self) -> int:
        return MODEL_DIMENSION

    @property
    def model_id(self) -> str:
        return MODEL_NAME

    def embed_query(self, text: str, /) -> tuple[float, ...]:
        return self.embed_documents([text])[0]

    def embed_documents(self, texts: Sequence[str], /) -> tuple[tuple[float, ...], ...]:
        if not texts:
            return ()
        try:
            vectors = tuple(
                validate_embedding(
                    cast(Sequence[float], vector.tolist()), dimension=MODEL_DIMENSION
                )
                for vector in self._model.embed(list(texts), batch_size=16)
            )
        except EmbeddingContractError:
            raise
        except Exception:
            raise RuntimeError("local ONNX embedding failed") from None
        if len(vectors) != len(texts):
            raise EmbeddingContractError(
                "embedding response count does not match input"
            )
        return vectors


class TimedEmbeddings:
    def __init__(self, inner: FastEmbedOnnxEmbeddings) -> None:
        self.inner = inner
        self.profile = inner.profile
        self.query_latencies_ms: list[float] = []

    @property
    def dimension(self) -> int:
        return self.inner.dimension

    @property
    def model_id(self) -> str:
        return self.inner.model_id

    def embed_query(self, text: str, /) -> tuple[float, ...]:
        started = time.perf_counter()
        vector = self.inner.embed_query(text)
        self.query_latencies_ms.append((time.perf_counter() - started) * 1000)
        return vector

    def embed_documents(self, texts: Sequence[str], /) -> tuple[tuple[float, ...], ...]:
        return self.inner.embed_documents(texts)


def make_metric_samples(
    dataset: SemanticRagDataset,
    corpus: CorpusBuild,
    ranked_by_query: Mapping[str, Sequence[str]],
    latency_by_query_ms: Mapping[str, float],
) -> tuple[RagDatasetSample, ...]:
    chunks_by_source: dict[str, list[str]] = {}
    for chunk in corpus.chunks:
        chunks_by_source.setdefault(chunk.source_id, []).append(chunk.chunk_id)
    samples: list[RagDatasetSample] = []
    for query in dataset.queries:
        relevance = {
            chunk_id: grade
            for source_id, grade in query.relevance.items()
            for chunk_id in chunks_by_source[source_id]
        }
        relevance.update(
            {
                chunk_id: 0
                for source_id in query.negative_sources
                for chunk_id in chunks_by_source[source_id]
            }
        )
        samples.append(
            RagDatasetSample(
                query_id=query.query_id,
                ranked_document_ids=tuple(ranked_by_query.get(query.query_id, ())),
                relevance=relevance,
                retrieval_latency_ms=latency_by_query_ms.get(query.query_id),
            )
        )
    return tuple(samples)


def _model_file_identity(cache_dir: Path) -> dict[str, object]:
    candidates = tuple(cache_dir.rglob("*.onnx"))
    if len(candidates) != 1:
        raise RuntimeError("expected exactly one cached ONNX model artifact")
    model_path = candidates[0]
    digest = hashlib.sha256()
    with model_path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return {
        "repository": MODEL_REPOSITORY,
        "revision": model_path.parent.name,
        "artifact": model_path.name,
        "bytes": model_path.stat().st_size,
        "sha256": digest.hexdigest(),
    }


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def has_expected_provenance(
    metadata: Mapping[str, object],
    source: DatasetDocument,
    dataset: SemanticRagDataset,
) -> bool:
    return (
        metadata.get("agentrix_source_id") == source.source_id
        and metadata.get("agentrix_source_version") == source.version
        and metadata.get("agentrix_corpus_version") == dataset.corpus_version
        and metadata.get("agentrix_dataset_id") == dataset.dataset_id
        and metadata.get("source_metadata") == source.metadata
    )


def run_acceptance(
    *, dsn: str, cache_dir: Path, output_path: Path | None
) -> dict[str, object]:
    if not dsn.strip():
        raise ValueError("AGENTRIX_SEMANTIC_PGVECTOR_DSN is required")
    dataset = load_dataset()
    provider = TimedEmbeddings(FastEmbedOnnxEmbeddings(cache_dir=cache_dir))
    documents = tuple(
        SourceDocument(
            source_id=item.source_id,
            version=item.version,
            content=item.content,
            metadata=cast(dict[str, object], item.metadata),
        )
        for item in dataset.documents
    )
    corpus = build_corpus(
        documents,
        embedding_provider=provider,
        corpus_version=dataset.corpus_version,
    )
    multi_chunk_sources = {
        source_id: count
        for source_id, count in _count_chunks_by_source(corpus).items()
        if count > 1
    }
    if not multi_chunk_sources:
        raise ValueError("acceptance corpus must exercise multi-chunk indexing")
    # Build and validate all model outputs before creating any database objects.
    started = time.perf_counter()
    embeddings = provider.embed_documents(
        tuple(chunk.content for chunk in corpus.chunks)
    )
    embedding_latency_ms = (time.perf_counter() - started) * 1000
    if len(embeddings) != len(corpus.chunks):
        raise EmbeddingContractError("embedding response count does not match corpus")
    dimension_mismatch_rejected = False
    try:
        validate_embedding(embeddings[0], dimension=MODEL_DIMENSION - 1)
    except EmbeddingContractError:
        dimension_mismatch_rejected = True
    else:
        raise RuntimeError("embedding dimension mismatch was not rejected")

    try:
        import psycopg
        from pgvector import Vector
        from pgvector.psycopg import register_vector
    except ImportError:
        raise RuntimeError(
            "Install the existing Agentrix pgvector extra in the isolated environment."
        ) from None

    schema = "agentrix_semrag_" + uuid.uuid4().hex[:12]
    table = f"{schema}.documents"
    wrong_dimension_profile = VectorIndexProfile(
        index_id=table,
        embedding=EmbeddingProfile(
            provider=provider.profile.provider,
            model_id=provider.model_id,
            dimension=MODEL_DIMENSION - 1,
            normalization=provider.profile.normalization,
        ),
    )
    mismatched_profile_rejected = False
    try:
        PgVectorRetriever(
            dsn,
            embedding_provider=provider,
            table_name=table,
            index_profile=wrong_dimension_profile,
        )
    except VectorStoreConfigurationError:
        mismatched_profile_rejected = True
    else:
        raise RuntimeError("mismatched embedding profile was not rejected")
    created = False
    insertion_ms = 0.0
    retrieval_latencies: dict[str, float] = {}
    rankings: dict[str, tuple[str, ...]] = {}
    top_evidence: dict[str, tuple[dict[str, object], ...]] = {}
    provenance_ok = True
    cleanup_ok = False
    try:
        with psycopg.connect(dsn) as connection:
            register_vector(connection)
            connection.execute(f"CREATE SCHEMA {_quote_identifier(schema)}")
            created = True
            connection.execute(
                f"CREATE TABLE {_quote_identifier(schema)}.documents ("
                "document_id text PRIMARY KEY, content text NOT NULL, "
                "metadata jsonb NOT NULL, "
                "version text NOT NULL, embedding vector(384) NOT NULL)"
            )
            insert_started = time.perf_counter()
            with connection.cursor() as cursor:
                cursor.executemany(
                    f"INSERT INTO {_quote_identifier(schema)}.documents "
                    "(document_id, content, metadata, version, embedding) "
                    "VALUES (%s, %s, %s::jsonb, %s, %s)",
                    [
                        (
                            chunk.chunk_id,
                            chunk.content,
                            json.dumps(
                                {
                                    **chunk.to_retrieval_document().metadata,
                                    "agentrix_dataset_id": dataset.dataset_id,
                                },
                                separators=(",", ":"),
                            ),
                            chunk.document_version,
                            Vector(list(vector)),
                        )
                        for chunk, vector in zip(corpus.chunks, embeddings, strict=True)
                    ],
                )
            insertion_ms = (time.perf_counter() - insert_started) * 1000
            connection.commit()

        index_profile = VectorIndexProfile(
            index_id=table,
            embedding=provider.profile,
        )
        retriever = PgVectorRetriever(
            dsn,
            embedding_provider=provider,
            table_name=table,
            metric="cosine",
            index_profile=index_profile,
        )
        source_by_chunk = {chunk.chunk_id: chunk.source_id for chunk in corpus.chunks}
        sources = {item.source_id: item for item in dataset.documents}
        for query in dataset.queries:
            started = time.perf_counter()
            response = await_search(retriever, query.query, dataset.k)
            retrieval_latencies[query.query_id] = (time.perf_counter() - started) * 1000
            rankings[query.query_id] = tuple(
                item.document_id for item in response.documents
            )
            top_evidence[query.query_id] = tuple(
                {
                    "document_id": item.document_id,
                    "source_id": source_by_chunk.get(item.document_id),
                    "source_version": item.metadata.get("agentrix_source_version"),
                    "corpus_version": item.metadata.get("agentrix_corpus_version"),
                    "score": item.score,
                }
                for item in response.documents
            )
            provenance_ok = provenance_ok and all(
                item.document_id in source_by_chunk
                and has_expected_provenance(
                    item.metadata, sources[source_by_chunk[item.document_id]], dataset
                )
                for item in response.documents
            )

        samples = make_metric_samples(dataset, corpus, rankings, retrieval_latencies)
        evaluation = evaluate_rag_dataset(
            dataset_id=dataset.dataset_id,
            dataset_version=dataset.dataset_version,
            corpus_version=dataset.corpus_version,
            k=dataset.k,
            samples=samples,
        )
        samples_by_query = {
            query.query_id: sample
            for query, sample in zip(dataset.queries, samples, strict=True)
        }
        metrics_by_kind = {
            kind: evaluate_rag_dataset(
                dataset_id=dataset.dataset_id,
                dataset_version=dataset.dataset_version,
                corpus_version=dataset.corpus_version,
                k=dataset.k,
                samples=tuple(
                    samples_by_query[query.query_id]
                    for query in dataset.queries
                    if query.kind == kind
                ),
            ).model_dump(mode="json")
            for kind in ("answerable", "ambiguous", "unanswerable")
        }
        report: dict[str, object] = {
            "schema_version": 1,
            "acceptance": "real_semantic_embeddings_pgvector",
            "dataset": {
                "id": dataset.dataset_id,
                "version": dataset.dataset_version,
                "document_count": len(dataset.documents),
                "chunk_count": len(corpus.chunks),
                "multi_chunk_sources": multi_chunk_sources,
                "query_count": len(dataset.queries),
                "query_kinds": {
                    kind: sum(query.kind == kind for query in dataset.queries)
                    for kind in ("answerable", "ambiguous", "unanswerable")
                },
                "file_sha256": hashlib.sha256(DATASET_PATH.read_bytes()).hexdigest(),
            },
            "embedding": {
                "provider": provider.profile.provider,
                "model_id": provider.model_id,
                "dimension": provider.dimension,
                "normalization": provider.profile.normalization,
                "model_artifact": _model_file_identity(cache_dir),
                "documents_embedded": len(embeddings),
                "dimension_mismatch_rejected": dimension_mismatch_rejected,
                "mismatched_profile_rejected": mismatched_profile_rejected,
                "document_batch_latency_ms": embedding_latency_ms,
                "query_latency_ms": _latency_summary(provider.query_latencies_ms),
            },
            "index": {
                "backend": "PostgreSQL/pgvector",
                "table": table,
                "metric": "cosine",
                "insert_latency_ms": insertion_ms,
                "inserted_count": len(corpus.chunks),
                "metadata_provenance_valid": provenance_ok,
                "cleanup_schema": schema,
            },
            "metrics": evaluation.model_dump(mode="json"),
            "metrics_by_query_kind": metrics_by_kind,
            "query_evidence": {
                query.query_id: {
                    "kind": query.kind,
                    "expected_evidence": query.expected_evidence,
                    "ranked": top_evidence[query.query_id],
                }
                for query in dataset.queries
            },
            "groundedness": {
                "status": "PENDING",
                "reason": (
                    "No local generation model is installed; retrieval acceptance "
                    "does not claim answer groundedness."
                ),
            },
            "cleanup": {"status": "PENDING"},
        }
    finally:
        if created:
            with psycopg.connect(dsn) as connection:
                connection.execute(
                    f"DROP SCHEMA IF EXISTS {_quote_identifier(schema)} CASCADE"
                )
            with psycopg.connect(dsn) as connection:
                cleanup_row = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = %s)",
                    (schema,),
                ).fetchone()
                cleanup_ok = cleanup_row is not None and cleanup_row[0] is False
    report["cleanup"] = {"status": "PASSED" if cleanup_ok else "NOT_CREATED"}
    report["index"] = {
        **cast(dict[str, object], report["index"]),
        "cleanup_completed": cleanup_ok,
    }
    report["acceptance_status"] = "MEASURED"
    report["pipeline_status"] = "PASSED" if cleanup_ok and provenance_ok else "FAILED"
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    return report


def await_search(retriever: PgVectorRetriever, query: str, top_k: int):
    import asyncio

    return asyncio.run(retriever.search(RetrievalRequest(query=query, top_k=top_k)))


def _latency_summary(values: Sequence[float]) -> dict[str, float | int]:
    if not values:
        raise ValueError("no query embedding latency observations were recorded")
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "mean": statistics.fmean(ordered),
        "p50": _quantile(ordered, 0.50),
        "p95": _quantile(ordered, 0.95),
        "p99": _quantile(ordered, 0.99),
    }


def _count_chunks_by_source(corpus: CorpusBuild) -> dict[str, int]:
    counts: dict[str, int] = {}
    for chunk in corpus.chunks:
        counts[chunk.source_id] = counts.get(chunk.source_id, 0) + 1
    return counts


def _quantile(values: Sequence[float], probability: float) -> float:
    if len(values) == 1:
        return values[0]
    index = (len(values) - 1) * probability
    lower = int(index)
    upper = min(lower + 1, len(values) - 1)
    return values[lower] + (values[upper] - values[lower]) * (index - lower)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path(".agentrix/semantic-rag/acceptance.json")
    )
    parser.add_argument(
        "--cache-dir", type=Path, default=Path("target/release-semantic-model")
    )
    args = parser.parse_args()
    dsn = os.environ.get("AGENTRIX_SEMANTIC_PGVECTOR_DSN", "")
    try:
        report = run_acceptance(
            dsn=dsn, cache_dir=args.cache_dir, output_path=args.output
        )
    except Exception as error:
        print(
            json.dumps(
                {
                    "acceptance_status": "BLOCKED",
                    "error_category": type(error).__name__,
                },
                indent=2,
            )
        )
        return 2
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["pipeline_status"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
