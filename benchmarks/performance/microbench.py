"""Bounded SDK, pgvector, and loopback-provider microbenchmarks for M10B."""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import os
import tempfile
import time
import tracemalloc
from contextlib import suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

from agentrix import Agentrix, ModelMessage, ModelRequest, RunStatus
from agentrix.integrations.vectordb.base import VectorIndexProfile
from agentrix.integrations.vectordb.pgvector import PgVectorRetriever
from agentrix.managed.errors import ProviderRateLimitError, ProviderTimeoutError
from agentrix.managed.models import RetrievalDocument, RetrievalRequest
from agentrix.managed.ollama import OllamaProvider
from agentrix.rag.embeddings import DeterministicFakeEmbeddings
from agentrix.scenarios import Scenario
from benchmarks.distributed.workloads import summarize_samples

DEFAULT_OUTPUT = Path("target/benchmark-results/m10b/microbench.json")
DEFAULT_SAMPLES = 20
DEFAULT_WARMUPS = 3
MAX_SAMPLES = 30
FAKE_PROVIDER_DELAY_SECONDS = 0.05
_REPLAY_SCENARIO = {
    "schema_version": 1,
    "id": "m10b-record-replay",
    "agent": "m10b-agent",
    "input": {},
    "simulation": {
        "initial_state": {"orders": {"m10b": {"status": "OPEN", "amount": 1}}},
        "faults": [],
    },
    "assertions": [{"type": "max_tool_effects", "tool": "lookup_order", "max": 0}],
    "limits": {"timeout_seconds": 2},
}


def validate_sample_counts(samples: int, warmups: int) -> None:
    """Keep percentile cohorts and setup overhead within the approved bounds."""
    if type(samples) is not int or not 20 <= samples <= MAX_SAMPLES:
        raise ValueError("samples must be between 20 and 30")
    if type(warmups) is not int or not 0 <= warmups <= 10:
        raise ValueError("warmups must be between 0 and 10")


def summarize_latency(values_ms: list[float]) -> dict[str, int | float | None | str]:
    """Use the distributed harness's existing interpolated percentile contract."""
    return summarize_samples(values_ms, "ms")


def validate_loopback_test_dsn(dsn: str) -> None:
    """Require an explicitly supplied loopback database with a test-like name."""
    if not dsn.strip():
        raise ValueError("a PostgreSQL test DSN is required")
    try:
        from psycopg.conninfo import conninfo_to_dict

        values = conninfo_to_dict(dsn)
        hosts = values.get("host", "").split(",")
        database = values.get("dbname", "")
        loopback = bool(hosts) and all(
            host == "localhost" or ipaddress.ip_address(host).is_loopback
            for host in hosts
        )
    except (ImportError, ValueError):
        raise ValueError(
            "DSN must target a loopback PostgreSQL test database"
        ) from None
    if not loopback or not any(
        token in database.casefold() for token in ("test", "m10b")
    ):
        raise ValueError("DSN must target a loopback PostgreSQL test database")


def _percentile_run(
    operation: Any, *, samples: int, warmups: int
) -> tuple[list[float], int]:
    for _ in range(warmups):
        operation()
    timings: list[float] = []
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        for _ in range(samples):
            started = time.perf_counter()
            operation()
            timings.append((time.perf_counter() - started) * 1000)
        peak_bytes = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return timings, peak_bytes


