"""Bounded PostgreSQL interruption using the existing isolated case topology.

This is an acceptance harness, not a general container-control command. It will
pause only a running loopback container bearing the caller's exact campaign ID.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import psutil
import psycopg

from agentrix.durable import AsyncDurableClient
from agentrix.durable.models import (
    DurableRetryPolicy,
    DurableStepInput,
    HandlerRetrySafety,
)
from benchmarks.performance import run_cases


def validate_container(metadata: dict[str, Any], name: str, run_id: str) -> None:
    """Reject ownership mismatches and non-loopback published endpoints."""
    if not name.startswith("agentrix-m46-m10b-"):
        raise ValueError("only a Campaign B disposable PostgreSQL is allowed")
    if metadata.get("Name") != "/" + name:
        raise ValueError("container name mismatch")
    if (
        metadata.get("Config", {}).get("Labels", {}).get("com.agentrix.m10b-run")
        != run_id
    ):
        raise ValueError("container campaign ownership mismatch")
    if metadata.get("State", {}).get("Status") != "running":
        raise ValueError("container must already be running")
    bindings = metadata.get("NetworkSettings", {}).get("Ports", {})
    postgres = bindings.get("5432/tcp") or []
    if not postgres or any(row.get("HostIp") != "127.0.0.1" for row in postgres):
        raise ValueError("PostgreSQL must be published only on IPv4 loopback")


def docker(*arguments: str) -> str:
    result = subprocess.run(
        ["docker", *arguments],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    return result.stdout


async def measure(
    scoped_url: str,
    base_url: str,
    *_: Any,
    container: str,
    campaign_id: str,
) -> dict[str, Any]:
    # Revalidate immediately before control, not just at command parsing.
    validate_container(
        json.loads(docker("inspect", container))[0], container, campaign_id
    )
    policy = DurableRetryPolicy(handler_safety=HandlerRetrySafety.PURE)
    async with AsyncDurableClient(
        base_url, read_timeout=10, total_timeout=15
    ) as client:
        ids = []
        for index in range(12):
            workflow = await client.create_workflow(
                name=f"m10b-pg-outage-{index}",
                steps=[
                    DurableStepInput(
                        name="bounded-delay",
                        handler_id="python.agent.delay",
                        input={"duration_ms": 1000, "value": index},
                        retry_policy=policy,
                    )
                ],
            )
            ids.append(workflow.id)
        with psycopg.connect(scoped_url, connect_timeout=3) as connection:
            states = connection.execute(
                "SELECT status,count(*) FROM workflow_runs WHERE id=ANY(%s) "
                "GROUP BY status",
                (ids,),
            ).fetchall()
            active_attempts = connection.execute(
                "SELECT count(*) FROM workflow_step_attempts "
                "WHERE workflow_run_id=ANY(%s) AND status='RUNNING'",
                (ids,),
            ).fetchone()[0]
        if active_attempts == 0 or sum(n for s, n in states if s != "COMPLETED") < 6:
            raise RuntimeError(
                "fault precondition: active attempts and backlog required"
            )
        paused = False
        started = time.perf_counter()
        try:
            paused = True
            await asyncio.to_thread(docker, "pause", container)
            await asyncio.sleep(3)
        finally:
            # No exception path deliberately leaves PostgreSQL paused.
            if paused:
                await asyncio.to_thread(docker, "unpause", container)
        restored = time.perf_counter()
        completed = await asyncio.gather(
            *(
                client.wait_for_workflow(wid, timeout=90, poll_interval=0.1)
                for wid in ids
            )
        )
        drained = time.perf_counter()
        if any(row.status.value != "COMPLETED" for row in completed):
            raise RuntimeError("not all accepted workflows recovered")
        evidence = [
            run_cases._verify_database(scoped_url, wid, "pg_recovery", 1) for wid in ids
        ]
        with psycopg.connect(scoped_url, connect_timeout=3) as connection:
            for index, wid in enumerate(ids):
                output = connection.execute(
                    "SELECT output FROM workflow_steps WHERE workflow_run_id=%s",
                    (wid,),
                ).fetchone()[0]
                if output.get("value") != index:
                    raise RuntimeError(
                        "recovered output does not match submitted value"
                    )
        return {
            "workloads": ["twelve pure one-second Python delays"],
            "warmups_per_workload": 0,
            "samples_per_workload": 12,
            "fault": "owned PostgreSQL process pause/unpause; connectivity stalls",
            "states_before_fault": dict(states),
            "active_attempts_before_fault": active_attempts,
            "pause_control_interval_ms": (restored - started) * 1000,
            "unpause_to_all_workflows_complete_ms": (drained - restored) * 1000,
            "accepted": len(ids),
            "completed": len(completed),
            "lost": 0,
            "invalid_committed_transitions": 0,
            "duplicate_successful_steps": 0,
            "persisted_evidence": evidence,
            "external_effects": "none; pure handlers, no exactly-once claim",
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument("--campaign-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    if psutil.virtual_memory().available < 384 * 1024**2:
        raise RuntimeError("resource floor: available RAM below 384 MiB")
    if shutil.disk_usage(root).free < 2 * 1024**3:
        raise RuntimeError("resource floor: disk below 2 GiB")
    validate_container(
        json.loads(docker("inspect", args.container))[0],
        args.container,
        args.campaign_id,
    )
    original = run_cases._measure

    async def probe(*arguments: Any) -> dict[str, Any]:
        return await measure(
            *arguments, container=args.container, campaign_id=args.campaign_id
        )

    # Reuse case orchestration/cleanup instead of maintaining a second topology.
    run_cases._measure = probe
    try:
        report = run_cases.run(
            args.database_url,
            root / "target/release/agentrix-coordinator.exe",
            root / "target/release/agentrix-worker.exe",
        )
    finally:
        run_cases._measure = original
    report.update(
        workloads=["pg_pause_recovery"], warmups_per_workload=0, samples_per_workload=12
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "output": str(args.output)}))


if __name__ == "__main__":
    main()
