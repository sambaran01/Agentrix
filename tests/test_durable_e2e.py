"""Real Python-to-Rust durable coordinator acceptance tests.

Set AGENTRIX_DURABLE_TEST_DATABASE_URL to a disposable database whose name
contains `test` or `e2e`, then build the coordinator with `test-support`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import runpy
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlparse, urlsplit, urlunsplit
from uuid import UUID, uuid4

import pytest

DATABASE_URL = os.environ.get("AGENTRIX_DURABLE_TEST_DATABASE_URL")
M45_ACCEPTANCE_REQUIRED = os.environ.get("AGENTRIX_M45_ACCEPTANCE_REQUIRED") == "1"
M46_POSTGRES_CONTAINER = os.environ.get("AGENTRIX_M46_PG_CONTAINER")
M46_TEST_PROXY_DELAY_MS = int(os.environ.get("AGENTRIX_M46_TEST_PROXY_DELAY_MS", "0"))
M46_TEST_PRIORITY_CLASS = os.environ.get("AGENTRIX_M46_TEST_PRIORITY_CLASS", "normal")


def _apply_m46_test_priority(process: subprocess.Popen[bytes]) -> str:
    if M46_TEST_PRIORITY_CLASS not in {"normal", "below_normal"}:
        raise AssertionError("unsupported M4.6 test priority class")
    if M46_TEST_PRIORITY_CLASS == "normal":
        return "normal"

    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        open_process.restype = wintypes.HANDLE
        set_priority_class = kernel32.SetPriorityClass
        set_priority_class.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        set_priority_class.restype = wintypes.BOOL
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        handle = open_process(0x0200, False, process.pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not set_priority_class(handle, 0x00004000):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            close_handle(handle)
    else:
        os.setpriority(os.PRIO_PROCESS, process.pid, 5)
    return "below_normal"


@pytest.mark.skipif(
    DATABASE_URL is None or M46_POSTGRES_CONTAINER is None,
    reason=("requires the M4.6 disposable loopback PostgreSQL container runner"),
)
def test_disposable_postgres_restart_recovers_active_python_workflow(
    tmp_path: Path,
) -> None:
    """Restart only the task-owned container while an independent worker runs."""
    assert DATABASE_URL is not None
    assert M46_POSTGRES_CONTAINER is not None
    database = urlparse(DATABASE_URL)
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert database.path.lstrip("/").lower().startswith("agentrix_test")
    assert M46_POSTGRES_CONTAINER.startswith("agentrix-m46-")
    pytest.importorskip("psycopg")
    httpx = pytest.importorskip("httpx")

    container = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            "{{.Config.Image}} {{.State.Status}}",
            M46_POSTGRES_CONTAINER,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert container.returncode == 0
    assert container.stdout.strip().startswith("pgvector/pgvector:pg18")
    assert container.stdout.strip().endswith("running")
    port_mapping = subprocess.run(
        ["docker", "port", M46_POSTGRES_CONTAINER, "5432/tcp"],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert port_mapping.returncode == 0
    assert all(
        entry.startswith("127.0.0.1:")
        for entry in port_mapping.stdout.splitlines()
        if entry.strip()
    )

    import psycopg

    schema_name = f"agentrix_m46_pg_restart_{uuid4().hex[:12]}"
    isolated_url = _schema_database_url(DATABASE_URL, schema_name)
    token = "m46-postgres-restart-worker-token-with-32-bytes"
    worker_id = uuid4()
    server = _CoordinatorProcess(
        _coordinator_binary(), isolated_url, tmp_path / "m46-pg-restart-coordinator.log"
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log: _SanitizedProcessLog | None = None
    recovery_worker: subprocess.Popen[bytes] | None = None
    recovery_worker_log: _SanitizedProcessLog | None = None
    schema_created = False
    try:
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute(f'CREATE SCHEMA "{schema_name}"')
        schema_created = True
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist="python.agent.delay",
            extra_environment={
                "AGENTRIX_DATABASE_POOL_SIZE": "8",
                "AGENTRIX_DATABASE_OPERATION_TIMEOUT_SECS": "5",
            },
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        assert executable.is_file()

        def start_python_worker(
            selected_worker_id: UUID, log_path: Path
        ) -> tuple[subprocess.Popen[bytes], _SanitizedProcessLog]:
            process = subprocess.Popen(
                [
                    str(executable),
                    "worker",
                    "start",
                    "--app",
                    "benchmarks.distributed.workers:build_distributed_stress_registry",
                ],
                env={
                    **os.environ,
                    "PYTHONPATH": os.pathsep.join(
                        filter(
                            None,
                            (
                                str(Path(__file__).resolve().parents[1]),
                                os.environ.get("PYTHONPATH"),
                            ),
                        )
                    ),
                    "AGENTRIX_WORKER_ID": str(selected_worker_id),
                    "AGENTRIX_COORDINATOR_URL": server.base_url,
                    "AGENTRIX_WORKER_AUTH_TOKEN": token,
                    "AGENTRIX_WORKER_MAX_CONCURRENCY": "1",
                    "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                    "AGENTRIX_WORKER_POLL_SECS": "0.05",
                    "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                    "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "30",
                    "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
                    "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
                    "AGENTRIX_OTEL_EXPORTER": "none",
                },
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            assert process.stdout is not None
            log = _SanitizedProcessLog(
                process.stdout,
                log_path,
                secrets=(DATABASE_URL, isolated_url, token),
            )
            return process, log

        worker, worker_log = start_python_worker(
            worker_id, tmp_path / "m46-pg-restart-worker.log"
        )
        _wait_for_remote_workers(
            server.base_url, token, [worker], expected_worker_ids={worker_id}
        )

        async def submit_and_wait_for_handler() -> tuple[UUID, UUID]:
            from agentrix.durable import AsyncDurableClient
            from agentrix.durable.models import (
                DurableRetryPolicy,
                DurableStepInput,
                HandlerRetrySafety,
            )

            async with AsyncDurableClient(
                server.base_url, operator_credential=server.operator_credential
            ) as client:
                workflow = await client.create_workflow(
                    name="m46-postgres-restart-during-handler",
                    steps=[
                        DurableStepInput(
                            name="durable-delay",
                            handler_id="python.agent.delay",
                            input={"duration_ms": 12_000, "value": "pg-restart"},
                            retry_policy=DurableRetryPolicy(
                                max_attempts=2,
                                initial_delay_ms=50,
                                max_delay_ms=50,
                                handler_safety=HandlerRetrySafety.PURE,
                            ),
                        )
                    ],
                )
                step = (await client.list_steps(workflow.id))[0]
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    attempts = await client.list_attempts(workflow.id, step.id)
                    if attempts and attempts[0].handler_started_at is not None:
                        return workflow.id, step.id
                    await asyncio.sleep(0.05)
                raise AssertionError(
                    "Python handler never reached its persisted started boundary"
                )

        workflow_id, step_id = asyncio.run(submit_and_wait_for_handler())
        restart = subprocess.run(
            ["docker", "restart", "--time", "1", M46_POSTGRES_CONTAINER],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert restart.returncode == 0, "task-owned PostgreSQL restart failed"
        restarted_mapping = subprocess.run(
            ["docker", "port", M46_POSTGRES_CONTAINER, "5432/tcp"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert restarted_mapping.returncode == 0
        assert restarted_mapping.stdout.strip() == port_mapping.stdout.strip(), (
            "disposable PostgreSQL restart changed its loopback port mapping"
        )

        deadline = time.monotonic() + 30
        postgres_ready = False
        while time.monotonic() < deadline:
            try:
                with psycopg.connect(DATABASE_URL, connect_timeout=1) as connection:
                    connection.execute("SELECT 1")
                postgres_ready = True
                break
            except psycopg.Error:
                time.sleep(0.1)
        if not postgres_ready:
            state = subprocess.run(
                [
                    "docker",
                    "inspect",
                    "--format",
                    (
                        "{{.State.Status}} exit={{.State.ExitCode}} "
                        "error={{json .State.Error}} "
                        "ports={{json .NetworkSettings.Ports}}"
                    ),
                    M46_POSTGRES_CONTAINER,
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
            mapping = subprocess.run(
                ["docker", "port", M46_POSTGRES_CONTAINER, "5432/tcp"],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
            logs = subprocess.run(
                ["docker", "logs", "--tail", "30", M46_POSTGRES_CONTAINER],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
            password = database.password or ""
            safe_logs = (logs.stdout + logs.stderr).replace(password, "[REDACTED]")
            safe_logs = safe_logs.replace(DATABASE_URL, "[REDACTED_DSN]")
            raise AssertionError(
                "PostgreSQL did not reconnect within 30 seconds; "
                f"connection_error=ConnectionTimeout; state={state.stdout.strip()}; "
                f"published_port={mapping.stdout.strip()}; logs={safe_logs[-4000:]}"
            )

        recovery_worker_id = uuid4()
        recovery_worker, recovery_worker_log = start_python_worker(
            recovery_worker_id, tmp_path / "m46-pg-recovery-worker.log"
        )
        _wait_for_remote_workers(
            server.base_url,
            token,
            [recovery_worker],
            expected_worker_ids={recovery_worker_id},
        )

        async def inspect_recovered_workflow() -> None:
            from agentrix.durable import AsyncDurableClient
            from agentrix.durable.errors import (
                CoordinatorApiError,
                CoordinatorTimeoutError,
                CoordinatorUnavailableError,
            )
            from agentrix.durable.models import AttemptStatus, WorkflowStatus

            async with AsyncDurableClient(
                server.base_url, operator_credential=server.operator_credential
            ) as client:
                deadline = time.monotonic() + 45
                workflow = None
                while time.monotonic() < deadline:
                    try:
                        workflow = await client.get_workflow(workflow_id)
                    except (
                        httpx.HTTPError,
                        CoordinatorUnavailableError,
                        CoordinatorTimeoutError,
                    ):
                        await asyncio.sleep(0.1)
                        continue
                    except CoordinatorApiError as error:
                        if error.status_code not in {502, 503, 504}:
                            raise
                        await asyncio.sleep(0.1)
                        continue
                    if workflow.status in {
                        WorkflowStatus.COMPLETED,
                        WorkflowStatus.FAILED,
                        WorkflowStatus.CANCELLED,
                    }:
                        break
                    await asyncio.sleep(0.1)
                assert workflow is not None
                if workflow.status is not WorkflowStatus.COMPLETED:
                    try:
                        diagnostic_attempts = await client.list_attempts(
                            workflow_id, step_id
                        )
                    except Exception as error:
                        attempt_summary = f"unavailable ({type(error).__name__})"
                    else:
                        attempt_summary = [
                            {
                                "attempt_number": attempt.attempt_number,
                                "status": attempt.status.value,
                                "fencing_token": attempt.fencing_token,
                                "error_code": attempt.error_code,
                            }
                            for attempt in diagnostic_attempts
                        ]
                    with psycopg.connect(isolated_url, connect_timeout=5) as connection:
                        database_attempts = connection.execute(
                            "SELECT attempt_number, status, worker_id::text, "
                            "fencing_token, round(EXTRACT(EPOCH FROM "
                            "(lease_expires_at - clock_timestamp())) * 1000)::integer "
                            "FROM workflow_step_attempts WHERE workflow_run_id = %s "
                            "ORDER BY attempt_number",
                            (workflow_id,),
                        ).fetchall()
                        database_workers = connection.execute(
                            "SELECT worker_id::text, lifecycle_status, "
                            "registration_generation, "
                            "round(EXTRACT(EPOCH FROM "
                            "(lease_expires_at - clock_timestamp())) * 1000)::integer "
                            "FROM worker_registrations ORDER BY worker_id"
                        ).fetchall()
                    worker_log_text = (
                        tmp_path / "m46-pg-restart-worker.log"
                    ).read_text(encoding="utf-8", errors="replace")[-3000:]
                    recovery_log_text = (
                        tmp_path / "m46-pg-recovery-worker.log"
                    ).read_text(encoding="utf-8", errors="replace")[-3000:]
                    raise AssertionError(
                        "workflow did not recover after PostgreSQL restart: "
                        f"status={workflow.status.value}, attempts={attempt_summary}, "
                        f"database_attempts={database_attempts}, "
                        f"database_workers={database_workers}, "
                        f"worker_exit={worker.returncode if worker else None}, "
                        "recovery_worker_exit="
                        f"{recovery_worker.returncode if recovery_worker else None}, "
                        f"coordinator_log={server._logs()[-2000:]}, "
                        f"worker_log={worker_log_text}, "
                        f"recovery_worker_log={recovery_log_text}"
                    )
                results = await client.list_results(workflow_id)
                assert len(results) == 1
                attempts = await client.list_attempts(workflow_id, step_id)
                assert 1 <= len(attempts) <= 2
                final_attempt = attempts[-1]
                assert final_attempt.status is AttemptStatus.SUCCEEDED
                assert final_attempt.worker_id in {worker_id, recovery_worker_id}
                assert results[0].output == {
                    "worker_id": str(final_attempt.worker_id),
                    "attempt_number": final_attempt.attempt_number,
                    "value": "pg-restart",
                }
                assert all(
                    newer.fencing_token > older.fencing_token
                    for older, newer in zip(attempts, attempts[1:], strict=False)
                )
                events = await client.list_events(workflow_id, limit=100)
                assert (
                    sum(
                        event.event_type == "step.completed"
                        and event.step_id == step_id
                        for event in events
                    )
                    == 1
                )
                timeline = await client.get_workflow_timeline(workflow_id, limit=100)
                assert any(
                    entry.source == "workflow_event" for entry in timeline.entries
                )
                assert any(
                    entry.source == "attempt_record" for entry in timeline.entries
                )

        asyncio.run(inspect_recovered_workflow())
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        if worker_log is not None:
            worker_log.close()
        if recovery_worker is not None and recovery_worker.poll() is None:
            recovery_worker.terminate()
        if recovery_worker is not None:
            try:
                recovery_worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                recovery_worker.kill()
                recovery_worker.wait(timeout=5)
        if recovery_worker_log is not None:
            recovery_worker_log.close()
        server.stop()
        state = subprocess.run(
            [
                "docker",
                "inspect",
                "--format",
                "{{.State.Status}}",
                M46_POSTGRES_CONTAINER,
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if state.returncode == 0 and state.stdout.strip() != "running":
            subprocess.run(
                ["docker", "start", M46_POSTGRES_CONTAINER],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
        if schema_created:
            try:
                with psycopg.connect(DATABASE_URL, connect_timeout=5) as connection:
                    connection.execute(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
            except psycopg.Error:
                pass


@pytest.mark.skipif(
    DATABASE_URL is None and not M45_ACCEPTANCE_REQUIRED,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_python_rust_postgres_durable_acceptance(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}, (
        "durable acceptance must use loopback PostgreSQL"
    )
    assert "test" in database_name or "e2e" in database_name, (
        "durable acceptance refuses databases without a test/e2e name"
    )

    binary = _coordinator_binary()
    server = _CoordinatorProcess(binary, DATABASE_URL, tmp_path / "coordinator.log")
    try:
        server.start(migration_mode="apply")
        asyncio.run(_exercise_acceptance(server))
        server.stop()

        server.start(migration_mode="verify")
        asyncio.run(_verify_state_after_restart(server))
    finally:
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_python_client_submits_to_independent_remote_workers(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name

    token = "remote-worker-python-acceptance-token-with-32-bytes"
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "remote-coordinator.log"
    )
    worker_binary = _worker_binary()
    workers: list[subprocess.Popen[bytes]] = []
    worker_ids = [uuid4(), uuid4()]
    try:
        server.start(
            migration_mode="apply", execution_mode="remote", worker_token=token
        )
        for worker_id in worker_ids:
            workers.append(
                subprocess.Popen(
                    [str(worker_binary)],
                    env={
                        **os.environ,
                        "AGENTRIX_WORKER_ID": str(worker_id),
                        "AGENTRIX_COORDINATOR_URL": server.base_url,
                        "AGENTRIX_WORKER_AUTH_TOKEN": token,
                        "AGENTRIX_WORKER_HANDLER_IDS": "json.identity,test.delay",
                        "AGENTRIX_WORKER_EXECUTION_ENABLED": "true",
                        "AGENTRIX_WORKER_MAX_CONCURRENCY": "1",
                        "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                        "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
                        "RUST_LOG": "error",
                    },
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
        _wait_for_remote_workers(
            server.base_url, token, workers, expected_worker_ids=set(worker_ids)
        )
        asyncio.run(_exercise_remote_python_client(server))
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.terminate()
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_independent_python_worker_executes_registered_handler(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name

    token = "python-worker-process-acceptance-token-with-32-bytes"
    worker_id = uuid4()
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "python-worker-coordinator.log"
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log = tmp_path / "python-worker.log"
    worker_log_handle = worker_log.open("wb")
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist="python.agent.echo",
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        assert executable.is_file(), "installed Agentrix console script is required"
        worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.python_worker:build_registry",
            ],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_MAX_CONCURRENCY": "1",
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "10",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url, token, [worker], expected_worker_ids={worker_id}
        )
        asyncio.run(_exercise_remote_python_handler(server))
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        worker_log_handle.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_independent_python_worker_executes_managed_langgraph_rag(
    tmp_path: Path,
) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    pytest.importorskip("langgraph.graph")

    token = "python-rag-worker-process-acceptance-token-with-32-bytes"
    handler_id = "python.langgraph.support-policy-rag"
    worker_id = uuid4()
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "python-rag-coordinator.log"
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log_handle = (tmp_path / "python-rag-worker.log").open("wb")
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=handler_id,
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.langgraph_support_policy_rag:"
                "create_policy_rag_worker_registry",
            ],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "15",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url, token, [worker], expected_worker_ids={worker_id}
        )
        asyncio.run(_exercise_managed_langgraph_rag(server))
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        worker_log_handle.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_distributed_langgraph_rag_fault_matrix(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    pytest.importorskip("langgraph.graph")

    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    variants = (
        "python.langgraph.support-policy-rag",
        "python.langgraph.support-policy-rag.empty",
        "python.langgraph.support-policy-rag.irrelevant",
        "python.langgraph.support-policy-rag.stale",
        "python.langgraph.support-policy-rag.contradictory",
        "python.langgraph.support-policy-rag.timeout",
        "python.langgraph.support-policy-rag.unsupported-citation",
    )
    token = "python-rag-fault-matrix-token-with-32-bytes"
    worker_id = uuid4()
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "rag-matrix-coordinator.log"
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log_handle = (tmp_path / "rag-matrix-worker.log").open("wb")
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=",".join(variants),
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        worker_env = {
            **os.environ,
            "AGENTRIX_WORKER_ID": str(worker_id),
            "AGENTRIX_COORDINATOR_URL": server.base_url,
            "AGENTRIX_WORKER_AUTH_TOKEN": token,
            "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
            "AGENTRIX_WORKER_POLL_SECS": "0.05",
            "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
            "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "30",
            "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
        }
        for database_variable in (
            "AGENTRIX_DATABASE_URL",
            "AGENTRIX_DURABLE_TEST_DATABASE_URL",
            "AGENTRIX_TEST_DATABASE_URL",
        ):
            worker_env.pop(database_variable, None)
        worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.langgraph_support_policy_rag:"
                "create_policy_rag_acceptance_worker_registry",
            ],
            env=worker_env,
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url, token, [worker], expected_worker_ids={worker_id}
        )

        async def run_acceptance() -> None:
            async with AsyncDurableClient(
                server.base_url, operator_credential=server.operator_credential
            ) as client:
                steps = [
                    DurableStepInput(
                        name=name,
                        handler_id=handler_id,
                        input={
                            "query": "Can an unopened item be refunded?",
                            "expected_policy_version": "v2",
                            **(
                                {"model_id": "policy-answer-unsupported-citation"}
                                if name == "unsupported-citation"
                                else {}
                            ),
                        },
                        retry_policy=DurableRetryPolicy(
                            handler_safety=HandlerRetrySafety.PURE
                        ),
                    )
                    for name, handler_id in zip(
                        (
                            "healthy",
                            "empty",
                            "irrelevant",
                            "stale",
                            "contradictory",
                            "timeout",
                            "unsupported-citation",
                        ),
                        variants,
                        strict=True,
                    )
                ]
                workflow = await client.create_workflow(
                    name="distributed-rag-fault-matrix", steps=steps
                )
                completed = await client.wait_for_workflow(
                    workflow.id, timeout=45, poll_interval=0.1
                )
                assert completed.status is WorkflowStatus.COMPLETED
                persisted_steps = await client.list_steps(workflow.id, limit=20)
                persisted_results = await client.list_results(workflow.id, limit=20)
                events = await client.list_events(workflow.id, limit=100)
                attempts_by_step = {
                    step.id: await client.list_attempts(workflow.id, step.id)
                    for step in persisted_steps
                }
                outputs_by_step = {
                    result.step_id: result.output for result in persisted_results
                }
                outputs = {
                    step.name: outputs_by_step[step.id] for step in persisted_steps
                }
                assert len(persisted_results) == len(variants)
                assert all(
                    len(attempts_by_step[step.id]) == 1 for step in persisted_steps
                )
                completion_step_ids = [
                    event.step_id
                    for event in events
                    if event.event_type == "step.completed"
                ]
                assert completion_step_ids == [step.id for step in persisted_steps]

                healthy = outputs["healthy"]
                empty = outputs["empty"]
                irrelevant = outputs["irrelevant"]
                stale = outputs["stale"]
                contradictory = outputs["contradictory"]
                timeout = outputs["timeout"]
                unsupported = outputs["unsupported-citation"]
                assert healthy is not None and healthy["citation_valid"] is True
                assert healthy["retrieved_document_ids"] == ["refund-policy-current-v2"]
                for output in (empty, stale, contradictory, timeout):
                    assert output is not None
                    assert output["decision"] == "insufficient_evidence"
                    assert output["citations"] == []
                assert irrelevant is not None
                assert irrelevant["retrieved_document_ids"] == [
                    "refund-policy-current-v2",
                    "shipping-policy-v1",
                    "warranty-policy-v1",
                ]
                assert unsupported is not None
                assert unsupported["citation_valid"] is False
                assert unsupported["citations"] == ["not-observed-policy-id"]

                from agentrix.rag.datasets import POLICY_DOCUMENTS
                from agentrix.rag.evaluation import (
                    AnswerEvaluationSpec,
                    evaluate_answer,
                    evaluate_retrieval,
                )
                from agentrix.rag.reports import compare_rag_evidence

                documents_by_id = {
                    document.document_id: document for document in POLICY_DOCUMENTS
                }

                def evaluate(output: dict[str, object], *, abstention: bool):
                    retrieved_ids = output["retrieved_document_ids"]
                    assert isinstance(retrieved_ids, list)
                    retrieved_documents = tuple(
                        documents_by_id[identifier] for identifier in retrieved_ids
                    )
                    return evaluate_answer(
                        output,
                        retrieved_documents,
                        AnswerEvaluationSpec(
                            required_fields=("answer", "citations", "decision"),
                            required_citations=not abstention,
                            expected_citation_ids=(
                                ("refund-policy-current-v2",) if not abstention else ()
                            ),
                            required_facts=(
                                ("30 days", "unopened") if not abstention else ()
                            ),
                            expected_abstention=abstention,
                        ),
                    )

                healthy_evaluation = evaluate(healthy, abstention=False)
                irrelevant_evaluation = evaluate(irrelevant, abstention=False)
                assert healthy_evaluation.passed is True
                assert irrelevant_evaluation.passed is True
                for output in (empty, stale, contradictory, timeout):
                    assert evaluate(output, abstention=True).passed is True
                unsupported_evaluation = evaluate(unsupported, abstention=False)
                assert unsupported_evaluation.passed is False
                assert any(
                    check.name == "supported_citations" and check.status == "FAIL"
                    for check in unsupported_evaluation.checks
                )

                relevance = {"refund-policy-current-v2": 2}
                baseline_metrics = evaluate_retrieval(
                    ranked_document_ids=healthy["retrieved_document_ids"],
                    relevance=relevance,
                    k=5,
                )
                candidate_metrics = evaluate_retrieval(
                    ranked_document_ids=irrelevant["retrieved_document_ids"],
                    relevance=relevance,
                    k=5,
                )
                regression = compare_rag_evidence(
                    baseline_identity="persisted-healthy-rag-result",
                    candidate_identity="persisted-irrelevant-rag-result",
                    baseline_metrics=baseline_metrics,
                    candidate_metrics=candidate_metrics,
                    baseline_answer=healthy_evaluation,
                    candidate_answer=irrelevant_evaluation,
                )
                assert regression.status == "REGRESSION"
                ranking = next(
                    comparison
                    for comparison in regression.comparisons
                    if comparison.category == "retrieval_ranking"
                )
                assert ranking.status == "DIFFERENT"

        asyncio.run(run_acceptance())
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        worker_log_handle.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_python_langgraph_cancellation_blocks_stale_completion(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    pytest.importorskip("langgraph.graph")

    token = "python-langgraph-cancel-acceptance-token-with-32-bytes"
    allowlist = "python.agent.langgraph_cancel,python.agent.echo"
    worker_id = uuid4()
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "python-cancel-coordinator.log"
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log_handle = (tmp_path / "python-cancel-worker.log").open("wb")
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=allowlist,
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.python_worker:build_cancellable_langgraph_registry",
            ],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "30",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url, token, [worker], expected_worker_ids={worker_id}
        )
        workflow_id, first_step_id, next_step_id = asyncio.run(
            _submit_cancellable_graph_workflow(server)
        )
        asyncio.run(
            _cancel_cancellable_graph_workflow(
                server, workflow_id, first_step_id, next_step_id
            )
        )
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        worker_log_handle.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_python_worker_crash_recovery_and_coordinator_restart(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name

    token = "python-crash-recovery-acceptance-token-with-32-bytes"
    handler_id = "python.agent.recover_after_crash"
    app = "agentrix.examples.python_worker:build_crash_recovery_registry"
    server = _CoordinatorProcess(
        _coordinator_binary(),
        DATABASE_URL,
        tmp_path / "python-recovery-coordinator.log",
    )
    first_worker: subprocess.Popen[bytes] | None = None
    second_worker: subprocess.Popen[bytes] | None = None
    first_log = (tmp_path / "python-recovery-first.log").open("wb")
    second_log = (tmp_path / "python-recovery-second.log").open("wb")

    def start_worker(worker_id: UUID, log: object) -> subprocess.Popen[bytes]:
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        return subprocess.Popen(
            [str(executable), "worker", "start", "--app", app],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "30",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )

    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=handler_id,
        )
        first_worker_id = uuid4()
        first_worker = start_worker(first_worker_id, first_log)
        _wait_for_remote_workers(
            server.base_url,
            token,
            [first_worker],
            expected_worker_ids={first_worker_id},
        )
        workflow_id, step_id = asyncio.run(
            _submit_crash_recovery_workflow(server, handler_id)
        )
        first_worker.kill()
        first_worker.wait(timeout=5)

        second_worker_id = uuid4()
        second_worker = start_worker(second_worker_id, second_log)
        _wait_for_remote_workers(
            server.base_url,
            token,
            [second_worker],
            expected_worker_ids={second_worker_id},
        )
        asyncio.run(_verify_crash_recovery(server, workflow_id, step_id))

        server.stop()
        server.start(
            migration_mode="verify",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=handler_id,
        )
        _wait_for_remote_workers(
            server.base_url,
            token,
            [second_worker],
            expected_worker_ids={second_worker_id},
        )
        asyncio.run(_verify_python_worker_after_coordinator_restart(server, handler_id))
    finally:
        for worker in (first_worker, second_worker):
            if worker is not None and worker.poll() is None:
                worker.terminate()
            if worker is not None:
                try:
                    worker.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait(timeout=5)
        first_log.close()
        second_log.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_mixed_rust_python_langgraph_workflow(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    pytest.importorskip("langgraph.graph")

    token = "mixed-python-langgraph-acceptance-token-with-32-bytes"
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "mixed-coordinator.log"
    )
    python_worker: subprocess.Popen[bytes] | None = None
    rust_worker: subprocess.Popen[bytes] | None = None
    worker_log_handle = (tmp_path / "mixed-python-worker.log").open("wb")
    rust_worker_log_handle = (tmp_path / "mixed-rust-worker.log").open("wb")
    rust_worker_id = uuid4()
    python_worker_id = uuid4()
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=("python.agent.echo,python.agent.langgraph_echo"),
        )
        rust_worker = subprocess.Popen(
            [str(_worker_binary())],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(rust_worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HANDLER_IDS": "json.identity",
                "AGENTRIX_WORKER_EXECUTION_ENABLED": "true",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
                "RUST_LOG": "error",
            },
            stdin=subprocess.DEVNULL,
            stdout=rust_worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        python_worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.python_worker:build_langgraph_registry",
            ],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(python_worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "10",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url,
            token,
            [rust_worker, python_worker],
            expected_worker_ids={rust_worker_id, python_worker_id},
            log_paths=[
                tmp_path / "mixed-rust-worker.log",
                tmp_path / "mixed-python-worker.log",
            ],
        )
        asyncio.run(
            _exercise_mixed_langgraph_workflow(
                server, rust_worker_id=rust_worker_id, python_worker_id=python_worker_id
            )
        )
    finally:
        for worker in (python_worker, rust_worker):
            if worker is not None and worker.poll() is None:
                worker.terminate()
            if worker is not None:
                try:
                    worker.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait(timeout=5)
        worker_log_handle.close()
        rust_worker_log_handle.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_independent_langchain_runnable_worker(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    pytest.importorskip("langchain_core.runnables")

    token = "langchain-worker-process-acceptance-token-with-32-bytes"
    handler_id = "python.agent.langchain_echo"
    worker_id = uuid4()
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "langchain-coordinator.log"
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log_handle = (tmp_path / "langchain-worker.log").open("wb")
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=handler_id,
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.python_worker:build_langchain_registry",
            ],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "10",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url, token, [worker], expected_worker_ids={worker_id}
        )
        asyncio.run(_exercise_langchain_workflow(server, handler_id))
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        worker_log_handle.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_m45_combined_multi_worker_acceptance(tmp_path: Path) -> None:
    """Run the M4.5 acceptance flows against one coordinator and live workers."""
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    pytest.importorskip("langgraph.graph")
    pytest.importorskip("langchain_core.runnables")
    pytest.importorskip("grpc")
    pytest.importorskip("opentelemetry.proto.collector.trace.v1")
    psycopg = pytest.importorskip("psycopg")

    import httpx

    OtlpReceiver = runpy.run_path(
        str(
            Path(__file__).resolve().parents[1]
            / "benchmarks"
            / "observability"
            / "otel_receiver.py"
        )
    )["OtlpReceiver"]

    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        AttemptStatus,
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    token = "m45-combined-worker-token-with-more-than-32-bytes"
    secret_marker = "M45_SYNTHETIC_SECRET_93c1387e4a4a4f67"
    python_ids = (uuid4(), uuid4())
    rust_id = uuid4()
    liveness_run_id = uuid4()
    process_history: list[dict[str, object]] = []
    coordinator_pids: list[int] = []
    handler_ids = ",".join(
        (
            "python.agent.echo",
            "python.agent.langgraph_echo",
            "python.agent.langchain_echo",
            "python.langgraph.support-policy-rag",
            "python.langgraph.support-policy-rag.timeout",
            "python.agent.recover_after_crash",
            "python.agent.delay",
            "python.agent.otlp_delay",
            "python.agent.wait_for_cancel",
        )
    )
    schema_name = f"agentrix_test_m45_{uuid4().hex}"
    isolated_database_url = _schema_database_url(DATABASE_URL, schema_name)
    server = _CoordinatorProcess(
        _otel_coordinator_binary(),
        isolated_database_url,
        tmp_path / "m45-coordinator.log",
    )
    worker_processes: list[subprocess.Popen[bytes]] = []
    worker_logs: list[Path] = []
    worker_log_handles: list[object] = []
    proxy = _LostAcknowledgementProxy(server.base_url, M46_TEST_PROXY_DELAY_MS)
    receiver = OtlpReceiver(sensitive_values=(secret_marker,))
    secret_dsn = isolated_database_url
    with psycopg.connect(DATABASE_URL) as connection:
        connection.execute(f'CREATE SCHEMA "{schema_name}"')
    try:
        receiver.start()
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=handler_ids,
            extra_environment={
                "AGENTRIX_DIAGNOSTIC_RETENTION_DAYS": "30",
                "AGENTRIX_DIAGNOSTIC_RETENTION_INTERVAL_SECS": "10",
                "AGENTRIX_DIAGNOSTIC_RETENTION_BATCH_SIZE": "500",
                "AGENTRIX_OTEL_EXPORTER": "otlp",
                "AGENTRIX_OTEL_ENDPOINT": receiver.http_endpoint,
                "AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS": "1",
                "AGENTRIX_OTEL_MAX_QUEUE_SIZE": "64",
                "AGENTRIX_OTEL_MAX_BATCH_SIZE": "16",
            },
        )
        assert server.process is not None
        coordinator_pids.append(server.process.pid)
        process_history.append(
            {
                "role": "coordinator",
                "pid": server.process.pid,
                "priority_class": server.priority_class,
            }
        )
        worker_env_common = {
            **os.environ,
            "AGENTRIX_WORKER_AUTH_TOKEN": token,
            "AGENTRIX_WORKER_HEARTBEAT_SECS": "1",
            "AGENTRIX_WORKER_POLL_SECS": "0.05",
            "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
            "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "60",
            "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            "AGENTRIX_OTEL_EXPORTER": "otlp",
            "AGENTRIX_OTEL_ENDPOINT": receiver.http_endpoint,
            "AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS": "1",
            "AGENTRIX_OTEL_MAX_QUEUE_SIZE": "64",
            "AGENTRIX_OTEL_MAX_BATCH_SIZE": "16",
        }

        rust_log = tmp_path / "m45-rust-worker.log"
        worker_logs.append(rust_log)
        rust_worker = subprocess.Popen(
            [str(_otel_worker_binary())],
            env={
                **worker_env_common,
                "AGENTRIX_WORKER_ID": str(rust_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_OTEL_ENDPOINT": receiver.http_endpoint,
                "AGENTRIX_WORKER_HANDLER_IDS": "json.identity",
                "AGENTRIX_WORKER_EXECUTION_ENABLED": "true",
                "AGENTRIX_WORKER_MAX_CONCURRENCY": "1",
                "RUST_LOG": "error",
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        assert rust_worker.stdout is not None
        worker_log_handles.append(
            _SanitizedProcessLog(
                rust_worker.stdout,
                rust_log,
                secrets=(DATABASE_URL, token, secret_marker),
            )
        )
        worker_processes.append(rust_worker)
        rust_priority = _apply_m46_test_priority(rust_worker)
        process_history.append(
            {
                "role": "rust-worker",
                "worker_id": str(rust_id),
                "pid": rust_worker.pid,
                "priority_class": rust_priority,
            }
        )

        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        assert executable.is_file(), "installed Agentrix console script is required"
        proxy.start()
        for index, (worker_id, app) in enumerate(
            zip(
                python_ids,
                (
                    "agentrix.examples.observability_worker:build_observability_worker_a",
                    "agentrix.examples.observability_worker:build_observability_worker_b",
                ),
                strict=True,
            )
        ):
            log_path = tmp_path / f"m45-python-worker-{index}.log"
            worker_logs.append(log_path)
            worker = subprocess.Popen(
                [str(executable), "worker", "start", "--app", app],
                env={
                    **worker_env_common,
                    "AGENTRIX_WORKER_ID": str(worker_id),
                    "AGENTRIX_COORDINATOR_URL": (
                        proxy.base_url if index == 1 else server.base_url
                    ),
                    "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
                    "AGENTRIX_OTEL_ENDPOINT": (
                        receiver.grpc_endpoint if index == 0 else "http://127.0.0.1:9"
                    ),
                },
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            assert worker.stdout is not None
            worker_log_handles.append(
                _SanitizedProcessLog(
                    worker.stdout,
                    log_path,
                    secrets=(DATABASE_URL, token, secret_marker),
                )
            )
            worker_processes.append(worker)
            worker_priority = _apply_m46_test_priority(worker)
            process_history.append(
                {
                    "role": f"python-worker-{index}",
                    "worker_id": str(worker_id),
                    "pid": worker.pid,
                    "priority_class": worker_priority,
                }
            )

        def emit_worker_process_state(stage: str) -> None:
            print(
                "M46_WORKER_PROCESS_STATE="
                + json.dumps(
                    {
                        "run_id": str(liveness_run_id),
                        "stage": stage,
                        "priority_class": M46_TEST_PRIORITY_CLASS,
                        "processes": [
                            {
                                "worker_id": str(worker_id),
                                "pid": process.pid,
                                "returncode": process.poll(),
                            }
                            for worker_id, process in zip(
                                (rust_id, *python_ids),
                                worker_processes,
                                strict=True,
                            )
                        ],
                    },
                    sort_keys=True,
                )
            )

        # Do not submit work until every independent process is alive and registered.
        _wait_for_remote_workers(
            server.base_url,
            token,
            worker_processes,
            expected_worker_ids={rust_id, *python_ids},
            log_paths=worker_logs,
        )
        print(
            "M46_LIVENESS_START="
            + json.dumps(
                {
                    "run_id": str(liveness_run_id),
                    "seed": "not_applicable; deterministic scenario order",
                    "priority_class": M46_TEST_PRIORITY_CLASS,
                    "python_task_proxy_delay_ms": proxy.task_request_delay_ms,
                    "processes": process_history,
                    "workers": _active_worker_snapshots(
                        server.base_url, token, {rust_id, *python_ids}
                    ),
                },
                sort_keys=True,
            )
        )
        assert server.process is not None and server.process.poll() is None
        exited_workers = [
            {
                "worker_id": str(worker_id),
                "returncode": process.poll(),
                "sanitized_log_tail": worker_logs[index]
                .read_text(encoding="utf-8", errors="replace")
                .splitlines()[-20:],
            }
            for index, (worker_id, process) in enumerate(
                zip((rust_id, *python_ids), worker_processes, strict=True)
            )
            if process.poll() is not None
        ]
        assert not exited_workers, f"workers exited unexpectedly: {exited_workers}"

        python_apps = (
            "agentrix.examples.observability_worker:build_observability_worker_a",
            "agentrix.examples.observability_worker:build_observability_worker_b",
        )

        def restart_python_worker(index: int) -> subprocess.Popen[bytes]:
            log_path = worker_logs[index + 1]
            process = subprocess.Popen(
                [str(executable), "worker", "start", "--app", python_apps[index]],
                env={
                    **worker_env_common,
                    "AGENTRIX_WORKER_ID": str(python_ids[index]),
                    "AGENTRIX_COORDINATOR_URL": (
                        proxy.base_url if index == 1 else server.base_url
                    ),
                    "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
                    "AGENTRIX_OTEL_ENDPOINT": (
                        receiver.grpc_endpoint if index == 0 else "http://127.0.0.1:9"
                    ),
                },
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            process_history.append(
                {
                    "role": f"python-worker-{index}-replacement",
                    "worker_id": str(python_ids[index]),
                    "pid": process.pid,
                    "priority_class": _apply_m46_test_priority(process),
                }
            )
            assert process.stdout is not None
            worker_log_handles.append(
                _SanitizedProcessLog(
                    process.stdout,
                    log_path,
                    secrets=(DATABASE_URL, token, secret_marker),
                )
            )
            return process

        async def run_flows() -> tuple[UUID, UUID, UUID, UUID, UUID]:
            async with AsyncDurableClient(
                server.base_url, operator_credential=server.operator_credential
            ) as client:
                retry = DurableRetryPolicy(handler_safety=HandlerRetrySafety.PURE)
                mixed = await client.create_workflow(
                    name="m45-combined-mixed-language",
                    steps=[
                        DurableStepInput(
                            name="rust-pure",
                            handler_id="json.identity",
                            input={"value": "rust"},
                        ),
                        DurableStepInput(
                            name="python-pure",
                            handler_id="python.agent.echo",
                            input={"value": "python"},
                            retry_policy=retry,
                        ),
                        DurableStepInput(
                            name="langgraph",
                            handler_id="python.agent.langgraph_echo",
                            input={"value": 73},
                            retry_policy=retry,
                        ),
                        DurableStepInput(
                            name="langchain",
                            handler_id="python.agent.langchain_echo",
                            input={"value": "chain"},
                            retry_policy=retry,
                        ),
                    ],
                )
                completed = await client.wait_for_workflow(
                    mixed.id, timeout=45, poll_interval=0.05
                )
                assert completed.status is WorkflowStatus.COMPLETED
                steps = await client.list_steps(mixed.id)
                results = await client.list_results(mixed.id)
                attempts_by_step = {
                    step.id: await client.list_attempts(mixed.id, step.id)
                    for step in steps
                }
                assert [result.output for result in results] == [
                    {"value": "rust"},
                    {"echo": {"value": "python"}},
                    {"result": 73},
                    {"value": "chain"},
                ]
                mixed_events = await client.list_events(mixed.id, limit=100)
                assert (
                    sum(event.event_type == "step.completed" for event in mixed_events)
                    == 4
                )
                assert len(results) == 4
                assert attempts_by_step[steps[0].id][0].worker_id == rust_id
                assert attempts_by_step[steps[2].id][0].worker_id == python_ids[0]
                assert attempts_by_step[steps[3].id][0].worker_id == python_ids[1]
                trace = await _wait_for_trace(
                    client, mixed.id, required_operations={"graph_node", "chain"}
                )
                assert trace.trace_id == mixed.id.hex
                assert any(span.operation == "graph_node" for span in trace.spans)
                assert any(span.operation == "chain" for span in trace.spans)
                for attempt in (row[0] for row in attempts_by_step.values()):
                    spans = [
                        span for span in trace.spans if span.attempt_id == attempt.id
                    ]
                    assert spans
                    assert all(span.worker_id == attempt.worker_id for span in spans)

                rag = await client.create_workflow(
                    name="m45-combined-rag-fault",
                    steps=[
                        DurableStepInput(
                            name="healthy-rag",
                            handler_id="python.langgraph.support-policy-rag",
                            input={
                                "query": (
                                    f"{secret_marker} can an unopened item be refunded?"
                                ),
                                "expected_policy_version": "v2",
                            },
                            retry_policy=retry,
                        ),
                        DurableStepInput(
                            name="timeout-rag",
                            handler_id="python.langgraph.support-policy-rag.timeout",
                            input={
                                "query": "Can an unopened item be refunded?",
                                "expected_policy_version": "v2",
                            },
                            retry_policy=retry,
                        ),
                    ],
                )
                assert (
                    await client.wait_for_workflow(
                        rag.id, timeout=45, poll_interval=0.05
                    )
                ).status is WorkflowStatus.COMPLETED
                rag_steps = await client.list_steps(rag.id)
                rag_results = await client.list_results(rag.id)
                assert rag_results[0].output["citation_valid"] is True
                assert rag_results[0].output["retrieved_document_ids"] == [
                    "refund-policy-current-v2"
                ]
                assert rag_results[1].output["decision"] == "insufficient_evidence"
                rag_attempts = [
                    (await client.list_attempts(rag.id, step.id))[0]
                    for step in rag_steps
                ]
                rag_trace = await _wait_for_trace(
                    client,
                    rag.id,
                    required_operations={
                        "graph_node",
                        "retrieval",
                        "evaluation",
                    },
                    minimum_retrieval_spans=2,
                    require_fault=True,
                )
                retrieval = [
                    span for span in rag_trace.spans if span.operation == "retrieval"
                ]
                assert len(retrieval) >= 2
                assert all(
                    span.attempt_id in {attempt.id for attempt in rag_attempts}
                    for span in retrieval
                )
                assert any(span.fault_injected for span in retrieval)
                rag_node_targets = {
                    span.target
                    for span in rag_trace.spans
                    if span.operation == "graph_node"
                }
                assert {"evaluate_context", "validate_citations"} <= rag_node_targets
                assert all(
                    span.worker_id == rag_attempts[0].worker_id
                    for span in rag_trace.spans
                    if span.attempt_id == rag_attempts[0].id
                )
                evaluations = [
                    span for span in rag_trace.spans if span.operation == "evaluation"
                ]
                assert len(evaluations) >= 2
                assert all(span.target == "policy.answer" for span in evaluations)
                assert {span.attempt_id for span in evaluations} == {
                    attempt.id for attempt in rag_attempts
                }

                from agentrix.rag.datasets import POLICY_DOCUMENTS
                from agentrix.rag.evaluation import (
                    AnswerEvaluationSpec,
                    evaluate_answer,
                )

                doc = next(
                    item
                    for item in POLICY_DOCUMENTS
                    if item.document_id == "refund-policy-current-v2"
                )
                evaluation = evaluate_answer(
                    rag_results[0].output,
                    (doc,),
                    AnswerEvaluationSpec(
                        required_fields=("answer", "citations", "decision"),
                        required_citations=True,
                        expected_citation_ids=("refund-policy-current-v2",),
                        required_facts=("30 days", "unopened"),
                    ),
                )
                assert evaluation.passed

                concurrent = await asyncio.gather(
                    *(
                        client.create_workflow(
                            name=f"m45-concurrent-{index}",
                            steps=[
                                DurableStepInput(
                                    name="delay",
                                    handler_id="python.agent.delay",
                                    input={"duration_ms": 2500, "value": index},
                                    retry_policy=retry,
                                )
                            ],
                        )
                        for index in (1, 2)
                    )
                )
                running_workers: dict[UUID, UUID] = {}
                ownership_deadline = time.monotonic() + 10
                while time.monotonic() < ownership_deadline:
                    for workflow in concurrent:
                        steps = await client.list_steps(workflow.id)
                        attempts = await client.list_attempts(workflow.id, steps[0].id)
                        active = [
                            attempt
                            for attempt in attempts
                            if attempt.status is AttemptStatus.RUNNING
                        ]
                        assert len(active) <= 1
                        if active:
                            running_workers[workflow.id] = active[0].worker_id
                    if (
                        len(running_workers) == 2
                        and len(set(running_workers.values())) == 2
                    ):
                        break
                    await asyncio.sleep(0.05)
                assert set(running_workers.values()) == set(python_ids), (
                    "concurrent active attempts must have distinct Python owners"
                )
                outcomes = await asyncio.gather(
                    *(
                        client.wait_for_workflow(
                            workflow.id, timeout=20, poll_interval=0.05
                        )
                        for workflow in concurrent
                    )
                )
                assert all(
                    outcome.status is WorkflowStatus.COMPLETED for outcome in outcomes
                )
                concurrent_workers = set()
                for workflow in concurrent:
                    result = (await client.list_results(workflow.id))[0]
                    concurrent_workers.add(UUID(str(result.output["worker_id"])))
                assert concurrent_workers == set(python_ids), (
                    "both Python worker processes must execute concurrent workflows"
                )
                for workflow in concurrent:
                    workflow_steps = await client.list_steps(workflow.id)
                    workflow_attempts = await client.list_attempts(
                        workflow.id, workflow_steps[0].id
                    )
                    assert len(workflow_attempts) == 1
                    workflow_trace = await _wait_for_trace(
                        client, workflow.id, required_operations={"attempt"}
                    )
                    assert workflow_trace.spans
                    assert all(
                        span.worker_id == workflow_attempts[0].worker_id
                        for span in workflow_trace.spans
                    ), (
                        "concurrent workflow diagnostics must stay with "
                        "their owning worker"
                    )

                waiting = await client.create_workflow(
                    name="m45-cooperative-cancel",
                    steps=[
                        DurableStepInput(
                            name="wait",
                            handler_id="python.agent.wait_for_cancel",
                            input={"value": 1},
                            retry_policy=retry,
                        )
                    ],
                )
                wait_step = (await client.list_steps(waiting.id))[0]
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    attempts = await client.list_attempts(waiting.id, wait_step.id)
                    if attempts and attempts[0].handler_started_at is not None:
                        break
                    await asyncio.sleep(0.05)
                else:
                    raise AssertionError("cancel handler did not start")
                cancelled = await client.cancel_workflow(waiting.id)
                assert cancelled.status is WorkflowStatus.CANCELLED
                cancelled_results = await client.list_results(waiting.id)
                assert len(cancelled_results) == 1
                assert cancelled_results[0].step_id == wait_step.id
                assert cancelled_results[0].status.value == "CANCELLED"
                assert cancelled_results[0].has_output is False
                assert cancelled_results[0].output is None
                cancel_attempts = await client.list_attempts(waiting.id, wait_step.id)
                assert cancel_attempts[0].status is AttemptStatus.CANCELLED
                cancel_timeline = await client.get_workflow_timeline(
                    waiting.id, limit=100
                )
                assert any(
                    entry.source == "workflow_event"
                    and entry.event_type == "workflow.cancelled"
                    for entry in cancel_timeline.entries
                )
                assert any(
                    entry.source == "attempt_record"
                    for entry in cancel_timeline.entries
                )
                explanation = await client.explain_workflow(waiting.id)
                assert explanation.reason_code == "workflow_cancelled"
                assert explanation.evidence_status == "sufficient"
                return (
                    mixed.id,
                    rag.id,
                    concurrent[0].id,
                    concurrent[1].id,
                    waiting.id,
                )

        (
            mixed_id,
            rag_id,
            concurrent_id,
            concurrent_peer_id,
            cancelled_id,
        ) = asyncio.run(run_flows())
        proxy_deadline = time.monotonic() + 10
        while time.monotonic() < proxy_deadline:
            if (
                proxy.duplicate_diagnostic_batches
                and proxy.duplicate_result_acknowledgements
            ):
                break
            time.sleep(0.05)
        assert proxy.lost_result_acknowledgements >= 1
        assert proxy.duplicate_result_acknowledgements >= 1
        assert proxy.lost_result_attempt_id is not None
        assert proxy.duplicate_diagnostic_batches >= 1
        assert proxy.duplicate_diagnostic_stored == 0

        duplicate_attempt_workflow, duplicate_attempt_step = _attempt_workflow_identity(
            secret_dsn, proxy.lost_result_attempt_id
        )

        async def verify_duplicate_result_is_authoritative_once() -> None:
            from agentrix.durable import AsyncDurableClient

            async with AsyncDurableClient(
                server.base_url, operator_credential=server.operator_credential
            ) as client:
                events = await client.list_events(duplicate_attempt_workflow, limit=100)
                step_completions = [
                    event
                    for event in events
                    if event.event_type == "step.completed"
                    and event.step_id == duplicate_attempt_step
                ]
                step_results = [
                    result
                    for result in await client.list_results(
                        duplicate_attempt_workflow, limit=100
                    )
                    if result.step_id == duplicate_attempt_step
                ]
                assert len(step_completions) == 1
                assert len(step_results) == 1

        asyncio.run(verify_duplicate_result_is_authoritative_once())

        # Kill one Python process while its pure handler is running; the other
        # Python worker must reclaim the attempt under a higher fencing token.
        crash_workflow_id, crash_step_id = asyncio.run(
            _submit_crash_recovery_workflow(server, "python.agent.recover_after_crash")
        )
        from agentrix.durable import AsyncDurableClient

        async def crash_owner() -> tuple[object, int]:
            async with AsyncDurableClient(
                server.base_url, operator_credential=server.operator_credential
            ) as client:
                attempts = await client.list_attempts(crash_workflow_id, crash_step_id)
                assert len(attempts) == 1
                return attempts[0], int(attempts[0].attempt_number)

        crashed_attempt, _ = asyncio.run(crash_owner())
        crashed_worker_id = UUID(str(crashed_attempt.worker_id))
        crashed_index = python_ids.index(crashed_worker_id)
        crashed_process = worker_processes[crashed_index + 1]
        crashed_generation = _database_worker_generations(
            secret_dsn, {crashed_worker_id}
        )[str(crashed_worker_id)]
        crashed_process.kill()
        crashed_process.wait(timeout=5)
        process_history.append(
            {
                "role": "python-worker-crashed",
                "worker_id": str(crashed_worker_id),
                "pid": crashed_process.pid,
            }
        )
        worker_log_handles[crashed_index + 1].close()

        async def wait_for_crashed_registration_expiry() -> None:
            from agentrix.durable import AsyncDurableClient

            async with AsyncDurableClient(
                server.base_url,
                worker_auth_token=token,
                operator_credential=server.operator_credential,
            ) as client:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    registration = await client.get_worker(crashed_worker_id)
                    if registration.status == "EXPIRED":
                        assert (
                            registration.registration_generation == crashed_generation
                        )
                        return
                    await asyncio.sleep(0.1)
                raise AssertionError("killed Python worker registration did not expire")

        asyncio.run(wait_for_crashed_registration_expiry())
        asyncio.run(_verify_crash_recovery(server, crash_workflow_id, crash_step_id))
        recovered_attempts = asyncio.run(
            _read_attempts(server, crash_workflow_id, crash_step_id)
        )
        assert len(recovered_attempts) == 2
        assert recovered_attempts[1].worker_id != crashed_worker_id
        assert recovered_attempts[1].fencing_token > recovered_attempts[0].fencing_token
        assert recovered_attempts[0].lease_lost_at is not None

        replacement = restart_python_worker(crashed_index)
        worker_processes[crashed_index + 1] = replacement
        _wait_for_remote_workers(
            server.base_url,
            token,
            worker_processes,
            expected_worker_ids={rust_id, *python_ids},
            log_paths=worker_logs,
        )
        emit_worker_process_state("after_python_crash_recovery")
        stale_result = httpx.post(
            f"{server.base_url}/v1/workers/{crashed_worker_id}/tasks/"
            f"{recovered_attempts[0].id}/result",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "protocol_version": "worker-protocol/v1",
                "registration_generation": crashed_generation,
                "attempt_id": str(recovered_attempts[0].id),
                "fencing_token": recovered_attempts[0].fencing_token,
                "outcome": {
                    "outcome": "succeeded",
                    "output": {"attempt": 1, "input": {"wait_for_recovery": True}},
                },
            },
            timeout=5,
            trust_env=False,
        )
        assert stale_result.status_code == 409
        crash_timeline = asyncio.run(_workflow_timeline(server, crash_workflow_id))
        assert any(entry.source == "attempt_record" for entry in crash_timeline.entries)
        persisted_events_before_restart = [
            (entry.sequence, entry.event_type, entry.occurred_at)
            for entry in crash_timeline.entries
            if entry.source == "workflow_event"
        ]
        assert persisted_events_before_restart
        assert all(event[2] is not None for event in persisted_events_before_restart)

        # Worker B's unreachable exporter must not block heartbeats, lease renewal,
        # or bounded result submission.
        async def exercise_unreachable_collector() -> UUID:
            async with AsyncDurableClient(
                server.base_url,
                worker_auth_token=token,
                operator_credential=server.operator_credential,
            ) as client:
                workflow = await client.create_workflow(
                    name="m45-unreachable-otlp",
                    steps=[
                        DurableStepInput(
                            name="collector-unavailable",
                            handler_id="python.agent.otlp_delay",
                            input={"duration_ms": 5_000},
                            retry_policy=DurableRetryPolicy(
                                handler_safety=HandlerRetrySafety.PURE
                            ),
                        )
                    ],
                )
                step = (await client.list_steps(workflow.id))[0]
                deadline = time.monotonic() + 25
                heartbeat_sequence_at_handler_start: int | None = None
                while time.monotonic() < deadline:
                    current_worker = await client.get_worker(python_ids[1])
                    current_attempts = await client.list_attempts(workflow.id, step.id)
                    if (
                        current_attempts
                        and current_attempts[0].handler_started_at is not None
                        and heartbeat_sequence_at_handler_start is None
                    ):
                        heartbeat_sequence_at_handler_start = (
                            current_worker.heartbeat_sequence
                        )
                    state = await client.get_workflow(workflow.id)
                    if state.status is WorkflowStatus.COMPLETED:
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError(
                        "workflow did not complete with the OTLP collector unavailable"
                    )
                attempts = await client.list_attempts(workflow.id, step.id)
                assert heartbeat_sequence_at_handler_start is not None
                assert (
                    await client.get_worker(python_ids[1])
                ).heartbeat_sequence > heartbeat_sequence_at_handler_start, (
                    "worker heartbeats stopped during export failure"
                )
                assert len(attempts) == 1
                assert attempts[0].status is AttemptStatus.SUCCEEDED
                assert attempts[0].worker_id == python_ids[1]
                assert attempts[0].heartbeat_at > attempts[0].started_at
                return workflow.id

        unreachable_otlp_id = asyncio.run(exercise_unreachable_collector())
        emit_worker_process_state("after_unreachable_otlp_workflow")

        _exercise_retention(
            secret_dsn,
            mixed_id=mixed_id,
            rag_id=rag_id,
        )
        diagnostics_before_coordinator_restart = _diagnostic_row_count(secret_dsn)

        # Restart the coordinator without stopping either Python worker.
        emit_worker_process_state("before_coordinator_restart")
        before_restart = _active_worker_generations(server.base_url, token)
        assert set(before_restart) >= {str(worker_id) for worker_id in python_ids}
        coordinator_before_restart_pid = (
            server.process.pid if server.process is not None else None
        )
        server.stop()
        emit_worker_process_state("after_coordinator_stop")
        server.start(
            migration_mode="verify",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=handler_ids,
            extra_environment={
                "AGENTRIX_DIAGNOSTIC_RETENTION_DAYS": "30",
                "AGENTRIX_DIAGNOSTIC_RETENTION_INTERVAL_SECS": "10",
                "AGENTRIX_DIAGNOSTIC_RETENTION_BATCH_SIZE": "500",
                "AGENTRIX_OTEL_EXPORTER": "otlp",
                "AGENTRIX_OTEL_ENDPOINT": receiver.http_endpoint,
                "AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS": "1",
                "AGENTRIX_OTEL_MAX_QUEUE_SIZE": "64",
                "AGENTRIX_OTEL_MAX_BATCH_SIZE": "16",
            },
        )
        assert server.process is not None
        coordinator_pids.append(server.process.pid)
        emit_worker_process_state("after_coordinator_start")
        process_history.append(
            {
                "role": "coordinator-restart",
                "pid": server.process.pid,
                "priority_class": server.priority_class,
            }
        )
        _wait_for_remote_workers(
            server.base_url,
            token,
            worker_processes,
            expected_worker_ids={rust_id, *python_ids},
            log_paths=worker_logs,
        )
        emit_worker_process_state("after_worker_reconnection")
        after_restart = _active_worker_generations(server.base_url, token)
        assert all(
            after_restart[str(worker_id)] >= before_restart[str(worker_id)]
            for worker_id in python_ids
        ), "coordinator restart must not regress a worker registration generation"
        print(
            "M46_LIVENESS_COORDINATOR_RESTART="
            + json.dumps(
                {
                    "run_id": str(liveness_run_id),
                    "previous_pid": coordinator_before_restart_pid,
                    "current_pid": server.process.pid,
                    "workers_before_generations": before_restart,
                    "workers_after_generations": after_restart,
                    "worker_snapshots": _active_worker_snapshots(
                        server.base_url, token, {rust_id, *python_ids}
                    ),
                },
                sort_keys=True,
            )
        )
        assert (
            _diagnostic_row_count(secret_dsn) >= diagnostics_before_coordinator_restart
        )
        asyncio.run(
            _verify_python_worker_after_coordinator_restart(
                server, "python.agent.recover_after_crash"
            )
        )
        emit_worker_process_state("after_coordinator_restart_recovery")
        crash_timeline_after_restart = asyncio.run(
            _workflow_timeline(server, crash_workflow_id)
        )
        persisted_events_after_restart = [
            (entry.sequence, entry.event_type, entry.occurred_at)
            for entry in crash_timeline_after_restart.entries
            if entry.source == "workflow_event"
        ]
        assert persisted_events_after_restart == persisted_events_before_restart
        assert all(
            entry.occurred_at is None
            for entry in crash_timeline_after_restart.entries
            if entry.source == "diagnostic_span"
        )

        with psycopg.connect(secret_dsn) as connection:
            diagnostics = connection.execute(
                "SELECT row_to_json(spans)::text FROM workflow_diagnostic_spans spans"
            ).fetchall()
        assert all(secret_marker not in row[0] for row in diagnostics)
        timeline = _run_durable_cli(
            server.base_url,
            "timeline",
            str(rag_id),
            "--json",
            operator_credential=server.operator_credential,
        )
        trace = _run_durable_cli(
            server.base_url,
            "trace",
            str(rag_id),
            "--json",
            operator_credential=server.operator_credential,
        )
        assert secret_marker not in timeline
        assert secret_marker not in trace
        for log_path in [*worker_logs, server.log_path]:
            log = log_path.read_text(encoding="utf-8", errors="replace")
            assert token not in log
            assert secret_marker not in log

        assert server.process is not None and server.process.poll() is None
        exited_workers = [
            {
                "worker_id": str(worker_id),
                "pid": process.pid,
                "returncode": process.poll(),
                "sanitized_log_tail": worker_logs[index]
                .read_text(encoding="utf-8", errors="replace")
                .splitlines()[-20:],
            }
            for index, (worker_id, process) in enumerate(
                zip((rust_id, *python_ids), worker_processes, strict=True)
            )
            if process.poll() is not None
        ]
        worker_registration_snapshot = _active_worker_snapshots(
            server.base_url, token, {rust_id, *python_ids}
        )
        assert not exited_workers, (
            f"workers exited unexpectedly: {exited_workers}; "
            f"process history: {process_history}; "
            f"worker registrations: {worker_registration_snapshot}"
        )
        if M46_TEST_PROXY_DELAY_MS > 0:
            assert proxy.delayed_task_request_count > 0, (
                "configured task-request delay was never injected by the proxy"
            )
        print(
            "M46_LIVENESS_COMPLETE="
            + json.dumps(
                {
                    "run_id": str(liveness_run_id),
                    "status": "passed",
                    "priority_class": M46_TEST_PRIORITY_CLASS,
                    "python_task_proxy_delay_ms": proxy.task_request_delay_ms,
                    "delayed_task_request_count": proxy.delayed_task_request_count,
                    "coordinator_pids": coordinator_pids,
                    "processes": process_history,
                    "workflow_ids": [
                        str(workflow_id)
                        for workflow_id in (
                            mixed_id,
                            rag_id,
                            concurrent_id,
                            concurrent_peer_id,
                            cancelled_id,
                            crash_workflow_id,
                            unreachable_otlp_id,
                        )
                    ],
                    "workers": _active_worker_snapshots(
                        server.base_url, token, {rust_id, *python_ids}
                    ),
                    "attempts": _database_attempt_snapshots(
                        secret_dsn,
                        [
                            mixed_id,
                            rag_id,
                            concurrent_id,
                            concurrent_peer_id,
                            cancelled_id,
                            crash_workflow_id,
                            unreachable_otlp_id,
                        ],
                    ),
                },
                sort_keys=True,
            )
        )
        for worker in worker_processes:
            if worker.poll() is None:
                worker.terminate()
            worker.wait(timeout=8)
        worker_processes.clear()
        for handle in worker_log_handles:
            handle.close()
        worker_log_handles.clear()
        server.stop()
        exporter_deadline = time.monotonic() + 8
        while time.monotonic() < exporter_deadline:
            if receiver.snapshot()["spans"] > 0:
                break
            time.sleep(0.05)
        receiver_metrics = receiver.snapshot()
        assert receiver_metrics["spans"] > 0
        assert receiver_metrics["sensitive_payload_hits"] == 0
        del mixed_id, concurrent_id, concurrent_peer_id, cancelled_id
    finally:
        try:
            for worker in worker_processes:
                if worker.poll() is None:
                    worker.terminate()
                try:
                    worker.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait(timeout=5)
            for handle in worker_log_handles:
                handle.close()
        finally:
            try:
                proxy.stop()
            finally:
                try:
                    server.stop()
                finally:
                    try:
                        receiver.stop()
                    finally:
                        with psycopg.connect(DATABASE_URL) as connection:
                            connection.execute(
                                f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'
                            )


@pytest.mark.skipif(
    DATABASE_URL is None and not M45_ACCEPTANCE_REQUIRED,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_m45_otlp_failure_isolation(tmp_path: Path) -> None:
    """Verify an unreachable OTLP endpoint cannot hold durable worker progress."""
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    psycopg = pytest.importorskip("psycopg")

    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        AttemptStatus,
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    schema_name = f"agentrix_test_m45_otlp_{uuid4().hex}"
    isolated_database_url = _schema_database_url(DATABASE_URL, schema_name)
    token = "m45-otlp-failure-worker-token-with-more-than-32-bytes"
    worker_id = uuid4()
    collector_endpoint = f"http://127.0.0.1:{_free_port()}"
    server = _CoordinatorProcess(
        _otel_coordinator_binary(),
        isolated_database_url,
        tmp_path / "m45-otlp-failure-coordinator.log",
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log: _SanitizedProcessLog | None = None

    with psycopg.connect(DATABASE_URL) as connection:
        connection.execute(f'CREATE SCHEMA "{schema_name}"')
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist="python.agent.otlp_delay",
            extra_environment={
                "AGENTRIX_OTEL_EXPORTER": "otlp",
                "AGENTRIX_OTEL_ENDPOINT": collector_endpoint,
                "AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS": "1",
                "AGENTRIX_OTEL_MAX_QUEUE_SIZE": "64",
                "AGENTRIX_OTEL_MAX_BATCH_SIZE": "16",
            },
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        assert executable.is_file(), "installed Agentrix console script is required"
        worker_log_path = tmp_path / "m45-otlp-failure-python-worker.log"
        worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.observability_worker:build_observability_worker_b",
            ],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "1",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "30",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
                "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
                "AGENTRIX_OTEL_EXPORTER": "otlp",
                "AGENTRIX_OTEL_ENDPOINT": collector_endpoint,
                "AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS": "1",
                "AGENTRIX_OTEL_MAX_QUEUE_SIZE": "64",
                "AGENTRIX_OTEL_MAX_BATCH_SIZE": "16",
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        assert worker.stdout is not None
        worker_log = _SanitizedProcessLog(
            worker.stdout,
            worker_log_path,
            secrets=(DATABASE_URL, isolated_database_url, token),
        )
        _wait_for_remote_workers(
            server.base_url,
            token,
            [worker],
            expected_worker_ids={worker_id},
            log_paths=[worker_log_path],
        )

        async def run_durable_workflow() -> tuple[float, UUID, UUID]:
            async with AsyncDurableClient(
                server.base_url,
                worker_auth_token=token,
                operator_credential=server.operator_credential,
            ) as client:
                workflow = await client.create_workflow(
                    name="m45-otlp-failure-isolation",
                    steps=[
                        DurableStepInput(
                            name="work-through-export-failure",
                            handler_id="python.agent.otlp_delay",
                            input={"duration_ms": 5_000},
                            retry_policy=DurableRetryPolicy(
                                handler_safety=HandlerRetrySafety.PURE
                            ),
                        )
                    ],
                )
                step = (await client.list_steps(workflow.id))[0]
                started = time.monotonic()
                heartbeat_sequence_at_handler_start: int | None = None
                deadline = started + 25
                while time.monotonic() < deadline:
                    current_worker = await client.get_worker(worker_id)
                    current_attempts = await client.list_attempts(workflow.id, step.id)
                    if (
                        current_attempts
                        and current_attempts[0].handler_started_at is not None
                        and heartbeat_sequence_at_handler_start is None
                    ):
                        heartbeat_sequence_at_handler_start = (
                            current_worker.heartbeat_sequence
                        )
                    status = await client.get_workflow(workflow.id)
                    if status.status is WorkflowStatus.COMPLETED:
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError(
                        "durable workflow did not complete with the OTLP "
                        "collector unavailable"
                    )
                elapsed = time.monotonic() - started
                attempts = await client.list_attempts(workflow.id, step.id)
                results = await client.list_results(workflow.id)
                events = await client.list_events(workflow.id, limit=100)
                assert heartbeat_sequence_at_handler_start is not None
                assert (
                    await client.get_worker(worker_id)
                ).heartbeat_sequence > heartbeat_sequence_at_handler_start, (
                    "worker heartbeats stopped during export failure"
                )
                assert len(attempts) == 1
                assert attempts[0].status is AttemptStatus.SUCCEEDED
                assert attempts[0].worker_id == worker_id
                assert attempts[0].heartbeat_at > attempts[0].started_at
                assert len(results) == 1
                assert (
                    sum(event.event_type == "step.completed" for event in events) == 1
                )
                assert elapsed < 20, "export failure delayed durable result submission"
                return elapsed, workflow.id, step.id

        elapsed, workflow_id, step_id = asyncio.run(run_durable_workflow())
        assert elapsed < 20
        assert worker.poll() is None
        assert server.process is not None and server.process.poll() is None

        shutdown_started = time.perf_counter()
        worker.terminate()
        try:
            worker.wait(timeout=5)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait(timeout=2)
            raise AssertionError(
                "Python worker shutdown exceeded five seconds during OTLP outage"
            ) from None
        shutdown_ms = (time.perf_counter() - shutdown_started) * 1000
        print(f"M46_OTLP_WORKER_OUTAGE_SHUTDOWN_MS={shutdown_ms:.3f}")
        assert shutdown_ms < 3500
        # subprocess.terminate() is TerminateProcess on Windows, which cannot
        # deliver SIGTERM to let the Python worker's handler exit with status 0.
        if os.name != "nt":
            assert worker.returncode == 0

        async def confirm_shutdown_did_not_change_execution_state() -> None:
            async with AsyncDurableClient(
                server.base_url,
                worker_auth_token=token,
                operator_credential=server.operator_credential,
            ) as client:
                workflow = await client.get_workflow(workflow_id)
                attempts = await client.list_attempts(workflow_id, step_id)
                results = await client.list_results(workflow_id)
                events = await client.list_events(workflow_id, limit=100)
                assert workflow.status is WorkflowStatus.COMPLETED
                assert len(attempts) == 1
                assert attempts[0].status is AttemptStatus.SUCCEEDED
                assert len(results) == 1
                assert (
                    sum(event.event_type == "step.completed" for event in events) == 1
                )

        asyncio.run(confirm_shutdown_did_not_change_execution_state())
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        if worker_log is not None:
            worker_log.close()
        server.stop()
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')


async def _exercise_remote_python_handler(server: _CoordinatorProcess) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.create_workflow(
            name="python-worker-echo",
            input={"origin": "python-worker"},
            steps=[
                DurableStepInput(
                    name="echo",
                    handler_id="python.agent.echo",
                    input={"message": "from Python process"},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                )
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=20, poll_interval=0.05
        )
        assert completed.status is WorkflowStatus.COMPLETED
        steps = await client.list_steps(workflow.id, limit=10)
        results = await client.list_results(workflow.id, limit=10)
        events = await client.list_events(workflow.id, limit=100)
        assert steps[0].handler_id == "python.agent.echo"
        assert results[0].output == {"echo": {"message": "from Python process"}}
        assert [event.event_type for event in events].count("step.completed") == 1
        attempts = await client.list_attempts(workflow.id, steps[0].id)
        assert len(attempts) == 1
        assert attempts[0].status.value == "SUCCEEDED"


async def _exercise_managed_langgraph_rag(server: _CoordinatorProcess) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.create_workflow(
            name="managed-langgraph-rag",
            input={"query": "Can an unopened item be refunded?"},
            steps=[
                DurableStepInput(
                    name="retrieve-and-answer",
                    handler_id="python.langgraph.support-policy-rag",
                    input={
                        "query": "Can an unopened item be refunded?",
                        "expected_policy_version": "v2",
                    },
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                )
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=30, poll_interval=0.1
        )
        assert completed.status is WorkflowStatus.COMPLETED
        steps = await client.list_steps(workflow.id, limit=10)
        results = await client.list_results(workflow.id, limit=10)
        attempts = await client.list_attempts(workflow.id, steps[0].id)
        assert results[0].output["decision"] == "answered"
        assert results[0].output["citation_valid"] is True
        assert results[0].output["retrieved_document_ids"] == [
            "refund-policy-current-v2"
        ]
        assert len(attempts) == 1
        assert attempts[0].status.value == "SUCCEEDED"

        trace = await client.get_workflow_trace(workflow.id, limit=100)
        deadline = time.monotonic() + 5
        while not trace.spans and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
            trace = await client.get_workflow_trace(workflow.id, limit=100)
        assert trace.status == "complete"
        assert trace.trace_id == workflow.id.hex
        operations = {span.operation for span in trace.spans}
        assert {"attempt", "graph", "graph_node", "model", "retrieval"} <= operations
        attempt_span = next(span for span in trace.spans if span.operation == "attempt")
        assert attempt_span.attempt_id == attempts[0].id
        assert attempt_span.worker_id == attempts[0].worker_id
        assert attempt_span.span_id == attempts[0].id.hex[:16]
        graph_spans = [span for span in trace.spans if span.operation == "graph"]
        assert any(span.parent_span_id == attempt_span.span_id for span in graph_spans)
        node_span_ids = {
            span.span_id for span in trace.spans if span.operation == "graph_node"
        }
        assert node_span_ids
        recorded_span_ids = {span.span_id for span in trace.spans}
        assert all(
            span.parent_span_id in recorded_span_ids
            for span in trace.spans
            if span.operation == "graph_node"
        )
        assert all(
            span.parent_span_id is not None
            for span in trace.spans
            if span.operation in {"model", "retrieval"}
        )

        timeline_payload = json.loads(
            _run_durable_cli(
                server.base_url,
                "timeline",
                str(workflow.id),
                "--json",
                operator_credential=server.operator_credential,
            )
        )
        assert timeline_payload["trace_id"] == workflow.id.hex
        trace_payload = json.loads(
            _run_durable_cli(
                server.base_url,
                "trace",
                str(workflow.id),
                "--json",
                operator_credential=server.operator_credential,
            )
        )
        assert {span["operation"] for span in trace_payload["spans"]} >= {
            "attempt",
            "graph",
            "graph_node",
            "model",
            "retrieval",
        }
        metrics_payload = json.loads(
            _run_durable_cli(
                server.base_url,
                "metrics",
                str(workflow.id),
                "--json",
                operator_credential=server.operator_credential,
            )
        )
        assert metrics_payload["metrics"]["model_count"] == 1
        explanation_payload = json.loads(
            _run_durable_cli(
                server.base_url,
                "explain",
                str(workflow.id),
                "--json",
                operator_credential=server.operator_credential,
            )
        )
        assert explanation_payload["reason_code"] == "workflow_completed"


async def _exercise_acceptance(server: _CoordinatorProcess) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.errors import CoordinatorApiError
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        DurableStepResolution,
        ErrorCategory,
        ExternalOperationStatus,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.create_workflow(
            name="python-rust-three-step",
            input={"origin": "python-sdk"},
            steps=[
                DurableStepInput(
                    name=name,
                    handler_id="json.identity",
                    input={"step": name, "value": index},
                )
                for index, name in enumerate(("prepare", "process", "finish"), start=1)
            ],
        )
        assert workflow.status is WorkflowStatus.PENDING
        assert isinstance(workflow.id, UUID)
        completed = await client.wait_for_workflow(
            workflow.id, timeout=20, poll_interval=0.05
        )
        assert completed.status is WorkflowStatus.COMPLETED

        steps = await client.list_steps(workflow.id, limit=10)
        results = await client.list_results(workflow.id, limit=10)
        events = await client.list_events(workflow.id, limit=100)
        assert [step.ordinal for step in steps] == [0, 1, 2]
        assert all(step.status.value == "COMPLETED" for step in steps)
        assert [item.output for item in results] == [
            {"step": "prepare", "value": 1},
            {"step": "process", "value": 2},
            {"step": "finish", "value": 3},
        ]
        assert all(item.has_output for item in results)
        assert [event.sequence for event in events] == sorted(
            event.sequence for event in events
        )
        completed_step_ids = [
            event.step_id for event in events if event.event_type == "step.completed"
        ]
        assert completed_step_ids == [step.id for step in steps]
        assert steps[0].retry_policy.max_attempts == 3
        for step in steps:
            attempts = await client.list_attempts(workflow.id, step.id)
            assert len(attempts) == 1
            assert attempts[0].status.value == "SUCCEEDED"

        server.completed_workflow_id = workflow.id

        workflow_file = Path.cwd() / "examples" / "durable" / "identity-workflow.json"
        cli_submission = _run_durable_cli(
            server.base_url,
            "submit",
            str(workflow_file),
            "--json",
            operator_credential=server.operator_credential,
        )
        cli_workflow_id = UUID(json.loads(cli_submission)["id"])
        cli_completed = await client.wait_for_workflow(
            cli_workflow_id, timeout=20, poll_interval=0.05
        )
        assert cli_completed.status is WorkflowStatus.COMPLETED
        cli_status = json.loads(
            _run_durable_cli(
                server.base_url,
                "status",
                str(cli_workflow_id),
                "--json",
                operator_credential=server.operator_credential,
            )
        )
        assert cli_status["status"] == "COMPLETED"
        cli_results = json.loads(
            _run_durable_cli(
                server.base_url,
                "results",
                str(cli_workflow_id),
                "--json",
                operator_credential=server.operator_credential,
            )
        )
        assert cli_results[0]["output"] == {"value": 42}

        with pytest.raises(CoordinatorApiError) as unknown_handler:
            await client.create_workflow(
                name="unknown-handler",
                steps=[DurableStepInput(name="unknown", handler_id="python.callable")],
            )
        assert unknown_handler.value.status_code == 400
        assert unknown_handler.value.code == "invalid_workflow"
        assert "python.callable" not in str(unknown_handler.value)
        with pytest.raises(CoordinatorApiError) as missing_workflow:
            await client.get_workflow(uuid4())
        assert missing_workflow.value.status_code == 404
        assert missing_workflow.value.code == "not_found"

        ambiguous = await client.create_workflow(
            name="ambiguous-external-operation",
            steps=[
                DurableStepInput(
                    name="effect",
                    handler_id="test.ambiguous",
                    input={},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.NON_REPEATABLE,
                        retryable_error_categories=[ErrorCategory.UNAVAILABLE],
                    ),
                )
            ],
        )
        blocked = await client.wait_for_workflow(
            ambiguous.id, timeout=20, poll_interval=0.05
        )
        assert blocked.status is WorkflowStatus.NEEDS_ATTENTION
        ambiguous_step = (await client.list_steps(ambiguous.id))[0]
        operation = await client.get_external_operation(ambiguous.id, ambiguous_step.id)
        assert operation.status.value == "UNKNOWN"
        ambiguous_attempts = await client.list_attempts(ambiguous.id, ambiguous_step.id)
        assert ambiguous_attempts[0].outcome_category.value == "AMBIGUOUS"
        ambiguous_events = await client.list_events(ambiguous.id)
        event_sequence = {
            event.event_type: event.sequence for event in ambiguous_events
        }
        assert (
            event_sequence["external_operation.declared"]
            < event_sequence["step.outcome_ambiguous"]
            < event_sequence["workflow.needs_attention"]
        )
        evidence = {"verification": "disposable test fixture"}
        resolution = DurableStepResolution(
            expected_version=operation.version,
            status=ExternalOperationStatus.CONFIRMED_APPLIED,
            result={"operation_ref": "fixture-confirmed"},
            evidence=evidence,
        )
        stale_resolution = resolution.model_copy(
            update={"expected_version": operation.version + 1}
        )
        with pytest.raises(CoordinatorApiError) as stale_version:
            await client.resolve_external_operation(
                ambiguous.id, ambiguous_step.id, stale_resolution
            )
        assert stale_version.value.status_code == 409
        assert stale_version.value.code == "version_conflict"
        assert (
            await client.get_external_operation(ambiguous.id, ambiguous_step.id)
        ).status.value == "UNKNOWN"
        resolved_step = await client.resolve_external_operation(
            ambiguous.id, ambiguous_step.id, resolution
        )
        assert resolved_step.status.value == "COMPLETED"
        assert (
            await client.get_workflow(ambiguous.id)
        ).status is WorkflowStatus.COMPLETED

        cancellation = await client.create_workflow(
            name="cancel-before-next-step",
            steps=[
                DurableStepInput(
                    name="wait",
                    handler_id="test.delay",
                    input={"duration_ms": 30_000},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE,
                        retryable_error_categories=[ErrorCategory.TIMEOUT],
                    ),
                ),
                DurableStepInput(
                    name="must-not-start", handler_id="json.identity", input={}
                ),
            ],
        )
        cancel_steps = await client.list_steps(cancellation.id)
        deadline = time.monotonic() + 10
        first_attempts = []
        while time.monotonic() < deadline:
            first_attempts = await client.list_attempts(
                cancellation.id, cancel_steps[0].id
            )
            if first_attempts:
                break
            await asyncio.sleep(0.05)
        assert len(first_attempts) == 1
        cancelled = await client.cancel_workflow(cancellation.id)
        assert cancelled.status is WorkflowStatus.CANCELLED
        final_cancel_steps = await client.list_steps(cancellation.id)
        assert [step.status.value for step in final_cancel_steps] == [
            "CANCELLED",
            "CANCELLED",
        ]
        assert await client.list_attempts(cancellation.id, cancel_steps[1].id) == []


async def _verify_state_after_restart(server: _CoordinatorProcess) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import WorkflowStatus

    workflow_id = getattr(server, "completed_workflow_id", None)
    assert isinstance(workflow_id, UUID)
    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.get_workflow(workflow_id)
        assert workflow.status is WorkflowStatus.COMPLETED
        results = await client.list_results(workflow_id)
        assert len(results) == 3
        assert results[0].output == {"step": "prepare", "value": 1}


def _coordinator_binary() -> Path:
    configured = os.environ.get("AGENTRIX_COORDINATOR_BINARY")
    if configured:
        binary = Path(configured)
    else:
        name = "agentrix-coordinator.exe" if os.name == "nt" else "agentrix-coordinator"
        binary = Path("target") / "debug" / name
    if not binary.is_file():
        raise AssertionError(
            "build the coordinator with `cargo build --locked -p "
            "agentrix-coordinator --features test-support` before this test"
        )
    return binary.resolve()


def _worker_binary() -> Path:
    configured = os.environ.get("AGENTRIX_WORKER_BINARY")
    if configured:
        binary = Path(configured)
    else:
        name = "agentrix-worker.exe" if os.name == "nt" else "agentrix-worker"
        binary = Path("target") / "debug" / name
    if not binary.is_file():
        raise AssertionError(
            "build the worker with `cargo build --locked --workspace` first"
        )
    return binary.resolve()


def _otel_coordinator_binary() -> Path:
    name = "agentrix-coordinator.exe" if os.name == "nt" else "agentrix-coordinator"
    binary = Path("target") / "observability-otel" / "debug" / name
    if not binary.is_file():
        raise AssertionError(
            "build the coordinator with `CARGO_TARGET_DIR=target/observability-otel "
            "cargo build --locked -p agentrix-coordinator --features "
            "test-support,otel` before this test"
        )
    return binary.resolve()


def _otel_worker_binary() -> Path:
    name = "agentrix-worker.exe" if os.name == "nt" else "agentrix-worker"
    binary = Path("target") / "observability-otel" / "debug" / name
    if not binary.is_file():
        raise AssertionError(
            "build the worker with `CARGO_TARGET_DIR=target/observability-otel "
            "cargo build --locked -p agentrix-worker --features otel` before this test"
        )
    return binary.resolve()


def _wait_for_remote_workers(
    base_url: str,
    token: str,
    workers: list[subprocess.Popen[bytes]],
    *,
    expected_worker_ids: set[UUID],
    log_paths: list[Path] | None = None,
) -> None:
    import httpx

    if not expected_worker_ids or len(expected_worker_ids) != len(workers):
        raise AssertionError("expected worker IDs must match the launched processes")
    expected_ids = {str(worker_id) for worker_id in expected_worker_ids}
    deadline = time.monotonic() + 20
    last_worker_summary = "not received"
    while time.monotonic() < deadline:
        if any(worker.poll() is not None for worker in workers):
            exited = [
                {"pid": worker.pid, "returncode": worker.returncode}
                for worker in workers
                if worker.poll() is not None
            ]
            logs = [
                path.read_text(encoding="utf-8", errors="replace")
                for path in log_paths or []
            ]
            raise AssertionError(
                f"remote worker process exited before registration: {exited}; "
                f"worker logs: {logs}"
            )
        active_ids: set[str] = set()
        offset = 0
        while True:
            response = httpx.get(
                f"{base_url}/v1/workers?limit=20&offset={offset}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=1,
                trust_env=False,
            )
            if response.status_code != 200:
                last_worker_summary = f"HTTP {response.status_code} at offset {offset}"
                break
            items = response.json()["items"]
            active_ids.update(
                item["worker_id"]
                for item in items
                if item["status"] == "ACTIVE"
                and item["available"]
                and item["worker_id"] in expected_ids
            )
            last_worker_summary = (
                f"{len(active_ids)}/{len(expected_ids)} expected workers active "
                "and available across "
                f"{offset // 20 + 1} pages"
            )
            if expected_ids.issubset(active_ids):
                return
            if len(items) < 20:
                break
            offset += len(items)
        time.sleep(0.05)
    raise AssertionError(
        "remote workers failed to register and become active; "
        f"last coordinator summary: {last_worker_summary}"
    )


async def _exercise_remote_python_client(server: _CoordinatorProcess) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import DurableStepInput, WorkflowStatus

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.create_workflow(
            name="python-to-remote-rust-three-step",
            input={"origin": "python-sdk"},
            steps=[
                DurableStepInput(
                    name=name,
                    handler_id="json.identity",
                    input={"step": name, "value": index},
                )
                for index, name in enumerate(("prepare", "process", "finish"), start=1)
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=20, poll_interval=0.05
        )
        assert completed.status is WorkflowStatus.COMPLETED
        steps = await client.list_steps(workflow.id, limit=10)
        results = await client.list_results(workflow.id, limit=10)
        events = await client.list_events(workflow.id, limit=100)
        assert [step.ordinal for step in steps] == [0, 1, 2]
        assert [result.output for result in results] == [
            {"step": "prepare", "value": 1},
            {"step": "process", "value": 2},
            {"step": "finish", "value": 3},
        ]
        assert [
            event.step_id for event in events if event.event_type == "step.completed"
        ] == [step.id for step in steps]
        for step in steps:
            attempts = await client.list_attempts(workflow.id, step.id)
            assert len(attempts) == 1
            assert attempts[0].status.value == "SUCCEEDED"
            assert attempts[0].worker_id is not None


async def _submit_crash_recovery_workflow(
    server: _CoordinatorProcess, handler_id: str
) -> tuple[UUID, UUID]:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
    )

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.create_workflow(
            name="python-worker-crash-recovery",
            steps=[
                DurableStepInput(
                    name="crash-on-first-attempt",
                    handler_id=handler_id,
                    input={"wait_for_recovery": True},
                    retry_policy=DurableRetryPolicy(
                        max_attempts=3,
                        handler_safety=HandlerRetrySafety.PURE,
                    ),
                )
            ],
        )
        step = (await client.list_steps(workflow.id))[0]
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            attempts = await client.list_attempts(workflow.id, step.id)
            if attempts and attempts[0].handler_started_at is not None:
                return workflow.id, step.id
            await asyncio.sleep(0.05)
        raise AssertionError("Python handler did not begin before crash injection")


async def _verify_crash_recovery(
    server: _CoordinatorProcess, workflow_id: UUID, step_id: UUID
) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import AttemptStatus, WorkflowStatus

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.wait_for_workflow(
            workflow_id, timeout=40, poll_interval=0.1
        )
        assert workflow.status is WorkflowStatus.COMPLETED
        attempts = await client.list_attempts(workflow_id, step_id)
        assert len(attempts) == 2
        assert attempts[0].status is AttemptStatus.ABANDONED
        assert attempts[1].status is AttemptStatus.SUCCEEDED
        assert attempts[1].fencing_token > attempts[0].fencing_token
        result = (await client.list_results(workflow_id))[0]
        assert result.output == {
            "attempt": 2,
            "input": {"wait_for_recovery": True},
        }


async def _verify_python_worker_after_coordinator_restart(
    server: _CoordinatorProcess, handler_id: str
) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.create_workflow(
            name="python-worker-after-coordinator-restart",
            steps=[
                DurableStepInput(
                    name="continues-after-restart",
                    handler_id=handler_id,
                    input={"complete_after_restart": True},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                )
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=20, poll_interval=0.1
        )
        assert completed.status is WorkflowStatus.COMPLETED
        result = (await client.list_results(workflow.id))[0]
        assert result.output == {
            "attempt": 1,
            "input": {"complete_after_restart": True},
        }


async def _submit_cancellable_graph_workflow(
    server: _CoordinatorProcess,
) -> tuple[UUID, UUID, UUID]:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
    )

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.create_workflow(
            name="cancel-running-langgraph-worker",
            steps=[
                DurableStepInput(
                    name="waiting-graph",
                    handler_id="python.agent.langgraph_cancel",
                    input={"value": 42},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                ),
                DurableStepInput(
                    name="must-not-run",
                    handler_id="python.agent.echo",
                    input={"value": "not executed"},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                ),
            ],
        )
        steps = await client.list_steps(workflow.id)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            attempts = await client.list_attempts(workflow.id, steps[0].id)
            if attempts and attempts[0].handler_started_at is not None:
                return workflow.id, steps[0].id, steps[1].id
            await asyncio.sleep(0.05)
        raise AssertionError("LangGraph worker handler did not start")


async def _cancel_cancellable_graph_workflow(
    server: _CoordinatorProcess,
    workflow_id: UUID,
    first_step_id: UUID,
    next_step_id: UUID,
) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import AttemptStatus, WorkflowStatus

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        cancelled = await client.cancel_workflow(workflow_id)
        assert cancelled.status is WorkflowStatus.CANCELLED
        first_attempts = await client.list_attempts(workflow_id, first_step_id)
        assert first_attempts[0].status is AttemptStatus.CANCELLED
        assert await client.list_attempts(workflow_id, next_step_id) == []
        steps = await client.list_steps(workflow_id)
        assert all(step.status.value == "CANCELLED" for step in steps)


async def _exercise_mixed_langgraph_workflow(
    server: _CoordinatorProcess,
    *,
    rust_worker_id: UUID,
    python_worker_id: UUID,
) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.create_workflow(
            name="mixed-rust-python-langgraph",
            steps=[
                DurableStepInput(
                    name="rust",
                    handler_id="json.identity",
                    input={"origin": "rust"},
                ),
                DurableStepInput(
                    name="python",
                    handler_id="python.agent.echo",
                    input={"origin": "python"},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                ),
                DurableStepInput(
                    name="langgraph",
                    handler_id="python.agent.langgraph_echo",
                    input={"value": 73},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                ),
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=30, poll_interval=0.05
        )
        assert completed.status is WorkflowStatus.COMPLETED
        steps = await client.list_steps(workflow.id)
        results = await client.list_results(workflow.id)
        assert [step.handler_id for step in steps] == [
            "json.identity",
            "python.agent.echo",
            "python.agent.langgraph_echo",
        ]
        assert [result.output for result in results] == [
            {"origin": "rust"},
            {"echo": {"origin": "python"}},
            {"result": 73},
        ]
        for step in steps:
            attempts = await client.list_attempts(workflow.id, step.id)
            assert len(attempts) == 1
            assert attempts[0].status.value == "SUCCEEDED"
            expected_worker = (
                rust_worker_id if step.name == "rust" else python_worker_id
            )
            assert attempts[0].worker_id == expected_worker
        trace = await client.get_workflow_trace(workflow.id, limit=100)
        span_ids = {span.span_id for span in trace.spans}
        graph_spans = [span for span in trace.spans if span.operation == "graph"]
        node_spans = [span for span in trace.spans if span.operation == "graph_node"]
        assert node_spans
        assert all(span.parent_span_id in span_ids for span in node_spans)
        assert any(
            span.worker_id == python_worker_id
            for span in trace.spans
            if span.operation == "graph_node"
        )
        assert graph_spans


async def _exercise_langchain_workflow(
    server: _CoordinatorProcess, handler_id: str
) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.create_workflow(
            name="python-langchain-runnable",
            steps=[
                DurableStepInput(
                    name="runnable",
                    handler_id=handler_id,
                    input={"value": "persisted from LangChain"},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                )
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=20, poll_interval=0.05
        )
        assert completed.status is WorkflowStatus.COMPLETED
        result = (await client.list_results(workflow.id))[0]
        assert result.output == {"value": "persisted from LangChain"}
        steps = await client.list_steps(workflow.id)
        attempts = await client.list_attempts(workflow.id, steps[0].id)
        assert len(attempts) == 1
        trace = await client.get_workflow_trace(workflow.id, limit=100)
        assert trace.status == "complete"
        chain_spans = [span for span in trace.spans if span.operation == "chain"]
        assert len(chain_spans) >= 1
        assert all(span.attempt_id == attempts[0].id for span in chain_spans)
        assert all(span.worker_id == attempts[0].worker_id for span in chain_spans)
        span_ids = {span.span_id for span in trace.spans}
        assert all(span.parent_span_id in span_ids for span in chain_spans)


def _run_durable_cli(
    base_url: str,
    *arguments: str,
    operator_credential: str | None = None,
) -> str:
    name = "agentrix.exe" if os.name == "nt" else "agentrix"
    executable = Path(sys.executable).with_name(name)
    if not executable.is_file():
        raise AssertionError("the installed Agentrix console script is unavailable")
    environment = os.environ.copy()
    if operator_credential is not None:
        environment["AGENTRIX_OPERATOR_CREDENTIAL"] = operator_credential
    completed = subprocess.run(
        [str(executable), "durable", "--coordinator-url", base_url, *arguments],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        env=environment,
    )
    if completed.returncode != 0:
        combined_output = f"{completed.stdout}{completed.stderr}"
        if operator_credential is not None:
            combined_output = combined_output.replace(operator_credential, "[REDACTED]")
        raise AssertionError(
            f"durable CLI failed with exit code {completed.returncode}: "
            f"{combined_output}"
        )
    return completed.stdout


class _CoordinatorProcess:
    def __init__(self, binary: Path, database_url: str, log_path: Path) -> None:
        self.binary = binary
        self.database_url = database_url
        self.port = _free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.process: subprocess.Popen[bytes] | None = None
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.completed_workflow_id: UUID | None = None
        self.priority_class = "normal"
        self.operator_credential: str | None = None
        self._log_handle: object

    def start(
        self,
        *,
        migration_mode: str,
        execution_mode: str = "enabled",
        worker_token: str | None = None,
        python_handler_allowlist: str | None = None,
        extra_environment: dict[str, str] | None = None,
    ) -> None:
        import httpx

        if self.operator_credential is None:
            self.operator_credential = _provision_test_operator_credential(
                self.binary, self.database_url
            )

        environment = os.environ.copy()
        environment.update(
            {
                "AGENTRIX_DATABASE_URL": self.database_url,
                "AGENTRIX_PERSISTENCE_MODE": "postgres",
                "AGENTRIX_EXECUTION_MODE": execution_mode,
                "AGENTRIX_HTTP_ADDR": f"127.0.0.1:{self.port}",
                "AGENTRIX_ENVIRONMENT": "test",
                "AGENTRIX_DATABASE_MIGRATION_MODE": migration_mode,
                "AGENTRIX_WORKER_CONCURRENCY": "1",
                "AGENTRIX_WORKER_POLL_INTERVAL_MS": "50",
                "AGENTRIX_WORKFLOW_LEASE_SECS": "6",
                "AGENTRIX_WORKFLOW_HEARTBEAT_SECS": "1",
                "AGENTRIX_STEP_HANDLER_TIMEOUT_SECS": "60",
                "AGENTRIX_SHUTDOWN_TIMEOUT_SECS": "2",
                "AGENTRIX_LOG_LEVEL": "error",
                "AGENTRIX_LOG_FORMAT": "json",
            }
        )
        if worker_token is not None:
            environment.update(
                {
                    "AGENTRIX_WORKER_CONTROL_PLANE": "enabled",
                    "AGENTRIX_WORKER_AUTH_TOKEN": worker_token,
                    "AGENTRIX_WORKER_HEARTBEAT_SECS": "1",
                    "AGENTRIX_WORKER_LEASE_SECS": "4",
                    "AGENTRIX_WORKER_EXPIRATION_SCAN_SECS": "1",
                }
            )
        if python_handler_allowlist is not None:
            environment["AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST"] = (
                python_handler_allowlist
            )
        if extra_environment is not None:
            environment.update(extra_environment)
        self.process = subprocess.Popen(
            [str(self.binary)],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        self.priority_class = _apply_m46_test_priority(self.process)
        assert self.process.stdout is not None
        self._log_handle = _SanitizedProcessLog(
            self.process.stdout,
            self.log_path,
            secrets=(self.database_url, worker_token or ""),
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise AssertionError(
                    f"coordinator exited with {self.process.returncode}: {self._logs()}"
                )
            try:
                response = httpx.get(
                    f"{self.base_url}/health/ready", timeout=0.5, trust_env=False
                )
                if response.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        raise AssertionError(f"coordinator failed to become ready: {self._logs()}")

    def stop(self) -> None:
        process = self.process
        if process is None:
            return
        if process.poll() is None:
            if os.name == "nt":
                process.terminate()
            else:
                process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        self._log_handle.close()
        self.process = None

    def _logs(self) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
        except OSError:
            return "coordinator log is unavailable"


def _provision_test_operator_credential(binary: Path, database_url: str) -> str:
    """Provision a disposable local operator using the coordinator's real CLI."""
    environment = os.environ.copy()
    environment.update(
        {
            "AGENTRIX_DATABASE_URL": database_url,
            "AGENTRIX_PERSISTENCE_MODE": "postgres",
            "AGENTRIX_EXECUTION_MODE": "disabled",
            "AGENTRIX_ENVIRONMENT": "test",
            "AGENTRIX_HTTP_ADDR": "127.0.0.1:0",
            "AGENTRIX_DATABASE_MIGRATION_MODE": "apply",
            "AGENTRIX_LOG_LEVEL": "error",
            "AGENTRIX_LOG_FORMAT": "json",
        }
    )

    def run(action: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(binary), "operator-credential", action],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
            env=environment,
        )

    result = run("setup")
    if result.returncode != 0 and "already configured" in result.stderr.lower():
        result = run("rotate")
    if result.returncode != 0:
        raise AssertionError(
            "could not provision an isolated test operator credential; "
            f"coordinator CLI exited with {result.returncode} (output withheld)"
        )
    match = re.search(r"agx_op_v1_[0-9a-f]{64}", result.stdout)
    if match is None:
        raise AssertionError(
            "coordinator CLI did not return the expected test credential format"
        )
    return match.group(0)


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _schema_database_url(database_url: str, schema: str) -> str:
    parsed = urlsplit(database_url)
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key != "options"
    ]
    query.append(("options", f"-c search_path={schema}"))
    rendered_query = "&".join(
        f"{quote(key, safe='')}={quote(value, safe='')}" for key, value in query
    )
    return urlunsplit(parsed._replace(query=rendered_query))