def _record_replay_benchmark(*, samples: int, warmups: int) -> dict[str, object]:
    timings_record: list[float] = []
    timings_replay: list[float] = []
    artifact_bytes: list[int] = []
    replay_outcomes: list[str] = []
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        for sample in range(warmups + samples):
            with tempfile.TemporaryDirectory(prefix="agentrix-m10b-") as temporary_root:
                root = Path(temporary_root)
                app = Agentrix(
                    report_dir=root / "runs", recording_dir=root / "recordings"
                )
                app.register_reference_tools()

                async def agent(input_data: dict[str, object], context: Any):
                    return await context.tools.call("lookup_order", order_id="m10b")

                app.register_agent("m10b-agent", agent)
                scenario = Scenario.model_validate(
                    {**_REPLAY_SCENARIO, "input": {"sample": sample}}
                )
                started = time.perf_counter()
                result = asyncio.run(app.run(scenario, record=True))
                record_ms = (time.perf_counter() - started) * 1000
                if result.status is not RunStatus.PASSED or result.recording_id is None:
                    raise RuntimeError("SDK simulation or recording did not pass")
                if result.recording_path is None:
                    raise RuntimeError("recording artifact path was not returned")
                size = Path(result.recording_path).stat().st_size
                started = time.perf_counter()
                replay = asyncio.run(app.replay(result.recording_id))
                replay_ms = (time.perf_counter() - started) * 1000
                if sample >= warmups:
                    timings_record.append(record_ms)
                    timings_replay.append(replay_ms)
                    artifact_bytes.append(size)
                    replay_outcomes.append(replay.outcome.value)
                if replay.outcome.value != "REPLAYED":
                    raise RuntimeError(
                        "strict SDK replay did not reproduce the recording"
                    )
        peak_heap_bytes = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return {
        "origin": "real_python_sdk_simulation_recording_and_strict_replay",
        "timing_scope": (
            "end-to-end app call including event-loop creation and local artifact I/O"
        ),
        "warmups": warmups,
        "samples": samples,
        "recording_latency_ms": summarize_latency(timings_record),
        "strict_replay_latency_ms": summarize_latency(timings_replay),
        "recording_artifact_bytes": summarize_samples(artifact_bytes, "bytes"),
        "python_heap_peak_bytes": peak_heap_bytes,
        "replay_outcomes": sorted(set(replay_outcomes)),
        "live_provider_calls": 0,
    }


