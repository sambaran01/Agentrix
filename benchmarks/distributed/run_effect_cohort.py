"""Run a separate local Rust idempotent-effect cohort against an audited provider.

Build the coordinator with `--features test-support`. This cohort is deliberately
separate from the remote Python-worker load; it does not enable remote effects.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import UTC, datetime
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
    WorkflowStatus,
)
from benchmarks.distributed.run_stress import (  # noqa: E402
    _crash_process,
    _preserve_failure_logs,
    _wait_during_coordinator_restart,
)
from benchmarks.observability.run_baseline import (  # noqa: E402
    Process,
    create_schema,
    drop_schema,
    free_port,
    machine_metadata,
    schema_url,
    validate_database_url,
    wait_for_coordinator,
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url", default=os.environ.get("AGENTRIX_DURABLE_TEST_DATABASE_URL")
    )
    parser.add_argument("--workflows", type=int, default=100)
    parser.add_argument("--warmups", type=int, default=3)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--delay-after-commit-ms", type=int, default=5000)
    parser.add_argument("--restart-after-commits", type=int, default=1)
    parser.add_argument(
        "--coordinator-binary",
        type=Path,
        default=ROOT
        / "target"
        / "debug"
        / ("agentrix-coordinator.exe" if os.name == "nt" else "agentrix-coordinator"),
    )
    parser.add_argument(
        "--output", type=Path, default=Path("target/distributed/m6-effects.json")
    )
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or AGENTRIX_DURABLE_TEST_DATABASE_URL is required")
    if args.workflows < 1 or args.warmups < 0 or not 1 <= args.concurrency <= 100:
        parser.error("workflows >= 1, warmups >= 0, concurrency 1..100 required")
    if not 0 <= args.delay_after_commit_ms <= 30000:
        parser.error("--delay-after-commit-ms must be 0..30000")
    if not 1 <= args.restart_after_commits <= args.workflows:
        parser.error("--restart-after-commits must be within measured workflows")
    validate_database_url(args.database_url)
    return args


def _provider_audit(base_url: str) -> dict[str, Any]:
    response = httpx.get(f"{base_url}/audit", timeout=3, trust_env=False)
    response.raise_for_status()
    audit: dict[str, Any] = response.json()
    for field in (
        "committed_effect_count",
        "duplicate_committed_effect_count",
        "idempotent_replay_count",
    ):
        if not isinstance(audit.get(field), int):
            raise ValueError(f"provider audit missing integer {field}")
    if not isinstance(audit.get("commits"), list):
        raise ValueError("provider audit missing commits")
    return audit


def _operation_evidence(
    database_url: str, workflow_ids: list[UUID]
) -> dict[str, dict[str, Any]]:
    with psycopg.connect(database_url, connect_timeout=3) as connection:
        rows = connection.execute(
            """
            SELECT operation.workflow_run_id::text,
                   operation.operation_key::text,
                   operation.status,
                   count(attempt.id)::integer
            FROM workflow_external_operations AS operation
            JOIN workflow_step_attempts AS attempt
              ON attempt.step_id = operation.step_id
            WHERE operation.workflow_run_id = ANY(%s::uuid[])
            GROUP BY operation.workflow_run_id, operation.operation_key,
                     operation.status
            """,
            (workflow_ids,),
        ).fetchall()
    return {
        workflow_id: {
            "operation_key": operation_key,
            "external_operation_status": status,
            "attempt_count": attempt_count,
        }
        for workflow_id, operation_key, status, attempt_count in rows
    }


def _active_provider_commits(
    database_url: str, workflow_ids: list[UUID]
) -> list[dict[str, str | int]]:
    with psycopg.connect(database_url, connect_timeout=3) as connection:
        rows = connection.execute(
            """
            SELECT operation.workflow_run_id::text,
                   operation.operation_key::text,
                   attempt.id::text,
                   attempt.attempt_number,
                   operation.status,
                   attempt.status,
                   step.status
            FROM workflow_external_operations AS operation
            JOIN workflow_steps AS step
              ON step.workflow_run_id = operation.workflow_run_id
             AND step.id = operation.step_id
            JOIN workflow_step_attempts AS attempt
              ON attempt.id = operation.last_attempt_id
            WHERE operation.workflow_run_id = ANY(%s::uuid[])
              AND operation.status = 'CONFIRMED_APPLIED'
              AND attempt.status = 'RUNNING'
              AND step.status = 'RUNNING'
            ORDER BY operation.created_at
            """,
            (workflow_ids,),
        ).fetchall()
    return [
        {
            "workflow_id": str(workflow_id),
            "operation_key": str(operation_key),
            "attempt_id": str(attempt_id),
            "attempt_number": int(attempt_number),
            "external_operation_status": str(operation_status),
            "attempt_status": str(attempt_status),
            "step_status": str(step_status),
        }
        for (
            workflow_id,
            operation_key,
            attempt_id,
            attempt_number,
            operation_status,
            attempt_status,
            step_status,
        ) in rows
    ]


async def _wait_provider_commits(
    base_url: str, minimum_commits: int, timeout: float
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            audit = await asyncio.to_thread(_provider_audit, base_url)
        except httpx.HTTPError:
            await asyncio.sleep(0.05)
            continue
        if audit["committed_effect_count"] >= minimum_commits:
            return audit
        await asyncio.sleep(0.05)
    raise TimeoutError("provider commit threshold not reached before restart")


async def _wait_active_provider_commits(
    database_url: str, workflow_ids: list[UUID], timeout: float
) -> list[dict[str, str | int]]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        active = await asyncio.to_thread(
            _active_provider_commits, database_url, workflow_ids
        )
        if active:
            return active
        await asyncio.sleep(0.05)
    raise TimeoutError(
        "no provider-confirmed effect remained in a persisted running attempt "
        "before restart"
    )


async def _create_effect_workflow(
    client: AsyncDurableClient, sample_index: int, delay_ms: int
) -> UUID:
    workflow = await client.create_workflow(
        name=f"m6-effect-{sample_index}",
        steps=[
            DurableStepInput(
                name="idempotent-effect",
                handler_id="test.provider_effect_idempotent",
                input={"delay_after_commit_ms": delay_ms},
                retry_policy=DurableRetryPolicy(
                    max_attempts=2,
                    handler_safety=HandlerRetrySafety.PROVIDER_IDEMPOTENT,
                ),
            )
        ],
        input={"fixture_seed": 46_2026, "sample_index": sample_index},
    )
    return workflow.id


async def run(args: argparse.Namespace) -> dict[str, Any]:
    if not args.coordinator_binary.is_file():
        raise FileNotFoundError(args.coordinator_binary)
    run_id = uuid4().hex[:12]
    schema = f"agentrix_m6_effects_{run_id}"
    scoped_url = schema_url(args.database_url, schema)
    coordinator_port = free_port()
    provider_port = free_port()
    coordinator_url = f"http://127.0.0.1:{coordinator_port}"
    provider_url = f"http://127.0.0.1:{provider_port}"
    output_path = args.output if args.output.is_absolute() else ROOT / args.output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.TemporaryDirectory(prefix="agentrix-m6-effects-")
    temp_dir = Path(temp.name)
    provider: Process | None = None
    coordinator: Process | None = None
    processes: list[Process] = []
    schema_created = False
    audit_path = temp_dir / "provider-audit.jsonl"
    try:
        create_schema(args.database_url, schema)
        schema_created = True
        provider = Process(
            [
                sys.executable,
                str(ROOT / "benchmarks" / "distributed" / "provider.py"),
                "--port",
                str(provider_port),
                "--audit-file",
                str(audit_path),
            ],
            dict(os.environ),
            temp_dir / "provider.log",
            (args.database_url, scoped_url),
        )
        processes.append(provider)
        await _wait_provider_commits(provider_url, 0, timeout=10)
        environment = {
            **os.environ,
            "AGENTRIX_DATABASE_URL": scoped_url,
            "AGENTRIX_PERSISTENCE_MODE": "postgres",
            "AGENTRIX_EXECUTION_MODE": "enabled",
            "AGENTRIX_HTTP_ADDR": f"127.0.0.1:{coordinator_port}",
            "AGENTRIX_ENVIRONMENT": "test",
            "AGENTRIX_DATABASE_MIGRATION_MODE": "apply",
            "AGENTRIX_TEST_EFFECT_PROVIDER_URL": provider_url + "/",
            "AGENTRIX_LOG_LEVEL": "error",
            "AGENTRIX_LOG_FORMAT": "json",
            "AGENTRIX_STEP_HANDLER_TIMEOUT_SECS": "35",
            "AGENTRIX_WORKFLOW_LEASE_SECS": "15",
            "AGENTRIX_WORKFLOW_HEARTBEAT_SECS": "2",
        }
        coordinator = Process(
            [str(args.coordinator_binary)],
            environment,
            temp_dir / "coordinator.log",
            (args.database_url, scoped_url),
        )
        processes.append(coordinator)
        await asyncio.to_thread(wait_for_coordinator, coordinator_url, coordinator, 30)
        async with AsyncDurableClient(coordinator_url) as client:
            for warmup_index in range(args.warmups):
                warmup_id = await _create_effect_workflow(client, -warmup_index - 1, 0)
                warmup = await client.wait_for_workflow(
                    warmup_id, timeout=60, poll_interval=0.05
                )
                if warmup.status is not WorkflowStatus.COMPLETED:
                    raise RuntimeError("effect warmup did not complete")
            audit_before = await asyncio.to_thread(_provider_audit, provider_url)
            semaphore = asyncio.Semaphore(args.concurrency)

            async def submit(index: int) -> str:
                async with semaphore:
                    return await _create_effect_workflow(
                        client, index, args.delay_after_commit_ms
                    )

            started = time.perf_counter()
            workflow_ids = await asyncio.gather(
                *(submit(index) for index in range(args.workflows))
            )
            await _wait_provider_commits(
                provider_url,
                audit_before["committed_effect_count"] + args.restart_after_commits,
                timeout=30,
            )
            active_provider_commits = await _wait_active_provider_commits(
                scoped_url, workflow_ids, timeout=5
            )
            old_pid = coordinator.process.pid
            restart_started = time.perf_counter()
            await asyncio.to_thread(_crash_process, coordinator)
            coordinator = Process(
                [str(args.coordinator_binary)],
                environment,
                temp_dir / "coordinator-restarted.log",
                (args.database_url, scoped_url),
            )
            processes.append(coordinator)
            await asyncio.to_thread(
                wait_for_coordinator, coordinator_url, coordinator, 30
            )
            ready_after_ms = (time.perf_counter() - restart_started) * 1000
            wait_semaphore = asyncio.Semaphore(min(args.concurrency, 20))

            async def wait_for_result(workflow_id: UUID) -> Any:
                async with wait_semaphore:
                    return await _wait_during_coordinator_restart(
                        client, workflow_id, timeout_seconds=600
                    )

            statuses = await asyncio.gather(
                *(wait_for_result(value) for value in workflow_ids)
            )
            elapsed_seconds = time.perf_counter() - started
            audit_after = await asyncio.to_thread(_provider_audit, provider_url)
            operations = await asyncio.to_thread(
                _operation_evidence, scoped_url, workflow_ids
            )
        commits = (
            audit_after["committed_effect_count"]
            - audit_before["committed_effect_count"]
        )
        duplicates = (
            audit_after["duplicate_committed_effect_count"]
            - audit_before["duplicate_committed_effect_count"]
        )
        completed = sum(
            status.status is WorkflowStatus.COMPLETED for status in statuses
        )
        measured_commits = audit_after["commits"][
            audit_before["committed_effect_count"] :
        ]
        provider_operation_keys = {
            record["operation_id"] for record in measured_commits
        }
        persisted_operation_keys = {
            record["operation_key"] for record in operations.values()
        }
        audit_matches_persisted_keys = (
            len(operations) == args.workflows
            and provider_operation_keys == persisted_operation_keys
        )
        provider_replays = (
            audit_after["idempotent_replay_count"]
            - audit_before["idempotent_replay_count"]
        )
        recovered_committed_operations = sum(
            item["workflow_id"] in operations
            and operations[str(item["workflow_id"])]["external_operation_status"]
            == "CONFIRMED_APPLIED"
            for item in active_provider_commits
        )
        raw_audit_output = output_path.with_suffix(".provider-audit.jsonl")
        shutil.copyfile(audit_path, raw_audit_output)
        report = {
            "schema_version": "agentrix-m6-effect-cohort/v1",
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "status": (
                "passed"
                if completed == args.workflows
                and commits == args.workflows
                and duplicates == 0
                and audit_matches_persisted_keys
                and recovered_committed_operations > 0
                else "failed"
            ),
            "environment": machine_metadata(args.database_url),
            "topology": {
                "coordinator_mode": "local_test_support",
                "provider": "separate_loopback_process",
                "remote_effectful_handlers": False,
            },
            "profile": {
                "workflows": args.workflows,
                "warmups_excluded": args.warmups,
                "concurrency": args.concurrency,
                "delay_after_commit_ms": args.delay_after_commit_ms,
                "restart_after_provider_commits": args.restart_after_commits,
                "measured_duration_seconds": elapsed_seconds,
            },
            "coordinator_restart": {
                "old_pid": old_pid,
                "new_pid": coordinator.process.pid,
                "coordinator_ready_after_crash_ms": ready_after_ms,
            },
            "results": {
                "completed_workflows": completed,
                "failed_or_unresolved_workflows": args.workflows - completed,
                "provider_committed_effects": commits,
                "provider_duplicate_committed_effects": duplicates,
                "provider_idempotent_replays": provider_replays,
                "active_provider_commits_at_crash": active_provider_commits,
                "committed_operations_recovered_from_evidence": (
                    recovered_committed_operations
                ),
                "provider_operation_keys_match_persisted_ledger": (
                    audit_matches_persisted_keys
                ),
                "attempt_counts_by_workflow": {
                    workflow_id: record["attempt_count"]
                    for workflow_id, record in operations.items()
                },
                "raw_provider_audit": str(raw_audit_output),
            },
            "limitations": [
                "This separate local Rust effect cohort does not prove remote "
                "Python effect execution, which remains unsupported."
            ],
        }
        output_path.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return report
    except Exception:
        _preserve_failure_logs(processes, output_path)
        if audit_path.is_file():
            try:
                shutil.copyfile(
                    audit_path, output_path.with_suffix(".provider-audit.jsonl")
                )
            except OSError:
                pass
        raise
    finally:
        if coordinator is not None:
            coordinator.stop()
        if provider is not None:
            provider.stop()
        if schema_created:
            drop_schema(args.database_url, schema)
        temp.cleanup()


def main() -> int:
    args = parse_args()
    report = asyncio.run(run(args))
    print(json.dumps({"status": report["status"], "output": str(args.output)}))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
