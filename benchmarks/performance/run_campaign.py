"""Serialized, resource-guarded wrapper around the existing durable load harness.

No infrastructure is started here. Only the captured child tree and its freshly
observed isolated schemas may be cleaned after a safety stop.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import psutil
import psycopg
from psycopg import sql

from benchmarks.observability.run_baseline import (
    SanitizedLog,
    schema_url,
    validate_database_url,
)

ROOT = Path(__file__).resolve().parents[2]
MIB = 1024 * 1024


def safety_reason(
    sample: dict[str, Any], *, cpu_streak: int, breach_streak: int
) -> str | None:
    """Pure policy: all thresholds are explicit and persisted with every run."""
    if breach_streak >= 2:
        if sample["available_ram_bytes"] < 384 * MIB:
            return "available RAM below 384 MiB"
        if sample["disk_free_bytes"] < 2048 * MIB:
            return "disk free below 2 GiB"
        if sample["child_tree_rss_bytes"] > 1024 * MIB:
            return "owned process-tree RSS above 1 GiB"
    if cpu_streak >= 30:
        return "host CPU at least 90 percent for 30 samples"
    return None


def db_sample(dsn: str, owned_schema: str) -> tuple[dict[str, Any], set[str]]:
    """Bounded read-only live observations; no tool inputs/payloads are exported."""
    with psycopg.connect(dsn, connect_timeout=2, autocommit=True) as conn:
        conn.execute("SET statement_timeout='1500ms'")
        row = conn.execute(
            "SELECT count(*),count(*) FILTER (WHERE state='active'),"
            "count(*) FILTER (WHERE cardinality(pg_blocking_pids(pid))>0) "
            "FROM pg_stat_activity WHERE datname=current_database() "
            "AND pid<>pg_backend_pid()"
        ).fetchone()
        assert row is not None
        schemas = {
            r[0]
            for r in conn.execute(
                "SELECT nspname FROM pg_namespace WHERE nspname = %s", (owned_schema,)
            ).fetchall()
        }
        snapshot: dict[str, Any] = {
            "connections": row[0],
            "active_connections": row[1],
            "blocked_sessions": row[2],
            "schemas": {},
        }
        for schema in sorted(schemas):
            try:
                data = conn.execute(
                    sql.SQL(
                        "SELECT count(*),count(*) FILTER (WHERE status='COMPLETED'),"
                        "count(*) FILTER (WHERE status IN ('FAILED','CANCELLED')),"
                        "count(*) FILTER (WHERE status IN ('PENDING','RUNNING')),"
                        "COALESCE(EXTRACT(EPOCH FROM clock_timestamp()-"
                        "min(created_at) FILTER(WHERE status='PENDING')),0) "
                        "FROM {}.workflow_runs"
                    ).format(sql.Identifier(schema))
                ).fetchone()
                attempts = conn.execute(
                    sql.SQL(
                        "SELECT count(*),count(*) FILTER(WHERE status='RUNNING'),"
                        "count(*) FILTER(WHERE status='SUCCEEDED'),"
                        "count(*) FILTER(WHERE attempt_number>1) "
                        "FROM {}.workflow_step_attempts"
                    ).format(sql.Identifier(schema))
                ).fetchone()
                assert data is not None and attempts is not None
                snapshot["schemas"][schema] = {
                    "workflows": data[0],
                    "completed": data[1],
                    "failed_cancelled": data[2],
                    "active_workflows": data[3],
                    "oldest_pending_seconds": float(data[4]),
                    "attempts": attempts[0],
                    "running_attempts": attempts[1],
                    "succeeded_attempts": attempts[2],
                    "retry_attempts": attempts[3],
                }
            except (psycopg.errors.UndefinedTable, psycopg.errors.InvalidSchemaName):
                continue
        return snapshot, schemas


@contextmanager
def measurement_lock(path: Path, run_id: str) -> Iterator[None]:
    handle = path.open("x", encoding="utf-8")
    identity = os.fstat(handle.fileno())
    try:
        handle.write(run_id)
        handle.flush()
        yield
    finally:
        try:
            handle.close()
        finally:
            try:
                current = path.lstat()
            except FileNotFoundError:
                pass
            else:
                if (current.st_dev, current.st_ino) == (
                    identity.st_dev,
                    identity.st_ino,
                ):
                    path.unlink()


def monitored_run(args: argparse.Namespace) -> dict[str, Any]:
    validate_database_url(args.database_url)
    run_id = uuid4().hex[:12]
    out = args.output_dir.resolve() / f"{args.name}-{run_id}"
    out.mkdir(parents=True, exist_ok=False)
    with measurement_lock(args.output_dir.resolve() / "measurement.lock", run_id):
        return _monitored_run_unlocked(args, run_id, out)


def _monitored_run_unlocked(
    args: argparse.Namespace, run_id: str, out: Path
) -> dict[str, Any]:
    child_report = out / "load.json"
    command = [
        sys.executable,
        "-m",
        "benchmarks.distributed.run_stress",
        "--database-url",
        args.database_url,
        "--coordinator-binary",
        str(args.coordinator.resolve()),
        "--worker-binary",
        str(args.worker.resolve()),
        "--output",
        str(child_report),
        "--concurrency",
        str(args.concurrency),
        "--run-id",
        run_id,
        "--retain-logs",
        "--workflows",
        str(args.workflows),
        "--rust-workers",
        str(args.rust_workers),
        "--python-workers",
        str(args.python_workers),
        "--worker-concurrency",
        str(args.worker_concurrency),
        "--warmups-per-workload",
        "1",
        "--database-pool-size",
        "8",
        "--log-level",
        "info",
        "--command-timeout-seconds",
        str(args.timeout),
    ]
    if args.duration:
        command += [
            "--duration-seconds",
            str(args.duration),
            "--max-workflows",
            "10000",
        ]
    if args.redis_url:
        command += ["--redis-url", args.redis_url, "--require-redis"]
    if args.fault == "coordinator":
        command += ["--restart-coordinator-after", "5"]
    if args.fault == "worker":
        command += ["--crash-python-worker-after", "5"]
    if args.fault == "redis":
        command += ["--redis-outage-after", "5"]
    environment = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            (
                "AWS_",
                "OPENAI_",
                "ANTHROPIC_",
                "GEMINI_",
                "GOOGLE_",
                "OPENROUTER_",
                "AGENTRIX_",
            )
        )
    }
    if args.redis_container:
        environment["AGENTRIX_M62_REDIS_CONTAINER"] = args.redis_container
    environment["PYTHONUNBUFFERED"] = "1"
    started = time.monotonic()
    report: dict[str, Any] = {
        "schema_version": "agentrix-m10b-guard/v1",
        "run_id": run_id,
        "name": args.name,
        "command": [
            "[REDACTED_LOCAL_DATABASE_URL]"
            if x == args.database_url
            else "[REDACTED_LOCAL_REDIS_URL]"
            if x == args.redis_url
            else x
            for x in command
        ],
        "concurrency": args.concurrency,
        "seed": 462026,
        "requested_duration_seconds": args.duration,
        "binaries": {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (args.coordinator, args.worker)
        },
        "safety_limits": {
            "available_ram_floor_mib": 384,
            "disk_floor_mib": 2048,
            "child_rss_ceiling_mib": 1024,
            "cpu_ceiling_percent": 90,
            "cpu_consecutive_samples": 30,
        },
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    owned: dict[int, float] = {}
    schemas: set[str] = set()
    guard_reason = None
    max_rss = 0
    min_ram = psutil.virtual_memory().available
    sample_count = 0
    cpu_streak = 0
    breach_streak = 0
    database_last = 0.0
    next_profile = 0.0
    process: subprocess.Popen[bytes] | None = None
    log_drains: list[SanitizedLog] = []
    try:
        # Record host sampler initialization outside child setup/measured time.
        psutil.cpu_percent(interval=None)
        with (out / "resources.jsonl").open("w", encoding="utf-8") as trends:
            process = subprocess.Popen(
                command,
                cwd=ROOT,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            assert process.stdout is not None and process.stderr is not None
            redact = tuple(x for x in (args.database_url, args.redis_url) if x)
            log_drains = [
                SanitizedLog(process.stdout, out / "child.stdout.log", redact),
                SanitizedLog(process.stderr, out / "child.stderr.log", redact),
            ]
            parent = psutil.Process(process.pid)
            while process.poll() is None:
                now = time.monotonic()
                rows = []
                for child in [parent, *parent.children(recursive=True)]:
                    try:
                        owned[child.pid] = child.create_time()
                        mem = child.memory_info()
                        rows.append(
                            {
                                "pid": child.pid,
                                "name": child.name(),
                                "rss": mem.rss,
                                "cpu_seconds": sum(child.cpu_times()[:2]),
                                "threads": child.num_threads(),
                                "handles": child.num_handles()
                                if hasattr(child, "num_handles")
                                else child.num_fds(),
                            }
                        )
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                rss = sum(row["rss"] for row in rows)
                ram = psutil.virtual_memory().available
                sample = {
                    "elapsed_seconds": now - started,
                    "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "host_cpu_percent": psutil.cpu_percent(interval=None),
                    "available_ram_bytes": ram,
                    "disk_free_bytes": shutil.disk_usage(ROOT).free,
                    "child_tree_rss_bytes": rss,
                    "processes": rows,
                }
                max_rss = max(max_rss, rss)
                min_ram = min(min_ram, ram)
                sample_count += 1
                cpu_streak = cpu_streak + 1 if sample["host_cpu_percent"] >= 90 else 0
                breach = (
                    ram < 384 * MIB
                    or sample["disk_free_bytes"] < 2048 * MIB
                    or rss > 1024 * MIB
                )
                breach_streak = breach_streak + 1 if breach else 0
                if now - database_last >= 5:
                    database_last = now
                    try:
                        data, active = db_sample(
                            args.database_url, f"agentrix_m46_stress_{run_id}"
                        )
                        sample["database"] = data
                        active = active.intersection({f"agentrix_m46_stress_{run_id}"})
                        schemas.update(active)
                        # One bounded read-only profile after process setup.
                        if active and now >= next_profile and now - started >= 30:
                            from benchmarks.performance.profile_database import (
                                profile_database,
                            )

                            for schema in sorted(active):
                                profile = profile_database(
                                    schema_url(args.database_url, schema), pool_max=8
                                )
                                (out / "database-profile.json").write_text(
                                    json.dumps(profile, indent=2, default=str) + "\n"
                                )
                            next_profile = float("inf")
                    except (psycopg.Error, RuntimeError, ValueError) as error:
                        sample["database_observation_error"] = type(error).__name__
                trends.write(json.dumps(sample) + "\n")
                trends.flush()
                guard_reason = safety_reason(
                    sample, cpu_streak=cpu_streak, breach_streak=breach_streak
                )
                if now - started > args.timeout + 90:
                    guard_reason = "bounded outer command timeout"
                if guard_reason:
                    break
                time.sleep(1)
            if guard_reason and process.poll() is None:
                # Exact captured tree, no global process-name termination.
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    check=False,
                )
            process.wait(timeout=15)
        report.update(
            child_exit_code=process.returncode,
            safety_stop=guard_reason,
            outer_elapsed_seconds=time.monotonic() - started,
            resource_samples=sample_count,
            peak_child_tree_rss_bytes=max_rss,
            min_available_ram_bytes=min_ram,
        )
        if child_report.is_file():
            data = json.loads(child_report.read_text())
            report["load_status"] = data.get("status")
            report["measured_duration_seconds"] = data.get("profile", {}).get(
                "measured_duration_seconds"
            )
        report["status"] = (
            "SAFETY_STOP"
            if guard_reason
            else "PASS"
            if process.returncode == 0 and report.get("load_status") == "passed"
            else "FAIL"
        )
    finally:
        cleanup = []
        if process is not None and process.poll() is None:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        for pid, created in reversed(list(owned.items())):
            try:
                child = psutil.Process(pid)
                if child.create_time() == created and child.is_running():
                    child.kill()
                    child.wait(timeout=5)
                    cleanup.append(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.TimeoutExpired):
                continue
        if guard_reason:
            with psycopg.connect(
                args.database_url, connect_timeout=3, autocommit=True
            ) as connection:
                for schema in schemas:
                    if re.fullmatch(r"agentrix_m46_stress_[a-f0-9]{12}", schema):
                        connection.execute(
                            sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                                sql.Identifier(schema)
                            )
                        )
        for drain in log_drains:
            drain.close()
        report["cleanup_extra_owned_pids"] = cleanup
        report["finished_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        (out / "guard.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--coordinator",
        type=Path,
        default=ROOT / "target/release/agentrix-coordinator.exe",
    )
    parser.add_argument(
        "--worker", type=Path, default=ROOT / "target/release/agentrix-worker.exe"
    )
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--workflows", type=int, default=24)
    parser.add_argument("--duration", type=int)
    parser.add_argument("--rust-workers", type=int, default=1)
    parser.add_argument("--python-workers", type=int, default=1)
    parser.add_argument("--worker-concurrency", type=int, default=2)
    parser.add_argument("--redis-url")
    parser.add_argument("--redis-container")
    parser.add_argument("--fault", choices=["coordinator", "worker", "redis"])
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9-]{1,64}", args.name):
        parser.error("name must be a bounded safe identifier")
    report = monitored_run(args)
    print(
        json.dumps(
            {
                "status": report["status"],
                "name": report["name"],
                "run_id": report["run_id"],
                "safety_stop": report.get("safety_stop"),
                "elapsed": report.get("outer_elapsed_seconds"),
            }
        )
    )
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
