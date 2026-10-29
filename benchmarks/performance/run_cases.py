"""Run bounded, serialized durable-handler latency cases against local services."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agentrix.durable import AsyncDurableClient  # noqa: E402
from agentrix.durable.models import (  # noqa: E402
    DurableRetryPolicy,
    DurableStepInput,
    HandlerRetrySafety,
)
from benchmarks.distributed.run_stress import PYTHON_HANDLER_IDS  # noqa: E402
from benchmarks.observability.run_baseline import (  # noqa: E402
    Process,
    create_schema,
    drop_schema,
    free_port,
    schema_url,
    validate_database_url,
    wait_for_coordinator,
    wait_for_workers,
)
from benchmarks.performance.workloads import make_workflow  # noqa: E402

WARMUPS = 2
SAMPLES = 10
WORKLOADS = (
    "noop",
    "single",
    "sequential",
    "parallel_dag",
    "python",
    "rust",
    "mixed",
    "retry",
    "approval",
)
TIMEOUT_SECONDS = 4
CAPACITY_PROFILES = {"noop": "noop", "python_echo": "python", "mixed_2step": "mixed"}
CAPACITY_CONCURRENCIES = (1, 10)
CAPACITY_SAMPLES = 40


def percentiles(values: list[float]) -> dict[str, float | int | None]:
    """Return interpolated latency percentiles and the number of observations."""
    if not values:
        return {"sample_count": 0, "p50_ms": None, "p95_ms": None, "p99_ms": None}
    ordered = sorted(values)

    def percentile(fraction: float) -> float:
        position = (len(ordered) - 1) * fraction
        lower = int(position)
        upper = min(lower + 1, len(ordered) - 1)
        return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)

    return {
        "sample_count": len(ordered),
        "p50_ms": round(percentile(0.50), 3),
        "p95_ms": round(percentile(0.95), 3),
        "p99_ms": round(percentile(0.99), 3),
    }


def _exe(name: str) -> str:
    return name + ".exe" if os.name == "nt" else name


def _operator_token(binary: Path, environment: dict[str, str]) -> str:
    result = subprocess.run(
        [str(binary), "operator-credential", "setup"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )
    match = re.search(r"agx_op_v1_[0-9a-f]{64}", result.stdout)
    if result.returncode or match is None or match.group() in result.stderr:
        raise RuntimeError(
            "isolated operator credential setup failed (details withheld)"
        )
    return match.group()


def _assert_loopback_url(url: str) -> None:
    validate_database_url(url)
    parsed = httpx.URL(url)
    if parsed.host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("database URL must target loopback PostgreSQL")
    database = parsed.path.lstrip("/").lower()
    if not (database == "agentrix_test" or database.startswith("agentrix_test_")):
        raise ValueError("database name must be agentrix_test[_*]")


def _verify_database(
    scoped_url: str, workflow_id: UUID, workload: str, expected_steps: int
) -> dict[str, int]:
    with psycopg.connect(scoped_url, connect_timeout=3) as connection:
        workflow = connection.execute(
            "SELECT status FROM workflow_runs WHERE id=%s", (workflow_id,)
        ).fetchone()
        steps = connection.execute(
            "SELECT id,status,output,input,handler_id FROM workflow_steps "
            "WHERE workflow_run_id=%s ORDER BY ordinal",
            (workflow_id,),
        ).fetchall()
        attempts = connection.execute(
            "SELECT a.step_id,a.attempt_number,a.status,a.outcome_category,"
            "a.error_code,"
            "a.retry_decision "
            "FROM workflow_step_attempts a WHERE a.workflow_run_id=%s "
            "ORDER BY a.step_id,a.attempt_number",
            (workflow_id,),
        ).fetchall()
        external = connection.execute(
            "SELECT count(*) FROM workflow_external_operations "
            "WHERE workflow_run_id=%s",
            (workflow_id,),
        ).fetchone()
        events = connection.execute(
            "SELECT sequence,event_type,workflow_step_id,previous_status,new_status "
            "FROM workflow_events WHERE workflow_run_id=%s ORDER BY sequence",
            (workflow_id,),
        ).fetchall()
    if [row[0] for row in events] != list(range(1, len(events) + 1)):
        raise RuntimeError("Persisted event sequence is not contiguous")
    workflow_completions = sum(row[1] == "workflow.completed" for row in events)
    step_completions = sum(row[1] == "step.completed" for row in events)
    if workflow_completions != 1 or step_completions != expected_steps:
        raise RuntimeError("Terminal event count differs from accepted results")
    if any(
        row[3] in {"COMPLETED", "FAILED", "CANCELLED"}
        and row[4] in {"PENDING", "RUNNING", "RETRY_WAIT"}
        for row in events
    ):
        raise RuntimeError("Event history leaves a terminal state")
    if workflow != ("COMPLETED",) or len(steps) != expected_steps:
        raise RuntimeError(f"{workload} did not complete with the expected steps")
    if any(row[1] != "COMPLETED" or row[2] is None for row in steps):
        raise RuntimeError(f"{workload} is missing completed step output")
    for _, _, output, payload, handler in steps:
        if handler == "json.identity" and output != payload:
            raise RuntimeError("Rust identity output differs from submitted input")
        if handler == "python.agent.echo" and output != {"echo": payload}:
            raise RuntimeError("Python echo output differs from submitted input")
        if handler == "python.agent.retry_after_timeout" and output != {
            "attempt_number": 2,
            "input": payload,
        }:
            raise RuntimeError("Retry output differs from successful second attempt")
    wanted_attempts = 2 if workload == "retry" else expected_steps
    if len(attempts) != wanted_attempts or any(
        row[2]
        not in ({"SUCCEEDED", "FAILED"} if workload == "retry" else {"SUCCEEDED"})
        for row in attempts
    ):
        raise RuntimeError(f"{workload} has unexpected attempt evidence")
    if workload == "retry" and (
        [row[1] for row in attempts] != [1, 2]
        or [row[2] for row in attempts] != ["FAILED", "SUCCEEDED"]
        or attempts[0][3:6] != ("KNOWN_NO_EFFECT", "execution_timeout", "SCHEDULED")
    ):
        raise RuntimeError(
            "retry fixture lacks the persisted remote timeout/retry/success contract"
        )
    if external is None or external[0] != 0:
        raise RuntimeError(f"pure workload {workload} created an external operation")
    return {
        "step_outputs": len(steps),
        "attempts": len(attempts),
        "external_operations": external[0],
        "workflow_completion_events": workflow_completions,
        "step_completion_events": step_completions,
        "event_sequence_gaps": 0,
        "invalid_terminal_transitions": 0,
    }


async def _wait_pending_approval(
    base_url: str, token: str, workflow_id: UUID
) -> tuple[dict[str, Any], float]:
    started = time.perf_counter()
    deadline = started + 20
    async with httpx.AsyncClient(
        base_url=base_url, timeout=3, trust_env=False
    ) as client:
        while time.perf_counter() < deadline:
            response = await client.get(
                "/v1/approvals",
                headers={"Authorization": f"Bearer {token}"},
                params={"limit": 100, "offset": 0},
            )
            response.raise_for_status()
            body = response.json()
            items = body.get("items", []) if isinstance(body, dict) else body
            approval = next(
                (
                    item
                    for item in items
                    if item.get("workflow_run_id") == str(workflow_id)
                    and item.get("status") == "PENDING"
                ),
                None,
            )
            if approval is not None:
                return approval, (time.perf_counter() - started) * 1000
            await asyncio.sleep(0.05)
    raise TimeoutError("approval did not become pending within 20 seconds")


async def _run_case(
    client: AsyncDurableClient,
    *,
    workload: str,
    index: int,
    operator_token: str | None,
    base_url: str,
) -> dict[str, Any]:
    fixture = make_workflow(workload, index)
    steps = fixture.steps
    policy = fixture.policy
    started = time.perf_counter()
    created = await client.create_workflow(
        name=fixture.name, steps=steps, policy=policy
    )
    if workload != "approval":
        completed = await client.wait_for_workflow(
            created.id, timeout=90, poll_interval=0.05
        )
        elapsed = (time.perf_counter() - started) * 1000
        if completed.status.value != "COMPLETED":
            raise RuntimeError(f"{workload} workflow ended as {completed.status.value}")
        return {
            "workflow_id": str(created.id),
            "elapsed_ms": elapsed,
            "approval_wait_ms": None,
            "approval_execution_ms": None,
        }

    if operator_token is None:
        raise RuntimeError("approval case requires operator credential")
    approval, pending_ms = await _wait_pending_approval(
        base_url, operator_token, created.id
    )
    approval_id = approval.get("id")
    version = approval.get("version")
    if (
        not isinstance(approval_id, str)
        or not isinstance(version, int)
        or isinstance(version, bool)
        or version < 1
    ):
        raise RuntimeError("pending approval is missing its id or version")
    approval_id = str(UUID(approval_id))
    execution_started = time.perf_counter()
    decision = {"decision_id": str(uuid4()), "expected_version": version}
    async with httpx.AsyncClient(base_url=base_url, timeout=5, trust_env=False) as http:
        response = await http.post(
            f"/v1/approvals/{approval_id}/approve",
            headers={"Authorization": f"Bearer {operator_token}"},
            json=decision,
        )
        response.raise_for_status()
    completed = await client.wait_for_workflow(
        created.id, timeout=90, poll_interval=0.05
    )
    execution_ms = (time.perf_counter() - execution_started) * 1000
    if completed.status.value != "COMPLETED":
        raise RuntimeError(f"approval workflow ended as {completed.status.value}")
    return {
        "workflow_id": str(created.id),
        "elapsed_ms": None,
        "approval_wait_ms": pending_ms,
        "approval_execution_ms": execution_ms,
    }


async def _run_capacity_cohort(
    client: AsyncDurableClient,
    scoped_url: str,
    profile: str,
    workload: str,
    concurrency: int,
    rust_worker_ids: set[str],
    python_worker_ids: set[str],
) -> dict[str, Any]:
    """Measure a bounded rolling cohort; inspect persisted evidence after timing."""
    semaphore = asyncio.Semaphore(concurrency)
    workflow_ids: list[UUID] = []
    latencies: list[float] = []
    cohort_started = time.perf_counter()

    async def submit_and_wait(index: int) -> None:
        async with semaphore:
            profile_index = list(CAPACITY_PROFILES).index(profile)
            concurrency_index = CAPACITY_CONCURRENCIES.index(concurrency)
            sample_index = (
                1000
                + (profile_index * len(CAPACITY_CONCURRENCIES) + concurrency_index)
                * CAPACITY_SAMPLES
                + index
            )
            fixture = make_workflow(workload, sample_index)
            started = time.perf_counter()
            created = await client.create_workflow(
                name=f"m10b-capacity-{profile}-c{concurrency}-{index}",
                steps=fixture.steps,
            )
            workflow_ids.append(created.id)
            completed = await client.wait_for_workflow(
                created.id, timeout=90, poll_interval=0.05
            )
            if completed.status.value != "COMPLETED":
                raise RuntimeError(
                    f"capacity {profile} workflow ended as {completed.status.value}"
                )
            latencies.append((time.perf_counter() - started) * 1000)

    await asyncio.gather(*(submit_and_wait(index) for index in range(CAPACITY_SAMPLES)))
    elapsed_seconds = time.perf_counter() - cohort_started
    if (
        len(workflow_ids) != CAPACITY_SAMPLES
        or len(set(workflow_ids)) != CAPACITY_SAMPLES
    ):
        raise RuntimeError(
            f"capacity {profile} accepted workflow IDs are missing or duplicated"
        )

    expected_steps = len(make_workflow(workload, 1000).steps)
    with psycopg.connect(scoped_url, connect_timeout=3) as connection:
        workflows = connection.execute(
            "SELECT id::text, status FROM workflow_runs WHERE id = ANY(%s)",
            (workflow_ids,),
        ).fetchall()
        attempts = connection.execute(
            """SELECT a.workflow_run_id::text, a.worker_id::text, a.status,
                      s.handler_id
               FROM workflow_step_attempts AS a
               JOIN workflow_steps AS s ON s.id = a.step_id
               WHERE a.workflow_run_id = ANY(%s)
               ORDER BY a.workflow_run_id, a.step_id, a.attempt_number""",
            (workflow_ids,),
        ).fetchall()
        duplicates = connection.execute(
            """SELECT count(*) FROM (
                   SELECT step_id FROM workflow_step_attempts
                   WHERE workflow_run_id = ANY(%s)
                   GROUP BY step_id
                   HAVING count(*) FILTER (WHERE status = 'SUCCEEDED') > 1
               ) AS duplicate_steps""",
            (workflow_ids,),
        ).fetchone()

    persisted_ids = {row[0] for row in workflows}
    expected_ids = {str(workflow_id) for workflow_id in workflow_ids}
    missing = len(expected_ids - persisted_ids)
    if missing or len(workflows) != CAPACITY_SAMPLES:
        raise RuntimeError(f"capacity {profile} persisted workflow count mismatch")
    invalid_workflows = sum(status != "COMPLETED" for _, status in workflows)
    if invalid_workflows:
        raise RuntimeError(f"capacity {profile} has a non-completed workflow")
    if len(attempts) != CAPACITY_SAMPLES * expected_steps:
        raise RuntimeError(f"capacity {profile} has missing or duplicate attempts")
    if any(status != "SUCCEEDED" for _, _, status, _ in attempts):
        raise RuntimeError(f"capacity {profile} has an unsuccessful attempt")
    if duplicates is None or duplicates[0] != 0:
        raise RuntimeError(
            f"capacity {profile} has duplicate successful terminal results"
        )

    for workflow_id in workflow_ids:
        _verify_database(scoped_url, workflow_id, workload, expected_steps)

    worker_distribution: dict[str, dict[str, int | str]] = {}
    expected_rust_handlers = {"json.identity"}
    expected_python_handlers = {"python.agent.echo"}
    for _, worker_id, _, handler_id in attempts:
        if handler_id in expected_rust_handlers:
            role, allowed_ids = "rust", rust_worker_ids
        elif handler_id in expected_python_handlers:
            role, allowed_ids = "python", python_worker_ids
        else:
            raise RuntimeError(f"capacity {profile} used an unexpected handler")
        if worker_id is None or worker_id not in allowed_ids:
            raise RuntimeError(
                f"capacity {profile} attempt has unexpected worker attribution"
            )
        worker = worker_distribution.setdefault(
            worker_id, {"runtime": role, "attempts": 0}
        )
        if worker["runtime"] != role:
            raise RuntimeError("one worker ID was attributed to multiple runtimes")
        worker["attempts"] = int(worker["attempts"]) + 1

    expected_roles = (
        {"rust", "python"}
        if workload == "mixed"
        else {"rust" if workload == "noop" else "python"}
    )
    if {
        str(worker["runtime"]) for worker in worker_distribution.values()
    } != expected_roles:
        raise RuntimeError(f"capacity {profile} worker distribution omitted a runtime")

    return {
        "profile": profile,
        "workload": workload,
        "concurrency": concurrency,
        "requested_workflows": CAPACITY_SAMPLES,
        "accepted_workflows": len(workflow_ids),
        "completed_workflows": len(workflows),
        "e2e_latency": percentiles(latencies),
        "cohort_elapsed_seconds": round(elapsed_seconds, 6),
        "achieved_completed_per_second": round(len(workflows) / elapsed_seconds, 3),
        "persistence_invariants": {
            "lost_workflows": missing,
            "invalid_workflows": invalid_workflows,
            "duplicate_workflow_ids": len(workflow_ids) - len(set(workflow_ids)),
            "missing_or_duplicate_attempts": len(workflows) * expected_steps
            - len(attempts),
            "unsuccessful_attempts": sum(row[2] != "SUCCEEDED" for row in attempts),
            "duplicate_successful_steps": duplicates[0],
        },
        "worker_attempts": worker_distribution,
    }


async def _measure(
    scoped_url: str,
    base_url: str,
    operator_token: str | None,
    warmups: int,
    samples: int,
    include_fairness_cohorts: bool,
    include_throughput_cohorts: bool,
    rust_worker_ids: set[str],
    python_worker_ids: set[str],
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "warmups_per_workload": warmups,
        "samples_per_workload": samples,
        "cases": {},
    }
    latencies: dict[str, list[float]] = {name: [] for name in WORKLOADS}
    approval_wait: list[float] = []
    approval_execution: list[float] = []
    async with AsyncDurableClient(
        base_url, total_timeout=100, read_timeout=95, operator_credential=operator_token
    ) as client:
        for index in range(-warmups, 0):
            for workload in WORKLOADS:
                sample = await _run_case(
                    client,
                    workload=workload,
                    index=index,
                    operator_token=operator_token,
                    base_url=base_url,
                )
                _verify_database(
                    scoped_url,
                    UUID(sample["workflow_id"]),
                    workload,
                    len(make_workflow(workload, index).steps),
                )
        evidence: dict[str, list[dict[str, Any]]] = {name: [] for name in WORKLOADS}
        for index in range(samples):
            for workload in WORKLOADS:
                sample = await _run_case(
                    client,
                    workload=workload,
                    index=index,
                    operator_token=operator_token,
                    base_url=base_url,
                )
                evidence[workload].append(
                    _verify_database(
                        scoped_url,
                        UUID(sample["workflow_id"]),
                        workload,
                        len(make_workflow(workload, index).steps),
                    )
                )
                if sample["elapsed_ms"] is not None:
                    latencies[workload].append(sample["elapsed_ms"])
                if sample["approval_wait_ms"] is not None:
                    approval_wait.append(sample["approval_wait_ms"])
                    approval_execution.append(sample["approval_execution_ms"])
        report["cases"] = {
            name: {
                "latency": percentiles(values),
                "evidence_sample_count": len(evidence[name]),
                "persisted_evidence": evidence[name],
            }
            for name, values in latencies.items()
        }
        report["cases"]["approval"] = {
            "approval_pending_wait": percentiles(approval_wait),
            "post_decision_execution": percentiles(
                [float(x) for x in approval_execution]
            ),
            "evidence_sample_count": len(evidence["approval"]),
            "persisted_evidence": evidence["approval"],
        }
        if include_fairness_cohorts:
            fairness: dict[str, list[float]] = {"long": [], "short": []}
            pending: list[tuple[str, UUID, float]] = []
            cohort_started = time.perf_counter()
            for kind, duration in (("long", 1000), ("short", 50)):
                for index in range(4):
                    step = DurableStepInput(
                        name=f"{kind}-{index}",
                        handler_id="python.agent.delay",
                        input={"duration_ms": duration, "value": index},
                        retry_policy=DurableRetryPolicy(
                            handler_safety=HandlerRetrySafety.PURE
                        ),
                    )
                    created = await client.create_workflow(
                        name=f"m10b-fairness-{kind}-{index}-{uuid4().hex[:8]}",
                        steps=[step],
                    )
                    pending.append((kind, created.id, cohort_started))

            async def finish(kind: str, workflow_id: UUID, started: float) -> None:
                completed = await client.wait_for_workflow(
                    workflow_id, timeout=90, poll_interval=0.05
                )
                if completed.status.value != "COMPLETED":
                    raise RuntimeError(f"fairness {kind} workflow failed")
                _verify_database(scoped_url, workflow_id, "fairness", 1)
                fairness[kind].append((time.perf_counter() - started) * 1000)

            await asyncio.gather(*(finish(*item) for item in pending))
            report["fairness_cohorts"] = {
                "handler_id": "python.agent.delay",
                "long_duration_ms": 1000,
                "short_duration_ms": 50,
                "cohort_size_per_class": 4,
                "latency_from_first_submission": {
                    kind: percentiles(values) for kind, values in fairness.items()
                },
                "persisted_evidence": (
                    "all eight completed with one attempt and no external operation"
                ),
            }
        if include_throughput_cohorts:
            cohorts = []
            for profile, workload in CAPACITY_PROFILES.items():
                for concurrency in CAPACITY_CONCURRENCIES:
                    cohorts.append(
                        await _run_capacity_cohort(
                            client,
                            scoped_url,
                            profile,
                            workload,
                            concurrency,
                            rust_worker_ids,
                            python_worker_ids,
                        )
                    )
            report["throughput_cohorts"] = {
                "window": "rolling_semaphore_bounded",
                "workflows_per_cohort": CAPACITY_SAMPLES,
                "setup_and_warmups_included": False,
                "cohorts": cohorts,
            }
    return report


def run(
    database_url: str,
    coordinator_binary: Path,
    rust_worker_binary: Path,
    *,
    python_workers: int = 1,
    rust_workers: int = 1,
    include_fairness_cohorts: bool = False,
    include_throughput_cohorts: bool = False,
) -> dict[str, Any]:
    _assert_loopback_url(database_url)
    if python_workers not in {1, 2} or rust_workers not in {1, 2}:
        raise ValueError("worker counts must be 1 or 2; both runtimes are required")
    for binary in (coordinator_binary, rust_worker_binary):
        if not binary.is_file():
            raise FileNotFoundError(f"required production binary is missing: {binary}")
    run_id = uuid4().hex
    schema = f"agentrix_m10b_cases_{run_id}"
    scoped_url = schema_url(database_url, schema)
    coordinator_port = free_port()
    base_url = f"http://127.0.0.1:{coordinator_port}"
    temp = tempfile.TemporaryDirectory(prefix="agentrix-m10b-cases-")
    temp_dir = Path(temp.name)
    processes: list[Process] = []
    created_schema = False
    token = ""
    worker_token = secrets.token_urlsafe(48)
    try:
        create_schema(database_url, schema)
        created_schema = True
        clean_env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(
                (
                    "AGENTRIX_",
                    "AWS_",
                    "OPENAI_",
                    "ANTHROPIC_",
                    "GEMINI_",
                    "GOOGLE_",
                    "OPENROUTER_",
                )
            )
        }
        coordinator_env = {
            **clean_env,
            "AGENTRIX_DATABASE_URL": scoped_url,
            "AGENTRIX_DATABASE_POOL_SIZE": "8",
            "AGENTRIX_DATABASE_CONNECT_TIMEOUT_SECS": "3",
            "AGENTRIX_DATABASE_OPERATION_TIMEOUT_SECS": "10",
            "AGENTRIX_PERSISTENCE_MODE": "postgres",
            "AGENTRIX_EXECUTION_MODE": "remote",
            "AGENTRIX_HTTP_ADDR": f"127.0.0.1:{coordinator_port}",
            "AGENTRIX_ENVIRONMENT": "test",
            "AGENTRIX_DATABASE_MIGRATION_MODE": "apply",
            "AGENTRIX_WORKER_CONTROL_PLANE": "enabled",
            "AGENTRIX_WORKER_AUTH_TOKEN": worker_token,
            "AGENTRIX_WORKER_HEARTBEAT_SECS": "1",
            "AGENTRIX_WORKER_LEASE_SECS": "12",
            "AGENTRIX_WORKER_EXPIRATION_SCAN_SECS": "1",
            "AGENTRIX_WORKER_POLL_INTERVAL_MS": "50",
            "AGENTRIX_WORKFLOW_LEASE_SECS": "20",
            "AGENTRIX_WORKFLOW_HEARTBEAT_SECS": "2",
            "AGENTRIX_STEP_HANDLER_TIMEOUT_SECS": str(TIMEOUT_SECONDS),
            "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST": ",".join(PYTHON_HANDLER_IDS),
            "AGENTRIX_LOG_LEVEL": "info",
            "AGENTRIX_LOG_FORMAT": "json",
            "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
            "AGENTRIX_OTEL_EXPORTER": "none",
        }
        token = _operator_token(coordinator_binary, coordinator_env)
        secrets_to_redact = (database_url, scoped_url, token, worker_token)
        coordinator = Process(
            [str(coordinator_binary)],
            coordinator_env,
            temp_dir / "coordinator.log",
            secrets_to_redact,
        )
        processes.append(coordinator)
        wait_for_coordinator(base_url, coordinator, timeout=30)

        rust_ids = [uuid4() for _ in range(rust_workers)]
        python_ids = [uuid4() for _ in range(python_workers)]
        all_ids = rust_ids + python_ids
        worker_env = {
            **clean_env,
            "AGENTRIX_WORKER_AUTH_TOKEN": worker_token,
            "AGENTRIX_WORKER_HEARTBEAT_SECS": "1",
            "AGENTRIX_WORKER_POLL_SECS": "0.05",
            "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "3",
            "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "60",
            "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "3",
            "AGENTRIX_WORKER_MAX_CONCURRENCY": "2",
            "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
            "AGENTRIX_OTEL_EXPORTER": "none",
            "PYTHONPATH": os.pathsep.join(
                filter(None, (str(ROOT), os.environ.get("PYTHONPATH")))
            ),
        }
        python_entry = Path(sys.executable).with_name(_exe("agentrix"))
        if not python_entry.is_file():
            raise FileNotFoundError("installed agentrix console script is required")
        for index, worker_id in enumerate(rust_ids):
            processes.append(
                Process(
                    [str(rust_worker_binary)],
                    {
                        **worker_env,
                        "AGENTRIX_WORKER_ID": str(worker_id),
                        "AGENTRIX_COORDINATOR_URL": base_url,
                        "AGENTRIX_WORKER_HANDLER_IDS": "json.identity",
                        "AGENTRIX_WORKER_EXECUTION_ENABLED": "true",
                        "RUST_LOG": "info",
                    },
                    temp_dir / f"rust-worker-{index}.log",
                    secrets_to_redact,
                )
            )
        for index, worker_id in enumerate(python_ids):
            processes.append(
                Process(
                    [
                        str(python_entry),
                        "worker",
                        "start",
                        "--app",
                        "benchmarks.distributed.workers:build_distributed_stress_registry",
                    ],
                    {
                        **worker_env,
                        "AGENTRIX_WORKER_ID": str(worker_id),
                        "AGENTRIX_COORDINATOR_URL": base_url,
                    },
                    temp_dir / f"python-worker-{index}.log",
                    secrets_to_redact,
                )
            )
        wait_for_workers(
            base_url, worker_token, processes[1:], set(all_ids), timeout=30
        )
        report = asyncio.run(
            _measure(
                scoped_url,
                base_url,
                token,
                WARMUPS,
                SAMPLES,
                include_fairness_cohorts,
                include_throughput_cohorts,
                {str(worker_id) for worker_id in rust_ids},
                {str(worker_id) for worker_id in python_ids},
            )
        )
        report.update(
            {
                "schema_version": "agentrix-m10b-cases/v1",
                "run_id": run_id,
                "workloads": list(WORKLOADS),
                "warmups_per_workload": WARMUPS,
                "samples_per_workload": SAMPLES,
                "coordinator_binary": str(coordinator_binary),
                "rust_worker_binary": str(rust_worker_binary),
                "worker_counts": {"rust": rust_workers, "python": python_workers},
                "pool_size": 8,
                "log_level": "info",
                "diagnostics_enabled": True,
                "schema": schema,
                "status": "PASS",
            }
        )
        return report
    finally:
        for process in reversed(processes):
            process.stop()
        if created_schema:
            drop_schema(database_url, schema)
        temp.cleanup()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("AGENTRIX_DURABLE_TEST_DATABASE_URL"),
        required="AGENTRIX_DURABLE_TEST_DATABASE_URL" not in os.environ,
    )
    parser.add_argument(
        "--coordinator-binary",
        type=Path,
        default=ROOT / "target" / "release" / _exe("agentrix-coordinator"),
    )
    parser.add_argument(
        "--worker-binary",
        type=Path,
        default=ROOT / "target" / "release" / _exe("agentrix-worker"),
    )
    parser.add_argument("--python-workers", type=int, choices=(1, 2), default=1)
    parser.add_argument("--rust-workers", type=int, choices=(1, 2), default=1)
    parser.add_argument(
        "--fairness-cohorts",
        action="store_true",
        help=(
            "also submit overlapping 1 s and 50 ms cohorts through the existing "
            "python.agent.delay handler"
        ),
    )
    parser.add_argument(
        "--throughput-cohorts",
        action="store_true",
        help=(
            "also run bounded 40-workflow noop, Python echo, and mixed throughput "
            "cohorts at concurrency 1 and 10"
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "target" / "benchmark-results" / "m10b" / "run-cases.json",
    )
    args = parser.parse_args(argv)
    output = args.output.resolve()
    if output.exists():
        raise FileExistsError(f"refusing to overwrite benchmark report: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    report = run(
        args.database_url,
        args.coordinator_binary.resolve(),
        args.worker_binary.resolve(),
        python_workers=args.python_workers,
        rust_workers=args.rust_workers,
        include_fairness_cohorts=args.fairness_cohorts,
        include_throughput_cohorts=args.throughput_cohorts,
    )
    with output.open("x", encoding="utf-8") as report_file:
        report_file.write(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps(
            {
                "status": report["status"],
                "run_id": report["run_id"],
                "output": str(output),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
