"""Measure the four-step managed-provider workflow against a local fixture."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

try:
    import psutil
except ImportError:  # pragma: no cover - optional process sampler
    psutil = None  # type: ignore[assignment]


MODEL_ID = "agentrix-local-openai-v1"
EXPECTED_OUTPUT = "Agentrix coordinates and observes AI workflow execution."
HANDLERS = (
    "python.agentrix.workflow_input",
    "python.agentrix.prompt_template",
    "python.agentrix.llm_model_call",
    "python.agentrix.workflow_output",
)


@dataclass(frozen=True)
class RunResult:
    workflow_id: str | None
    status: str
    client_latency_ms: float | None
    submission_api_latency_ms: float | None
    error_code: str | None = None


def percentile(values: Sequence[float], quantile: float) -> float | None:
    """Return the nearest-rank percentile, or None when no samples exist."""
    if not values:
        return None
    if not 0 <= quantile <= 1:
        raise ValueError("quantile must be between 0 and 1")
    ordered = sorted(values)
    rank = max(1, math.ceil(quantile * len(ordered)))
    return ordered[rank - 1]


def distribution(values: Sequence[float]) -> dict[str, float | int | None]:
    return {
        "sample_count": len(values),
        "p50": percentile(values, 0.50),
        "p95": percentile(values, 0.95),
        "p99": percentile(values, 0.99),
        "mean": statistics.fmean(values) if values else None,
    }


def _cpu_percent_from_delta(cpu_seconds: float, wall_seconds: float) -> float:
    """Return CPU use on a one-core basis from process-time deltas."""
    if wall_seconds <= 0 or cpu_seconds <= 0:
        return 0.0
    return cpu_seconds / wall_seconds * 100


def _reference(
    kind: str,
    *,
    path: list[str],
    step_id: str | None = None,
    expected_type: str,
) -> dict[str, Any]:
    source: dict[str, Any] = {"kind": kind}
    if step_id is not None:
        source["step_id"] = step_id
    source["path"] = path
    return {
        "$agentrix_ref": {
            "version": 1,
            "source": source,
            "expected_type": expected_type,
        }
    }


def build_workflow_request(
    *, run_name: str, credential_id: str, seed: int
) -> dict[str, Any]:
    """Build the fixed four-step workflow used for every measured sample."""
    step_ids = [str(uuid.uuid4()) for _ in HANDLERS]
    return {
        "name": run_name,
        "input": {"question": "What does Agentrix do?", "benchmark_seed": seed},
        "dataflow_version": 1,
        "steps": [
            {
                "id": step_ids[0],
                "name": "Workflow Input",
                "handler_id": HANDLERS[0],
                "input": {
                    "question": _reference(
                        "workflow_input", path=["question"], expected_type="string"
                    )
                },
                "depends_on": [],
            },
            {
                "id": step_ids[1],
                "name": "Prompt Template",
                "handler_id": HANDLERS[1],
                "input": {
                    "template": "Answer this question: {{question}}",
                    "values": _reference(
                        "step_output",
                        step_id=step_ids[0],
                        path=[],
                        expected_type="object",
                    ),
                },
                "depends_on": [step_ids[0]],
            },
            {
                "id": step_ids[2],
                "name": "LLM Model Call",
                "handler_id": HANDLERS[2],
                "input": {
                    "credential_id": credential_id,
                    "provider_id": "groq",
                    "model_id": MODEL_ID,
                    "user_prompt": _reference(
                        "step_output",
                        step_id=step_ids[1],
                        path=["prompt"],
                        expected_type="string",
                    ),
                    "max_output_tokens": 128,
                },
                "depends_on": [step_ids[1]],
            },
            {
                "id": step_ids[3],
                "name": "Workflow Output",
                "handler_id": HANDLERS[3],
                "input": {
                    "value": _reference(
                        "step_output",
                        step_id=step_ids[2],
                        path=["text"],
                        expected_type="string",
                    )
                },
                "depends_on": [step_ids[2]],
            },
        ],
    }


async def _submit_and_wait(
    client: httpx.AsyncClient,
    *,
    operator_token: str,
    credential_id: str,
    seed: int,
    run_name: str,
    timeout_seconds: float,
) -> RunResult:
    payload = build_workflow_request(
        run_name=run_name, credential_id=credential_id, seed=seed
    )
    started = time.perf_counter()
    try:
        submission_started = time.perf_counter()
        created = await client.post(
            "/v1/workflows",
            json=payload,
            headers={"Authorization": f"Bearer {operator_token}"},
        )
        submission_ms = (time.perf_counter() - submission_started) * 1000
        if created.status_code != 201:
            body = (
                created.json()
                if created.headers.get("content-type", "").startswith(
                    "application/json"
                )
                else {}
            )
            code = body.get("error", {}).get("code") if isinstance(body, dict) else None
            return RunResult(None, "submission_error", None, submission_ms, code)
        workflow_id = created.json()["id"]
        deadline = time.perf_counter() + timeout_seconds
        while time.perf_counter() < deadline:
            response = await client.get(f"/v1/workflows/{workflow_id}")
            if response.status_code != 200:
                return RunResult(workflow_id, "inspection_error", None, submission_ms)
            status = response.json().get("status", "unknown")
            if status in {"COMPLETED", "FAILED", "CANCELLED", "NEEDS_ATTENTION"}:
                return RunResult(
                    workflow_id,
                    status,
                    (time.perf_counter() - started) * 1000,
                    submission_ms,
                    response.json().get("error_code"),
                )
            await asyncio.sleep(0.05)
        return RunResult(
            workflow_id,
            "timed_out",
            (time.perf_counter() - started) * 1000,
            submission_ms,
        )
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return RunResult(
            None,
            "client_error",
            (time.perf_counter() - started) * 1000,
            None,
            type(exc).__name__,
        )


def _process_tree(pid: int) -> list[Any]:
    if psutil is None:
        return []
    try:
        root = psutil.Process(pid)
        return [root, *root.children(recursive=True)]
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return []


async def _sample_resources(
    stop: asyncio.Event, pids: dict[str, int], output: dict[str, Any]
) -> None:
    if psutil is None:
        output["availability"] = "unavailable"
        output["reason"] = "psutil is not installed"
        return
    samples: dict[str, list[tuple[float, float, int]]] = {name: [] for name in pids}
    previous_cpu: dict[str, dict[tuple[int, float], float]] = {
        name: {} for name in pids
    }
    errors = 0
    for name, pid in pids.items():
        for process in _process_tree(pid):
            try:
                cpu_times = process.cpu_times()
                previous_cpu[name][(process.pid, process.create_time())] = (
                    cpu_times.user + cpu_times.system
                )
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                errors += 1
    previous_sample_at = time.perf_counter()
    while not stop.is_set():
        await asyncio.sleep(0.1)
        sample_at = time.perf_counter()
        wall_delta = sample_at - previous_sample_at
        previous_sample_at = sample_at
        for name, root_pid in pids.items():
            processes = _process_tree(root_pid)
            if not processes:
                errors += 1
                continue
            cpu = 0.0
            rss = 0
            counted = 0
            current_cpu: dict[tuple[int, float], float] = {}
            for process in processes:
                try:
                    identity = (process.pid, process.create_time())
                    cpu_times = process.cpu_times()
                    cpu_seconds = cpu_times.user + cpu_times.system
                    previous_seconds = previous_cpu[name].get(identity)
                    if previous_seconds is not None:
                        cpu += _cpu_percent_from_delta(
                            cpu_seconds - previous_seconds, wall_delta
                        )
                    current_cpu[identity] = cpu_seconds
                    rss += process.memory_info().rss
                    counted += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    errors += 1
            previous_cpu[name] = current_cpu
            if counted:
                samples[name].append((cpu, rss / (1024 * 1024), counted))
    output["availability"] = "measured"
    output["sampling_interval_ms"] = 100
    output["collection_errors"] = errors
    output["process_groups"] = {
        name: {
            "sample_count": len(values),
            "peak_cpu_percent_one_core_basis": max(
                (v[0] for v in values), default=None
            ),
            "mean_cpu_percent_one_core_basis": statistics.fmean(v[0] for v in values)
            if values
            else None,
            "peak_aggregate_rss_mib": max((v[1] for v in values), default=None),
            "mean_aggregate_rss_mib": statistics.fmean(v[1] for v in values)
            if values
            else None,
            "max_process_count": max((v[2] for v in values), default=0),
        }
        for name, values in samples.items()
    }


async def _run_profile(
    client: httpx.AsyncClient,
    *,
    concurrency: int,
    samples: int,
    warmups: int,
    operator_token: str,
    credential_id: str,
    seed: int,
    timeout_seconds: float,
    pids: dict[str, int],
    profile_index: int,
) -> dict[str, Any]:
    for warmup_index in range(warmups):
        warmup = await _submit_and_wait(
            client,
            operator_token=operator_token,
            credential_id=credential_id,
            seed=seed,
            run_name=f"m11.4.3-warmup-{concurrency}-{warmup_index}-{uuid.uuid4().hex[:8]}",
            timeout_seconds=timeout_seconds,
        )
        if warmup.status != "COMPLETED":
            raise RuntimeError(
                f"warm-up failed at concurrency {concurrency}: {warmup.status}"
            )

    semaphore = asyncio.Semaphore(concurrency)

    async def run_one(index: int) -> RunResult:
        async with semaphore:
            return await _submit_and_wait(
                client,
                operator_token=operator_token,
                credential_id=credential_id,
                seed=seed,
                run_name=f"m11.4.3-bench-{concurrency}-{index}-{uuid.uuid4().hex[:8]}",
                timeout_seconds=timeout_seconds,
            )

    resource_result: dict[str, Any] = {}
    stop = asyncio.Event()
    sampler = asyncio.create_task(_sample_resources(stop, pids, resource_result))
    wall_started = time.perf_counter()
    results = await asyncio.gather(*(run_one(i) for i in range(samples)))
    elapsed_seconds = time.perf_counter() - wall_started
    stop.set()
    await sampler

    latencies = [
        result.client_latency_ms
        for result in results
        if result.status == "COMPLETED" and result.client_latency_ms is not None
    ]
    submissions = [
        result.submission_api_latency_ms
        for result in results
        if result.submission_api_latency_ms is not None
    ]
    completed = sum(result.status == "COMPLETED" for result in results)
    run_ids = [result.workflow_id for result in results if result.workflow_id]
    return {
        "requested_concurrency": concurrency,
        "sample_count": samples,
        "warmup_count": warmups,
        "completed": completed,
        "failed_or_nonterminal": samples - completed,
        "throughput_completed_per_second": completed / elapsed_seconds
        if elapsed_seconds
        else None,
        "measurement_elapsed_seconds": elapsed_seconds,
        "client_observed_end_to_end_latency_ms": distribution(latencies),
        "workflow_submission_api_latency_ms": distribution(submissions),
        "resource_usage": resource_result,
        "workflow_ids": run_ids,
        "outcomes": [
            {
                "workflow_id": result.workflow_id,
                "status": result.status,
                "client_latency_ms": result.client_latency_ms,
                "submission_api_latency_ms": result.submission_api_latency_ms,
                "error_code": result.error_code,
            }
            for result in results
        ],
        "profile_index": profile_index,
    }


def _persisted_measurements(
    args: argparse.Namespace, workflow_ids: list[str]
) -> list[dict[str, Any]]:
    if not workflow_ids:
        return []
    psql = args.psql or "psql"
    id_list = ",".join(f"'{workflow_id}'::uuid" for workflow_id in workflow_ids)
    query = f"""
