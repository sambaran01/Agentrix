"""Reproducible local M4.5 observability overhead benchmark.

Requires an isolated loopback PostgreSQL database named `agentrix_test[_*]` or
`agentrix_e2e[_*]`, built coordinator/worker binaries, and installed Python extras.
The report is descriptive; it does not claim statistical significance.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import random
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit
from uuid import UUID, uuid4

import httpx
import psycopg

from agentrix.durable import HandlerRetrySafety

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SEED = 45_2026
PYTHON_HANDLER_IDS = (
    "python.agent.echo",
    "python.agent.langgraph_echo",
    "python.langgraph.support-policy-rag",
)
MODES = ("disabled", "local", "otlp")


@dataclass(frozen=True)
class ModeConfig:
    name: str
    diagnostics_enabled: bool
    otlp_enabled: bool
    coordinator_binary: Path
    worker_binary: Path


class SanitizedLog:
    """Drain a process pipe while redacting credentials before persistence."""

    def __init__(self, pipe: Any, path: Path, secrets: tuple[str, ...]) -> None:
        self.pipe = pipe
        self.path = path
        self.secrets = tuple(value for value in secrets if value)
        self.thread = threading.Thread(target=self._drain, daemon=True)
        self.thread.start()

    def _drain(self) -> None:
        with self.path.open("ab") as output:
            for raw_line in iter(self.pipe.readline, b""):
                line = raw_line.decode("utf-8", errors="replace")
                for secret in self.secrets:
                    line = line.replace(secret, "[REDACTED]")
                line = re.sub(
                    r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[REDACTED]", line
                )
                line = re.sub(
                    r"(?i)postgres(?:ql)?://[^\s\"']+", "[REDACTED_DSN]", line
                )
                line = re.sub(
                    r"M45_SYNTHETIC_SECRET_[A-Za-z0-9_-]+", "[REDACTED]", line
                )
                output.write(line.encode("utf-8"))
                output.flush()

    def close(self) -> None:
        self.thread.join(timeout=5)
        self.pipe.close()


class Process:
    def __init__(
        self,
        command: list[str],
        environment: dict[str, str],
        log_path: Path,
        secrets: tuple[str, ...],
    ) -> None:
        import psutil

        self.stopped = False
        self.process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        try:
            self._created_time = psutil.Process(self.process.pid).create_time()
        except psutil.NoSuchProcess:
            self._created_time = None
        assert self.process.stdout is not None
        self.log = SanitizedLog(self.process.stdout, log_path, secrets)

    def stop(self) -> None:
        if self.stopped:
            return
        import psutil

        descendants = []
        if self.process.poll() is None:
            try:
                parent = psutil.Process(self.process.pid)
                expected = getattr(self, "_created_time", parent.create_time())
                if expected != parent.create_time():
                    raise RuntimeError(
                        "benchmark process identity changed before cleanup"
                    )
                descendants = parent.children(recursive=True)
            except psutil.NoSuchProcess:
                pass
        # Launchers can return before their interpreters; stop only captured
        # descendant identities, never all Python/worker processes by name.
        for child in reversed(descendants):
            try:
                child.terminate()
            except psutil.NoSuchProcess:
                pass
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        _, alive = psutil.wait_procs(descendants, timeout=8)
        for child in alive:
            try:
                child.kill()
            except psutil.NoSuchProcess:
                pass
        _, survivors = psutil.wait_procs(alive, timeout=5)
        self.log.close()
        self.stopped = True
        if survivors:
            raise RuntimeError("owned benchmark descendants survived cleanup")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("AGENTRIX_DURABLE_TEST_DATABASE_URL"),
        help="loopback URL for a disposable agentrix_test/e2e database",
    )
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--warmups", type=int, default=3)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument(
        "--coordinator-binary",
        type=Path,
        default=ROOT / "target" / "debug" / _exe("agentrix-coordinator"),
    )
    parser.add_argument(
        "--worker-binary",
        type=Path,
        default=ROOT / "target" / "debug" / _exe("agentrix-worker"),
    )
    parser.add_argument(
        "--otel-coordinator-binary",
        type=Path,
        default=ROOT
        / "target"
        / "observability-otel"
        / "debug"
        / _exe("agentrix-coordinator"),
    )
    parser.add_argument(
        "--otel-worker-binary",
        type=Path,
        default=ROOT
        / "target"
        / "observability-otel"
        / "debug"
        / _exe("agentrix-worker"),
    )
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    if not arguments.database_url:
        parser.error("--database-url or AGENTRIX_DURABLE_TEST_DATABASE_URL is required")
    if arguments.samples < 3 or arguments.warmups < 1 or arguments.concurrency < 1:
        parser.error("samples >= 3, warmups >= 1, and concurrency >= 1 are required")
    return arguments


def _exe(name: str) -> str:
    return name + ".exe" if os.name == "nt" else name


def validate_database_url(database_url: str) -> None:
    parsed = urlsplit(database_url)
    database_name = parsed.path.lstrip("/").lower()
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("benchmark refuses non-loopback PostgreSQL")
    if not (
        database_name == "agentrix_test"
        or database_name.startswith("agentrix_test_")
        or database_name == "agentrix_e2e"
        or database_name.startswith("agentrix_e2e_")
    ):
        raise ValueError("database name must be agentrix_test[_*] or agentrix_e2e[_*]")


def schema_url(database_url: str, schema: str) -> str:
    parsed = urlsplit(database_url)
    query = parse_qsl(parsed.query, keep_blank_values=True)
    query.append(("options", f"-c search_path={schema}"))
    rendered_query = "&".join(
        f"{quote(key, safe='')}={quote(value, safe='')}" for key, value in query
    )
    return urlunsplit(parsed._replace(query=rendered_query))


def create_schema(database_url: str, schema: str) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(f'CREATE SCHEMA "{schema}"')


def drop_schema(database_url: str, schema: str) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_for_coordinator(base_url: str, process: Process, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.process.poll() is not None:
            raise RuntimeError(
                f"coordinator exited before ready; log={process.log.path}"
            )
        try:
            response = httpx.get(
                f"{base_url}/health/ready", timeout=0.5, trust_env=False
            )
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    raise TimeoutError("coordinator startup exceeded 30 seconds")


def wait_for_workers(
    base_url: str,
    token: str,
    processes: list[Process],
    worker_ids: set[UUID],
    timeout: float = 30,
) -> None:
    deadline = time.monotonic() + timeout
    headers = {"Authorization": f"Bearer {token}"}
    while time.monotonic() < deadline:
        exited = [
            process for process in processes if process.process.poll() is not None
        ]
        if exited:
            details: list[str] = []
            for process in exited:
                process.stop()
                output = process.log.path.read_text(encoding="utf-8", errors="replace")[
                    -4000:
                ]
                details.append(
                    f"{process.log.path.name} exited "
                    f"with {process.process.returncode}: {output}"
                )
            raise RuntimeError(
                "worker exited before registration:\n" + "\n".join(details)
            )
        response = httpx.get(
            f"{base_url}/v1/workers?limit=100&offset=0",
            headers=headers,
            timeout=2,
            trust_env=False,
        )
        if response.status_code == 200:
            active = {
                UUID(item["worker_id"])
                for item in response.json()["items"]
                if item["status"] == "ACTIVE" and item["available"]
            }
            if worker_ids <= active:
                return
        time.sleep(0.05)
    raise TimeoutError("required Rust/Python workers did not all register")


def percentile(samples: list[float], percent: float) -> float | None:
    if not samples:
        return None
    return statistics.quantiles(samples, n=100, method="inclusive")[
        max(0, min(99, round(percent) - 1))
    ]


def summarize(samples: list[float], unit: str) -> dict[str, Any]:
    mean = statistics.fmean(samples) if samples else None
    standard_deviation = statistics.stdev(samples) if len(samples) >= 2 else None
    return {
        "sample_count": len(samples),
        "unit": unit,
        "p50": percentile(samples, 50),
        "p95": percentile(samples, 95),
        "mean": mean,
        "standard_deviation": standard_deviation,
        "coefficient_of_variation_percent": (
            None
            if mean in (None, 0) or standard_deviation is None
            else standard_deviation / mean * 100
        ),
    }


def storage_bytes(database_url: str) -> int:
    with psycopg.connect(database_url) as connection:
        return int(
            connection.execute(
                "SELECT COALESCE(pg_total_relation_size("
                "to_regclass('workflow_diagnostic_spans')), 0)"
            ).fetchone()[0]
        )


def diagnostic_rows(database_url: str) -> int:
    with psycopg.connect(database_url) as connection:
        return int(
            connection.execute(
                "SELECT count(*) FROM workflow_diagnostic_spans"
            ).fetchone()[0]
        )


def machine_metadata(database_url: str) -> dict[str, Any]:
    with psycopg.connect(database_url) as connection:
        postgres_version = connection.execute("SELECT version()").fetchone()[0]
    psutil_metadata: dict[str, Any] = {"memory_total_bytes": None}
    try:
        import psutil

        psutil_metadata["memory_total_bytes"] = int(psutil.virtual_memory().total)
    except ImportError:
        psutil_metadata["psutil"] = "unavailable"
    return {
        "platform": platform.platform(),
        "architecture": platform.machine(),
        "processor": platform.processor() or None,
        "logical_cpu_count": os.cpu_count(),
        **psutil_metadata,
        "python": sys.version.split()[0],
        "postgresql": postgres_version,
        "rustc": command_version("rustc", "--version"),
        "cargo": command_version("cargo", "--version"),
    }


def command_version(command: str, flag: str) -> str | None:
    executable = shutil.which(command)
    if executable is None:
        return None
    result = subprocess.run(
        [executable, flag],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def fixture_steps(workload: str, sample_index: int) -> list[dict[str, Any]]:
    rng = random.Random(SEED + sample_index)
    value = rng.randrange(1, 1_000_000)
    retry = {"handler_safety": HandlerRetrySafety.PURE}
    if workload == "simple":
        return [
            {
                "name": "python-first",
                "handler_id": "python.agent.echo",
                "input": {"value": value, "ordinal": 1},
                "retry_policy": retry,
            },
            {
                "name": "python-middle",
                "handler_id": "python.agent.echo",
                "input": {"value": value, "ordinal": 2},
                "retry_policy": retry,
            },
            {
                "name": "python-last",
                "handler_id": "python.agent.echo",
                "input": {"value": value, "ordinal": 3},
                "retry_policy": retry,
            },
        ]
    if workload == "agent":
        return [
            {
                "name": "langgraph",
                "handler_id": "python.agent.langgraph_echo",
                "input": {"value": value},
                "retry_policy": retry,
            }
        ]
    if workload == "rag":
        return [
            {
                "name": "deterministic-rag",
                "handler_id": "python.langgraph.support-policy-rag",
                "input": {
                    "query": (
                        "M45_SYNTHETIC_SECRET_BENCHMARK "
                        "Can an unopened item be refunded?"
                    ),
                    "expected_policy_version": "v2",
                },
                "retry_policy": retry,
            }
        ]
    raise ValueError(f"unknown benchmark workload: {workload}")


def psutil_snapshot(
    processes: list[Process],
) -> tuple[dict[int, float], dict[int, int]] | None:
    try:
        import psutil
    except ImportError:
        return None
    cpu: dict[int, float] = {}
    memory: dict[int, int] = {}
    for wrapper in processes:
        try:
            process = psutil.Process(wrapper.process.pid)
            cpu[process.pid] = sum(process.cpu_times()[:2])
            memory[process.pid] = int(process.memory_info().rss)
        except (psutil.Error, OSError):
            continue
    return cpu, memory


def psutil_delta(
    before: tuple[dict[int, float], dict[int, int]] | None,
    after: tuple[dict[int, float], dict[int, int]] | None,
) -> dict[str, Any]:
    if before is None or after is None:
        return {
            "worker_cpu_seconds": None,
            "worker_rss_bytes_at_measurement_end": None,
            "status": "unavailable: install psutil",
        }
    before_cpu, _ = before
    after_cpu, after_memory = after
    return {
        "worker_cpu_seconds": sum(
            value - before_cpu.get(pid, value) for pid, value in after_cpu.items()
        ),
        "worker_rss_bytes_at_measurement_end": max(after_memory.values(), default=None),
        "status": "measured with psutil",
    }


def worker_timings(paths: list[Path], attempt_ids: set[str]) -> dict[str, float]:
    durations: dict[str, float] = {}
    for path in paths:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            attempt_id = row.get("attempt_id")
            duration = row.get("duration_ms")
            if attempt_id in attempt_ids and isinstance(duration, (int, float)):
                durations[attempt_id] = float(duration)
    return durations


async def run_workflow_sample(
    client: Any,
    *,
    workload: str,
    sample_index: int,
    diagnostics_enabled: bool,
    timing_paths: list[Path],
    storage_url: str,
) -> dict[str, Any]:
    from agentrix.durable.models import WorkflowStatus

    start_ns = time.perf_counter_ns()
    workflow = await client.create_workflow(
        name=f"observability-benchmark-{workload}",
        steps=fixture_steps(workload, sample_index),
        input={"fixture_seed": SEED, "sample_index": sample_index},
    )
    completed = await client.wait_for_workflow(
        workflow.id, timeout=90, poll_interval=0.05
    )
    end_to_end_ms = (time.perf_counter_ns() - start_ns) / 1_000_000
    if completed.status is not WorkflowStatus.COMPLETED:
        raise RuntimeError(f"benchmark workflow failed: {workload}")

    steps = await client.list_steps(workflow.id, limit=10)
    persisted_step_latencies: list[float] = []
    attempts_for_steps = []
    for step in steps:
        attempts = await client.list_attempts(workflow.id, step.id)
        if len(attempts) != 1:
            raise RuntimeError(
                "benchmark expects exactly one persisted attempt per step"
            )
        attempt = attempts[0]
        attempts_for_steps.append(attempt)
        if attempt.handler_started_at is not None and attempt.completed_at is not None:
            persisted_step_latencies.append(
                max(
                    0.0,
                    (attempt.completed_at - attempt.handler_started_at).total_seconds()
                    * 1000,
                )
            )
    execution_durations = worker_timings(
        timing_paths, {str(attempt.id) for attempt in attempts_for_steps}
    )

    started = time.perf_counter_ns()
    await client.get_workflow_timeline(workflow.id, limit=100)
    timeline_query_ms = (time.perf_counter_ns() - started) / 1_000_000
    started = time.perf_counter_ns()
    await client.get_workflow_trace(workflow.id, limit=100)
    trace_query_ms = (time.perf_counter_ns() - started) / 1_000_000
    return {
        "workflow_end_to_end_ms": end_to_end_ms,
        "step_execution_ms": list(execution_durations.values()),
        "step_attempt_start_to_commit_ms": persisted_step_latencies,
        "timeline_query_ms": timeline_query_ms,
        "trace_query_ms": trace_query_ms,
        "diagnostic_ingestion_ms": None,
        "diagnostic_ingestion_unavailable_reason": (
            "No persisted timestamp separates diagnostic receipt from the worker's "
            "submission start."
        ),
        "diagnostics_enabled": diagnostics_enabled,
        "storage_bytes": storage_bytes(storage_url),
    }


async def run_mode(
    config: ModeConfig,
    *,
    base_database_url: str,
    samples: int,
    warmups: int,
    concurrency: int,
    temp_dir: Path,
) -> dict[str, Any]:
    from agentrix.durable import AsyncDurableClient

    mode_suffix = uuid4().hex[:12]
    schema = f"agentrix_m45_bench_{config.name}_{mode_suffix}"
    create_schema(base_database_url, schema)
    scoped_url = schema_url(base_database_url, schema)
    token = f"m45-benchmark-{uuid4().hex}-token"
    rust_worker_id = uuid4()
    python_worker_ids = (uuid4(), uuid4())
    coordinator_port = free_port()
    base_url = f"http://127.0.0.1:{coordinator_port}"
    log_secrets = (base_database_url, scoped_url, token)
    processes: list[Process] = []
    receiver = None
    try:
        if config.otlp_enabled:
            from benchmarks.observability.otel_receiver import OtlpReceiver

            receiver = OtlpReceiver(
                sensitive_values=("M45_SYNTHETIC_SECRET_BENCHMARK",)
            )
            receiver.start()

        coordinator_environment = {
            **os.environ,
            "AGENTRIX_DATABASE_URL": scoped_url,
            "AGENTRIX_PERSISTENCE_MODE": "postgres",
            "AGENTRIX_EXECUTION_MODE": "remote",
            "AGENTRIX_HTTP_ADDR": f"127.0.0.1:{coordinator_port}",
            "AGENTRIX_ENVIRONMENT": "test",
            "AGENTRIX_DATABASE_MIGRATION_MODE": "apply",
            "AGENTRIX_WORKER_CONTROL_PLANE": "enabled",
            "AGENTRIX_WORKER_AUTH_TOKEN": token,
            "AGENTRIX_WORKER_HEARTBEAT_SECS": "1",
            "AGENTRIX_WORKER_LEASE_SECS": "4",
            "AGENTRIX_WORKER_EXPIRATION_SCAN_SECS": "1",
            "AGENTRIX_WORKER_POLL_INTERVAL_MS": "50",
            "AGENTRIX_WORKFLOW_LEASE_SECS": "6",
            "AGENTRIX_WORKFLOW_HEARTBEAT_SECS": "1",
            "AGENTRIX_STEP_HANDLER_TIMEOUT_SECS": "60",
            "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST": ",".join(PYTHON_HANDLER_IDS),
            "AGENTRIX_LOG_LEVEL": "error",
            "AGENTRIX_LOG_FORMAT": "json",
            "AGENTRIX_OTEL_EXPORTER": "otlp" if config.otlp_enabled else "none",
        }
        if config.otlp_enabled:
            assert receiver is not None
            coordinator_environment["AGENTRIX_OTEL_ENDPOINT"] = receiver.http_endpoint
            coordinator_environment["AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS"] = "2"
            coordinator_environment["AGENTRIX_OTEL_MAX_QUEUE_SIZE"] = "64"
            coordinator_environment["AGENTRIX_OTEL_MAX_BATCH_SIZE"] = "16"
        coordinator = Process(
            [str(config.coordinator_binary)],
            coordinator_environment,
            temp_dir / f"{config.name}-coordinator.log",
            log_secrets,
        )
        processes.append(coordinator)
        wait_for_coordinator(base_url, coordinator)

        worker_environment = {
            **os.environ,
            "AGENTRIX_WORKER_AUTH_TOKEN": token,
            "AGENTRIX_WORKER_HEARTBEAT_SECS": "1",
            "AGENTRIX_WORKER_POLL_SECS": "0.05",
            "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "3",
            "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "60",
            "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "3",
            "AGENTRIX_DIAGNOSTICS_ENABLED": str(config.diagnostics_enabled).lower(),
            "AGENTRIX_OTEL_EXPORTER": "otlp" if config.otlp_enabled else "none",
            "AGENTRIX_OTEL_MAX_QUEUE_SIZE": "64",
            "AGENTRIX_OTEL_MAX_BATCH_SIZE": "16",
            "AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS": "2",
        }
        if config.otlp_enabled:
            assert receiver is not None
            worker_environment["AGENTRIX_OTEL_ENDPOINT"] = receiver.http_endpoint
        rust_worker = Process(
            [str(config.worker_binary)],
            {
                **worker_environment,
                "AGENTRIX_WORKER_ID": str(rust_worker_id),
                "AGENTRIX_COORDINATOR_URL": base_url,
                "AGENTRIX_WORKER_HANDLER_IDS": "json.identity",
                "AGENTRIX_WORKER_EXECUTION_ENABLED": "true",
                "AGENTRIX_WORKER_MAX_CONCURRENCY": "1",
                "RUST_LOG": "error",
            },
            temp_dir / f"{config.name}-rust-worker.log",
            log_secrets,
        )
        processes.append(rust_worker)

        worker_script = Path(sys.executable).with_name(_exe("agentrix"))
        if not worker_script.is_file():
            raise FileNotFoundError("installed `agentrix` console script is required")
        registry = (
            "agentrix.examples.observability_worker:"
            "build_observability_benchmark_worker_registry"
        )
        timing_paths = [
            temp_dir / f"{config.name}-python-{index}.timings.jsonl"
            for index in range(2)
        ]
        for index, worker_id in enumerate(python_worker_ids):
            python_environment = {
                **worker_environment,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": base_url,
                "AGENTRIX_DIAGNOSTICS_ENABLED": str(config.diagnostics_enabled).lower(),
                "AGENTRIX_BENCHMARK_TIMING_FILE": str(timing_paths[index]),
            }
            if config.otlp_enabled:
                assert receiver is not None
                python_environment["AGENTRIX_OTEL_ENDPOINT"] = receiver.grpc_endpoint
            processes.append(
                Process(
                    [str(worker_script), "worker", "start", "--app", registry],
                    python_environment,
                    temp_dir / f"{config.name}-python-{index}.log",
                    log_secrets,
                )
            )

        wait_for_workers(
            base_url,
            token,
            processes[1:],
            {rust_worker_id, *python_worker_ids},
        )
        storage_url = scoped_url
        storage_before = storage_bytes(storage_url)
        row_count_before = diagnostic_rows(storage_url)
        workload_samples: dict[str, dict[str, list[float]]] = {
            workload: {
                "workflow_end_to_end_ms": [],
                "step_execution_ms": [],
                "step_attempt_start_to_commit_ms": [],
                "timeline_query_ms": [],
                "trace_query_ms": [],
            }
            for workload in ("simple", "agent", "rag")
        }
        all_workloads = ("simple", "agent", "rag")
        async with AsyncDurableClient(base_url) as client:
            for workload in all_workloads:
                for batch_start in range(0, warmups, concurrency):
                    batch_size = min(concurrency, warmups - batch_start)
                    await asyncio.gather(
                        *(
                            run_workflow_sample(
                                client,
                                workload=workload,
                                sample_index=batch_start + offset,
                                diagnostics_enabled=config.diagnostics_enabled,
                                timing_paths=timing_paths,
                                storage_url=storage_url,
                            )
                            for offset in range(batch_size)
                        )
                    )
            cpu_before = psutil_snapshot(processes[1:])
            for workload in all_workloads:
                for batch_start in range(0, samples, concurrency):
                    batch_size = min(concurrency, samples - batch_start)
                    results = await asyncio.gather(
                        *(
                            run_workflow_sample(
                                client,
                                workload=workload,
                                sample_index=warmups + batch_start + offset,
                                diagnostics_enabled=config.diagnostics_enabled,
                                timing_paths=timing_paths,
                                storage_url=storage_url,
                            )
                            for offset in range(batch_size)
                        )
                    )
                    for result in results:
                        workload_samples[workload]["workflow_end_to_end_ms"].append(
                            result["workflow_end_to_end_ms"]
                        )
                        workload_samples[workload]["step_execution_ms"].extend(
                            result["step_execution_ms"]
                        )
                        workload_samples[workload][
                            "step_attempt_start_to_commit_ms"
                        ].extend(result["step_attempt_start_to_commit_ms"])
                        workload_samples[workload]["timeline_query_ms"].append(
                            result["timeline_query_ms"]
                        )
                        workload_samples[workload]["trace_query_ms"].append(
                            result["trace_query_ms"]
                        )
        cpu_after = psutil_snapshot(processes[1:])
        psutil_metrics = psutil_delta(cpu_before, cpu_after)

        summaries: dict[str, Any] = {}
        for workload, measures in workload_samples.items():
            summaries[workload] = {
                metric: summarize(values, "ms") for metric, values in measures.items()
            }
        storage_after = storage_bytes(storage_url)
        row_count_after = diagnostic_rows(storage_url)
        from importlib.metadata import PackageNotFoundError, version

        try:
            python_worker_version = version("agentrix")
        except PackageNotFoundError:
            python_worker_version = None
        for process in reversed(processes[1:]):
            process.stop()
        processes[0].stop()
        receiver_metrics = receiver.snapshot() if receiver is not None else None
        return {
            "mode": config.name,
            "diagnostics_enabled": config.diagnostics_enabled,
            "otlp_export_enabled": config.otlp_enabled,
            "sample_count_per_workload": samples,
            "warmup_count_per_workload": warmups,
            "concurrency": concurrency,
            "worker_processes": {"rust": 1, "python": 2},
            "warmups_excluded_from_statistics": True,
            "workloads": summaries,
            "diagnostic_ingestion_latency": {
                "value": None,
                "unit": "ms",
                "status": "unavailable",
                "reason": (
                    "There is no persisted diagnostic submission-start timestamp."
                ),
            },
            "diagnostic_relation_storage_growth_bytes": max(
                0, storage_after - storage_before
            ),
            "diagnostic_rows_before": row_count_before,
            "diagnostic_rows_after": row_count_after,
            "worker_cpu_seconds_total": psutil_metrics["worker_cpu_seconds"],
            "worker_rss_bytes_at_measurement_end": psutil_metrics[
                "worker_rss_bytes_at_measurement_end"
            ],
            "worker_cpu_memory_status": psutil_metrics["status"],
            "otlp_receiver": receiver_metrics,
            "exporter_queue_depth": None,
            "exporter_dropped_spans": None,
            "exporter_queue_metrics_status": "not exposed by configured SDKs",
            "python_sdk_version": python_worker_version,
        }
    finally:
        cleanup_errors: list[Exception] = []
        for process in reversed(processes):
            try:
                process.stop()
            except Exception as error:
                cleanup_errors.append(error)
        if receiver is not None:
            try:
                receiver.stop()
            except Exception as error:
                cleanup_errors.append(error)
        drop_schema(base_database_url, schema)
        if cleanup_errors:
            raise RuntimeError(
                "one or more benchmark processes did not shut down cleanly"
            )


def overhead(enabled: dict[str, Any], disabled: dict[str, Any]) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for workload in ("simple", "agent", "rag"):
        metric_output: dict[str, Any] = {}
        for metric in ("workflow_end_to_end_ms", "step_execution_ms"):
            baseline = disabled["workloads"][workload][metric]
            current = enabled["workloads"][workload][metric]
            metric_output[metric] = {}
            for stat in ("p50", "p95"):
                base_value = baseline[stat]
                enabled_value = current[stat]
                metric_output[metric][stat] = (
                    None
                    if base_value in (None, 0) or enabled_value is None
                    else (enabled_value - base_value) / base_value * 100
                )
        output[workload] = metric_output
    return output


async def async_main(arguments: argparse.Namespace) -> dict[str, Any]:
    validate_database_url(arguments.database_url)
    binaries = {
        "disabled": (arguments.coordinator_binary, arguments.worker_binary),
        "local": (arguments.otel_coordinator_binary, arguments.otel_worker_binary),
        "otlp": (arguments.otel_coordinator_binary, arguments.otel_worker_binary),
    }
    for name, (coordinator_binary, worker_binary) in binaries.items():
        if not coordinator_binary.is_file() or not worker_binary.is_file():
            raise FileNotFoundError(
                f"missing binaries required for {name} benchmark mode"
            )

    machine = machine_metadata(arguments.database_url)
    with tempfile.TemporaryDirectory(prefix="agentrix-m45-benchmark-") as temp_root:
        temp_dir = Path(temp_root)
        results: dict[str, Any] = {}
        for name in MODES:
            coordinator_binary, worker_binary = binaries[name]
            config = ModeConfig(
                name=name,
                diagnostics_enabled=name != "disabled",
                otlp_enabled=name == "otlp",
                coordinator_binary=coordinator_binary.resolve(),
                worker_binary=worker_binary.resolve(),
            )
            results[name] = await run_mode(
                config,
                base_database_url=arguments.database_url,
                samples=arguments.samples,
                warmups=arguments.warmups,
                concurrency=arguments.concurrency,
                temp_dir=temp_dir,
            )
    return {
        "benchmark": "agentrix-m4.5-observability",
        "seed": SEED,
        "measurement_units": "latencies in milliseconds; storage in bytes",
        "statistical_claim": "descriptive percentiles only; no significance claim",
        "machine": machine,
        "modes": results,
        "overhead_percent_vs_disabled": {
            name: overhead(results[name], results["disabled"])
            for name in ("local", "otlp")
        },
        "limitations": {
            "queue_wait_duration": (
                "unavailable: queued/eligible timestamp is not persisted"
            ),
            "result_submission_latency": (
                "unavailable: submission start is not persisted"
            ),
            "diagnostic_ingestion_latency": "unavailable: no submission-start boundary",
            "global_workflow_rate": "unavailable: no global aggregate metric endpoint",
            "exporter_queue_depth": "unavailable: not exposed by configured SDKs",
            "exporter_drop_count": "unavailable: not exposed by configured SDKs",
            "export_failures": (
                "OTLP receiver counts accepted exports; SDK exporter failures are "
                "not exposed as a metric"
            ),
        },
    }


def main() -> int:
    arguments = parse_args()
    try:
        report = asyncio.run(async_main(arguments))
    except Exception as error:
        message = str(error).replace(arguments.database_url, "[REDACTED_DSN]")
        message = re.sub(r"(?i)postgres(?:ql)?://[^\s\"']+", "[REDACTED_DSN]", message)
        print(
            f"observability benchmark failed: {type(error).__name__}: {message}",
            file=sys.stderr,
        )
        return 1
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if arguments.output:
        arguments.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