def _retrieval_benchmark(dsn: str, *, samples: int, warmups: int) -> dict[str, object]:
    import psycopg
    from pgvector import Vector
    from pgvector.psycopg import register_vector

    embedding = DeterministicFakeEmbeddings(dimension=32, model_id="agentrix-hash-v1")
    schema = "agentrix_m10b_micro_" + uuid4().hex[:12]
    docs = tuple(
        RetrievalDocument(
            document_id=f"doc-{index:02d}",
            content=(
                f"Deterministic benchmark document number {index} "
                "about local reliability."
            ),
            metadata={"benchmark": "m10b"},
            version="synthetic-v1",
        )
        for index in range(20)
    )
    vectors = embedding.embed_documents(tuple(item.content for item in docs))
    all_index_ms: list[float] = []
    hnsw_build_ms: list[float] = []
    all_retrieval_ms: list[float] = []
    table_sizes: list[int] = []
    index_sizes: list[int] = []
    created = False
    try:
        with psycopg.connect(
            dsn, connect_timeout=3, application_name="agentrix_m10b_microbench"
        ) as connection:
            extension = connection.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
            ).fetchone()
            if extension is None or extension[0] is not True:
                raise RuntimeError(
                    "loopback test database does not have pgvector installed"
                )
            register_vector(connection)
            connection.execute(f'CREATE SCHEMA "{schema}"')
            created = True
            for sample in range(warmups + samples):
                table = f"{schema}.documents_{sample:02d}"
                short_table = f"documents_{sample:02d}"
                started = time.perf_counter()
                connection.execute(
                    f'CREATE TABLE "{schema}"."{short_table}" ('
                    "document_id text PRIMARY KEY, content text NOT NULL, "
                    "metadata jsonb NOT NULL, version text NOT NULL, "
                    "embedding vector(32) NOT NULL)"
                )
                connection.cursor().executemany(
                    f'INSERT INTO "{schema}"."{short_table}" '
                    "(document_id, content, metadata, version, embedding) "
                    "VALUES (%s, %s, %s::jsonb, %s, %s)",
                    [
                        (
                            doc.document_id,
                            doc.content,
                            json.dumps(doc.metadata),
                            doc.version,
                            Vector(list(vector)),
                        )
                        for doc, vector in zip(docs, vectors, strict=True)
                    ],
                )
                hnsw_started = time.perf_counter()
                connection.execute(
                    f'CREATE INDEX "ix_{sample:02d}" ON "{schema}"."{short_table}" '
                    "USING hnsw (embedding vector_cosine_ops)"
                )
                index_only_ms = (time.perf_counter() - hnsw_started) * 1000
                connection.commit()
                index_ms = (time.perf_counter() - started) * 1000
                retriever = PgVectorRetriever(
                    dsn,
                    embedding_provider=embedding,
                    table_name=table,
                    metric="cosine",
                    query_timeout_ms=2500,
                    index_profile=VectorIndexProfile(
                        index_id=table, embedding=embedding.profile
                    ),
                )
                started = time.perf_counter()
                response = asyncio.run(
                    retriever.search(
                        RetrievalRequest(
                            query="local reliability",
                            top_k=5,
                            metadata_filter={"benchmark": "m10b"},
                        )
                    )
                )
                retrieval_ms = (time.perf_counter() - started) * 1000
                if len(response.documents) != 5:
                    raise RuntimeError(
                        "pgvector retrieval returned an unexpected result count"
                    )
                sizes = connection.execute(
                    "SELECT pg_relation_size(%s::regclass), "
                    "pg_indexes_size(%s::regclass)",
                    (table, table),
                ).fetchone()
                if sizes is None:
                    raise RuntimeError("pgvector benchmark table size was unavailable")
                if sample >= warmups:
                    all_index_ms.append(index_ms)
                    hnsw_build_ms.append(index_only_ms)
                    all_retrieval_ms.append(retrieval_ms)
                    table_sizes.append(int(sizes[0]))
                    index_sizes.append(int(sizes[1]))
                connection.execute(f'DROP TABLE "{schema}"."{short_table}"')
                connection.commit()
    finally:
        if created:
            with psycopg.connect(
                dsn,
                connect_timeout=3,
                application_name="agentrix_m10b_microbench_cleanup",
            ) as connection:
                connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    return {
        "origin": (
            "real_loopback_postgresql_pgvector_with_deterministic_fake_embeddings"
        ),
        "embedding_provider": "deterministic fake token-hash; not semantic",
        "embedding_model_id": embedding.model_id,
        "embedding_dimension": embedding.dimension,
        "warmups": warmups,
        "samples": samples,
        "documents_per_index": len(docs),
        "fixture_load_and_index_latency_ms": summarize_latency(all_index_ms),
        "hnsw_create_index_statement_ms": summarize_latency(hnsw_build_ms),
        "query_embedding_cache_state": "same query repeated; cache warm after warmup",
        "retrieval_latency_ms": summarize_latency(all_retrieval_ms),
        "table_size_bytes": summarize_samples(table_sizes, "bytes"),
        "index_size_bytes": summarize_samples(index_sizes, "bytes"),
        "index_method": "hnsw cosine",
        "retrieval_timing_scope": (
            "end-to-end adapter call including event-loop creation, connection, "
            "query, and result mapping"
        ),
        "corpus_semantics": (
            "synthetic text and deterministic token-hash vectors; "
            "not semantic retrieval quality"
        ),
        "cleanup_schema": schema,
        "cleanup_completed": True,
    }


