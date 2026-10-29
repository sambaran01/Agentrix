"""Run reproducible durable workflow load against independent worker processes.

This harness reuses the process/log helpers from the M4.5 observability baseline.
It requires a disposable loopback PostgreSQL database and never starts or modifies
the host PostgreSQL service.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

import httpx
import psycopg

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Imports below need the repository root when this file is run by path.
from agentrix.durable import AsyncDurableClient  # noqa: E402
from agentrix.durable.errors import (  # noqa: E402
    CoordinatorTimeoutError,
    CoordinatorUnavailableError,
)
from agentrix.durable.models import WorkflowStatus  # noqa: E402
from benchmarks.distributed.workloads import (  # noqa: E402
    SEED,
    WORKLOADS,
    make_steps,
    summarize_samples,
)  # noqa: E402
from benchmarks.observability.run_baseline import (  # noqa: E402
    Process,
    create_schema,
    drop_schema,
    free_port,
    machine_metadata,
    schema_url,
    storage_bytes,
    validate_database_url,
    wait_for_coordinator,
    wait_for_workers,
)  # noqa: E402

PYTHON_HANDLER_IDS = (
    "python.agent.delay",
    "python.agent.echo",
    "python.agent.langgraph_echo",
    "python.agent.langchain_echo",
    "python.agent.otlp_delay",
    "python.agent.recover_after_crash",
    "python.agent.retry_after_timeout",
    "python.agent.wait_for_cancel",
    "python.langgraph.support-policy-rag",
    "python.langgraph.support-policy-rag.contradictory",
    "python.langgraph.support-policy-rag.empty",
    "python.langgraph.support-policy-rag.irrelevant",
    "python.langgraph.support-policy-rag.stale",
    "python.langgraph.support-policy-rag.timeout",
    "python.langgraph.support-policy-rag.unsupported-citation",
)
RETRY_HANDLER_TIMEOUT_SECONDS = 4
WORKFLOW_WAIT_TIMEOUT_SECONDS = 90
REDIS_WAKE_STREAM = "agentrix:work:wake:v1"
REDIS_MAX_RESPONSE_LINE_BYTES = 64 * 1024
REDIS_MAX_BULK_RESPONSE_BYTES = 64 * 1024
REDIS_MAX_ARRAY_LENGTH = 16
REDIS_MAX_RESPONSE_NESTING = 2


@dataclass(frozen=True)
class SampleResult:
    workflow_id: UUID | None
    workload: str
    elapsed_ms: float | None
    status: str
    step_count: int
    error_code: str | None = None


class PostgresConnectionSampler:
    """Sample total and active DB connections without including its own session."""

    def __init__(self, database_url: str, interval_seconds: float = 0.25) -> None:
        self.database_url = database_url
        self.interval_seconds = interval_seconds
        self.stop_event = threading.Event()
        self.samples: list[tuple[int, int, int]] = []
        self.errors = 0
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> dict[str, Any]:
        self.stop_event.set()
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            return {
                "status": "unavailable",
                "reason": (
                    "PostgreSQL connection sampler did not stop within 3 seconds."
                ),
                "sample_count": len(self.samples),
                "collection_errors": self.errors,
            }
        if not self.samples:
            return {
                "status": "unavailable",
                "reason": "No PostgreSQL connection samples were collected.",
                "sample_count": 0,
                "collection_errors": self.errors,
            }
        return {
            "status": "measured",
            "unit": "connections",
            "sample_count": len(self.samples),
            "max_connections_setting": max(sample[0] for sample in self.samples),
            "peak_database_connections": max(sample[1] for sample in self.samples),
            "peak_active_database_connections": max(
                sample[2] for sample in self.samples
            ),
            "collection_errors": self.errors,
        }

    def _run(self) -> None:
        query = """
            WITH sampler AS (SELECT pg_backend_pid() AS pid)
            SELECT current_setting('max_connections')::integer,
                   count(*) FILTER (WHERE activity.pid <> sampler.pid)::integer,
                   count(*) FILTER (
                       WHERE activity.pid <> sampler.pid AND activity.state = 'active'
                   )::integer
            FROM pg_stat_activity AS activity
            CROSS JOIN sampler
            WHERE activity.datname = current_database()
        """
        try:
            with psycopg.connect(
                self.database_url,
                application_name="agentrix_m46_connection_sampler",
                connect_timeout=2,
                autocommit=True,
                options="-c statement_timeout=1000",
            ) as connection:
                while not self.stop_event.is_set():
                    try:
                        row = connection.execute(query).fetchone()
                        if row is not None:
                            self.samples.append((int(row[0]), int(row[1]), int(row[2])))
                    except psycopg.Error:
                        self.errors += 1
                    self.stop_event.wait(self.interval_seconds)
        except psycopg.Error:
            self.errors += 1


class ProcessResourceSampler:
    """Record sampled process peaks during the measured interval."""

    def __init__(
        self,
        processes: list[tuple[str, Process]],
        interval_seconds: float = 0.1,
    ) -> None:
        self.processes = processes
        self.interval_seconds = interval_seconds
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.samples = 0
        self.errors = 0
        self.peak_rss_by_role: dict[str, dict[int, int]] = {}
        self.peak_aggregate_rss_by_role: dict[str, int] = {}
        self.cpu_by_role: dict[str, dict[int, tuple[float, float]]] = {}

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> dict[str, Any]:
        self.stop_event.set()
        self.thread.join(timeout=3)
        if self.thread.is_alive() or not self.samples:
            return {
                "status": "unavailable",
                "reason": (
                    "Resource sampler did not stop within 3 seconds."
                    if self.thread.is_alive()
                    else "No process resource samples were collected."
                ),
                "sample_count": self.samples,
                "collection_errors": self.errors,
            }
        by_role: dict[str, Any] = {}
        for role in sorted(self.peak_rss_by_role):
            rss = self.peak_rss_by_role[role]
            cpu = self.cpu_by_role.get(role, {})
            by_role[role] = {
                "sampled_process_count": len(rss),
                "sampled_peak_rss_bytes_by_process": rss,
                "sampled_peak_aggregate_rss_bytes": (
                    self.peak_aggregate_rss_by_role[role]
                ),
                "sampled_cpu_seconds": sum(
                    max(0.0, last - first) for first, last in cpu.values()
                ),
            }
        return {
            "status": "measured",
            "sample_count": self.samples,
            "sample_interval_seconds": self.interval_seconds,
            "collection_errors": self.errors,
            "rss_semantics": (
                "Peak of periodic RSS samples during the measured interval; "
                "shorter spikes may be missed."
            ),
            "cpu_semantics": (
                "Difference between first and last sampled cumulative process CPU "
                "times; activity after the last sample may be missed."
            ),
            "unit": {"cpu": "seconds", "rss": "bytes"},
            "by_role": by_role,
        }

    def _run(self) -> None:
        try:
            psutil = importlib.import_module("psutil")
        except ImportError:
            return
        while not self.stop_event.is_set():
            self.samples += 1
            aggregate_rss: dict[str, int] = {}
            for role, wrapper in self.processes:
                try:
                    process = psutil.Process(wrapper.process.pid)
                    memory = int(process.memory_info().rss)
                    cpu_seconds = sum(process.cpu_times()[:2])
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    self.errors += 1
                    continue
                role_rss = self.peak_rss_by_role.setdefault(role, {})
                role_rss[process.pid] = max(role_rss.get(process.pid, 0), memory)
                aggregate_rss[role] = aggregate_rss.get(role, 0) + memory
                role_cpu = self.cpu_by_role.setdefault(role, {})
                first, _last = role_cpu.get(process.pid, (cpu_seconds, cpu_seconds))
                role_cpu[process.pid] = (first, cpu_seconds)
            for role, memory in aggregate_rss.items():
                self.peak_aggregate_rss_by_role[role] = max(
                    self.peak_aggregate_rss_by_role.get(role, 0), memory
                )
            self.stop_event.wait(self.interval_seconds)


def percentile_summary(samples: list[float], unit: str) -> dict[str, Any]:
    """Summarize variability while avoiding statistical-significance claims."""
    summary = summarize_samples(samples, unit)
    mean = summary["mean"]
    standard_deviation = None
    if len(samples) >= 2:
        import statistics

        standard_deviation = statistics.stdev(samples)
    summary["standard_deviation"] = standard_deviation
    summary["coefficient_of_variation_percent"] = (
        None
        if mean in (None, 0) or standard_deviation is None
        else standard_deviation / float(mean) * 100
    )
    return summary


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("AGENTRIX_DURABLE_TEST_DATABASE_URL"),
        help="isolated loopback PostgreSQL URL; defaults to the durable E2E variable",
    )
    parser.add_argument(
        "--redis-url",
        default=os.environ.get("AGENTRIX_REDIS_URL") or None,
        help="isolated loopback Redis URL; defaults to AGENTRIX_REDIS_URL",
    )
    parser.add_argument(
        "--require-redis",
        action="store_true",
        help="fail unless Redis is configured and reachable before starting the run",
    )
    parser.add_argument("--workflows", type=int, default=100)
    parser.add_argument("--duration-seconds", type=int)
    parser.add_argument("--max-workflows", type=int)
    parser.add_argument("--warmups-per-workload", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--rust-workers", type=int, default=2)
    parser.add_argument("--python-workers", type=int, default=2)
    parser.add_argument("--database-pool-size", type=int, default=32)
    parser.add_argument(
        "--log-level",
        choices=("trace", "debug", "info", "warn", "error"),
        default="error",
    )
    parser.add_argument("--worker-concurrency", type=int, default=1)
    parser.add_argument(
        "--restart-coordinator-after",
        type=int,
        help=(
            "restart coordinator during the first in-flight batch after "
            "this many measured submissions"
        ),
    )
    parser.add_argument(
        "--crash-python-worker-after",
        type=int,
        help=(
            "crash the first Python worker during its in-flight attempt "
            "after this many submissions"
        ),
    )
    parser.add_argument(
        "--redis-outage-after",
        type=int,
        help=(
            "stop wrapper-owned disposable Redis at the next workflow-batch "
            "boundary after this measured submission threshold"
        ),
    )
    parser.add_argument("--command-timeout-seconds", type=int, default=1800)
    parser.add_argument(
        "--run-id",
        help="optional 12-character lowercase hex ID for this isolated schema",
    )
    parser.add_argument(
        "--output", type=Path, default=Path("target/distributed/m46-stress.json")
    )
    parser.add_argument(
        "--preserve-logs",
        "--retain-logs",
        dest="preserve_logs",
        action="store_true",
        help="copy sanitized coordinator and worker logs beside the report",
    )
    parser.add_argument(
        "--coordinator-binary",
        type=Path,
        default=ROOT / "target" / "debug" / _executable_name("agentrix-coordinator"),
    )
    parser.add_argument(
        "--worker-binary",
        type=Path,
        default=ROOT / "target" / "debug" / _executable_name("agentrix-worker"),
    )
    parser.add_argument(
        "--otel-coordinator-binary",
        type=Path,
        default=ROOT
        / "target"
        / "observability-otel"
        / "debug"
        / _executable_name("agentrix-coordinator"),
    )
    parser.add_argument(
        "--otel-worker-binary",
        type=Path,
        default=ROOT
        / "target"
        / "observability-otel"
        / "debug"
        / _executable_name("agentrix-worker"),
    )
    parser.add_argument(
        "--otlp",
        action="store_true",
        help="export to the harness's local OTLP receiver",
    )
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or AGENTRIX_DURABLE_TEST_DATABASE_URL is required")
    if args.duration_seconds is None and args.workflows < 1:
        parser.error("--workflows must be positive")
    if args.duration_seconds is not None and not 600 <= args.duration_seconds <= 1800:
        parser.error(
            "--duration-seconds must be 600 through 1800 for sustained profiles"
        )
    if args.max_workflows is not None and args.max_workflows < 1:
        parser.error("--max-workflows must be positive")
    if args.warmups_per_workload < 0:
        parser.error("--warmups-per-workload cannot be negative")
    if not 1 <= args.concurrency <= 1000:
        parser.error("--concurrency must be between 1 and 1000")
    if not 1 <= args.rust_workers <= 64 or not 1 <= args.python_workers <= 64:
        parser.error("Rust and Python worker counts must be between 1 and 64")
    if not 1 <= args.database_pool_size <= 100:
        parser.error("--database-pool-size must be between 1 and 100")
    if args.run_id is not None and re.fullmatch(r"[a-f0-9]{12}", args.run_id) is None:
        parser.error("--run-id must be exactly 12 lowercase hexadecimal characters")
    if not 1 <= args.worker_concurrency <= 64:
        parser.error("--worker-concurrency must be between 1 and 64")
    for name in (
        "restart_coordinator_after",
        "crash_python_worker_after",
        "redis_outage_after",
    ):
        value = getattr(args, name)
        if value is not None and value < 1:
            parser.error(f"--{name.replace('_', '-')} must be positive")
        if (
            value is not None
            and args.duration_seconds is None
            and value >= args.workflows
        ):
            parser.error(f"--{name.replace('_', '-')} must be less than --workflows")
    if not 60 <= args.command_timeout_seconds <= 7200:
        parser.error("--command-timeout-seconds must be between 60 and 7200")
    try:
        validate_database_url(args.database_url)
    except ValueError as error:
        parser.error(str(error))
    if args.redis_url is not None:
        try:
            validate_redis_url(args.redis_url)
        except ValueError as error:
            parser.error(str(error))
    elif args.require_redis:
        parser.error("--require-redis requires --redis-url or AGENTRIX_REDIS_URL")
    if args.redis_outage_after is not None and args.redis_url is None:
        parser.error("--redis-outage-after requires a configured Redis URL")
    if args.redis_outage_after is not None and not args.require_redis:
        parser.error("--redis-outage-after requires --require-redis")
    return args


def validate_redis_url(redis_url: str) -> tuple[str, int]:
    try:
        parsed = urlsplit(redis_url)
        host = parsed.hostname
        port = parsed.port or 6379
    except ValueError as error:
        raise ValueError("Redis URL must identify a loopback Redis endpoint") from error
    if (
        parsed.scheme != "redis"
        or host not in {"localhost", "127.0.0.1", "::1"}
        or not 1 <= port <= 65535
        or parsed.query
        or parsed.fragment
        or (parsed.path.strip("/") and not parsed.path.strip("/").isdigit())
    ):
        raise ValueError("Redis URL must identify a loopback Redis endpoint")
    return host, port


def _read_resp_line(reader: BinaryIO) -> bytes:
    line = reader.readline(REDIS_MAX_RESPONSE_LINE_BYTES + 3)
    if len(line) > REDIS_MAX_RESPONSE_LINE_BYTES + 2 or not line.endswith(b"\r\n"):
        raise RuntimeError("invalid or oversized Redis response line")
    return line[:-2]


def _read_resp(reader: BinaryIO, depth: int = 0) -> Any:
    if depth > REDIS_MAX_RESPONSE_NESTING:
        raise RuntimeError("Redis response nesting exceeds limit")
    prefix = reader.read(1)
    if prefix in {b"+", b"-"}:
        payload = _read_resp_line(reader)
        if prefix == b"-":
            raise RuntimeError("Redis command rejected")
        return payload.decode("utf-8", errors="replace")
    if prefix == b":":
        return int(_read_resp_line(reader))
    if prefix == b"$":
        length = int(_read_resp_line(reader))
        if length == -1:
            return None
        if length < -1:
            raise RuntimeError("invalid Redis bulk response length")
        if length > REDIS_MAX_BULK_RESPONSE_BYTES:
            raise RuntimeError("Redis bulk response exceeds limit")
        payload = reader.read(length)
        if len(payload) != length or reader.read(2) != b"\r\n":
            raise RuntimeError("invalid Redis bulk response")
        return payload
    if prefix == b"*":
        length = int(_read_resp_line(reader))
        if length == -1:
            return None
        if length < -1:
            raise RuntimeError("invalid Redis array response length")
        if length > REDIS_MAX_ARRAY_LENGTH:
            raise RuntimeError("Redis array response exceeds limit")
        return [_read_resp(reader, depth + 1) for _ in range(length)]
    raise RuntimeError("unsupported Redis response")


class _RedisWireConnection:
    """Small RESP2 client for bounded local benchmark probes."""

    def __init__(self, redis_url: str, address: tuple[str, int]) -> None:
        parsed = urlsplit(redis_url)
        self.socket = socket.create_connection(address, timeout=2)
        self.socket.settimeout(2)
        self.reader = self.socket.makefile("rb")
        try:
            if parsed.username is not None or parsed.password is not None:
                username = unquote(parsed.username or "")
                password = unquote(parsed.password or "")
                auth = ("AUTH", username, password) if username else ("AUTH", password)
                if self.command(*auth) != "OK":
                    raise RuntimeError("Redis authentication failed")
            database = parsed.path.strip("/")
            if database and self.command("SELECT", database) != "OK":
                raise RuntimeError("Redis database selection failed")
        except Exception:
            self.close()
            raise

    def command(self, *parts: str) -> Any:
        encoded = [part.encode("utf-8") for part in parts]
        request = b"*" + str(len(encoded)).encode() + b"\r\n"
        request += b"".join(
            b"$" + str(len(part)).encode() + b"\r\n" + part + b"\r\n"
            for part in encoded
        )
        self.socket.sendall(request)
        return _read_resp(self.reader)

    def close(self) -> None:
        self.reader.close()
        self.socket.close()


def _preflight_redis(redis_url: str, address: tuple[str, int]) -> None:
    connection: _RedisWireConnection | None = None
    try:
        connection = _RedisWireConnection(redis_url, address)
        if connection.command("PING") != "PONG":
            raise RuntimeError("Redis PING failed")
    except (OSError, RuntimeError, ValueError):
        raise RuntimeError(
            "configured loopback Redis did not pass the bounded PING preflight"
        ) from None
    finally:
        if connection is not None:
            connection.close()


def _stop_m62_redis_container(container_name: str) -> None:
    match = re.fullmatch(r"agentrix-m62-redis-([a-f0-9]{32})", container_name)
    if match is None:
        raise ValueError("Redis outage requires the wrapper-owned disposable container")
    ownership = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            '{{.Name}}|{{index .Config.Labels "com.agentrix.m62-run"}}',
            container_name,
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    observed_name, separator, observed_label = ownership.stdout.strip().partition("|")
    if (
        ownership.returncode != 0
        or separator != "|"
        or observed_name.lstrip("/") != container_name
        or observed_label != match.group(1)
    ):
        raise RuntimeError(
            "Redis outage refused: disposable container ownership was not verified"
        )
    stopped = subprocess.run(
        ["docker", "stop", "--time", "5", container_name],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if stopped.returncode != 0:
        raise RuntimeError(
            "Redis outage could not stop the verified disposable container"
        )


def _wait_for_redis_unavailable(
    redis_url: str, address: tuple[str, int], timeout_seconds: float = 15
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            _preflight_redis(redis_url, address)
        except RuntimeError:
            return
        time.sleep(0.1)
    raise TimeoutError(
        "Redis continued to answer PING after its disposable container stopped"
    )


def _wait_for_post_outage_attempt(
    database_url: str,
    expected_worker_ids: set[str],
    timeout_seconds: float = 30,
) -> dict[str, str | int]:
    deadline = time.monotonic() + timeout_seconds
    query = """
        SELECT id::text, workflow_run_id::text, worker_id::text,
               fencing_token, started_at
        FROM workflow_step_attempts
        WHERE started_at >= %s
        ORDER BY started_at
        LIMIT 1
    """
    with psycopg.connect(
        database_url,
        connect_timeout=3,
        autocommit=True,
    ) as connection:
        connection.execute("SET statement_timeout = '1s'")
        outage_started_at = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        while time.monotonic() < deadline:
            row = connection.execute(query, (outage_started_at,)).fetchone()
            if row is not None:
                attempt_id, workflow_run_id, worker_id, fence, started_at = row
                if worker_id not in expected_worker_ids:
                    raise RuntimeError(
                        "post-outage PostgreSQL attempt has unexpected "
                        "worker attribution"
                    )
                return {
                    "attempt_id": str(attempt_id),
                    "workflow_run_id": str(workflow_run_id),
                    "worker_id": str(worker_id),
                    "fencing_token": int(fence),
                    "started_at_utc": started_at.isoformat(),
                    "outage_started_at_utc": outage_started_at.isoformat(),
                }
            time.sleep(0.05)
    raise TimeoutError(
        "no PostgreSQL attempt was persisted while Redis was verified unavailable"
    )


def _parse_redis_client_count(info: bytes) -> int:
    for line in info.decode("utf-8", errors="replace").splitlines():
        if line.startswith("connected_clients:"):
            return int(line.partition(":")[2])
    raise RuntimeError("Redis INFO response omitted connected_clients")


def summarize_redis_samples(
    samples: list[tuple[float, int, int]], collection_errors: int
) -> dict[str, Any]:
    if not samples:
        return {
            "status": "unavailable",
            "reason": "No Redis usage samples were collected.",
            "sample_count": 0,
            "collection_errors": collection_errors,
            "connected_clients": None,
            "wake_stream_length": None,
        }
    clients = [sample[1] for sample in samples]
    stream_lengths = [sample[2] for sample in samples]
    return {
        "status": "measured" if collection_errors == 0 else "partial",
        "sample_count": len(samples),
        "sample_interval_seconds": samples[1][0] - samples[0][0]
        if len(samples) > 1
        else None,
        "collection_errors": collection_errors,
        "connected_clients": {
            "unit": "clients",
            "includes_harness_sampler_connection": True,
            "initial": clients[0],
            "peak": max(clients),
            "final": clients[-1],
        },
        "wake_stream_length": {
            "stream": REDIS_WAKE_STREAM,
            "unit": "entries",
            "initial": stream_lengths[0],
            "peak": max(stream_lengths),
            "final": stream_lengths[-1],
            "delta": stream_lengths[-1] - stream_lengths[0],
        },
        "scope": (
            "Redis INFO connected_clients is server-wide. Use a dedicated Redis "
            "instance to attribute counts to this run."
        ),
    }


class RedisMetricsSampler:
    """Sample connection count and wake stream length on one bounded connection."""

    def __init__(
        self,
        redis_url: str,
        address: tuple[str, int],
        interval_seconds: float = 0.25,
    ) -> None:
        self.redis_url = redis_url
        self.address = address
        self.interval_seconds = interval_seconds
        self.stop_event = threading.Event()
        self.ready_event = threading.Event()
        self.samples: list[tuple[float, int, int]] = []
        self.errors = 0
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self.thread.start()
        self.ready_event.wait(timeout=3)

    def stop(self) -> dict[str, Any]:
        self.stop_event.set()
        self.thread.join(timeout=5)
        if self.thread.is_alive():
            return {
                "status": "unavailable",
                "reason": "Redis metrics sampler did not stop within 5 seconds.",
                "sample_count": len(self.samples),
                "collection_errors": self.errors,
            }
        return summarize_redis_samples(self.samples, self.errors)

    def _run(self) -> None:
        connection: _RedisWireConnection | None = None
        while not self.stop_event.is_set():
            try:
                if connection is None:
                    connection = _RedisWireConnection(self.redis_url, self.address)
                info = connection.command("INFO", "clients")
                stream_length = connection.command("XLEN", REDIS_WAKE_STREAM)
                if not isinstance(info, bytes) or not isinstance(stream_length, int):
                    raise RuntimeError("Redis metrics response had an unexpected type")
                self.samples.append(
                    (
                        time.monotonic(),
                        _parse_redis_client_count(info),
                        stream_length,
                    )
                )
            except (OSError, RuntimeError, ValueError):
                self.errors += 1
                if connection is not None:
                    connection.close()
                    connection = None
            finally:
                self.ready_event.set()
            self.stop_event.wait(
                max(self.interval_seconds, 1.0)
                if connection is None
                else self.interval_seconds
            )
        if connection is not None:
            connection.close()


async def run_stress(args: argparse.Namespace) -> dict[str, Any]:
    database_url = str(args.database_url)
    _require_pgvector(database_url)
    redis_address = None
    redis_container_name: str | None = None
    if args.redis_url is not None:
        redis_address = validate_redis_url(args.redis_url)
        _preflight_redis(args.redis_url, redis_address)
    elif args.require_redis:
        raise ValueError("Redis is required for this M6 run")
    if args.redis_outage_after is not None:
        redis_container_name = os.environ.get("AGENTRIX_M62_REDIS_CONTAINER")
        if (
            args.redis_url is None
            or redis_container_name is None
            or re.fullmatch(r"agentrix-m62-redis-[a-f0-9]{32}", redis_container_name)
            is None
        ):
            raise ValueError(
                "Redis outage requires a wrapper-owned disposable Redis container"
            )
    coordinator_binary = (
        args.otel_coordinator_binary if args.otlp else args.coordinator_binary
    )
    worker_binary = args.otel_worker_binary if args.otlp else args.worker_binary
    if not coordinator_binary.is_file():
        raise FileNotFoundError(
            f"coordinator binary does not exist: {coordinator_binary}"
        )
    if not worker_binary.is_file():
        raise FileNotFoundError(f"worker binary does not exist: {worker_binary}")

    run_id = args.run_id or uuid4().hex[:12]
    schema_name = f"agentrix_m46_stress_{run_id}"
    scoped_url = schema_url(database_url, schema_name)
    token = f"m46-stress-{uuid4().hex}-worker-token"
    coordinator_port = free_port()
    base_url = f"http://127.0.0.1:{coordinator_port}"
    rust_ids = [uuid4() for _ in range(args.rust_workers)]
    python_ids = [uuid4() for _ in range(args.python_workers)]
    worker_ids = set(rust_ids + python_ids)
    processes: list[Process] = []
    process_roles: list[tuple[str, Process]] = []
    fault_events: list[dict[str, Any]] = []
    receiver: Any | None = None
    redis_sampler: RedisMetricsSampler | None = None
    redis_usage: dict[str, Any] = {
        "status": "not_configured",
        "reason": "Redis wake hints are disabled for this run.",
        "connected_clients": None,
        "wake_stream_length": None,
    }
    output_path = Path(args.output)
    if not output_path.is_absolute():
        output_path = ROOT / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.TemporaryDirectory(prefix="agentrix-m46-stress-")
    temp_dir = Path(temp.name)
    schema_created = False
    report: dict[str, Any] | None = None
    try:
        create_schema(database_url, schema_name)
        schema_created = True
        if args.otlp:
            from benchmarks.observability.otel_receiver import OtlpReceiver

            receiver = OtlpReceiver()
            receiver.start()

        coordinator_environment = {
            **os.environ,
            "AGENTRIX_DATABASE_URL": scoped_url,
            "AGENTRIX_DATABASE_POOL_SIZE": str(args.database_pool_size),
            "AGENTRIX_DATABASE_CONNECT_TIMEOUT_SECS": "3",
            "AGENTRIX_DATABASE_OPERATION_TIMEOUT_SECS": "10",
            "AGENTRIX_PERSISTENCE_MODE": "postgres",
            "AGENTRIX_EXECUTION_MODE": "remote",
            "AGENTRIX_HTTP_ADDR": f"127.0.0.1:{coordinator_port}",
            "AGENTRIX_ENVIRONMENT": "test",
            "AGENTRIX_DATABASE_MIGRATION_MODE": "apply",
            "AGENTRIX_WORKER_CONTROL_PLANE": "enabled",
            "AGENTRIX_WORKER_AUTH_TOKEN": token,
            "AGENTRIX_WORKER_HEARTBEAT_SECS": "1",
            "AGENTRIX_WORKER_LEASE_SECS": "12",
            "AGENTRIX_WORKER_EXPIRATION_SCAN_SECS": "1",
            "AGENTRIX_WORKER_POLL_INTERVAL_MS": "50",
            "AGENTRIX_WORKFLOW_LEASE_SECS": "20",
            "AGENTRIX_WORKFLOW_HEARTBEAT_SECS": "2",
            "AGENTRIX_STEP_HANDLER_TIMEOUT_SECS": str(RETRY_HANDLER_TIMEOUT_SECONDS),
            "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST": ",".join(PYTHON_HANDLER_IDS),
            "AGENTRIX_LOG_LEVEL": args.log_level,
            "AGENTRIX_LOG_FORMAT": "json",
            "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
            "AGENTRIX_OTEL_EXPORTER": "otlp" if args.otlp else "none",
            "AGENTRIX_OTEL_MAX_QUEUE_SIZE": "64",
            "AGENTRIX_OTEL_MAX_BATCH_SIZE": "16",
            "AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS": "2",
        }
        coordinator_environment.pop("AGENTRIX_REDIS_URL", None)
        if args.redis_url is not None:
            coordinator_environment["AGENTRIX_REDIS_URL"] = args.redis_url
        if args.otlp:
            assert receiver is not None
            coordinator_environment["AGENTRIX_OTEL_ENDPOINT"] = receiver.http_endpoint

        secrets = (database_url, scoped_url, token) + (
            (args.redis_url,) if args.redis_url is not None else ()
        )
        coordinator = Process(
            [str(coordinator_binary)],
            coordinator_environment,
            temp_dir / "coordinator.log",
            secrets,
        )
        processes.append(coordinator)
        process_roles.append(("coordinator", coordinator))
        wait_for_coordinator(base_url, coordinator, timeout=30)

        worker_environment = {
            **os.environ,
            "AGENTRIX_WORKER_AUTH_TOKEN": token,
            "AGENTRIX_WORKER_HEARTBEAT_SECS": "1",
            "AGENTRIX_WORKER_POLL_SECS": "0.05",
            "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "3",
            "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "60",
            "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "3",
            "AGENTRIX_WORKER_MAX_CONCURRENCY": str(args.worker_concurrency),
            "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
            "AGENTRIX_OTEL_EXPORTER": "otlp" if args.otlp else "none",
            "AGENTRIX_OTEL_MAX_QUEUE_SIZE": "64",
            "AGENTRIX_OTEL_MAX_BATCH_SIZE": "16",
            "AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS": "2",
        }
        worker_environment.pop("AGENTRIX_REDIS_URL", None)
        if args.redis_url is not None:
            worker_environment["AGENTRIX_REDIS_URL"] = args.redis_url
        existing_pythonpath = worker_environment.get("PYTHONPATH")
        worker_environment["PYTHONPATH"] = os.pathsep.join(
            value for value in (str(ROOT), existing_pythonpath) if value
        )
        if args.otlp:
            assert receiver is not None
            worker_environment["AGENTRIX_OTEL_ENDPOINT"] = receiver.grpc_endpoint

        for index, worker_id in enumerate(rust_ids):
            worker = Process(
                [str(worker_binary)],
                {
                    **worker_environment,
                    "AGENTRIX_WORKER_ID": str(worker_id),
                    "AGENTRIX_COORDINATOR_URL": base_url,
                    "AGENTRIX_WORKER_HANDLER_IDS": "json.identity",
                    "AGENTRIX_WORKER_EXECUTION_ENABLED": "true",
                    "RUST_LOG": args.log_level,
                },
                temp_dir / f"rust-worker-{index}.log",
                secrets,
            )
            processes.append(worker)
            process_roles.append(("rust_worker", worker))

        python_entrypoint = Path(sys.executable).with_name(_executable_name("agentrix"))
        if not python_entrypoint.is_file():
            raise FileNotFoundError("installed `agentrix` console script is required")
        python_registry = (
            "benchmarks.distributed.workers:build_distributed_stress_registry"
        )
        for index, worker_id in enumerate(python_ids):
            worker = Process(
                [str(python_entrypoint), "worker", "start", "--app", python_registry],
                {
                    **worker_environment,
                    "AGENTRIX_WORKER_ID": str(worker_id),
                    "AGENTRIX_COORDINATOR_URL": base_url,
                    "AGENTRIX_BENCHMARK_TIMING_FILE": str(
                        temp_dir / f"python-worker-{index}.timings.jsonl"
                    ),
                },
                temp_dir / f"python-worker-{index}.log",
                secrets,
            )
            processes.append(worker)
            process_roles.append(("python_worker", worker))

        wait_for_workers(
            base_url,
            token,
            processes[1:],
            worker_ids,
            timeout=30,
        )
        _ensure_alive(processes, "worker registration")

        from agentrix.durable import AsyncDurableClient

        workflow_results: list[SampleResult] = []
        workload_by_workflow: dict[UUID, str] = {}
        async with AsyncDurableClient(base_url) as client:
            warmup_index = -1
            for _ in range(args.warmups_per_workload):
                for workload in WORKLOADS:
                    warmup = await _run_sample(
                        client,
                        workload=workload,
                        sample_index=warmup_index,
                    )
                    if warmup.status != WorkflowStatus.COMPLETED.value:
                        raise RuntimeError(
                            f"warm-up workload {workload} failed ({warmup.error_code})"
                        )
                    warmup_index -= 1

            storage_before = _storage_snapshot(scoped_url)
            process_before = _process_snapshot(process_roles)
            connection_sampler = PostgresConnectionSampler(scoped_url)
            resource_sampler = ProcessResourceSampler(process_roles)
            connection_sampler.start()
            resource_sampler.start()
            if args.redis_url is not None and redis_address is not None:
                redis_sampler = RedisMetricsSampler(args.redis_url, redis_address)
                redis_sampler.start()
            measurement_started = time.perf_counter()
            deadline = (
                measurement_started + args.duration_seconds
                if args.duration_seconds is not None
                else None
            )
            next_sample_index = 0
            measured_target = args.workflows
            coordinator_restarted = False
            python_worker_crashed = False
            redis_outage_injected = False
            while True:
                if deadline is None and next_sample_index >= measured_target:
                    break
                if deadline is not None and time.perf_counter() >= deadline:
                    break
                if (
                    args.max_workflows is not None
                    and next_sample_index >= args.max_workflows
                ):
                    break
                batch_size = min(args.concurrency, measured_target - next_sample_index)
                if deadline is not None:
                    batch_size = args.concurrency
                    if args.max_workflows is not None:
                        batch_size = min(
                            batch_size, args.max_workflows - next_sample_index
                        )
                if batch_size <= 0:
                    break
                _ensure_alive(processes, "workflow submission")
                indices = range(next_sample_index, next_sample_index + batch_size)
                inject_coordinator = (
                    args.restart_coordinator_after is not None
                    and not coordinator_restarted
                    and next_sample_index >= args.restart_coordinator_after
                )
                inject_worker = (
                    args.crash_python_worker_after is not None
                    and not python_worker_crashed
                    and next_sample_index >= args.crash_python_worker_after
                )
                inject_redis_outage = (
                    args.redis_outage_after is not None
                    and not redis_outage_injected
                    and next_sample_index >= args.redis_outage_after
                )
                submissions_complete = asyncio.Event()
                mark_submitted = _submission_notifier(batch_size, submissions_complete)

                fault_tasks: list[asyncio.Task[dict[str, Any]]] = []
                if inject_coordinator:
                    fault_tasks.append(
                        asyncio.create_task(
                            _restart_coordinator_during_claim(
                                submissions_complete,
                                scoped_url,
                                processes,
                                process_roles,
                                coordinator_environment,
                                coordinator_binary,
                                base_url,
                                temp_dir,
                                secrets,
                            )
                        )
                    )
                    coordinator_restarted = True
                if inject_worker:
                    fault_tasks.append(
                        asyncio.create_task(
                            _crash_python_worker_during_claim(
                                submissions_complete,
                                scoped_url,
                                processes,
                                python_ids[0],
                                processes[1 + args.rust_workers],
                            )
                        )
                    )
                    python_worker_crashed = True
                if inject_redis_outage:
                    assert redis_container_name is not None
                    assert args.redis_url is not None
                    assert redis_address is not None
                    fault_tasks.append(
                        asyncio.create_task(
                            _inject_redis_outage_after_submission(
                                submissions_complete,
                                next_sample_index + batch_size,
                                redis_container_name,
                                args.redis_url,
                                redis_address,
                                scoped_url,
                                {str(worker_id) for worker_id in worker_ids},
                            )
                        )
                    )
                    redis_outage_injected = True
                batch = await asyncio.gather(
                    *(
                        _run_sample(
                            client,
                            workload=WORKLOADS[index % len(WORKLOADS)],
                            sample_index=index,
                            on_submitted=mark_submitted if fault_tasks else None,
                            tolerate_coordinator_outage=inject_coordinator,
                        )
                        for index in indices
                    )
                )
                if fault_tasks:
                    fault_events.extend(await asyncio.gather(*fault_tasks))
                workflow_results.extend(batch)
                for sample in batch:
                    if sample.workflow_id is not None:
                        workload_by_workflow[sample.workflow_id] = sample.workload
                next_sample_index += batch_size

            measurement_ended = time.perf_counter()
            connection_metrics = connection_sampler.stop()
            sampled_resources = resource_sampler.stop()
            if redis_sampler is not None:
                redis_usage = redis_sampler.stop()
                redis_sampler = None
            process_after = _process_snapshot(process_roles)
            storage_after = _storage_snapshot(scoped_url)

        shutdown_samples = []
        for process in reversed(processes[1:]):
            stop_started = time.perf_counter()
            process.stop()
            shutdown_samples.append((time.perf_counter() - stop_started) * 1000)
        stop_started = time.perf_counter()
        coordinator_process = processes[0]
        coordinator_process.stop()
        shutdown_samples.append((time.perf_counter() - stop_started) * 1000)
        receiver_metrics = receiver.snapshot() if receiver is not None else None

        evidence = _workflow_evidence(scoped_url, workload_by_workflow)
        metrics = _build_metrics(
            workflow_results,
            evidence,
            workload_by_workflow,
            database_url=scoped_url,
            measured_duration_seconds=measurement_ended - measurement_started,
            timing_paths=[
                temp_dir / f"python-worker-{index}.timings.jsonl"
                for index in range(args.python_workers)
            ],
        )
        violations = _invariants(
            evidence,
            worker_ids=worker_ids,
            rust_ids=set(rust_ids),
            python_ids=set(python_ids),
            workflow_results=workflow_results,
        )
        failures = sum(
            1
            for sample in workflow_results
            if sample.status != WorkflowStatus.COMPLETED.value
        )
        requested_faults = sum(
            value is not None
            for value in (
                args.restart_coordinator_after,
                args.crash_python_worker_after,
                args.redis_outage_after,
            )
        )
        redis_measurement_valid = (
            not args.require_redis or redis_usage.get("sample_count", 0) > 0
        )
        redis_outage_evidence_valid = args.redis_outage_after is None or any(
            event.get("type") == "redis_outage"
            and event.get("redis_ping_unavailable_verified") is True
            and event.get("postgres_claim_after_outage") is not None
            for event in fault_events
        )
        report = {
            "schema_version": "agentrix-distributed-stress/v1",
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "status": (
                "passed"
                if failures == 0
                and _all_invariants_passed(violations)
                and len(fault_events) == requested_faults
                and redis_measurement_valid
                and redis_outage_evidence_valid
                else "failed"
            ),
            "seed": SEED,
            "environment": {
                **machine_metadata(database_url),
                "pgvector_version": _pgvector_version(database_url),
                "python_worker_package_version": _python_package_version(),
                "database_name": urlsplit(database_url).path.lstrip("/"),
                "isolated_schema": schema_name,
            },
            "topology": {
                "coordinator_processes": 1,
                "rust_worker_processes": len(rust_ids),
                "python_worker_processes": len(python_ids),
                "registered_worker_count": len(worker_ids),
                "worker_concurrency": args.worker_concurrency,
                "independent_os_processes": True,
                "registered_before_workload_submission": True,
                "coordinator_binary": str(coordinator_binary),
                "worker_binary": str(worker_binary),
            },
            "profile": {
                "requested_concurrency": args.concurrency,
                "measured_workflows": len(workflow_results),
                "warmups_per_workload": args.warmups_per_workload,
                "warmups_excluded_from_measurements": True,
                "sustained_duration_seconds": args.duration_seconds,
                "database_pool_size": args.database_pool_size,
                "log_level": args.log_level,
                "preserve_logs": args.preserve_logs,
                "measured_duration_seconds": measurement_ended - measurement_started,
                "otel_export_enabled": args.otlp,
                "diagnostics_enabled": True,
                "workloads": list(WORKLOADS),
                "paid_external_llm_calls": 0,
            },
            "redis_wake_hints": {
                "mode": "loopback_streams" if redis_address is not None else "disabled",
                "preflight": "passed" if redis_address is not None else "not_run",
                "host": None if redis_address is None else redis_address[0],
                "port": None if redis_address is None else redis_address[1],
                "hint_consumption": "not_observed_by_load_harness",
            },
            "redis_usage": redis_usage,
            "fault_events": fault_events,
            "fault_schedule": {
                "restart_coordinator_after_submissions": (
                    args.restart_coordinator_after
                ),
                "crash_python_worker_after_submissions": (
                    args.crash_python_worker_after
                ),
                "redis_outage_after_submissions": args.redis_outage_after,
                "requested_fault_count": requested_faults,
                "observed_fault_count": len(fault_events),
            },
            "metrics": metrics,
            "postgres_connection_usage": connection_metrics,
            "postgres_storage": {
                "status": "measured",
                "unit": "bytes",
                "database_bytes_before": storage_before["database_bytes"],
                "database_bytes_after": storage_after["database_bytes"],
                "database_growth_bytes": (
                    storage_after["database_bytes"] - storage_before["database_bytes"]
                ),
                "diagnostic_table_bytes_before": storage_before["diagnostic_bytes"],
                "diagnostic_table_bytes_after": storage_after["diagnostic_bytes"],
                "diagnostic_table_growth_bytes": (
                    storage_after["diagnostic_bytes"]
                    - storage_before["diagnostic_bytes"]
                ),
                "diagnostic_rows_before": storage_before["diagnostic_rows"],
                "diagnostic_rows_after": storage_after["diagnostic_rows"],
            },
            "process_resources": _resource_delta(
                process_roles, process_before, process_after
            ),
            "sampled_process_resources": sampled_resources,
            "exporter": {
                "queue_capacity": 64 if args.otlp else None,
                "batch_capacity": 16 if args.otlp else None,
                "export_timeout_seconds": 2 if args.otlp else None,
                "queue_depth": None,
                "dropped_span_count": None,
                "queue_metrics_status": (
                    "unavailable from the configured SDK processors"
                ),
                "receiver_counts": receiver_metrics,
                "shutdown_latency": percentile_summary(shutdown_samples, "ms"),
            },
            "unavailable_metrics": {
                "queue_depth": "No coordinator queue metric is exposed.",
                "claim_request_latency": (
                    "No persisted claim-request/claim-response boundary exists."
                ),
                "queue_wait": (
                    "First-step creation-to-attempt-start latency is reported; "
                    "per-step eligibility time is not persisted."
                ),
                "result_submission_latency": (
                    "No persisted worker submission-start timestamp exists."
                ),
                "global_workflow_rate": (
                    "Only this harness's completed workflow throughput is measured."
                ),
                "rust_handler_execution_latency": (
                    "Rust worker handler duration is not separately emitted; "
                    "persisted attempt start-to-commit is reported."
                ),
            },
            "invariant_checks": violations,
            "failure_count": failures,
            "statistical_note": (
                "Descriptive local measurements only; no statistical "
                "significance or capacity claim."
            ),
        }
        output_path.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return report
    except Exception:
        _preserve_failure_logs(processes, output_path)
        raise
    finally:
        if redis_sampler is not None:
            redis_sampler.stop()
        for process in reversed(processes):
            process.stop()
        if args.preserve_logs:
            _preserve_process_logs(processes, output_path)
        if receiver is not None:
            receiver.stop()
        if schema_created:
            drop_schema(database_url, schema_name)
        temp.cleanup()


def _submission_notifier(expected: int, event: asyncio.Event) -> Callable[[], None]:
    submitted = 0

    def mark() -> None:
        nonlocal submitted
        submitted += 1
        if submitted == expected:
            event.set()

    return mark


async def _inject_redis_outage_after_submission(
    submissions_complete: asyncio.Event,
    submitted_workflow_count: int,
    container_name: str,
    redis_url: str,
    redis_address: tuple[str, int],
    database_url: str,
    expected_worker_ids: set[str],
) -> dict[str, Any]:
    await asyncio.wait_for(submissions_complete.wait(), timeout=30)
    await asyncio.to_thread(_stop_m62_redis_container, container_name)
    await asyncio.to_thread(
        _wait_for_redis_unavailable,
        redis_url,
        redis_address,
    )
    post_outage_attempt = await asyncio.to_thread(
        _wait_for_post_outage_attempt,
        database_url,
        expected_worker_ids,
    )
    return {
        "type": "redis_outage",
        "trigger": "submitted_batch",
        "submitted_workflow_count": submitted_workflow_count,
        "container_ownership_verified": True,
        "redis_ping_unavailable_verified": True,
        "postgres_claim_after_outage": post_outage_attempt,
        "timestamp_utc": datetime.now(UTC).isoformat(),
    }


def _wait_for_running_attempt(database_url: str, worker_id: UUID | None) -> str:
    deadline = time.monotonic() + 30
    query = """
        SELECT id::text
        FROM workflow_step_attempts
        WHERE status = 'RUNNING'
          AND (%s::uuid IS NULL OR worker_id = %s::uuid)
        ORDER BY started_at DESC
        LIMIT 1
    """
    with psycopg.connect(
        database_url,
        connect_timeout=3,
        autocommit=True,
    ) as connection:
        connection.execute("SET statement_timeout = '1s'")
        while time.monotonic() < deadline:
            row = connection.execute(
                query, (str(worker_id) if worker_id else None,) * 2
            ).fetchone()
            if row is not None:
                return str(row[0])
            time.sleep(0.05)
    raise TimeoutError("no active attempt observed for deterministic process fault")


def _crash_process(wrapper: Process) -> dict[str, Any]:
    # A Windows console launcher may own a separate Python interpreter process.
    # Capture exact owned identities before termination; never kill by process name.
    import psutil

    if wrapper.process.poll() is not None:
        raise RuntimeError("target process exited before crash injection")
    parent = psutil.Process(wrapper.process.pid)
    if getattr(wrapper, "_created_time", parent.create_time()) != parent.create_time():
        raise RuntimeError("target process identity changed before crash injection")
    owned = [*parent.children(recursive=True), parent]
    identities = [(item.pid, item.create_time()) for item in owned]
    for pid, created in reversed(identities[:-1]):
        try:
            item = psutil.Process(pid)
            if item.create_time() == created:
                item.kill()
        except psutil.NoSuchProcess:
            pass
    wrapper.process.kill()
    wrapper.process.wait(timeout=5)
    survivors = []
    for pid, created in identities:
        try:
            item = psutil.Process(pid)
            if item.create_time() == created:
                item.wait(timeout=5)
        except psutil.NoSuchProcess:
            pass
        except psutil.TimeoutExpired:
            survivors.append(pid)
    wrapper.log.close()
    wrapper.stopped = True
    if survivors:
        raise RuntimeError("owned processes survived crash injection")
    return {
        "captured_process_count": len(identities),
        "all_captured_processes_exited": True,
        "captured_pids": [pid for pid, _ in identities],
    }


async def _restart_coordinator_during_claim(
    submissions_complete: asyncio.Event,
    database_url: str,
    processes: list[Process],
    process_roles: list[tuple[str, Process]],
    environment: dict[str, str],
    binary: Path,
    base_url: str,
    temp_dir: Path,
    secrets: tuple[str, ...],
) -> dict[str, Any]:
    await asyncio.wait_for(submissions_complete.wait(), timeout=30)
    attempt_id = await asyncio.to_thread(_wait_for_running_attempt, database_url, None)
    previous = processes[0]
    old_pid = previous.process.pid
    started = time.perf_counter()
    await asyncio.to_thread(_crash_process, previous)
    replacement = Process(
        [str(binary)], environment, temp_dir / "coordinator-restarted.log", secrets
    )
    processes[0] = replacement
    process_roles[0] = ("coordinator", replacement)
    await asyncio.to_thread(wait_for_coordinator, base_url, replacement, 30)
    return {
        "type": "coordinator_crash_restart",
        "trigger": "persisted_running_attempt_after_batch_submission",
        "observed_attempt_id": attempt_id,
        "old_pid": old_pid,
        "new_pid": replacement.process.pid,
        "coordinator_ready_after_ms": (time.perf_counter() - started) * 1000,
        "workflow_recovery_latency_ms": None,
        "workflow_recovery_latency_status": "not_measured_by_this_hook",
    }


async def _crash_python_worker_during_claim(
    submissions_complete: asyncio.Event,
    database_url: str,
    processes: list[Process],
    worker_id: UUID,
    target: Process,
) -> dict[str, Any]:
    await asyncio.wait_for(submissions_complete.wait(), timeout=30)
    attempt_id = await asyncio.to_thread(
        _wait_for_running_attempt, database_url, worker_id
    )
    termination = await asyncio.to_thread(_crash_process, target)
    processes.remove(target)
    return {
        "type": "python_worker_crash",
        "process_termination": termination,
        "trigger": "persisted_running_attempt_after_batch_submission",
        "observed_attempt_id": attempt_id,
        "worker_id": str(worker_id),
        "pid": target.process.pid,
        "recovery_latency_ms": None,
        "recovery_latency_status": "not_measured_by_this_hook",
    }


async def _wait_during_coordinator_restart(
    client: AsyncDurableClient,
    workflow_id: UUID,
    timeout_seconds: float = WORKFLOW_WAIT_TIMEOUT_SECONDS,
) -> Any:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            workflow = await client.get_workflow(workflow_id)
        except (CoordinatorUnavailableError, CoordinatorTimeoutError):
            await asyncio.sleep(0.05)
            continue
        if (
            workflow.status.is_terminal
            or workflow.status is WorkflowStatus.NEEDS_ATTENTION
        ):
            return workflow
        await asyncio.sleep(0.05)
    raise TimeoutError(
        "workflow did not reach terminal state after coordinator restart"
    )


async def _run_sample(
    client: AsyncDurableClient,
    *,
    workload: str,
    sample_index: int,
    on_submitted: Callable[[], None] | None = None,
    tolerate_coordinator_outage: bool = False,
) -> SampleResult:
    steps = make_steps(workload, sample_index)
    started = time.perf_counter_ns()
    workflow_id: UUID | None = None
    try:
        workflow = await client.create_workflow(
            name=f"m46-stress-{workload}-{sample_index}",
            steps=steps,
            input={"fixture_seed": SEED, "sample_index": sample_index},
        )
        workflow_id = workflow.id
        if on_submitted is not None:
            on_submitted()
        if tolerate_coordinator_outage:
            completed = await _wait_during_coordinator_restart(client, workflow.id)
        else:
            completed = await client.wait_for_workflow(
                workflow.id,
                timeout=WORKFLOW_WAIT_TIMEOUT_SECONDS,
                poll_interval=0.05,
            )
        elapsed = (time.perf_counter_ns() - started) / 1_000_000
        if completed.status is not WorkflowStatus.COMPLETED:
            return SampleResult(
                workflow.id,
                workload,
                elapsed,
                completed.status.value,
                len(steps),
                f"terminal_status_{completed.status.value.lower()}",
            )
        results = await client.list_results(workflow.id)
        validation_error = _validate_results(workload, sample_index, steps, results)
        if validation_error is not None:
            return SampleResult(
                workflow.id,
                workload,
                elapsed,
                "result_validation_failed",
                len(steps),
                validation_error,
            )
        return SampleResult(
            workflow.id,
            workload,
            elapsed,
            WorkflowStatus.COMPLETED.value,
            len(steps),
        )
    except (
        httpx.HTTPError,
        CoordinatorUnavailableError,
        CoordinatorTimeoutError,
        TimeoutError,
        RuntimeError,
        ValueError,
    ) as error:
        elapsed = (time.perf_counter_ns() - started) / 1_000_000
        return SampleResult(
            workflow_id,
            workload,
            elapsed,
            "execution_error",
            len(steps),
            type(error).__name__.lower(),
        )


def _validate_results(
    workload: str,
    sample_index: int,
    steps: list[Any],
    results: list[Any],
) -> str | None:
    if len(results) != len(steps):
        return "result_count_mismatch"
    if workload == "pure":
        for ordinal, result in enumerate(results, start=1):
            output = result.output
            if not isinstance(output, dict) or output.get("echo") != {
                "sample": sample_index,
                "value": steps[ordinal - 1].input["value"],
                "ordinal": ordinal,
            }:
                return "pure_output_mismatch"
    elif workload == "mixed":
        if results[0].output != steps[0].input:
            return "rust_identity_output_mismatch"
        if results[1].output != {"echo": steps[1].input}:
            return "python_echo_output_mismatch"
    elif workload in {"langgraph", "diagnostic"}:
        if not all(isinstance(result.output, dict) for result in results):
            return "langgraph_output_not_object"
    elif workload == "rag":
        output = results[0].output
        if not isinstance(output, dict) or output.get("citation_valid") is not True:
            return "rag_citation_validation_failed"
        if output.get("retrieved_document_ids") != ["refund-policy-current-v2"]:
            return "rag_retrieval_fixture_mismatch"
    elif workload == "retry":
        output = results[0].output
        if not isinstance(output, dict) or output.get("attempt_number") != 2:
            return "retry_attempt_not_observed"
    return None


def _workflow_evidence(
    database_url: str, workload_by_workflow: dict[UUID, str]
) -> dict[str, Any]:
    if not workload_by_workflow:
        return {
            "attempt_count": 0,
            "retry_count": 0,
            "successful_attempt_count": 0,
            "worker_attempts": {},
            "attempt_latency_ms": [],
            "handler_start_to_commit_ms": [],
            "claim_to_handler_start_ms": [],
            "first_step_queue_wait_ms": [],
            "lease_expired_attempt_count": 0,
            "trace_operations": {},
            "duplicate_successful_results": 0,
            "diagnostic_attempt_identity_mismatches": 0,
        }
    workflow_ids = list(workload_by_workflow)
    with psycopg.connect(database_url) as connection:
        attempts = connection.execute(
            """
            SELECT a.workflow_run_id, a.step_id, s.handler_id, a.attempt_number,
                   a.worker_id, a.status, a.started_at, a.completed_at,
                   a.handler_started_at, a.fencing_token,
                   a.worker_registration_generation, a.outcome_category,
                   w.created_at, s.ordinal
            FROM workflow_step_attempts AS a
            JOIN workflow_steps AS s ON s.id = a.step_id
            JOIN workflow_runs AS w ON w.id = a.workflow_run_id
            WHERE a.workflow_run_id = ANY(%s)
            ORDER BY a.workflow_run_id, a.step_id, a.attempt_number
            """,
            (workflow_ids,),
        ).fetchall()
        trace_rows = connection.execute(
            """
            SELECT d.workflow_run_id, d.operation, count(*)::integer,
                   count(*) FILTER (WHERE d.fault_injected)::integer
            FROM workflow_diagnostic_spans AS d
            WHERE d.workflow_run_id = ANY(%s)
            GROUP BY d.workflow_run_id, d.operation
            """,
            (workflow_ids,),
        ).fetchall()
        duplicate_successes = int(
            connection.execute(
                """
                SELECT count(*)::integer FROM (
                    SELECT step_id
                    FROM workflow_step_attempts
                    WHERE workflow_run_id = ANY(%s)
                    GROUP BY step_id
                    HAVING count(*) FILTER (WHERE status = 'SUCCEEDED') > 1
                ) AS duplicate_steps
                """,
                (workflow_ids,),
            ).fetchone()[0]
        )
        identity_mismatches = int(
            connection.execute(
                """
                SELECT count(*)::integer
                FROM workflow_diagnostic_spans AS d
                LEFT JOIN workflow_step_attempts AS a
                  ON a.id = d.attempt_id
                 AND a.workflow_run_id = d.workflow_run_id
                 AND a.worker_id = d.worker_id
                 AND a.fencing_token = d.fencing_token
                 AND a.worker_registration_generation = d.registration_generation
                WHERE d.workflow_run_id = ANY(%s) AND a.id IS NULL
                """,
                (workflow_ids,),
            ).fetchone()[0]
        )

    worker_attempts: dict[str, dict[str, int]] = {}
    attempt_latency_ms: list[float] = []
    handler_start_to_commit_ms: list[float] = []
    claim_to_handler_start_ms: list[float] = []
    first_step_queue_wait_ms: list[float] = []
    lease_expired_attempt_count = 0
    retry_count = 0
    successful_count = 0
    for row in attempts:
        workflow_id, _step_id, handler_id, attempt_number, worker_id, status = row[:6]
        role = "rust" if handler_id == "json.identity" else "python"
        worker_key = str(worker_id)
        counts = worker_attempts.setdefault(
            worker_key, {"rust": 0, "python": 0, "attempts": 0}
        )
        counts[role] += 1
        counts["attempts"] += 1
        if int(attempt_number) > 1:
            retry_count += 1
        if row[11] == "LEASE_EXPIRED":
            lease_expired_attempt_count += 1
        if status == "SUCCEEDED":
            successful_count += 1
        started_at = row[6]
        if int(row[13]) == 0 and int(attempt_number) == 1 and started_at is not None:
            first_step_queue_wait_ms.append(
                max(0.0, (started_at - row[12]).total_seconds() * 1000)
            )
        completed_at = row[7]
        if completed_at is not None and started_at is not None:
            attempt_latency_ms.append(
                (completed_at - started_at).total_seconds() * 1000
            )
        handler_started_at = row[8]
        if completed_at is not None and handler_started_at is not None:
            handler_start_to_commit_ms.append(
                (completed_at - handler_started_at).total_seconds() * 1000
            )
        if handler_started_at is not None and started_at is not None:
            claim_to_handler_start_ms.append(
                (handler_started_at - started_at).total_seconds() * 1000
            )

    trace_operations: dict[str, dict[str, dict[str, int]]] = {}
    for workflow_id, operation, span_count, fault_count in trace_rows:
        trace_operations.setdefault(str(workflow_id), {})[operation] = {
            "span_count": int(span_count),
            "fault_injected_count": int(fault_count),
        }
    return {
        "attempt_count": len(attempts),
        "retry_count": retry_count,
        "successful_attempt_count": successful_count,
        "worker_attempts": worker_attempts,
        "attempt_latency_ms": attempt_latency_ms,
        "handler_start_to_commit_ms": handler_start_to_commit_ms,
        "claim_to_handler_start_ms": claim_to_handler_start_ms,
        "first_step_queue_wait_ms": first_step_queue_wait_ms,
        "lease_expired_attempt_count": lease_expired_attempt_count,
        "trace_operations": trace_operations,
        "duplicate_successful_results": duplicate_successes,
        "diagnostic_attempt_identity_mismatches": identity_mismatches,
    }


def _build_metrics(
    samples: list[SampleResult],
    evidence: dict[str, Any],
    workload_by_workflow: dict[UUID, str],
    *,
    database_url: str,
    measured_duration_seconds: float,
    timing_paths: list[Path],
) -> dict[str, Any]:
    by_workload: dict[str, list[float]] = {workload: [] for workload in WORKLOADS}
    failed_by_workload: dict[str, list[float]] = {
        workload: [] for workload in WORKLOADS
    }
    accepted_workflows = sum(sample.workflow_id is not None for sample in samples)
    failed_accepted_workflows = sum(
        sample.workflow_id is not None
        and sample.status != WorkflowStatus.COMPLETED.value
        for sample in samples
    )
    failed_submissions = sum(sample.workflow_id is None for sample in samples)
    for sample in samples:
        if sample.elapsed_ms is not None:
            if sample.status == WorkflowStatus.COMPLETED.value:
                by_workload[sample.workload].append(sample.elapsed_ms)
            else:
                failed_by_workload[sample.workload].append(sample.elapsed_ms)
    persisted_attempt_ms = evidence["attempt_latency_ms"]

    timing_durations: dict[str, list[float]] = {workload: [] for workload in WORKLOADS}
    attempt_workloads: dict[str, str] = {}
    if workload_by_workflow:
        with psycopg.connect(database_url) as connection:
            # A mapping from attempts to workflow IDs is reconstructed from the DB,
            # not from worker-provided diagnostic fields.
            rows = connection.execute(
                """
                SELECT id::text, workflow_run_id::text
                FROM workflow_step_attempts
                WHERE workflow_run_id = ANY(%s)
                """,
                (list(workload_by_workflow),),
            ).fetchall()
        attempt_workloads = {
            attempt_id: workload_by_workflow[UUID(workflow_id)]
            for attempt_id, workflow_id in rows
        }
    for path in timing_paths:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
                attempt_id = str(event["attempt_id"])
                duration = float(event["duration_ms"])
            except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                continue
            workload = attempt_workloads.get(attempt_id)
            if workload is not None:
                timing_durations[workload].append(duration)

    return {
        "completed_workflows": sum(
            sample.status == WorkflowStatus.COMPLETED.value for sample in samples
        ),
        "failed_workflows": sum(
            sample.status != WorkflowStatus.COMPLETED.value for sample in samples
        ),
        "workflow_submission_attempt_count": len(samples),
        "accepted_workflow_count": accepted_workflows,
        "submission_outcome_unknown_count": failed_submissions,
        "failed_accepted_workflow_count": failed_accepted_workflows,
        "no_observed_workflow_id_rate": (
            failed_submissions / len(samples) if samples else None
        ),
        "accepted_workflow_failure_rate": (
            failed_accepted_workflows / accepted_workflows
            if accepted_workflows
            else None
        ),
        "completed_workflows_per_second": (
            None
            if measured_duration_seconds <= 0
            else sum(
                sample.status == WorkflowStatus.COMPLETED.value for sample in samples
            )
            / measured_duration_seconds
        ),
        "workflow_end_to_end_latency_by_workload": {
            workload: percentile_summary(values, "ms")
            for workload, values in by_workload.items()
        },
        "failed_elapsed_latency_by_workload": {
            workload: percentile_summary(values, "ms")
            for workload, values in failed_by_workload.items()
        },
        "python_handler_execution_latency_by_workload": {
            workload: percentile_summary(values, "ms")
            for workload, values in timing_durations.items()
        },
        "persisted_attempt_start_to_commit_latency": percentile_summary(
            persisted_attempt_ms, "ms"
        ),
        "persisted_handler_start_to_commit_latency": percentile_summary(
            evidence["handler_start_to_commit_ms"], "ms"
        ),
        "persisted_claim_to_handler_start_latency": percentile_summary(
            evidence["claim_to_handler_start_ms"], "ms"
        ),
        # Uses persisted creation/attempt timestamps for ordinal 0, attempt 1 only.
        "persisted_first_step_queue_wait_latency": percentile_summary(
            evidence.get("first_step_queue_wait_ms", []), "ms"
        ),
        "lease_expired_attempt_count": evidence.get("lease_expired_attempt_count", 0),
        "attempt_count": evidence["attempt_count"],
        "retry_count": evidence["retry_count"],
        "successful_attempt_count": evidence["successful_attempt_count"],
        "attempt_count_by_worker": evidence["worker_attempts"],
        "measured_sample_count_by_workload": {
            workload: len(values) for workload, values in by_workload.items()
        },
        "diagnostic_span_count_by_workflow": {
            workflow_id: sum(
                operation["span_count"] for operation in operations.values()
            )
            for workflow_id, operations in evidence["trace_operations"].items()
        },
    }


def _invariants(
    evidence: dict[str, Any],
    *,
    worker_ids: set[UUID],
    rust_ids: set[UUID],
    python_ids: set[UUID],
    workflow_results: list[SampleResult],
) -> dict[str, Any]:
    used_workers = {UUID(worker_id) for worker_id in evidence["worker_attempts"]}
    retry_samples = sum(sample.workload == "retry" for sample in workflow_results)
    retry_completed = sum(
        sample.workload == "retry" and sample.status == WorkflowStatus.COMPLETED.value
        for sample in workflow_results
    )
    retries_observed = evidence["retry_count"] >= retry_samples
    trace_operations = evidence["trace_operations"]
    graph_workflow_ids = {
        str(sample.workflow_id)
        for sample in workflow_results
        if sample.workflow_id is not None
        and sample.workload in {"langgraph", "diagnostic"}
        and sample.status == WorkflowStatus.COMPLETED.value
    }

    rag_workflow_ids = {
        str(sample.workflow_id)
        for sample in workflow_results
        if sample.workflow_id is not None
        and sample.workload == "rag"
        and sample.status == WorkflowStatus.COMPLETED.value
    }
    missing_graph_traces = [
        workflow_id
        for workflow_id in graph_workflow_ids
        if not any(
            operation == "graph_node"
            for operation in trace_operations.get(workflow_id, {})
        )
    ]
    missing_rag_traces = [
        workflow_id
        for workflow_id in rag_workflow_ids
        if not {"retrieval", "evaluation"}.issubset(
            trace_operations.get(workflow_id, {})
        )
    ]
    return {
        "at_most_one_accepted_terminal_result_per_step": {
            "passed": evidence["duplicate_successful_results"] == 0,
            "duplicate_successful_steps": evidence["duplicate_successful_results"],
        },
        "diagnostic_attempt_and_fence_attribution": {
            "passed": evidence["diagnostic_attempt_identity_mismatches"] == 0,
            "mismatched_spans": evidence["diagnostic_attempt_identity_mismatches"],
        },
        "all_requested_workers_registered_and_claimed": {
            "passed": worker_ids.issubset(used_workers),
            "expected_worker_count": len(worker_ids),
            "used_worker_count": len(worker_ids.intersection(used_workers)),
            "missing_worker_ids": [
                str(worker_id)
                for worker_id in sorted(worker_ids - used_workers, key=str)
            ],
        },
        "rust_worker_participation": {
            "passed": rust_ids.issubset(used_workers),
            "missing_worker_ids": [
                str(worker_id) for worker_id in sorted(rust_ids - used_workers, key=str)
            ],
        },
        "python_worker_participation": {
            "passed": python_ids.issubset(used_workers),
            "missing_worker_ids": [
                str(worker_id)
                for worker_id in sorted(python_ids - used_workers, key=str)
            ],
        },
        "retry_workload_completed_and_retried": {
            "passed": retry_completed == retry_samples and retries_observed,
            "retry_workflows": retry_samples,
            "completed_retry_workflows": retry_completed,
            "retry_attempts_observed": evidence["retry_count"],
        },
        "langgraph_node_spans_persisted": {
            "passed": not missing_graph_traces,
            "missing_workflow_ids": missing_graph_traces,
        },
        "rag_retrieval_and_evaluation_spans_persisted": {
            "passed": not missing_rag_traces,
            "missing_workflow_ids": missing_rag_traces,
        },
    }


def _all_invariants_passed(checks: dict[str, Any]) -> bool:
    return all(
        isinstance(check, dict) and check.get("passed") is True
        for check in checks.values()
    )


def _storage_snapshot(database_url: str) -> dict[str, int]:
    with psycopg.connect(database_url) as connection:
        database_bytes = int(
            connection.execute(
                "SELECT pg_database_size(current_database())"
            ).fetchone()[0]
        )
        diagnostic_bytes = storage_bytes(database_url)
        diagnostic_rows = int(
            connection.execute(
                "SELECT count(*) FROM workflow_diagnostic_spans"
            ).fetchone()[0]
        )
    return {
        "database_bytes": database_bytes,
        "diagnostic_bytes": diagnostic_bytes,
        "diagnostic_rows": diagnostic_rows,
    }


def _process_snapshot(
    processes: list[tuple[str, Process]],
) -> dict[str, dict[int, tuple[float, int]]] | None:
    try:
        psutil = importlib.import_module("psutil")
    except ImportError:
        return None
    snapshots: dict[str, dict[int, tuple[float, int]]] = {}
    for role, wrapper in processes:
        try:
            process = psutil.Process(wrapper.process.pid)
            snapshots.setdefault(role, {})[process.pid] = (
                sum(process.cpu_times()[:2]),
                int(process.memory_info().rss),
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return snapshots


def _resource_delta(
    processes: list[tuple[str, Process]],
    before: dict[str, dict[int, tuple[float, int]]] | None,
    after: dict[str, dict[int, tuple[float, int]]] | None,
) -> dict[str, Any]:
    if before is None or after is None:
        return {
            "status": "unavailable",
            "reason": (
                "psutil is not installed or process metrics could not be sampled."
            ),
            "by_role": None,
        }
    roles = {role for role, _ in processes}
    by_role: dict[str, dict[str, Any]] = {}
    for role in sorted(roles):
        before_role = before.get(role, {})
        after_role = after.get(role, {})
        cpu_seconds = sum(
            max(
                0.0,
                after_role[pid][0] - before_role.get(pid, (after_role[pid][0], 0))[0],
            )
            for pid in after_role
        )
        rss_values = [memory for _cpu, memory in after_role.values()]
        by_role[role] = {
            "process_count": len(after_role),
            "cpu_seconds": cpu_seconds,
            "rss_bytes_at_measurement_end_by_process": rss_values,
            "max_process_rss_bytes_at_measurement_end": max(rss_values, default=None),
        }
    return {
        "status": "measured",
        "unit": {"cpu": "seconds", "rss": "bytes"},
        "rss_semantics": "sampled at measurement end, not peak RSS",
        "by_role": by_role,
    }


def _require_pgvector(database_url: str) -> None:
    try:
        with psycopg.connect(database_url, connect_timeout=3) as connection:
            result = connection.execute(
                "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
            ).fetchone()
    except psycopg.Error as error:
        raise RuntimeError(
            "stress harness could not connect to the configured disposable PostgreSQL"
        ) from error
    if result is None:
        raise RuntimeError(
            "configured disposable PostgreSQL must have pgvector enabled"
        )


def _pgvector_version(database_url: str) -> str | None:
    with psycopg.connect(database_url) as connection:
        result = connection.execute(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        ).fetchone()
    return None if result is None else str(result[0])


def _python_package_version() -> str | None:
    try:
        from importlib.metadata import version

        return version("agentrix")
    except Exception:
        return None


def _ensure_alive(processes: list[Process], phase: str) -> None:
    exited = [wrapper for wrapper in processes if wrapper.process.poll() is not None]
    if exited:
        summaries = [
            f"{wrapper.log.path.name} exited with {wrapper.process.returncode}"
            for wrapper in exited
        ]
        raise RuntimeError(f"process exited during {phase}: {', '.join(summaries)}")


def _preserve_failure_logs(processes: list[Process], output_path: Path) -> None:
    log_directory = output_path.parent / f"{output_path.stem}-failure-logs"
    try:
        for wrapper in processes:
            wrapper.stop()
        log_directory.mkdir(parents=True, exist_ok=True)
        for wrapper in processes:
            if wrapper.log.path.is_file():
                shutil.copyfile(
                    wrapper.log.path,
                    log_directory / wrapper.log.path.name,
                )
    except OSError:
        return


def _preserve_process_logs(processes: list[Process], output_path: Path) -> None:
    log_directory = output_path.parent / f"{output_path.stem}-logs"
    try:
        log_directory.mkdir(parents=True, exist_ok=True)
        for wrapper in processes:
            if wrapper.log.path.is_file():
                shutil.copyfile(
                    wrapper.log.path,
                    log_directory / wrapper.log.path.name,
                )
    except OSError:
        return


def _executable_name(name: str) -> str:
    return name + ".exe" if os.name == "nt" else name


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = asyncio.run(
            asyncio.wait_for(
                run_stress(args),
                timeout=args.command_timeout_seconds,
            )
        )
    except Exception as error:
        print(f"distributed stress failed: {type(error).__name__}", file=sys.stderr)
        raise
    print(
        json.dumps(
            {
                "status": report["status"],
                "output": str(args.output),
                "logs": (
                    str(args.output.parent / f"{args.output.stem}-logs")
                    if args.preserve_logs
                    else None
                ),
                "measured_workflows": report["profile"]["measured_workflows"],
                "failures": report["failure_count"],
            },
            sort_keys=True,
        )
    )
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