class _SanitizedProcessLog:
    """Drain a child process pipe and redact credentials before writing logs."""

    def __init__(
        self, pipe: object, path: Path, *, secrets: tuple[str, ...] = ()
    ) -> None:
        self.pipe = pipe
        self.path = path
        self.secrets = tuple(secret for secret in secrets if secret)
        self._thread = threading.Thread(
            target=self._drain,
            name=f"sanitized-log-{path.stem}",
            daemon=True,
        )
        self._thread.start()

    def _drain(self) -> None:
        with self.path.open("ab") as output:
            while True:
                line = self.pipe.readline()  # type: ignore[attr-defined]
                if not line:
                    return
                text = line.decode("utf-8", errors="replace")
                for secret in self.secrets:
                    text = text.replace(secret, "[REDACTED]")
                text = re.sub(
                    r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*",
                    r"\1[REDACTED]",
                    text,
                )
                text = re.sub(
                    r"(?i)postgres(?:ql)?://[^\s\"']+", "[REDACTED_DSN]", text
                )
                text = re.sub(
                    r"M45_SYNTHETIC_SECRET_[A-Za-z0-9_-]+", "[REDACTED]", text
                )
                output.write(text.encode("utf-8"))
                output.flush()

    def close(self) -> None:
        self._thread.join(timeout=5)
        close = getattr(self.pipe, "close", None)
        if callable(close):
            close()