async def _fake_provider_benchmark(*, samples: int, warmups: int) -> dict[str, object]:
    import httpx

    requests: dict[str, int] = {"latency": 0, "throttle": 0, "timeout": 0}
    server_tasks: set[asyncio.Task[None]] = set()

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            server_tasks.add(task)
        try:
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
            length = 0
            for line in header.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1].strip())
            body = json.loads(await reader.readexactly(length))
            model = body["model"]
            kind = (
                "throttle"
                if model == "fake-throttle"
                else "timeout"
                if model == "fake-timeout"
                else "latency"
            )
            requests[kind] += 1
            if kind == "timeout":
                await asyncio.sleep(0.15)
            else:
                if kind == "latency":
                    await asyncio.sleep(FAKE_PROVIDER_DELAY_SECONDS)
                status = b"429 Too Many Requests" if kind == "throttle" else b"200 OK"
                response = (
                    b"{}"
                    if kind == "throttle"
                    else json.dumps(
                        {
                            "model": model,
                            "done": True,
                            "message": {
                                "role": "assistant",
                                "content": "synthetic response",
                            },
                        }
                    ).encode()
                )
                writer.write(
                    b"HTTP/1.1 "
                    + status
                    + b"\r\nContent-Type: application/json\r\n"
                    + (
                        f"Content-Length: {len(response)}\r\nConnection: close\r\n\r\n"
                    ).encode()
                    + response
                )
                await writer.drain()
        except (
            asyncio.IncompleteReadError,
            ConnectionError,
            TimeoutError,
            ValueError,
            KeyError,
            TypeError,
        ):
            pass
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()
            if task is not None:
                server_tasks.discard(task)

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = httpx.AsyncClient(trust_env=False)
    latencies: list[float] = []
    request = ModelRequest(
        model="fake-latency",
        messages=(ModelMessage(role="user", content="bounded synthetic probe"),),
    )
    try:
        provider = OllamaProvider(
            endpoint=f"http://127.0.0.1:{port}",
            timeout_seconds=1,
            max_retries=0,
            client=client,
        )
        for sample in range(warmups + samples):
            started = time.perf_counter()
            response = await provider.generate(request)
            elapsed = (time.perf_counter() - started) * 1000
            if response.content != "synthetic response":
                raise RuntimeError("loopback fake provider response did not validate")
            if sample >= warmups:
                latencies.append(elapsed)

        throttled = OllamaProvider(
            endpoint=f"http://127.0.0.1:{port}",
            timeout_seconds=1,
            max_retries=0,
            client=client,
        )
        try:
            await throttled.generate(
                request.model_copy(update={"model": "fake-throttle"})
            )
        except ProviderRateLimitError:
            pass
        else:
            raise RuntimeError(
                "loopback throttle did not map to ProviderRateLimitError"
            )
        timed = OllamaProvider(
            endpoint=f"http://127.0.0.1:{port}",
            timeout_seconds=0.03,
            max_retries=0,
            client=client,
        )
        try:
            await timed.generate(request.model_copy(update={"model": "fake-timeout"}))
        except ProviderTimeoutError:
            pass
        else:
            raise RuntimeError("loopback timeout did not map to ProviderTimeoutError")
    finally:
        await client.aclose()
        server.close()
        await server.wait_closed()
        pending = list(server_tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    return {
        "origin": (
            "real_loopback_http_using_agentrix_ollama_adapter_and_synthetic_responder"
        ),
        "provider": "OllamaProvider",
        "model": "synthetic-fake; no local Ollama model used",
        "configured_responder_delay_ms": FAKE_PROVIDER_DELAY_SECONDS * 1000,
        "warmups": warmups,
        "samples": samples,
        "latency_ms": summarize_latency(latencies),
        "failure_contract_probes": {
            "throttle": "ProviderRateLimitError",
            "timeout": "ProviderTimeoutError",
            "retries": 0,
        },
        "request_counts": requests,
        "external_provider_calls": 0,
    }


def run_microbench(
    dsn: str,
    output: Path,
    *,
    samples: int = DEFAULT_SAMPLES,
    warmups: int = DEFAULT_WARMUPS,
) -> dict[str, object]:
    """Run bounded synthetic SDK/provider probes and actual isolated pgvector work."""
    validate_sample_counts(samples, warmups)
    validate_loopback_test_dsn(dsn)
    if output.exists():
        raise FileExistsError(
            f"refusing to overwrite existing benchmark report: {output}"
        )
    report: dict[str, object] = {
        "schema_version": "agentrix-m10b-microbench/v1",
        "measurement_status": "MEASURED",
        "samples": samples,
        "warmups": warmups,
        "workloads": {
            "record_replay": _record_replay_benchmark(samples=samples, warmups=warmups),
            "retrieval": _retrieval_benchmark(dsn, samples=samples, warmups=warmups),
            "local_fake_provider": asyncio.run(
                _fake_provider_benchmark(samples=samples, warmups=warmups)
            ),
        },
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="\n") as report_file:
        report_file.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dsn", default=os.environ.get("AGENTRIX_M10B_PGVECTOR_DSN", "")
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--samples", type=int, default=DEFAULT_SAMPLES)
    parser.add_argument("--warmups", type=int, default=DEFAULT_WARMUPS)
    args = parser.parse_args()
    report = run_microbench(
        args.dsn, args.output, samples=args.samples, warmups=args.warmups
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
