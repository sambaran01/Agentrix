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
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import psycopg

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Imports below need the repository root when this file is run by path.
from agentrix.durable import AsyncDurableClient  # noqa: E402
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
    parser.add_argument("--workflows", type=int, default=100)
    parser.add_argument("--duration-seconds", type=int)
    parser.add_argument("--max-workflows", type=int)
    parser.add_argument("--warmups-per-workload", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--rust-workers", type=int, default=2)
    parser.add_argument("--python-workers", type=int, default=2)
    parser.add_argument("--worker-concurrency", type=int, default=1)
    parser.add_argument("--command-timeout-seconds", type=int, default=1800)
    parser.add_argument(
        "--output", type=Path, default=Path("target/distributed/m46-stress.json")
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
    if args.duration_seconds is not None and not 600 <= args.duration_seconds <= 900:
        parser.error(
            "--duration-seconds must be 600 through 900 for sustained profiles"
        )
    if args.max_workflows is not None and args.max_workflows < 1:
        parser.error("--max-workflows must be positive")
    if args.warmups_per_workload < 0:
        parser.error("--warmups-per-workload cannot be negative")
    if not 1 <= args.concurrency <= 1000:
        parser.error("--concurrency must be between 1 and 1000")
    if not 2 <= args.rust_workers <= 64 or not 2 <= args.python_workers <= 64:
        parser.error("at least two and at most 64 Rust and Python workers are required")
    if not 1 <= args.worker_concurrency <= 64:
        parser.error("--worker-concurrency must be between 1 and 64")
    if not 60 <= args.command_timeout_seconds <= 7200:
        parser.error("--command-timeout-seconds must be between 60 and 7200")
    try:
        validate_database_url(args.database_url)
    except ValueError as error:
        parser.error(str(error))
    return args


async def run_stress(args: argparse.Namespace) -> dict[str, Any]:
    database_url = str(args.database_url)
    _require_pgvector(database_url)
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

    run_id = uuid4().hex[:12]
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
    receiver: Any | None = None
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
            "AGENTRIX_DATABASE_POOL_SIZE": "32",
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
            "AGENTRIX_LOG_LEVEL": "error",
            "AGENTRIX_LOG_FORMAT": "json",
            "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
            "AGENTRIX_OTEL_EXPORTER": "otlp" if args.otlp else "none",
            "AGENTRIX_OTEL_MAX_QUEUE_SIZE": "64",
            "AGENTRIX_OTEL_MAX_BATCH_SIZE": "16",
            "AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS": "2",
        }
        if args.otlp:
            assert receiver is not None
            coordinator_environment["AGENTRIX_OTEL_ENDPOINT"] = receiver.http_endpoint

        secrets = (database_url, scoped_url, token)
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
                    "RUST_LOG": "error",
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
            connection_sampler.start()
            measurement_started = time.perf_counter()
            deadline = (
                measurement_started + args.duration_seconds
                if args.duration_seconds is not None
                else None
            )
            next_sample_index = 0
            measured_target = args.workflows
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
                batch = await asyncio.gather(
                    *(
                        _run_sample(
                            client,
                            workload=WORKLOADS[index % len(WORKLOADS)],
                            sample_index=index,
                        )
                        for index in indices
                    )
                )
                workflow_results.extend(batch)
                for sample in batch:
                    if sample.workflow_id is not None:
                        workload_by_workflow[sample.workflow_id] = sample.workload
                next_sample_index += batch_size

            measurement_ended = time.perf_counter()
            connection_metrics = connection_sampler.stop()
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
        report = {
            "schema_version": "agentrix-distributed-stress/v1",
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "status": (
                "passed"
                if failures == 0 and _all_invariants_passed(violations)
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
                "rust_worker_processes": args.rust_workers,
                "python_worker_processes": args.python_workers,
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
                "measured_duration_seconds": measurement_ended - measurement_started,
                "otel_export_enabled": args.otlp,
                "diagnostics_enabled": True,
                "workloads": list(WORKLOADS),
                "paid_external_llm_calls": 0,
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
                "queue_wait": "No authoritative queue-entered timestamp exists.",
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
        for process in reversed(processes):
            process.stop()
        if receiver is not None:
            receiver.stop()
        if schema_created:
            drop_schema(database_url, schema_name)
        temp.cleanup()


async def _run_sample(
    client: AsyncDurableClient,
    *,
    workload: str,
    sample_index: int,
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
    except (httpx.HTTPError, TimeoutError, RuntimeError, ValueError) as error:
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
                   a.worker_registration_generation
            FROM workflow_step_attempts AS a
            JOIN workflow_steps AS s ON s.id = a.step_id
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
        if status == "SUCCEEDED":
            successful_count += 1
        started_at = row[6]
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
    for sample in samples:
        if sample.elapsed_ms is not None:
            by_workload[sample.workload].append(sample.elapsed_ms)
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
                "measured_workflows": report["profile"]["measured_workflows"],
                "failures": report["failure_count"],
            },
            sort_keys=True,
        )
    )
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