class _LostAcknowledgementProxy:
    """Forward worker HTTP with bounded M4.6 delay and acknowledgment faults."""

    def __init__(self, upstream: str, task_request_delay_ms: int = 0) -> None:
        if not 0 <= task_request_delay_ms <= 1000:
            raise ValueError("test proxy task delay must be between 0 and 1000 ms")
        self.upstream = upstream
        self.task_request_delay_ms = task_request_delay_ms
        self.delayed_task_request_count = 0
        self.port = _free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.lost_result_attempt_id: UUID | None = None
        self.lost_result_acknowledgements = 0
        self.duplicate_result_acknowledgements = 0
        self.duplicate_diagnostic_batches = 0
        self.duplicate_diagnostic_stored: int | None = None
        self._lock = threading.Lock()
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                self._forward()

            def do_POST(self) -> None:
                self._forward()

            def _forward(self) -> None:
                import httpx

                length = int(self.headers.get("content-length", "0"))
                if length > 2 * 1024 * 1024:
                    self._respond(413, b"{}")
                    return
                payload = self.rfile.read(length) if length else b""
                headers = {
                    name: self.headers[name]
                    for name in ("authorization", "content-type")
                    if self.headers.get(name) is not None
                }
                try:
                    if "/tasks/" in self.path and proxy.task_request_delay_ms > 0:
                        with proxy._lock:
                            proxy.delayed_task_request_count += 1
                        time.sleep(proxy.task_request_delay_ms / 1000)
                    response = httpx.request(
                        self.command,
                        proxy.upstream + self.path,
                        content=payload,
                        headers=headers,
                        timeout=5,
                        trust_env=False,
                    )
                    if (
                        self.path.endswith("/diagnostics")
                        and response.status_code == 200
                    ):
                        duplicate = httpx.post(
                            proxy.upstream + self.path,
                            content=payload,
                            headers=headers,
                            timeout=5,
                            trust_env=False,
                        )
                        with proxy._lock:
                            proxy.duplicate_diagnostic_batches += 1
                            try:
                                proxy.duplicate_diagnostic_stored = int(
                                    duplicate.json()["stored"]
                                )
                            except (ValueError, KeyError, TypeError):
                                proxy.duplicate_diagnostic_stored = None
                        response = duplicate
                    if self.path.endswith("/result") and response.status_code == 200:
                        with proxy._lock:
                            should_drop = proxy.lost_result_acknowledgements == 0
                            if should_drop:
                                proxy.lost_result_acknowledgements += 1
                                attempt_id = self.path.rstrip("/").split("/")[-2]
                                proxy.lost_result_attempt_id = UUID(attempt_id)
                            elif response.json().get("duplicate") is True:
                                proxy.duplicate_result_acknowledgements += 1
                        if should_drop:
                            self._respond(
                                502, b'{"error":"synthetic lost acknowledgement"}'
                            )
                            return
                    self._respond(response.status_code, response.content)
                except (httpx.HTTPError, ValueError):
                    self._respond(502, b"{}")

            def _respond(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                del format, args

        class ClientDisconnectTolerantServer(ThreadingHTTPServer):
            def handle_error(self, request, client_address) -> None:
                exception_type = sys.exc_info()[0]
                if exception_type is not None and issubclass(
                    exception_type, ConnectionError
                ):
                    return
                super().handle_error(request, client_address)

        self._server = ClientDisconnectTolerantServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="m45-worker-http-proxy",
            daemon=True,
        )
        self._started = False
        self._stopped = False

    def start(self) -> None:
        if self._started:
            return
        self._thread.start()
        self._started = True

    def stop(self) -> None:
        if self._stopped:
            return
        if self._started:
            self._server.shutdown()
        self._server.server_close()
        if self._thread.is_alive():
            self._thread.join(timeout=5)
        self._stopped = True