SELECT w.id,
       EXTRACT(EPOCH FROM (w.completed_at - w.created_at)) * 1000,
       EXTRACT(EPOCH FROM (first_attempt.first_started_at - w.created_at)) * 1000,
       EXTRACT(EPOCH FROM (first_attempt.first_handler_at - w.created_at)) * 1000,
       COALESCE(attempts.attempt_count, 0),
       COALESCE(attempts.retry_count, 0),
       inference.latency_ms,
       EXTRACT(EPOCH FROM (inference.dispatched_at - inference.created_at)) * 1000
FROM workflow_runs w
LEFT JOIN LATERAL (
    SELECT MIN(a.started_at) AS first_started_at,
           MIN(a.handler_started_at) AS first_handler_at
    FROM workflow_step_attempts a
    WHERE a.workflow_run_id = w.id
) first_attempt ON TRUE
LEFT JOIN LATERAL (
    SELECT COUNT(*)::integer AS attempt_count,
           GREATEST(COUNT(*) - COUNT(DISTINCT a.step_id), 0)::integer AS retry_count
    FROM workflow_step_attempts a
    WHERE a.workflow_run_id = w.id
) attempts ON TRUE
LEFT JOIN LATERAL (
    SELECT i.latency_ms, i.created_at, i.dispatched_at
    FROM workflow_inference_attempts i
    WHERE i.workflow_run_id = w.id
    ORDER BY i.created_at DESC
    LIMIT 1
) inference ON TRUE
WHERE w.id IN ({id_list})
ORDER BY w.created_at, w.id
"""
    command = [
        psql,
        "--no-psqlrc",
        "--no-align",
        "--tuples-only",
        "--field-separator=\t",
        "--set=ON_ERROR_STOP=1",
        "--host",
        args.db_host,
        "--port",
        str(args.db_port),
        "--username",
        args.db_user,
        "--dbname",
        args.db_name,
        "--command",
        query,
    ]
    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        env=os.environ.copy(),
        timeout=20,
    )
    if completed.returncode != 0:
        return []
    rows: list[dict[str, Any]] = []
    for line in completed.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) != 8:
            continue
        rows.append(
            {
                "workflow_id": fields[0],
                "persisted_workflow_duration_ms": _number(fields[1]),
                "worker_claim_delay_ms": _number(fields[2]),
                "handler_start_delay_ms": _number(fields[3]),
                "attempt_count": int(fields[4]),
                "retry_count": int(fields[5]),
                "provider_request_latency_ms": _number(fields[6]),
                "dispatch_preparation_ms": _number(fields[7]),
            }
        )
    return rows


def _number(value: str) -> float | None:
    return float(value) if value and value != "NULL" else None


def _psql_scalar(args: argparse.Namespace, query: str) -> str | None:
    command = [
        args.psql or "psql",
        "--no-psqlrc",
        "--no-align",
        "--tuples-only",
        "--set=ON_ERROR_STOP=1",
        "--host",
        args.db_host,
        "--port",
        str(args.db_port),
        "--username",
        args.db_user,
        "--dbname",
        args.db_name,
        "--command",
        query,
    ]
    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        env=os.environ.copy(),
        timeout=20,
    )
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def _database_size_bytes(args: argparse.Namespace) -> int | None:
    value = _psql_scalar(args, "SELECT pg_database_size(current_database());")
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _summarize_persisted(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "sample_count": len(rows),
        "workflow_duration_ms": distribution(
            [
                v
                for row in rows
                if (v := row["persisted_workflow_duration_ms"]) is not None
            ]
        ),
        "worker_claim_delay_ms": distribution(
            [v for row in rows if (v := row["worker_claim_delay_ms"]) is not None]
        ),
        "handler_start_delay_ms": distribution(
            [v for row in rows if (v := row["handler_start_delay_ms"]) is not None]
        ),
        "provider_request_latency_ms": distribution(
            [v for row in rows if (v := row["provider_request_latency_ms"]) is not None]
        ),
        "dispatch_preparation_ms": distribution(
            [v for row in rows if (v := row["dispatch_preparation_ms"]) is not None]
        ),
        "total_attempts": sum(row["attempt_count"] for row in rows),
        "total_retries": sum(row["retry_count"] for row in rows),
        "per_workflow": rows,
    }


async def run(args: argparse.Namespace) -> dict[str, Any]:
    token = Path(args.operator_token_file).read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError("operator token file is empty")
    database_size_before = _database_size_bytes(args)
    database_version = _psql_scalar(args, "SELECT version();")
    memory_total = psutil.virtual_memory().total if psutil is not None else None
    client = httpx.AsyncClient(
        base_url=args.coordinator_url.rstrip("/"),
        timeout=httpx.Timeout(args.request_timeout_seconds),
        trust_env=False,
    )
    try:
        ready = await client.get("/health/ready")
        if ready.status_code != 200:
            raise RuntimeError("coordinator readiness check failed")
        counter_before = _read_counter(args.provider_counter_file)
        started_at = datetime.now().astimezone().isoformat()
        profiles: list[dict[str, Any]] = []
        for profile_index, concurrency in enumerate(args.concurrency):
            profiles.append(
                await _run_profile(
                    client,
                    concurrency=concurrency,
                    samples=args.samples,
                    warmups=args.warmups,
                    operator_token=token,
                    credential_id=args.credential_id,
                    seed=args.seed,
                    timeout_seconds=args.workflow_timeout_seconds,
                    pids={
                        name: pid
                        for name, pid in {
                            "coordinator": args.coordinator_pid,
                            "python_worker": args.worker_pid,
                        }.items()
                        if pid is not None
                    },
                    profile_index=profile_index,
                )
            )
    finally:
        await client.aclose()

    all_ids = [
        workflow_id for profile in profiles for workflow_id in profile["workflow_ids"]
    ]
    persisted_rows = _persisted_measurements(args, all_ids)
    database_size_after = _database_size_bytes(args)
    persisted_by_id = {row["workflow_id"]: row for row in persisted_rows}
    for profile in profiles:
        profile_rows = [
            persisted_by_id[workflow_id]
            for workflow_id in profile["workflow_ids"]
            if workflow_id in persisted_by_id
        ]
        profile["persisted_metrics"] = _summarize_persisted(profile_rows)
        profile.pop("workflow_ids")
    report = {
        "schema_version": "agentrix.m11-byok-benchmark.v1",
        "started_at": started_at,
        "coordinator_url": args.coordinator_url,
        "environment": {
            "platform": platform.platform(),
            "architecture": platform.machine(),
            "python_version": platform.python_version(),
            "logical_cpu_count": os.cpu_count(),
            "memory_total_bytes": memory_total,
        },
        "postgres": {
            "host": args.db_host,
            "port": args.db_port,
            "database": args.db_name,
            "user": args.db_user,
            "server_version": database_version,
            "database_size_before_bytes": database_size_before,
            "database_size_after_bytes": database_size_after,
            "database_growth_bytes": (
                database_size_after - database_size_before
                if database_size_before is not None and database_size_after is not None
                else None
            ),
            "persistence_latency": {
                "availability": "unavailable",
                "reason": (
                    "Per-transaction PostgreSQL persistence timings are not "
                    "persisted or exported."
                ),
            },
        },
        "workload": {
            "workflow_definition": (
                "four-step input -> prompt template -> managed BYOK model "
                "call -> output"
            ),
            "handlers": list(HANDLERS),
            "provider": "loopback deterministic fixture",
            "model_id": MODEL_ID,
            "seed": args.seed,
            "samples_per_concurrency": args.samples,
            "warmups_per_concurrency": args.warmups,
            "concurrency_levels": args.concurrency,
            "poll_interval_ms": 50,
        },
        "provider_counter_before": counter_before,
        "profiles": profiles,
    }
    after = _read_counter(args.provider_counter_file)
    report["provider_counter_after"] = after
    report["provider_requests_observed"] = (
        after - counter_before
        if after is not None and counter_before is not None
        else None
    )
    report["provider_request_log_lines"] = _count_lines(args.provider_request_log)
    report["ended_at"] = datetime.now().astimezone().isoformat()
    return report


def _read_counter(path: str | None) -> int | None:
    if path is None:
        return None
    try:
        return int(Path(path).read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def _count_lines(path: str | None) -> int | None:
    if path is None:
        return None
    try:
        return sum(1 for line in Path(path).open(encoding="utf-8") if line.strip())
    except OSError:
        return None


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coordinator-url", default="http://127.0.0.1:8081")
    parser.add_argument("--operator-token-file", required=True)
    parser.add_argument("--credential-id", required=True)
    parser.add_argument("--provider-counter-file")
    parser.add_argument("--provider-request-log")
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--warmups", type=int, default=3)
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 5, 10])
    parser.add_argument("--seed", type=int, default=1143)
    parser.add_argument("--workflow-timeout-seconds", type=float, default=180)
    parser.add_argument("--request-timeout-seconds", type=float, default=10)
    parser.add_argument("--coordinator-pid", type=int)
    parser.add_argument("--worker-pid", type=int)
    parser.add_argument("--db-host", default="127.0.0.1")
    parser.add_argument("--db-port", type=int, default=5433)
    parser.add_argument("--db-name", default="agentrix_dev")
    parser.add_argument("--db-user", default="agentrix_app")
    parser.add_argument("--psql", help="psql executable path; defaults to PATH lookup")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.samples < 1 or args.warmups < 0:
        parser.error("samples must be positive and warmups cannot be negative")
    if any(value < 1 for value in args.concurrency):
        parser.error("concurrency levels must be positive")
    if not args.output.resolve().is_relative_to(Path.cwd().resolve() / "target"):
        # The acceptance output must remain in the ignored target tree.
        target = (Path.cwd() / "target").resolve()
        if not args.output.resolve().is_relative_to(target):
            parser.error("output must remain under the repository target directory")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    report = asyncio.run(run(args))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "output": str(args.output),
                "profiles": [
                    {
                        "concurrency": profile["requested_concurrency"],
                        "completed": profile["completed"],
                        "failed": profile["failed_or_nonterminal"],
                        "throughput": profile["throughput_completed_per_second"],
                        "end_to_end_ms": profile[
                            "client_observed_end_to_end_latency_ms"
                        ],
                    }
                    for profile in report["profiles"]
                ],
                "provider_requests_observed": report["provider_requests_observed"],
            },
            indent=2,
        )
    )
    return (
        0
        if all(profile["completed"] == args.samples for profile in report["profiles"])
        else 1
    )


if __name__ == "__main__":
    sys.exit(main())
