"""Run the real local BGE + Agentrix pgvector Campaign C benchmark."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import statistics
import time
import uuid
from pathlib import Path
from typing import Any

from agentrix.evaluation.campaign_c import dataset_sha256, load_campaign_dataset
from agentrix.evaluation.campaign_c_retrieval import evaluate_campaign_rankings
from agentrix.integrations.vectordb.base import VectorIndexProfile
from agentrix.integrations.vectordb.pgvector import PgVectorRetriever
from agentrix.managed.models import RetrievalRequest
from agentrix.rag.chunking import ChunkingConfig
from agentrix.rag.corpus import SourceDocument, build_corpus

_semantic_acceptance = importlib.import_module("scripts.evaluate_semantic_rag")
FastEmbedOnnxEmbeddings = _semantic_acceptance.FastEmbedOnnxEmbeddings
TimedEmbeddings = _semantic_acceptance.TimedEmbeddings
_model_file_identity = _semantic_acceptance._model_file_identity


def _identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


async def _benchmark(args: argparse.Namespace) -> dict[str, Any]:
    import psycopg
    from pgvector import Vector
    from pgvector.psycopg import register_vector

    dsn = os.environ.get("AGENTRIX_CAMPAIGN_C_PGVECTOR_DSN")
    if not dsn:
        raise RuntimeError("AGENTRIX_CAMPAIGN_C_PGVECTOR_DSN is required")
    dataset = load_campaign_dataset()
    dataset_hash = dataset_sha256(dataset)
    documents = [
        SourceDocument(
            source_id=document.document_id,
            version="campaign-c-v1",
            content=document.content,
            metadata={"campaign_dataset": dataset.dataset_id},
        )
        for document in dataset.documents
    ]
    raw = FastEmbedOnnxEmbeddings(cache_dir=args.cache_dir)
    provider = TimedEmbeddings(raw)
    chunking = ChunkingConfig(
        chunk_size_chars=args.chunk_size, overlap_chars=args.overlap
    )
    corpus_version = f"campaign-c-v1-chunk-{args.chunk_size}-overlap-{args.overlap}"
    corpus = build_corpus(
        documents,
        embedding_provider=provider,
        corpus_version=corpus_version,
        chunking=chunking,
    )
    vectors = provider.embed_documents([chunk.content for chunk in corpus.chunks])
    schema = "campaign_c_" + uuid.uuid4().hex[:12]
    table_name = f"{schema}.documents"
    inserted_ids = {chunk.chunk_id for chunk in corpus.chunks}
    with psycopg.connect(dsn) as connection:
        register_vector(connection)
        server_row = connection.execute("SELECT version()").fetchone()
        if server_row is None:
            raise RuntimeError("PostgreSQL version query returned no row")
        server = server_row[0]
        extension = connection.execute(
            "SELECT extversion FROM pg_extension WHERE extname='vector'"
        ).fetchone()
        if extension is None:
            raise RuntimeError("pgvector extension is not installed")
        connection.execute(f"CREATE SCHEMA {_identifier(schema)}")
        connection.execute(
            f"CREATE TABLE {_identifier(schema)}.documents ("
            "document_id text PRIMARY KEY, content text NOT NULL, "
            "metadata jsonb NOT NULL, version text NOT NULL, "
            "embedding vector(384) NOT NULL)"
        )
        connection.execute(
            f"CREATE INDEX ON {_identifier(schema)}.documents "
            "USING hnsw (embedding vector_cosine_ops) WITH (m=16, ef_construction=64)"
        )
        with connection.cursor() as cursor:
            cursor.executemany(
                f"INSERT INTO {_identifier(schema)}.documents "
                "(document_id,content,metadata,version,embedding) "
                "VALUES (%s,%s,%s::jsonb,%s,%s)",
                [
                    (
                        chunk.chunk_id,
                        chunk.content,
                        json.dumps(
                            {
                                **chunk.to_retrieval_document().metadata,
                                "agentrix_dataset_id": dataset.dataset_id,
                                "agentrix_dataset_sha256": dataset_hash,
                            },
                            separators=(",", ":"),
                        ),
                        chunk.document_version,
                        Vector(list(vector)),
                    )
                    for chunk, vector in zip(corpus.chunks, vectors, strict=True)
                ],
            )
        row_ids = {
            row[0]
            for row in connection.execute(
                f"SELECT document_id FROM {_identifier(schema)}.documents"
            ).fetchall()
        }
        dimensions = connection.execute(
            "SELECT min(vector_dims(embedding)), max(vector_dims(embedding)), "
            f"count(*) FROM {_identifier(schema)}.documents"
        ).fetchone()
        if row_ids != inserted_ids or dimensions != (384, 384, len(corpus.chunks)):
            raise RuntimeError("persisted pgvector rows do not match embedded corpus")
        connection.commit()

    index_profile = VectorIndexProfile(index_id=table_name, embedding=provider.profile)
    retriever = PgVectorRetriever(
        dsn,
        embedding_provider=provider,
        table_name=table_name,
        metric="cosine",
        index_profile=index_profile,
    )
    source_ids = {chunk.chunk_id: chunk.source_id for chunk in corpus.chunks}
    source_to_chunks: dict[str, list[str]] = {}
    for chunk in corpus.chunks:
        source_to_chunks.setdefault(chunk.source_id, []).append(chunk.chunk_id)
    applicable = [
        case for case in dataset.cases if case.category != "tool_calling_correctness"
    ]
    rankings: dict[str, tuple[str, ...]] = {}
    latencies: dict[str, float] = {}
    case_details: list[dict[str, Any]] = []
    no_positive_cases = 0
    no_positive_with_results = 0
    for case in applicable:
        started = time.perf_counter()
        response = await retriever.search(
            RetrievalRequest(
                query=case.question,
                top_k=10,
                metadata_filter={"agentrix_dataset_id": dataset.dataset_id},
            )
        )
        elapsed = (time.perf_counter() - started) * 1000
        ids = tuple(item.document_id for item in response.documents)
        if len(ids) != len(set(ids)) or not set(ids) <= row_ids:
            raise RuntimeError(f"retrieval row identity mismatch for {case.case_id}")
        rankings[case.case_id] = ids
        latencies[case.case_id] = elapsed
        if not case.relevant_document_ids:
            no_positive_cases += 1
            no_positive_with_results += int(bool(ids))
        case_details.append(
            {
                "case_id": case.case_id,
                "category": case.category,
                "split": case.split,
                "question": case.question,
                "expected_answer": case.ground_truth,
                "expected_supporting_passages": case.expected_supporting_passages,
                "retrieved_chunk_ids": ids,
                "retrieved_source_ids": tuple(source_ids[item] for item in ids),
                "retrieved_passages": tuple(
                    {
                        "chunk_id": item.document_id,
                        "source_id": source_ids[item.document_id],
                        "source_version": item.version,
                        "content": item.content,
                        "score": item.score,
                    }
                    for item in response.documents
                ),
                "expected_citation_source_ids": case.relevant_document_ids,
                "latency_ms": elapsed,
                "empty": not ids,
                "duplicate_count": len(ids) - len(set(ids)),
            }
        )
    metrics = {}
    for k in (1, 5, 10):
        result = evaluate_campaign_rankings(
            dataset,
            source_to_chunks,
            rankings,
            latencies,
            k=k,
            corpus_version=corpus_version,
        )
        metrics[str(k)] = {
            field: getattr(result, field).model_dump(mode="json")
            for field in (
                "recall_at_k",
                "precision_at_k",
                "mean_reciprocal_rank",
                "ndcg_at_k",
                "retrieval_latency_ms",
            )
        }
    no_match = await retriever.search(
        RetrievalRequest(
            query="Campaign C metadata filter empty-result check",
            top_k=5,
            metadata_filter={"agentrix_dataset_id": "no-such-dataset"},
        )
    )
    sorted_latency = sorted(latencies.values())
    p95 = sorted_latency[min(len(sorted_latency) - 1, int(0.95 * len(sorted_latency)))]
    return {
        "evidence": "VERIFIED_OFFLINE_REAL_BGE_PGVECTOR",
        "dataset_id": dataset.dataset_id,
        "dataset_version": dataset.dataset_version,
        "dataset_sha256": dataset_hash,
        "embedding": {
            "provider": provider.profile.provider,
            "model_id": provider.model_id,
            "dimension": provider.dimension,
            "normalization": provider.profile.normalization,
            "artifact": _model_file_identity(args.cache_dir),
        },
        "postgresql_version": server,
        "pgvector_version": extension[0],
        "schema": schema,
        "table": table_name,
        "metric": "cosine",
        "index": "HNSW m=16 ef_construction=64 vector_cosine_ops",
        "chunking": chunking.model_dump(mode="json"),
        "corpus_version": corpus_version,
        "documents": len(documents),
        "chunks": len(corpus.chunks),
        "persisted_rows": dimensions[2],
        "query_count": len(applicable),
        "positive_relevance_query_count": len(
            [case for case in applicable if case.relevant_document_ids]
        ),
        "excluded_tool_cases": len(dataset.cases) - len(applicable),
        "no_positive_relevance_diagnostics": {
            "query_count": no_positive_cases,
            "queries_with_nonempty_top10": no_positive_with_results,
            "nonempty_top10_rate": (
                no_positive_with_results / no_positive_cases
                if no_positive_cases
                else None
            ),
            "scope": (
                "retrieval returned passages; this is not an answerability "
                "or abstention judgment"
            ),
        },
        "metrics_by_k": metrics,
        "latency_ms": {
            "p50": statistics.median(sorted_latency),
            "p95_nearest_rank": p95,
            "count": len(sorted_latency),
        },
        "empty_filter_result_count": len(no_match.documents),
        "duplicate_retrievals": sum(item["duplicate_count"] for item in case_details),
        "case_details": case_details,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--chunk-size", type=int, default=1200)
    parser.add_argument("--overlap", type=int, default=120)
    args = parser.parse_args()
    report = asyncio.run(_benchmark(args))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    printable = {key: value for key, value in report.items() if key != "case_details"}
    print(json.dumps(printable, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