def _active_worker_generations(base_url: str, token: str) -> dict[str, int]:
    import httpx

    response = httpx.get(
        f"{base_url}/v1/workers?limit=100&offset=0",
        headers={"Authorization": f"Bearer {token}"},
        timeout=5,
        trust_env=False,
    )
    response.raise_for_status()
    return {
        item["worker_id"]: int(item["registration_generation"])
        for item in response.json()["items"]
        if item.get("registration_generation") is not None
    }


def _active_worker_snapshots(
    base_url: str, token: str, worker_ids: set[UUID]
) -> list[dict[str, object]]:
    import httpx

    response = httpx.get(
        f"{base_url}/v1/workers?limit=100&offset=0",
        headers={"Authorization": f"Bearer {token}"},
        timeout=5,
        trust_env=False,
    )
    response.raise_for_status()
    return [
        {
            key: item[key]
            for key in (
                "worker_id",
                "registration_generation",
                "heartbeat_sequence",
                "status",
                "registered_at",
                "last_heartbeat_at",
                "lease_expires_at",
            )
            if key in item
        }
        for item in response.json()["items"]
        if UUID(item["worker_id"]) in worker_ids
    ]


def _database_attempt_snapshots(
    database_url: str, workflow_ids: list[UUID]
) -> list[dict[str, object]]:
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT id, workflow_run_id, step_id, worker_id, "
            "worker_registration_generation, fencing_token, status, started_at, "
            "handler_started_at, heartbeat_at, lease_expires_at, lease_lost_at, "
            "completed_at FROM workflow_step_attempts "
            "WHERE workflow_run_id = ANY(%s) ORDER BY workflow_run_id, started_at",
            (workflow_ids,),
        ).fetchall()
    return [
        {
            "attempt_id": str(row[0]),
            "workflow_id": str(row[1]),
            "step_id": str(row[2]),
            "worker_id": str(row[3]),
            "registration_generation": row[4],
            "fencing_token": row[5],
            "status": row[6],
            "started_at": row[7].isoformat() if row[7] else None,
            "handler_started_at": row[8].isoformat() if row[8] else None,
            "heartbeat_at": row[9].isoformat() if row[9] else None,
            "lease_expires_at": row[10].isoformat() if row[10] else None,
            "lease_lost_at": row[11].isoformat() if row[11] else None,
            "completed_at": row[12].isoformat() if row[12] else None,
        }
        for row in rows
    ]


