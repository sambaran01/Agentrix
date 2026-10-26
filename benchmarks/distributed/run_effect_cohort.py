"""Run a separate local Rust idempotent-effect cohort against an audited provider.

Build the coordinator with `--features test-support`. This cohort is deliberately
separate from the remote Python-worker load; it does not enable remote effects.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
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
    DurablePolicyDecision,
    DurablePolicyRule,
    DurableRetryPolicy,
    DurableStepInput,
    DurableWorkflowPolicy,
    ErrorCategory,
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

M7_PREAPPROVAL_OBSERVATION_SECONDS = 1.0
M7_APPROVAL_POLL_INTERVAL_SECONDS = 0.05
M7_NEGATIVE_OBSERVATION_SECONDS = 0.5
M7_APPROVAL_BINDING_TRIGGER = "workflow_approval_binding_immutable"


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
        "--m7-protected",
        action="store_true",
        help="require persisted operator approval for every measured provider effect",
    )
    parser.add_argument(
        "--coordinator-binary",
        type=Path,
        default=ROOT
        / "target"
        / "debug"
        / ("agentrix-coordinator.exe" if os.name == "nt" else "agentrix-coordinator"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="evidence output path (defaults to M6 or M7-specific output)",
    )
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or AGENTRIX_DURABLE_TEST_DATABASE_URL is required")
    if args.workflows < 2 or args.warmups < 0 or not 1 <= args.concurrency <= 100:
        parser.error("workflows >= 2, warmups >= 0, concurrency 1..100 required")
    if not 0 <= args.delay_after_commit_ms <= 30000:
        parser.error("--delay-after-commit-ms must be 0..30000")
    if not 1 <= args.restart_after_commits <= args.workflows:
        parser.error("--restart-after-commits must be within measured workflows")
    if args.output is None:
        args.output = Path(
            "target/distributed/m7-approval-effects.json"
            if args.m7_protected
            else "target/distributed/m6-effects.json"
        )
    output_path = args.output if args.output.is_absolute() else ROOT / args.output
    if args.m7_protected:
        m6_outputs = {
            (ROOT / "target/distributed/m6-effects.json").resolve(),
            (ROOT / "target/distributed/m6-effects.provider-audit.jsonl").resolve(),
        }
        if (
            output_path.resolve() in m6_outputs
            or output_path.with_suffix(".provider-audit.jsonl").resolve() in m6_outputs
        ):
            parser.error("--m7-protected output must preserve the existing M6 evidence")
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
        "provider_invocation_count",
        "lost_ack_count",
    ):
        if not isinstance(audit.get(field), int):
            raise ValueError(f"provider audit missing integer {field}")
    if not isinstance(audit.get("commits"), list):
        raise ValueError("provider audit missing commits")
    return audit


def _provider_count_snapshot(audit: dict[str, Any]) -> dict[str, int]:
    return {
        "provider_invocation_count": audit["provider_invocation_count"],
        "committed_effect_count": audit["committed_effect_count"],
    }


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


def _pending_approval_execution_state(
    database_url: str, approval_ids_by_workflow: dict[str, str]
) -> dict[str, Any]:
    approval_ids = list(approval_ids_by_workflow.values())
    with psycopg.connect(database_url, connect_timeout=3) as connection:
        connection.execute("SET statement_timeout TO '3000ms'")
        rows = connection.execute(
            """
            SELECT approval.workflow_run_id::text,
                   approval.id::text,
                   approval.status,
                   approval.decision_action,
                   approval.decided_at,
                   step.status,
                   count(attempt.id)::integer,
                   count(attempt.id) FILTER (
                       WHERE attempt.handler_started_at IS NOT NULL
                   )::integer,
                   (SELECT count(*)::integer
                    FROM workflow_approval_events AS approval_event
                    WHERE approval_event.approval_id = approval.id
                      AND approval_event.event_type = 'REQUESTED'),
                   (SELECT count(*)::integer
                    FROM workflow_approval_events AS approval_event
                    WHERE approval_event.approval_id = approval.id
                      AND approval_event.event_type = 'REJECTED'),
                   (SELECT count(*)::integer
                    FROM workflow_approval_events AS approval_event
                    WHERE approval_event.approval_id = approval.id
                      AND approval_event.event_type = 'EXPIRED')
            FROM workflow_approvals AS approval
            JOIN workflow_steps AS step
              ON step.id = approval.step_id
             AND step.workflow_run_id = approval.workflow_run_id
            LEFT JOIN workflow_step_attempts AS attempt
              ON attempt.step_id = step.id
             AND attempt.workflow_run_id = step.workflow_run_id
            WHERE approval.id = ANY(%s::uuid[])
            GROUP BY approval.workflow_run_id, approval.id, approval.status,
                     approval.decided_at, step.status
            ORDER BY approval.workflow_run_id
            """,
            (approval_ids,),
        ).fetchall()

    expected = dict(approval_ids_by_workflow)
    by_workflow: dict[str, dict[str, Any]] = {}
    for (
        workflow_id,
        approval_id,
        approval_status,
        decision_action,
        decided_at,
        step_status,
        attempt_count,
        handler_start_count,
        requested_event_count,
        rejected_event_count,
        expired_event_count,
    ) in rows:
        workflow_key = str(workflow_id)
        by_workflow[workflow_key] = {
            "approval_id": str(approval_id),
            "approval_status": str(approval_status),
            "decision_action": decision_action,
            "decided_at": decided_at.isoformat() if decided_at else None,
            "step_status": str(step_status),
            "attempt_count": int(attempt_count),
            "handler_start_count": int(handler_start_count),
            "requested_event_count": int(requested_event_count),
            "rejected_event_count": int(rejected_event_count),
            "expired_event_count": int(expired_event_count),
        }

    all_pending_and_unstarted = len(by_workflow) == len(expected) and all(
        workflow_id in expected
        and record["approval_id"] == expected[workflow_id]
        and record["approval_status"] == "PENDING"
        and record["decision_action"] is None
        and record["decided_at"] is None
        and record["step_status"] == "WAITING_APPROVAL"
        and record["attempt_count"] == 0
        and record["handler_start_count"] == 0
        and record["requested_event_count"] == 1
        and record["rejected_event_count"] == 0
        and record["expired_event_count"] == 0
        for workflow_id, record in by_workflow.items()
    )
    return {
        "all_pending_and_unstarted": all_pending_and_unstarted,
        "by_workflow": by_workflow,
    }


async def _observe_pending_approval_execution_state(
    database_url: str,
    approval_ids_by_workflow: dict[str, str],
    provider_url: str,
    audit_before: dict[str, Any],
) -> dict[str, Any]:
    started = time.monotonic()
    deadline = started + M7_PREAPPROVAL_OBSERVATION_SECONDS
    sample_count = 0
    last_persisted: dict[str, Any] = {}
    while True:
        last_persisted = await asyncio.to_thread(
            _pending_approval_execution_state, database_url, approval_ids_by_workflow
        )
        audit = await asyncio.to_thread(_provider_audit, provider_url)
        sample_count += 1
        provider_unchanged = (
            audit["provider_invocation_count"]
            == audit_before["provider_invocation_count"]
            and audit["committed_effect_count"]
            == audit_before["committed_effect_count"]
        )
        if not last_persisted["all_pending_and_unstarted"]:
            raise RuntimeError(
                "a protected workflow left pending approval before authorization"
            )
        if not provider_unchanged:
            raise RuntimeError(
                "protected provider work ran while approval requests were pending"
            )

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        await asyncio.sleep(min(M7_APPROVAL_POLL_INTERVAL_SECONDS, remaining))

    observed_seconds = time.monotonic() - started
    if sample_count < 2:
        raise RuntimeError("preapproval observation did not span multiple samples")
    return {
        "no_provider_call_before_approval": True,
        "preapproval_observation_seconds": observed_seconds,
        "preapproval_observation_samples": sample_count,
        "persisted_pending_state": last_persisted,
    }


async def _observe_negative_approval_outcome(
    database_url: str,
    workflow_id: UUID,
    approval_id: str,
    expected_approval_status: str,
    expected_step_status: str | None,
    provider_url: str,
    provider_before: dict[str, int],
    action_evidence: dict[str, Any],
    action_succeeded: bool,
) -> dict[str, Any]:
    expected_event_counts = {
        "PENDING": (1, 0, 0),
        "REJECTED": (1, 1, 0),
        "EXPIRED": (1, 0, 1),
    }.get(expected_approval_status)
    expected_decision_action = {
        "PENDING": None,
        "REJECTED": "REJECT",
        "EXPIRED": None,
    }.get(expected_approval_status)
    if expected_event_counts is None:
        raise ValueError("unsupported negative approval status")

    started = time.monotonic()
    deadline = started + M7_NEGATIVE_OBSERVATION_SECONDS
    sample_count = 0
    last_record: dict[str, Any] | None = None
    provider_after = provider_before
    while True:
        persisted = await asyncio.to_thread(
            _pending_approval_execution_state,
            database_url,
            {str(workflow_id): approval_id},
        )
        last_record = persisted["by_workflow"].get(str(workflow_id))
        if (
            last_record is None
            or last_record["approval_id"] != approval_id
            or last_record["approval_status"] != expected_approval_status
            or last_record["decision_action"] != expected_decision_action
            or last_record["attempt_count"] != 0
            or last_record["handler_start_count"] != 0
            or (
                last_record["requested_event_count"],
                last_record["rejected_event_count"],
                last_record["expired_event_count"],
            )
            != expected_event_counts
            or (
                expected_step_status is not None
                and last_record["step_status"] != expected_step_status
            )
        ):
            raise RuntimeError(
                f"unexpected persisted {expected_approval_status.lower()} state"
            )

        audit = await asyncio.to_thread(_provider_audit, provider_url)
        provider_after = _provider_count_snapshot(audit)
        sample_count += 1
        if provider_after != provider_before:
            raise RuntimeError(
                f"provider invoked during {expected_approval_status.lower()} scenario"
            )

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        await asyncio.sleep(min(M7_APPROVAL_POLL_INTERVAL_SECONDS, remaining))

    observed_seconds = time.monotonic() - started
    if sample_count < 2 or last_record is None:
        raise RuntimeError(
            "negative approval observation did not span multiple samples"
        )
    return {
        **action_evidence,
        "passed": action_succeeded,
        "workflow_id": str(workflow_id),
        "approval_id": approval_id,
        "approval_status": last_record["approval_status"],
        "decision_action": last_record["decision_action"],
        "step_status": last_record["step_status"],
        "attempt_count": last_record["attempt_count"],
        "handler_start_count": last_record["handler_start_count"],
        "requested_event_count": last_record["requested_event_count"],
        "rejected_event_count": last_record["rejected_event_count"],
        "expired_event_count": last_record["expired_event_count"],
        "provider_counts_before": provider_before,
        "provider_counts_after": provider_after,
        "provider_counts_unchanged": True,
        "observation_seconds": observed_seconds,
        "observation_samples": sample_count,
        "persisted_execution_state": last_record,
    }


def _make_approval_due_for_test(database_url: str, approval_id: str) -> None:
    """Make one isolated fixture approval due, restoring its trigger before commit."""
    with psycopg.connect(database_url, connect_timeout=3) as connection:
        connection.execute("SET lock_timeout TO '3000ms'")
        connection.execute("SET statement_timeout TO '3000ms'")
        trigger_state = connection.execute(
            """
            SELECT tgenabled
            FROM pg_trigger
            WHERE tgrelid = 'workflow_approvals'::regclass
              AND tgname = %s
              AND NOT tgisinternal
            """,
            (M7_APPROVAL_BINDING_TRIGGER,),
        ).fetchone()
        if trigger_state is None or trigger_state[0] != "O":
            raise RuntimeError("approval binding trigger is not enabled as expected")

        # ALTER TABLE holds an exclusive relation lock through this transaction.
        # The trigger is restored before commit; any failure rolls the transaction back.
        connection.execute(
            "ALTER TABLE workflow_approvals "
            "DISABLE TRIGGER workflow_approval_binding_immutable"
        )
        try:
            updated = connection.execute(
                """
                UPDATE workflow_approvals
                SET expires_at = clock_timestamp() - INTERVAL '1 second'
                WHERE id = %s
                  AND status = 'PENDING'
                  AND decision_id IS NULL
                  AND expires_at > clock_timestamp()
                RETURNING id
                """,
                (UUID(approval_id),),
            ).fetchone()
            if updated is None:
                raise RuntimeError(
                    "pending approval could not be made due for the fixture"
                )
        finally:
            connection.execute(
                "ALTER TABLE workflow_approvals "
                "ENABLE TRIGGER workflow_approval_binding_immutable"
            )


def _approval_dispatch_evidence(
    database_url: str, approval_ids_by_workflow: dict[str, str]
) -> dict[str, Any]:
    approval_ids = list(approval_ids_by_workflow.values())
    with psycopg.connect(database_url, connect_timeout=3) as connection:
        connection.execute("SET statement_timeout TO '3000ms'")
        rows = connection.execute(
            """
            SELECT approval.workflow_run_id::text,
                   approval.id::text,
                   approval.status,
                   approval.decision_action,
                   approval.decided_at,
                   step.status,
                   attempt.id::text,
                   attempt.attempt_number,
                   attempt.handler_started_at,
                   attempt.authorization_approval_id::text,
                   attempt.authorization_policy_fingerprint IS NOT NULL,
                   attempt.authorization_request_fingerprint IS NOT NULL,
                   EXISTS (
                       SELECT 1
                       FROM workflow_approval_events AS event
                       WHERE event.approval_id = approval.id
                         AND event.event_type = 'APPROVED'
                         AND event.decision_id = approval.decision_id
                         AND event.actor_credential_id = approval.actor_credential_id
                         AND event.occurred_at <= attempt.handler_started_at
                   )
            FROM workflow_approvals AS approval
            JOIN workflow_steps AS step
              ON step.id = approval.step_id
             AND step.workflow_run_id = approval.workflow_run_id
            LEFT JOIN workflow_step_attempts AS attempt
              ON attempt.step_id = step.id
             AND attempt.workflow_run_id = step.workflow_run_id
            WHERE approval.id = ANY(%s::uuid[])
            ORDER BY approval.workflow_run_id, attempt.attempt_number
            """,
            (approval_ids,),
        ).fetchall()

    expected = dict(approval_ids_by_workflow)
    by_workflow: dict[str, dict[str, Any]] = {}
    valid = len(rows) >= len(expected)
    for row in rows:
        (
            workflow_id,
            approval_id,
            approval_status,
            decision_action,
            decided_at,
            step_status,
            attempt_id,
            attempt_number,
            handler_started_at,
            authorization_approval_id,
            policy_receipt_present,
            request_receipt_present,
            approval_event_precedes_handler_start,
        ) = row
        workflow_key = str(workflow_id)
        record = by_workflow.get(workflow_key)
        if record is None:
            record = {
                "approval_id": str(approval_id),
                "approval_status": str(approval_status),
                "decision_action": decision_action,
                "decided_at": decided_at.isoformat() if decided_at else None,
                "step_status": str(step_status),
                "attempts": [],
            }
            by_workflow[workflow_key] = record
        if (
            workflow_key not in expected
            or record["approval_id"] != expected[workflow_key]
            or record["approval_status"] != "APPROVED"
            or record["decision_action"] != "APPROVE"
            or decided_at is None
        ):
            valid = False

        if attempt_id is None:
            continue
        attempt_authorized = (
            None
            if handler_started_at is None
            else (
                authorization_approval_id == str(approval_id)
                and bool(policy_receipt_present)
                and bool(request_receipt_present)
                and bool(approval_event_precedes_handler_start)
                and decided_at is not None
                and handler_started_at >= decided_at
            )
        )
        record["attempts"].append(
            {
                "attempt_id": str(attempt_id),
                "attempt_number": int(attempt_number),
                "handler_started_at": (
                    handler_started_at.isoformat() if handler_started_at else None
                ),
                "authorization_approval_id": (
                    str(authorization_approval_id)
                    if authorization_approval_id
                    else None
                ),
                "policy_receipt_present": bool(policy_receipt_present),
                "request_receipt_present": bool(request_receipt_present),
                "approval_event_precedes_handler_start": (
                    bool(approval_event_precedes_handler_start)
                    if handler_started_at is not None
                    else None
                ),
                "authorized_by_approved_request": attempt_authorized,
            }
        )
        if attempt_authorized is False:
            valid = False

    for workflow_id, record in by_workflow.items():
        started_attempts = sum(
            attempt["handler_started_at"] is not None for attempt in record["attempts"]
        )
        record["handler_start_count"] = started_attempts
        if workflow_id not in expected or started_attempts == 0:
            valid = False
    if len(by_workflow) != len(expected):
        valid = False
    return {
        "all_handler_starts_authorized": valid,
        "by_workflow": by_workflow,
    }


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


def _lost_ack_retry_state(
    database_url: str, workflow_id: UUID
) -> dict[str, str | int] | None:
    with psycopg.connect(database_url, connect_timeout=3) as connection:
        row = connection.execute(
            """
            SELECT operation.status,
                   operation.operation_key::text,
                   step.status,
                   attempt.status,
                   attempt.retry_decision,
                   attempt.attempt_number,
                   attempt.id::text
            FROM workflow_external_operations AS operation
            JOIN workflow_steps AS step
              ON step.workflow_run_id = operation.workflow_run_id
             AND step.id = operation.step_id
            JOIN workflow_step_attempts AS attempt
              ON attempt.id = operation.last_attempt_id
            WHERE operation.workflow_run_id = %s
            """,
            (workflow_id,),
        ).fetchone()
    if row is None:
        return None
    (
        operation_status,
        operation_key,
        step_status,
        attempt_status,
        retry_decision,
        number,
        attempt_id,
    ) = row
    if (
        operation_status != "UNKNOWN"
        or step_status != "RETRY_WAIT"
        or attempt_status != "AMBIGUOUS"
        or retry_decision != "SCHEDULED"
    ):
        return None
    return {
        "external_operation_status": str(operation_status),
        "operation_key": str(operation_key),
        "step_status": str(step_status),
        "attempt_status": str(attempt_status),
        "retry_decision": str(retry_decision),
        "attempt_number": int(number),
        "attempt_id": str(attempt_id),
    }


def _attempt_history(database_url: str, workflow_id: UUID) -> list[dict[str, Any]]:
    with psycopg.connect(database_url, connect_timeout=3) as connection:
        rows = connection.execute(
            """
            SELECT id::text,
                   attempt_number,
                   worker_id::text,
                   fencing_token,
                   status,
                   outcome_category,
                   retry_decision,
                   error_code,
                   started_at,
                   completed_at
            FROM workflow_step_attempts
            WHERE workflow_run_id = %s
            ORDER BY attempt_number
            """,
            (workflow_id,),
        ).fetchall()
    return [
        {
            "attempt_id": str(attempt_id),
            "attempt_number": int(attempt_number),
            "worker_id": str(worker_id),
            "fencing_token": int(fencing_token),
            "status": str(status),
            "outcome_category": outcome,
            "retry_decision": retry_decision,
            "error_code": error_code,
            "started_at": started_at.isoformat(),
            "completed_at": completed_at.isoformat() if completed_at else None,
        }
        for (
            attempt_id,
            attempt_number,
            worker_id,
            fencing_token,
            status,
            outcome,
            retry_decision,
            error_code,
            started_at,
            completed_at,
        ) in rows
    ]


async def _wait_for_lost_ack_retry_state(
    database_url: str, workflow_id: UUID, timeout: float
) -> dict[str, str | int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = await asyncio.to_thread(
            _lost_ack_retry_state, database_url, workflow_id
        )
        if state is not None:
            return state
        await asyncio.sleep(0.05)
    raise TimeoutError(
        "lost-ack workflow did not persist UNKNOWN/RETRY_WAIT/SCHEDULED before restart"
    )


async def _wait_provider_lost_ack(
    base_url: str, minimum_lost_acks: int, timeout: float
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            audit = await asyncio.to_thread(_provider_audit, base_url)
        except httpx.HTTPError:
            await asyncio.sleep(0.05)
            continue
        if audit["lost_ack_count"] >= minimum_lost_acks:
            return audit
        await asyncio.sleep(0.05)
    raise TimeoutError("provider did not drop the configured acknowledgment")


async def _unsafe_explicit_repeat_probe(
    base_url: str, operation_id: str
) -> dict[str, int]:
    before = await asyncio.to_thread(_provider_audit, base_url)
    for _ in range(2):
        response = await asyncio.to_thread(
            httpx.post,
            f"{base_url}/effect",
            json={"operation_id": operation_id, "idempotency_key": None},
            timeout=3,
            trust_env=False,
        )
        response.raise_for_status()
        if response.json().get("committed") is not True:
            raise RuntimeError(
                "explicit unsafe replay probe unexpectedly did not commit"
            )
    after = await asyncio.to_thread(_provider_audit, base_url)
    return {
        "provider_invocations": (
            after["provider_invocation_count"] - before["provider_invocation_count"]
        ),
        "committed_effects": (
            after["committed_effect_count"] - before["committed_effect_count"]
        ),
        "duplicate_committed_effects": (
            after["duplicate_committed_effect_count"]
            - before["duplicate_committed_effect_count"]
        ),
        "idempotent_replays": (
            after["idempotent_replay_count"] - before["idempotent_replay_count"]
        ),
    }


async def _create_effect_workflow(
    client: AsyncDurableClient,
    sample_index: int,
    delay_ms: int,
    *,
    drop_ack_once: bool = False,
    approval_required: bool = False,
) -> UUID:
    policy = (
        DurableWorkflowPolicy(
            schema_version=1,
            policy_id="m7-provider-effect",
            version=1,
            default_decision=DurablePolicyDecision.DENY,
            rules=[
                DurablePolicyRule(
                    handler_id="test.provider_effect_idempotent",
                    decision=DurablePolicyDecision.REQUIRE_APPROVAL,
                )
            ],
        )
        if approval_required
        else None
    )
    workflow = await client.create_workflow(
        name=f"m6-effect-{sample_index}",
        steps=[
            DurableStepInput(
                name="idempotent-effect",
                handler_id="test.provider_effect_idempotent",
                input={
                    "delay_after_commit_ms": delay_ms,
                    "drop_ack_once": drop_ack_once,
                },
                retry_policy=DurableRetryPolicy(
                    max_attempts=2,
                    initial_delay_ms=60_000 if drop_ack_once else 1_000,
                    max_delay_ms=60_000,
                    retryable_error_categories=(
                        [ErrorCategory.UNAVAILABLE] if drop_ack_once else []
                    ),
                    handler_safety=HandlerRetrySafety.PROVIDER_IDEMPOTENT,
                ),
            )
        ],
        input={"fixture_seed": 46_2026, "sample_index": sample_index},
        policy=policy,
    )
    return workflow.id


def _setup_operator_credential(
    coordinator_binary: Path, environment: dict[str, str]
) -> str:
    completed = subprocess.run(
        [str(coordinator_binary), "operator-credential", "setup"],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        env=environment,
    )
    if completed.returncode != 0:
        raise RuntimeError("could not provision isolated M7 acceptance authority")
    candidate = completed.stdout.strip().splitlines()[-1:]
    if not candidate or re.fullmatch(r"agx_op_v1_[0-9a-f]{64}", candidate[0]) is None:
        raise RuntimeError("operator setup did not return one versioned credential")
    return candidate[0]


async def _wait_for_pending_approvals(
    client: httpx.AsyncClient,
    coordinator_url: str,
    operator_credential: str,
    workflow_ids: list[UUID],
    timeout: float = 15,
) -> dict[str, str]:
    expected = {str(workflow_id) for workflow_id in workflow_ids}
    approvals: dict[str, str] = {}
    deadline = time.monotonic() + timeout
    while len(approvals) < len(expected) and time.monotonic() < deadline:
        offset = 0
        while True:
            response = await client.get(
                f"{coordinator_url}/v1/approvals",
                params={"status": "PENDING", "limit": 100, "offset": offset},
                headers={"authorization": f"Bearer {operator_credential}"},
            )
            response.raise_for_status()
            page = response.json()
            for item in page["items"]:
                workflow_id = item["workflow_run_id"]
                if workflow_id in expected:
                    approvals[workflow_id] = item["id"]
            if len(page["items"]) < 100:
                break
            offset += 100
        if len(approvals) < len(expected):
            await asyncio.sleep(0.05)
    if len(approvals) != len(expected):
        raise TimeoutError("not every protected workflow reached persisted approval")
    return approvals


async def _approve_m7_workflows(
    coordinator_url: str,
    operator_credential: str,
    workflow_ids: list[UUID],
    database_url: str,
    provider_url: str,
    audit_before: dict[str, Any],
) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        approvals = await _wait_for_pending_approvals(
            client, coordinator_url, operator_credential, workflow_ids
        )

        invalid = await client.get(
            f"{coordinator_url}/v1/approvals",
            headers={"authorization": "Bearer agx_op_v1_" + "0" * 64},
        )
        invalid_credential_rejected = invalid.status_code == 401
        preapproval_execution_evidence = (
            await _observe_pending_approval_execution_state(
                database_url,
                approvals,
                provider_url,
                audit_before,
            )
        )
        decisions: list[tuple[str, str, str]] = []
        duplicate_replayed = False
        conflicting_decision_rejected = False
        for index, (workflow_id, approval_id) in enumerate(sorted(approvals.items())):
            decision_id = str(uuid4())
            body = {"decision_id": decision_id, "expected_version": 1}
            response = await client.post(
                f"{coordinator_url}/v1/approvals/{approval_id}/approve",
                headers={"authorization": f"Bearer {operator_credential}"},
                json=body,
            )
            response.raise_for_status()
            if response.json()["status"] != "APPROVED":
                raise RuntimeError("approval endpoint did not persist APPROVED")
            if index == 0:
                duplicate = await client.post(
                    f"{coordinator_url}/v1/approvals/{approval_id}/approve",
                    headers={"authorization": f"Bearer {operator_credential}"},
                    json=body,
                )
                duplicate_replayed = duplicate.status_code == 200
                conflict = await client.post(
                    f"{coordinator_url}/v1/approvals/{approval_id}/reject",
                    headers={"authorization": f"Bearer {operator_credential}"},
                    json={"decision_id": str(uuid4()), "expected_version": 1},
                )
                conflicting_decision_rejected = conflict.status_code == 409
            decisions.append((workflow_id, approval_id, decision_id))
    return {
        "approval_ids_by_workflow": approvals,
        "decision_count": len(decisions),
        "invalid_credential_rejected": invalid_credential_rejected,
        "duplicate_decision_replayed": duplicate_replayed,
        "conflicting_decision_rejected": conflicting_decision_rejected,
        **preapproval_execution_evidence,
    }


async def _run_m7_negative_approval_scenarios(
    durable_client: AsyncDurableClient,
    coordinator_url: str,
    operator_credential: str,
    database_url: str,
    provider_url: str,
) -> dict[str, Any]:
    scenario_names = ("forged_decision", "rejection", "expiry")
    provider_before_all = _provider_count_snapshot(
        await asyncio.to_thread(_provider_audit, provider_url)
    )
    workflow_ids = await asyncio.gather(
        *(
            _create_effect_workflow(
                durable_client,
                -1001 - index,
                0,
                approval_required=True,
            )
            for index in range(len(scenario_names))
        )
    )
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        approvals = await _wait_for_pending_approvals(
            client, coordinator_url, operator_credential, workflow_ids
        )
        preapproval_evidence = await _observe_pending_approval_execution_state(
            database_url,
            approvals,
            provider_url,
            {
                "provider_invocation_count": provider_before_all[
                    "provider_invocation_count"
                ],
                "committed_effect_count": provider_before_all["committed_effect_count"],
            },
        )

        forged_workflow_id = workflow_ids[0]
        forged_approval_id = approvals[str(forged_workflow_id)]
        forged_provider_before = _provider_count_snapshot(
            await asyncio.to_thread(_provider_audit, provider_url)
        )
        missing_credential = await client.post(
            f"{coordinator_url}/v1/approvals/{forged_approval_id}/approve",
            json={"decision_id": str(uuid4()), "expected_version": 1},
        )
        invalid_credential = await client.post(
            f"{coordinator_url}/v1/approvals/{forged_approval_id}/approve",
            headers={"authorization": "Bearer agx_op_v1_" + "0" * 64},
            json={"decision_id": str(uuid4()), "expected_version": 1},
        )
        forged_actor = await client.post(
            f"{coordinator_url}/v1/approvals/{forged_approval_id}/approve",
            headers={"authorization": f"Bearer {operator_credential}"},
            json={
                "decision_id": str(uuid4()),
                "expected_version": 1,
                "actor": "local_operator",
            },
        )
        forged_evidence = await _observe_negative_approval_outcome(
            database_url,
            forged_workflow_id,
            forged_approval_id,
            "PENDING",
            "WAITING_APPROVAL",
            provider_url,
            forged_provider_before,
            {
                "missing_credential_status": missing_credential.status_code,
                "invalid_credential_status": invalid_credential.status_code,
                "forged_actor_field_status": forged_actor.status_code,
            },
            missing_credential.status_code == 401
            and invalid_credential.status_code == 401
            and forged_actor.status_code == 400,
        )

        rejection_workflow_id = workflow_ids[1]
        rejection_approval_id = approvals[str(rejection_workflow_id)]
        rejection_provider_before = _provider_count_snapshot(
            await asyncio.to_thread(_provider_audit, provider_url)
        )
        rejection = await client.post(
            f"{coordinator_url}/v1/approvals/{rejection_approval_id}/reject",
            headers={"authorization": f"Bearer {operator_credential}"},
            json={"decision_id": str(uuid4()), "expected_version": 1},
        )
        rejection_record = rejection.json() if rejection.status_code == 200 else {}
        rejection_evidence = await _observe_negative_approval_outcome(
            database_url,
            rejection_workflow_id,
            rejection_approval_id,
            "REJECTED",
            "FAILED",
            provider_url,
            rejection_provider_before,
            {
                "decision_response_status": rejection.status_code,
                "decision_response_state": rejection_record.get("status"),
            },
            rejection.status_code == 200
            and rejection_record.get("status") == "REJECTED",
        )

        expiry_workflow_id = workflow_ids[2]
        expiry_approval_id = approvals[str(expiry_workflow_id)]
        expiry_provider_before = _provider_count_snapshot(
            await asyncio.to_thread(_provider_audit, provider_url)
        )
        await asyncio.to_thread(
            _make_approval_due_for_test, database_url, expiry_approval_id
        )
        expiry_detail = await client.get(
            f"{coordinator_url}/v1/approvals/{expiry_approval_id}",
            headers={"authorization": f"Bearer {operator_credential}"},
        )
        expiry_detail_payload = (
            expiry_detail.json() if expiry_detail.status_code == 200 else {}
        )
        expiry_record = expiry_detail_payload.get("approval", {})
        expiry_evidence = await _observe_negative_approval_outcome(
            database_url,
            expiry_workflow_id,
            expiry_approval_id,
            "EXPIRED",
            None,
            provider_url,
            expiry_provider_before,
            {
                "test_fixture_expiry_update": "due_in_postgres_trigger_restored",
                "authoritative_detail_status": expiry_detail.status_code,
                "authoritative_approval_state": expiry_record.get("status"),
            },
            expiry_detail.status_code == 200
            and expiry_record.get("status") == "EXPIRED",
        )

    cleanup_provider_before = _provider_count_snapshot(
        await asyncio.to_thread(_provider_audit, provider_url)
    )
    forged_cleanup = await durable_client.cancel_workflow(workflow_ids[0])
    expiry_cleanup = await durable_client.cancel_workflow(workflow_ids[2])
    cleanup_provider_after = _provider_count_snapshot(
        await asyncio.to_thread(_provider_audit, provider_url)
    )
    cleanup_unchanged = cleanup_provider_after == cleanup_provider_before
    cleanup_states = {
        "forged_decision": forged_cleanup.status.value,
        "expiry": expiry_cleanup.status.value,
    }
    for name, evidence in (
        ("forged_decision", forged_evidence),
        ("expiry", expiry_evidence),
    ):
        evidence["provider_counts_after_cleanup"] = cleanup_provider_after
        evidence["provider_counts_unchanged_after_cleanup"] = cleanup_unchanged
        evidence["cleanup_workflow_status"] = cleanup_states[name]
        evidence["passed"] = (
            evidence["passed"]
            and cleanup_unchanged
            and cleanup_states[name] == WorkflowStatus.CANCELLED.value
        )

    scenarios = {
        "forged_decision": forged_evidence,
        "rejection": rejection_evidence,
        "expiry": expiry_evidence,
    }
    return {
        "preapproval_observation": preapproval_evidence,
        "scenarios": scenarios,
        "all_scenarios_passed": all(
            evidence["passed"] and evidence["provider_counts_unchanged"]
            for evidence in scenarios.values()
        ),
    }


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
        operator_credential = (
            _setup_operator_credential(args.coordinator_binary, environment)
            if args.m7_protected
            else None
        )
        coordinator = Process(
            [str(args.coordinator_binary)],
            environment,
            temp_dir / "coordinator.log",
            (args.database_url, scoped_url),
        )
        processes.append(coordinator)
        await asyncio.to_thread(wait_for_coordinator, coordinator_url, coordinator, 30)
        async with AsyncDurableClient(
            coordinator_url, operator_credential=operator_credential
        ) as client:
            for warmup_index in range(args.warmups):
                warmup_id = await _create_effect_workflow(client, -warmup_index - 1, 0)
                warmup = await client.wait_for_workflow(
                    warmup_id, timeout=60, poll_interval=0.05
                )
                if warmup.status is not WorkflowStatus.COMPLETED:
                    raise RuntimeError("effect warmup did not complete")
            negative_approval_evidence: dict[str, Any] | None = None
            if args.m7_protected:
                if operator_credential is None:
                    raise RuntimeError("M7 acceptance credential was not provisioned")
                negative_approval_evidence = await _run_m7_negative_approval_scenarios(
                    client,
                    coordinator_url,
                    operator_credential,
                    scoped_url,
                    provider_url,
                )
            audit_before = await asyncio.to_thread(_provider_audit, provider_url)
            semaphore = asyncio.Semaphore(args.concurrency)

            async def submit(index: int) -> str:
                async with semaphore:
                    workflow_id = await _create_effect_workflow(
                        client,
                        index,
                        args.delay_after_commit_ms,
                        drop_ack_once=index == 0,
                        approval_required=args.m7_protected,
                    )
                    return str(workflow_id)

            started = time.perf_counter()
            workflow_ids = await asyncio.gather(
                *(submit(index) for index in range(args.workflows))
            )
            parsed_workflow_ids = [UUID(value) for value in workflow_ids]
            m7_approval_evidence: dict[str, Any] | None = None
            if args.m7_protected:
                if operator_credential is None:
                    raise RuntimeError("M7 acceptance credential was not provisioned")
                m7_approval_evidence = await _approve_m7_workflows(
                    coordinator_url,
                    operator_credential,
                    parsed_workflow_ids,
                    scoped_url,
                    provider_url,
                    audit_before,
                )
                if negative_approval_evidence is None:
                    raise RuntimeError(
                        "M7 negative approval evidence was not collected"
                    )
                m7_approval_evidence["negative_scenarios"] = negative_approval_evidence
            lost_ack_workflow_id = parsed_workflow_ids[0]
            await _wait_provider_commits(
                provider_url,
                audit_before["committed_effect_count"] + args.restart_after_commits,
                timeout=30,
            )
            (
                active_provider_commits,
                lost_ack_retry_state,
                lost_ack_audit_before_restart,
            ) = await asyncio.gather(
                _wait_active_provider_commits(
                    scoped_url, parsed_workflow_ids, timeout=5
                ),
                _wait_for_lost_ack_retry_state(
                    scoped_url, lost_ack_workflow_id, timeout=10
                ),
                _wait_provider_lost_ack(
                    provider_url, audit_before["lost_ack_count"] + 1, timeout=10
                ),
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
                *(wait_for_result(value) for value in parsed_workflow_ids)
            )
            elapsed_seconds = time.perf_counter() - started
            audit_after = await asyncio.to_thread(_provider_audit, provider_url)
            operations = await asyncio.to_thread(
                _operation_evidence, scoped_url, parsed_workflow_ids
            )
            lost_ack_attempt_history = await asyncio.to_thread(
                _attempt_history, scoped_url, lost_ack_workflow_id
            )
            if m7_approval_evidence is not None:
                m7_approval_evidence[
                    "dispatch_authorization_evidence"
                ] = await asyncio.to_thread(
                    _approval_dispatch_evidence,
                    scoped_url,
                    m7_approval_evidence["approval_ids_by_workflow"],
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
        provider_invocations = (
            audit_after["provider_invocation_count"]
            - audit_before["provider_invocation_count"]
        )
        lost_ack_count = audit_after["lost_ack_count"] - audit_before["lost_ack_count"]
        lost_ack_operation_key = str(lost_ack_retry_state["operation_key"])
        lost_ack_commit_count = sum(
            record["operation_id"] == lost_ack_operation_key
            for record in audit_after["commits"]
        )
        lost_ack_provider_before_restart = {
            "lost_ack_count_delta": (
                lost_ack_audit_before_restart["lost_ack_count"]
                - audit_before["lost_ack_count"]
            ),
            "idempotent_replay_count_delta": (
                lost_ack_audit_before_restart["idempotent_replay_count"]
                - audit_before["idempotent_replay_count"]
            ),
            "committed_effects_for_operation": sum(
                record["operation_id"] == lost_ack_operation_key
                for record in lost_ack_audit_before_restart["commits"]
            ),
        }
        recovered_committed_operations = sum(
            item["workflow_id"] in operations
            and operations[str(item["workflow_id"])]["external_operation_status"]
            == "CONFIRMED_APPLIED"
            for item in active_provider_commits
        )
        lost_ack_operation = operations.get(str(lost_ack_workflow_id), {})
        lost_ack_recovered = (
            lost_ack_operation.get("external_operation_status") == "CONFIRMED_APPLIED"
            and len(lost_ack_attempt_history) == 2
            and lost_ack_attempt_history[0]["status"] == "AMBIGUOUS"
            and lost_ack_attempt_history[0]["retry_decision"] == "SCHEDULED"
            and lost_ack_attempt_history[1]["status"] == "SUCCEEDED"
        )
        unsafe_probe = await _unsafe_explicit_repeat_probe(
            provider_url, f"unsafe-probe-{run_id}"
        )
        raw_audit_output = output_path.with_suffix(".provider-audit.jsonl")
        shutil.copyfile(audit_path, raw_audit_output)
        if m7_approval_evidence is not None:
            approval_ids = list(
                m7_approval_evidence["approval_ids_by_workflow"].values()
            )
            with psycopg.connect(scoped_url, connect_timeout=3) as connection:
                approval_transition_counts: dict[str, int] = {
                    str(event_type): int(count)
                    for event_type, count in connection.execute(
                        """
                        SELECT event_type, count(*)::integer
                        FROM workflow_approval_events
                        WHERE approval_id = ANY(%s::uuid[])
                        GROUP BY event_type
                        """,
                        (approval_ids,),
                    ).fetchall()
                }
            m7_approval_evidence["transition_counts"] = approval_transition_counts
            m7_approval_evidence["request_count"] = len(approval_ids)
            m7_approval_evidence["approved_count"] = approval_transition_counts.get(
                "APPROVED", 0
            )
        report = {
            "schema_version": (
                "agentrix-m7-approval-effect-cohort/v1"
                if args.m7_protected
                else "agentrix-m6-effect-cohort/v1"
            ),
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "status": (
                "passed"
                if completed == args.workflows
                and commits == args.workflows
                and duplicates == 0
                and audit_matches_persisted_keys
                and recovered_committed_operations > 0
                and lost_ack_retry_state["retry_decision"] == "SCHEDULED"
                and lost_ack_provider_before_restart["lost_ack_count_delta"] == 1
                and lost_ack_provider_before_restart["idempotent_replay_count_delta"]
                == 0
                and lost_ack_provider_before_restart["committed_effects_for_operation"]
                == 1
                and lost_ack_recovered
                and provider_replays == 1
                and provider_invocations == args.workflows + 1
                and lost_ack_count == 1
                and (
                    m7_approval_evidence is None
                    or (
                        m7_approval_evidence["request_count"] == args.workflows
                        and m7_approval_evidence["approved_count"] == args.workflows
                        and m7_approval_evidence["no_provider_call_before_approval"]
                        and m7_approval_evidence["invalid_credential_rejected"]
                        and m7_approval_evidence["duplicate_decision_replayed"]
                        and m7_approval_evidence["conflicting_decision_rejected"]
                        and m7_approval_evidence["dispatch_authorization_evidence"][
                            "all_handler_starts_authorized"
                        ]
                        and m7_approval_evidence["negative_scenarios"][
                            "all_scenarios_passed"
                        ]
                    )
                )
                and lost_ack_commit_count == 1
                and unsafe_probe
                == {
                    "provider_invocations": 2,
                    "committed_effects": 2,
                    "duplicate_committed_effects": 1,
                    "idempotent_replays": 0,
                }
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
                "lost_ack_workflow_id": str(lost_ack_workflow_id),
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
                "provider_invocations": provider_invocations,
                "provider_lost_acknowledgments": lost_ack_count,
                "lost_ack_provider_evidence_before_restart": (
                    lost_ack_provider_before_restart
                ),
                "lost_ack_retry_state_before_restart": lost_ack_retry_state,
                "lost_ack_recovered_after_restart": lost_ack_recovered,
                "lost_ack_attempt_history": lost_ack_attempt_history,
                "provider_only_unsafe_explicit_repeat": unsafe_probe,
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
            "m7_approval_evidence": m7_approval_evidence,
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