def _database_worker_generations(
    database_url: str, worker_ids: set[UUID]
) -> dict[str, int]:
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT worker_id::text, registration_generation "
            "FROM worker_registrations WHERE worker_id = ANY(%s)",
            (list(worker_ids),),
        ).fetchall()
    return {str(worker_id): int(generation) for worker_id, generation in rows}


def _attempt_workflow_identity(
    database_url: str, attempt_id: UUID
) -> tuple[UUID, UUID]:
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(database_url) as connection:
        workflow_id, step_id = connection.execute(
            "SELECT step.workflow_run_id, step.id "
            "FROM workflow_step_attempts AS attempt "
            "JOIN workflow_steps AS step ON step.id = attempt.step_id "
            "WHERE attempt.id = %s",
            (attempt_id,),
        ).fetchone()
    return UUID(str(workflow_id)), UUID(str(step_id))


def _diagnostic_row_count(database_url: str) -> int:
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(database_url) as connection:
        return int(
            connection.execute(
                "SELECT count(*) FROM workflow_diagnostic_spans"
            ).fetchone()[0]
        )


async def _read_attempts(server: _CoordinatorProcess, workflow_id: UUID, step_id: UUID):
    from agentrix.durable import AsyncDurableClient

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        return await client.list_attempts(workflow_id, step_id)


async def _workflow_timeline(server: _CoordinatorProcess, workflow_id: UUID):
    from agentrix.durable import AsyncDurableClient

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        return await client.get_workflow_timeline(workflow_id, limit=100)


async def _wait_for_trace(
    client: object,
    workflow_id: UUID,
    *,
    required_operations: set[str],
    minimum_retrieval_spans: int = 0,
    require_fault: bool = False,
):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        trace = await client.get_workflow_trace(workflow_id, limit=100)  # type: ignore[attr-defined]
        operations = {span.operation for span in trace.spans}
        retrieval = [span for span in trace.spans if span.operation == "retrieval"]
        if (
            required_operations <= operations
            and len(retrieval) >= minimum_retrieval_spans
            and (not require_fault or any(span.fault_injected for span in retrieval))
        ):
            return trace
        await asyncio.sleep(0.05)
    raise AssertionError("required correlated diagnostics were not persisted in time")


async def _workflow_steps(server: _CoordinatorProcess, workflow_id: UUID):
    from agentrix.durable import AsyncDurableClient

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        return await client.list_steps(workflow_id)


async def _submit_and_wait(
    server: _CoordinatorProcess,
    *,
    name: str,
    handler_id: str,
    payload: dict[str, object],
) -> UUID:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(
        server.base_url, operator_credential=server.operator_credential
    ) as client:
        workflow = await client.create_workflow(
            name=name,
            steps=[
                DurableStepInput(
                    name="work",
                    handler_id=handler_id,
                    input=payload,
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                )
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=30, poll_interval=0.05
        )
        assert completed.status is WorkflowStatus.COMPLETED
        return workflow.id


def _exercise_retention(database_url: str, *, mixed_id: UUID, rag_id: UUID) -> None:
    """Wait for the real coordinator janitor to remove an expired span only."""
    psycopg = pytest.importorskip("psycopg")
    from psycopg.types.json import Jsonb

    with psycopg.connect(database_url) as connection:
        deadline = time.monotonic() + 20
        diagnostic_rows = []
        while time.monotonic() < deadline:
            diagnostic_rows = connection.execute(
                "SELECT event_id FROM workflow_diagnostic_spans "
                "WHERE workflow_run_id = %s ORDER BY recorded_at, event_id",
                (rag_id,),
            ).fetchall()
            if len(diagnostic_rows) >= 2:
                break
            time.sleep(0.05)
        assert len(diagnostic_rows) >= 2
        expired_event_id = diagnostic_rows[0][0]
        current_event_id = diagnostic_rows[-1][0]
        step_id, attempt_id = connection.execute(
            "SELECT step.id, attempt.id FROM workflow_steps AS step "
            "JOIN workflow_step_attempts AS attempt ON attempt.step_id = step.id "
            "WHERE step.workflow_run_id = %s ORDER BY step.ordinal LIMIT 1",
            (mixed_id,),
        ).fetchone()
        event_count = connection.execute(
            "SELECT count(*) FROM workflow_events WHERE workflow_run_id = %s",
            (rag_id,),
        ).fetchone()[0]
        connection.execute(
            "UPDATE workflow_diagnostic_spans SET recorded_at = "
            "clock_timestamp() - INTERVAL '60 days' WHERE event_id = %s",
            (expired_event_id,),
        )
        connection.execute(
            "INSERT INTO workflow_external_operations "
            "(workflow_run_id, step_id, operation_key, status, declared_attempt_id, "
            "last_attempt_id, evidence) VALUES (%s, %s, %s, 'UNKNOWN', %s, %s, %s)",
            (
                mixed_id,
                step_id,
                uuid4(),
                attempt_id,
                attempt_id,
                Jsonb({"retention_acceptance_fixture": True}),
            ),
        )
        connection.commit()

        deadline = time.monotonic() + 25
        removed = False
        while time.monotonic() < deadline:
            expired_count = connection.execute(
                "SELECT count(*) FROM workflow_diagnostic_spans WHERE event_id = %s",
                (expired_event_id,),
            ).fetchone()[0]
            current_count = connection.execute(
                "SELECT count(*) FROM workflow_diagnostic_spans WHERE event_id = %s",
                (current_event_id,),
            ).fetchone()[0]
            external_count = connection.execute(
                "SELECT count(*) FROM workflow_external_operations WHERE step_id = %s "
                "AND evidence @> '{\"retention_acceptance_fixture\":true}'::jsonb",
                (step_id,),
            ).fetchone()[0]
            after_event_count = connection.execute(
                "SELECT count(*) FROM workflow_events WHERE workflow_run_id = %s",
                (rag_id,),
            ).fetchone()[0]
            if expired_count == 0:
                removed = True
                assert current_count == 1
                assert external_count == 1
                assert after_event_count == event_count
                break
            time.sleep(0.25)
        assert removed, "diagnostic retention did not remove the expired row in time"
