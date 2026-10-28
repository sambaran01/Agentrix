"""Start a disposable M5.1 stack and seed browser-inspectable real workflows.

Run from the repository root with:
    uv run python web/e2e/launch_browser_acceptance.py

The launcher only binds services to loopback, uses a task-owned pgvector
container, redacts child logs, and removes its temporary database credentials
and container on timeout, error, or Ctrl+C.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import queue
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
PGVECTOR_IMAGE = "pgvector/pgvector:pg18-trixie"
PYTHON_HANDLER_IDS = ",".join(
    (
        "python.agent.echo",
        "python.agent.delay",
        "python.agent.langgraph_echo",
        "python.agent.langchain_echo",
        "python.agent.wait_for_cancel",
        "python.langgraph.support-policy-rag",
        "python.langgraph.support-policy-rag.timeout",
    )
)
PYTHON_APPS = (
    "agentrix.examples.observability_worker:build_observability_worker_a",
    "agentrix.examples.observability_worker:build_observability_worker_b",
)
SAFE_ACCEPTANCE_EXTRAS = (
    "durable",
    "worker",
    "otel",
    "langchain",
    "langgraph",
    "openai",
    "gemini",
    "anthropic",
    "openrouter",
    "ollama",
    "bedrock",
    "qdrant",
    "pgvector",
    "studio",
)
_LOCAL_DOCKER_ENDPOINT = re.compile(
    r"^(?:npipe:////\./pipe/docker(?:DesktopLinuxEngine|_engine)|"
    r"unix:///var/run/docker\.sock|tcp://(?:127\.0\.0\.1|localhost|\[::1\]):\d+)$"
)


def python_acceptance_sync_command() -> list[str]:
    """Install required full-stack extras without the advisory-blocked Chroma extra."""
    return [
        "uv",
        "sync",
        "--locked",
        "--all-packages",
        *[
            argument
            for extra in SAFE_ACCEPTANCE_EXTRAS
            for argument in ("--extra", extra)
        ],
    ]


def verify_local_docker_context(
    *, cwd: Path, env: Mapping[str, str] | None = None
) -> str:
    """Fail closed before creating a disposable DB unless Docker is local."""
    environment = os.environ if env is None else env
    docker_host = environment.get("DOCKER_HOST", "").strip()
    if docker_host and _LOCAL_DOCKER_ENDPOINT.fullmatch(docker_host) is None:
        raise RuntimeError("Refusing a non-local DOCKER_HOST override.")

    context = subprocess.run(
        ["docker", "context", "show"],
        cwd=cwd,
        capture_output=True,
        check=False,
        timeout=10,
        text=True,
    )
    selected = context.stdout.strip()
    if context.returncode != 0 or not selected:
        raise RuntimeError("Could not determine the selected Docker context.")
    inspected = subprocess.run(
        [
            "docker",
            "context",
            "inspect",
            "--format",
            "{{.Endpoints.docker.Host}}",
            selected,
        ],
        cwd=cwd,
        capture_output=True,
        check=False,
        timeout=10,
        text=True,
    )
    endpoint = inspected.stdout.strip()
    if inspected.returncode != 0 or _LOCAL_DOCKER_ENDPOINT.fullmatch(endpoint) is None:
        raise RuntimeError(
            f"Refusing Docker context {selected!r} because its endpoint is not local."
        )
    return selected


class SanitizedLog:
    """Continuously drain a child pipe and redact task credentials before disk."""

    def __init__(
        self,
        process: subprocess.Popen[bytes],
        path: Path,
        secrets_to_redact: Iterable[str],
    ) -> None:
        if process.stdout is None:
            raise RuntimeError("child process output pipe was not captured")
        self._pipe = process.stdout
        self._path = path
        self._secrets = tuple(value for value in secrets_to_redact if value)
        self._thread = threading.Thread(target=self._drain, daemon=True, name=path.stem)
        self._thread.start()

    def _sanitize(self, value: str) -> str:
        for secret in self._secrets:
            value = value.replace(secret, "[REDACTED]")
        value = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[REDACTED]", value)
        value = re.sub(r"(?i)postgres(?:ql)?://[^\s\"']+", "[REDACTED_DSN]", value)
        value = re.sub(r"M51_SYNTHETIC_SECRET_[A-Za-z0-9_-]+", "[REDACTED]", value)
        return value

    def _drain(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("ab") as output:
            while True:
                line = self._pipe.readline()
                if not line:
                    return
                output.write(
                    self._sanitize(line.decode("utf-8", errors="replace")).encode()
                )
                output.flush()

    def close(self) -> None:
        self._thread.join(timeout=5)


class LocalStack:
    def __init__(self, wait_minutes: int, manual_restart_controls: bool) -> None:
        self.run_id = uuid4().hex[:12]
        self.container_name = f"agentrix-m51-console-{self.run_id}"
        self.temp_dir = (
            Path(os.environ.get("TEMP", ROOT / "target")) / self.container_name
        )
        self.credential_file = self.temp_dir / "postgres.env"
        self.logs_dir = ROOT / "target" / "m51-browser-acceptance" / self.run_id
        self.wait_minutes = wait_minutes
        self.manual_restart_controls = manual_restart_controls
        self.password = secrets.token_hex(24)
        self.worker_token = secrets.token_urlsafe(48)
        self.database_url = ""
        self.container_started = False
        self.children: list[tuple[str, subprocess.Popen[bytes], SanitizedLog]] = []
        self.ports: dict[str, int] = {}
        self._stop = threading.Event()
        self.coordinator_down = False
        self._pre_restart_workers: dict[str, tuple[int, datetime | None]] = {}

    def run(self) -> None:
        old_sigint = signal.signal(signal.SIGINT, self._signal_stop)
        old_sigterm = signal.signal(signal.SIGTERM, self._signal_stop)
        try:
            self._preflight()
            self._build()
            self._start_database()
            self._start_coordinator()
            self._start_workers()
            self._wait_for_workers()
            self._start_frontend()
            asyncio.run(self._seed_and_verify())
            self._wait_for_manual_validation()
        finally:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            try:
                self._cleanup()
            finally:
                signal.signal(signal.SIGINT, old_sigint)
                signal.signal(signal.SIGTERM, old_sigterm)

    def _signal_stop(self, _signum: int, _frame: object) -> None:
        self._stop.set()
        raise KeyboardInterrupt

    def _preflight(self) -> None:
        missing = [
            tool
            for tool in ("docker", "cargo", "uv", "npm")
            if shutil.which(tool) is None
        ]
        if missing:
            raise RuntimeError(
                f"required local tools are unavailable: {', '.join(missing)}"
            )
        verify_local_docker_context(cwd=ROOT)
        if sys.prefix == sys.base_prefix:
            raise RuntimeError(
                "run with `uv run python web/e2e/launch_browser_acceptance.py`"
            )
        inspected = subprocess.run(
            ["docker", "image", "inspect", PGVECTOR_IMAGE],
            cwd=ROOT,
            capture_output=True,
            check=False,
            timeout=10,
        )
        if inspected.returncode != 0:
            raise RuntimeError(
                "the cached disposable PostgreSQL image is unavailable: "
                f"{PGVECTOR_IMAGE}"
            )

    def _build(self) -> None:
        self._checked(
            python_acceptance_sync_command(),
            name="uv-sync.log",
            timeout=300,
        )
        self._checked(
            ["cargo", "build", "--locked", "-p", "agentrix-coordinator"],
            name="coordinator-build.log",
            timeout=900,
        )
        self._checked(
            ["cargo", "build", "--locked", "-p", "agentrix-worker"],
            name="worker-build.log",
            timeout=900,
        )
        vite_shims = (
            ROOT / "web" / "node_modules" / ".bin" / "vite",
            ROOT / "web" / "node_modules" / ".bin" / "vite.cmd",
        )
        if not any(path.is_file() for path in vite_shims):
            self._checked(
                ["npm", "ci"],
                cwd=ROOT / "web",
                name="npm-ci.log",
                timeout=300,
            )
        self._checked(
            ["npm", "run", "build"],
            cwd=ROOT / "web",
            name="frontend-build.log",
            timeout=300,
        )

    def _checked(
        self,
        command: list[str],
        *,
        name: str,
        timeout: int,
        cwd: Path = ROOT,
    ) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.logs_dir / name
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        process = subprocess.Popen(
            _platform_command(command),
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
            start_new_session=os.name != "nt",
        )
        log = SanitizedLog(
            process,
            log_path,
            (self.password, self.worker_token, self.database_url),
        )
        try:
            try:
                return_code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired as error:
                self._stop_process(process)
                raise RuntimeError(
                    f"{name} exceeded its {timeout}-second bound"
                ) from error
            except KeyboardInterrupt:
                self._stop_process(process)
                raise
        finally:
            log.close()
        if return_code != 0:
            raise RuntimeError(f"{name} failed with exit code {return_code}")

    def _start_database(self) -> None:
        self.temp_dir.mkdir(parents=True, exist_ok=False)
        self.credential_file.write_text(
            "\n".join(
                (
                    "POSTGRES_USER=agentrix",
                    f"POSTGRES_PASSWORD={self.password}",
                    "POSTGRES_DB=agentrix_test_m51",
                    "",
                )
            ),
            encoding="utf-8",
        )
        self.ports["postgres"] = _free_loopback_port()
        started = subprocess.run(
            [
                "docker",
                "run",
                "--detach",
                "--name",
                self.container_name,
                "--label",
                f"com.agentrix.m51-run={self.run_id}",
                "--env-file",
                str(self.credential_file),
                "--publish",
                f"127.0.0.1:{self.ports['postgres']}:5432",
                PGVECTOR_IMAGE,
            ],
            cwd=ROOT,
            capture_output=True,
            check=False,
            timeout=30,
        )
        if started.returncode != 0:
            raise RuntimeError("the disposable pgvector container failed to start")
        self.container_started = True
        self.database_url = (
            f"postgresql://agentrix:{self.password}@127.0.0.1:"
            f"{self.ports['postgres']}/agentrix_test_m51"
        )
        self._wait_for_database()

    def _wait_for_database(self) -> None:
        deadline = time.monotonic() + 60
        last_error: str | None = None
        while time.monotonic() < deadline:
            try:
                import psycopg

                with psycopg.connect(
                    self.database_url, connect_timeout=2
                ) as connection:
                    connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
                    row = connection.execute(
                        "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
                    ).fetchone()
                    if row is None:
                        raise RuntimeError("pgvector extension did not install")
                return
            except Exception as error:  # the database may still be initializing
                last_error = type(error).__name__
                if self._stop.wait(0.25):
                    raise KeyboardInterrupt from error
        raise RuntimeError(
            "disposable PostgreSQL did not become ready within 60 seconds "
            f"({last_error})"
        )

    def _start_coordinator(self) -> None:
        self.ports["coordinator"] = _coordinator_port(self.ports, _free_loopback_port)
        environment = os.environ.copy()
        environment.update(
            {
                "AGENTRIX_DATABASE_URL": self.database_url,
                "AGENTRIX_PERSISTENCE_MODE": "postgres",
                "AGENTRIX_EXECUTION_MODE": "remote",
                "AGENTRIX_HTTP_ADDR": f"127.0.0.1:{self.ports['coordinator']}",
                "AGENTRIX_ENVIRONMENT": "test",
                "AGENTRIX_DATABASE_MIGRATION_MODE": "apply",
                "AGENTRIX_DATABASE_POOL_SIZE": "12",
                "AGENTRIX_DATABASE_CONNECT_TIMEOUT_SECS": "5",
                "AGENTRIX_DATABASE_OPERATION_TIMEOUT_SECS": "5",
                "AGENTRIX_WORKER_CONTROL_PLANE": "enabled",
                "AGENTRIX_WORKER_AUTH_TOKEN": self.worker_token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "1",
                "AGENTRIX_WORKER_LEASE_SECS": "4",
                "AGENTRIX_WORKER_EXPIRATION_SCAN_SECS": "1",
                "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST": PYTHON_HANDLER_IDS,
                "AGENTRIX_SHUTDOWN_TIMEOUT_SECS": "5",
                "AGENTRIX_LOG_LEVEL": "info",
                "AGENTRIX_LOG_FORMAT": "json",
                "AGENTRIX_OTEL_EXPORTER": "none",
            }
        )
        for inherited_dsn in (
            "AGENTRIX_TEST_DATABASE_URL",
            "AGENTRIX_DURABLE_TEST_DATABASE_URL",
            "AGENTRIX_PGVECTOR_TEST_DSN",
        ):
            environment.pop(inherited_dsn, None)
        self._start_process(
            "coordinator",
            [str(self._binary("agentrix-coordinator"))],
            environment,
            self.logs_dir / "coordinator.log",
        )
        self._wait_http(
            f"http://127.0.0.1:{self.ports['coordinator']}/health/ready",
            expected_status=(200,),
            timeout_seconds=60,
            label="coordinator readiness",
        )
        self.coordinator_down = False

    def _start_workers(self) -> None:
        coordinator_url = f"http://127.0.0.1:{self.ports['coordinator']}"
        rust_id = uuid4()
        rust_env = self._worker_environment(rust_id, coordinator_url)
        rust_env.update(
            {
                "AGENTRIX_WORKER_EXECUTION_ENABLED": "true",
                "AGENTRIX_WORKER_HANDLER_IDS": "json.identity,test.delay",
                "AGENTRIX_WORKER_MAX_CONCURRENCY": "1",
                "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
                "AGENTRIX_OTEL_EXPORTER": "none",
            }
        )
        self._start_process(
            "rust-worker",
            [str(self._binary("agentrix-worker"))],
            rust_env,
            self.logs_dir / "rust-worker.log",
        )

        cli = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        if not cli.is_file():
            raise RuntimeError("uv did not install the Agentrix Python worker CLI")
        for index, app in enumerate(PYTHON_APPS):
            worker_env = self._worker_environment(uuid4(), coordinator_url)
            worker_env.update(
                {
                    "AGENTRIX_WORKER_MAX_CONCURRENCY": "1",
                    "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
                    "AGENTRIX_OTEL_EXPORTER": "none",
                }
            )
            self._start_process(
                f"python-worker-{index + 1}",
                [str(cli), "worker", "start", "--app", app],
                worker_env,
                self.logs_dir / f"python-worker-{index + 1}.log",
            )

    def _worker_environment(
        self, worker_id: UUID, coordinator_url: str
    ) -> dict[str, str]:
        python_path = os.pathsep.join(
            filter(
                None,
                (
                    str(ROOT / "packages" / "python-sdk" / "src"),
                    str(ROOT),
                    os.environ.get("PYTHONPATH"),
                ),
            )
        )
        environment = os.environ.copy()
        environment.update(
            {
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": coordinator_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": self.worker_token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "3600",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "3",
                "AGENTRIX_DIAGNOSTICS_ENABLED": "true",
                "AGENTRIX_OTEL_EXPORTER": "none",
                "PYTHONPATH": python_path,
                "PYTHONUNBUFFERED": "1",
            }
        )
        for inherited_dsn in (
            "AGENTRIX_TEST_DATABASE_URL",
            "AGENTRIX_DURABLE_TEST_DATABASE_URL",
            "AGENTRIX_PGVECTOR_TEST_DSN",
            "AGENTRIX_DATABASE_URL",
        ):
            environment.pop(inherited_dsn, None)
        return environment

    def _wait_for_workers(self) -> None:
        import httpx

        base_url = f"http://127.0.0.1:{self.ports['coordinator']}"
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            self._assert_children_alive()
            try:
                response = httpx.get(
                    f"{base_url}/v1/console/workers?limit=20&offset=0",
                    timeout=1,
                    trust_env=False,
                )
                if response.status_code == 200:
                    workers = response.json().get("items", [])
                    runtimes = [
                        worker.get("capabilities", {}).get("runtime")
                        for worker in workers
                    ]
                    if runtimes.count("rust") >= 1 and runtimes.count("python") >= 2:
                        return
            except (httpx.HTTPError, ValueError):
                pass
            if self._stop.wait(0.2):
                raise KeyboardInterrupt
        raise RuntimeError(
            "Rust and both Python workers did not register within 60 seconds"
        )

    def _start_frontend(self) -> None:
        self.ports["frontend"] = _free_loopback_port()
        environment = os.environ.copy()
        environment["AGENTRIX_CONSOLE_COORDINATOR_URL"] = (
            f"http://127.0.0.1:{self.ports['coordinator']}"
        )
        command = [
            "npm",
            "run",
            "dev",
            "--",
            "--host",
            "127.0.0.1",
            "--strictPort",
            "--port",
            str(self.ports["frontend"]),
        ]
        if os.name == "nt":
            command = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", *command]
        self._start_process(
            "vite",
            command,
            environment,
            self.logs_dir / "vite.log",
            cwd=ROOT / "web",
        )
        frontend_url = f"http://127.0.0.1:{self.ports['frontend']}"
        self._wait_http(
            f"{frontend_url}/api/health/ready",
            expected_status=(200,),
            timeout_seconds=30,
            label="same-origin frontend API proxy",
        )

    def _start_process(
        self,
        name: str,
        command: list[str],
        environment: dict[str, str],
        log_path: Path,
        *,
        cwd: Path = ROOT,
    ) -> None:
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
            start_new_session=os.name != "nt",
        )
        log = SanitizedLog(
            process,
            log_path,
            (self.password, self.worker_token, self.database_url),
        )
        self.children.append((name, process, log))

    def _wait_http(
        self,
        url: str,
        *,
        expected_status: tuple[int, ...],
        timeout_seconds: int,
        label: str,
    ) -> None:
        import httpx

        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            self._assert_children_alive()
            try:
                response = httpx.get(url, timeout=1, trust_env=False)
                if response.status_code in expected_status:
                    return
            except httpx.HTTPError:
                pass
            if self._stop.wait(0.2):
                raise KeyboardInterrupt
        raise RuntimeError(
            f"{label} did not become ready within {timeout_seconds} seconds"
        )

    async def _seed_and_verify(self) -> None:
        from agentrix.durable import (
            AsyncDurableClient,
            DurableRetryPolicy,
            DurableStepInput,
            HandlerRetrySafety,
            WorkflowStatus,
        )

        base_url = f"http://127.0.0.1:{self.ports['coordinator']}"
        retry = DurableRetryPolicy(
            max_attempts=1, handler_safety=HandlerRetrySafety.PURE
        )
        async with AsyncDurableClient(base_url, total_timeout=20) as client:
            mixed = await client.create_workflow(
                name="m51-browser-mixed-language",
                steps=[
                    DurableStepInput(
                        name="rust-identity",
                        handler_id="json.identity",
                        input={"value": "rust"},
                        retry_policy=retry,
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
            rag = await client.create_workflow(
                name="m51-browser-deterministic-rag",
                steps=[
                    DurableStepInput(
                        name="support-policy-rag-healthy",
                        handler_id="python.langgraph.support-policy-rag",
                        input={
                            "query": "Can an unopened item be refunded?",
                            "expected_policy_version": "v2",
                        },
                        retry_policy=retry,
                    ),
                    DurableStepInput(
                        name="support-policy-rag-timeout-fault",
                        handler_id="python.langgraph.support-policy-rag.timeout",
                        input={
                            "query": "Can an unopened item be refunded?",
                            "expected_policy_version": "v2",
                        },
                        retry_policy=retry,
                    ),
                ],
            )
            failed = await client.create_workflow(
                name="m51-browser-handler-failure",
                steps=[
                    DurableStepInput(
                        name="invalid-langchain-input",
                        handler_id="python.agent.langchain_echo",
                        input={"missing_value": True},
                        retry_policy=retry,
                    )
                ],
            )

            mixed_done, rag_done, failed_done = await asyncio.gather(
                client.wait_for_workflow(mixed.id, timeout=100, poll_interval=0.1),
                client.wait_for_workflow(rag.id, timeout=100, poll_interval=0.1),
                client.wait_for_workflow(failed.id, timeout=100, poll_interval=0.1),
            )
            if mixed_done.status is not WorkflowStatus.COMPLETED:
                raise RuntimeError("mixed-language workflow did not complete")
            if rag_done.status is not WorkflowStatus.COMPLETED:
                raise RuntimeError("RAG workflow did not complete")
            if failed_done.status is not WorkflowStatus.FAILED:
                raise RuntimeError("failure workflow did not reach FAILED")

            mixed_results = await client.list_results(mixed.id)
            if [result.output for result in mixed_results] != [
                {"value": "rust"},
                {"echo": {"value": "python"}},
                {"result": 73},
                {"value": "chain"},
            ]:
                raise RuntimeError(
                    "mixed-language workflow persisted unexpected results"
                )
            mixed_steps = await client.list_steps(mixed.id)
            mixed_attempts = {
                attempt.id: attempt
                for step in mixed_steps
                for attempt in await client.list_attempts(mixed.id, step.id)
            }

            mixed_trace = await client.get_workflow_trace(mixed.id, limit=100)
            mixed_operations = {span.operation for span in mixed_trace.spans}
            if not {"graph_node", "chain"} <= mixed_operations:
                raise RuntimeError(
                    "mixed-language workflow is missing LangGraph/LangChain spans"
                )
            for span in mixed_trace.spans:
                attempt = mixed_attempts.get(span.attempt_id)
                if attempt is None or attempt.worker_id != span.worker_id:
                    raise RuntimeError(
                        "mixed-language trace span is not attributed to its "
                        "persisted attempt"
                    )

            rag_results = await client.list_results(rag.id)
            if len(rag_results) != 2 or rag_results[0].output is None:
                raise RuntimeError("RAG workflow results are missing")
            healthy_output = rag_results[0].output
            faulted_output = rag_results[1].output if len(rag_results) > 1 else None
            if (
                not isinstance(healthy_output, dict)
                or healthy_output.get("citation_valid") is not True
            ):
                raise RuntimeError("healthy RAG fixture did not validate its citation")
            if not isinstance(faulted_output, dict) or faulted_output.get(
                "decision"
            ) != ("insufficient_evidence"):
                raise RuntimeError(
                    "faulted RAG fixture did not produce safe abstention"
                )
            rag_steps = await client.list_steps(rag.id)
            rag_attempts = {
                attempt.id: attempt
                for step in rag_steps
                for attempt in await client.list_attempts(rag.id, step.id)
            }

            rag_trace = await client.get_workflow_trace(rag.id, limit=100)
            rag_operations = {span.operation for span in rag_trace.spans}
            if not {"retrieval", "evaluation"} <= rag_operations:
                raise RuntimeError(
                    "RAG workflow is missing retrieval/evaluation diagnostic spans"
                )
            if not any(
                span.operation == "retrieval" and span.fault_injected
                for span in rag_trace.spans
            ):
                raise RuntimeError(
                    "RAG timeout workflow is missing fault-injection evidence"
                )
            for span in rag_trace.spans:
                attempt = rag_attempts.get(span.attempt_id)
                if attempt is None or attempt.worker_id != span.worker_id:
                    raise RuntimeError(
                        "RAG trace span is not attributed to its persisted attempt"
                    )

            explanation = await client.explain_workflow(failed.id)
            if explanation.status != WorkflowStatus.FAILED:
                raise RuntimeError(
                    "failed workflow explanation disagrees with its terminal state"
                )

            import httpx

            with httpx.Client(
                base_url=base_url, timeout=5, trust_env=False
            ) as browser_api:
                worker_page = browser_api.get("/v1/console/workers?limit=20&offset=0")
                eval_page = browser_api.get("/v1/console/evaluations?limit=100")
                retrieval_page = browser_api.get(
                    "/v1/console/evaluations?limit=100&operation=retrieval"
                )
                for response in (worker_page, eval_page, retrieval_page):
                    response.raise_for_status()
                worker_runtimes = [
                    item["capabilities"]["runtime"]
                    for item in worker_page.json()["items"]
                ]
                if (
                    worker_runtimes.count("rust") < 1
                    or worker_runtimes.count("python") < 2
                ):
                    raise RuntimeError(
                        "read-only worker registry does not show all three processes"
                    )
                evaluation_ids = {
                    item["workflow_id"] for item in eval_page.json()["items"]
                }
                retrieval_ids = {
                    item["workflow_id"] for item in retrieval_page.json()["items"]
                }
                if rag.id.hex not in {
                    value.replace("-", "") for value in evaluation_ids
                }:
                    raise RuntimeError(
                        "RAG evaluation activity is absent from the console feed"
                    )
                if rag.id.hex not in {
                    value.replace("-", "") for value in retrieval_ids
                }:
                    raise RuntimeError(
                        "RAG retrieval activity is absent from the console feed"
                    )

            live = await client.create_workflow(
                name="m51-browser-live-running",
                steps=[
                    DurableStepInput(
                        name="cooperative-wait-for-cancellation",
                        handler_id="python.agent.wait_for_cancel",
                        input={"browser_acceptance": True},
                        retry_policy=retry,
                    )
                ],
            )
            await self._wait_workflow_state(client, live.id, WorkflowStatus.RUNNING, 15)
            self._print_browser_targets(
                live_id=str(live.id),
                mixed_id=str(mixed.id),
                rag_id=str(rag.id),
                failed_id=str(failed.id),
            )

    async def _wait_workflow_state(
        self, client: Any, workflow_id: UUID, desired: Any, timeout_seconds: int
    ) -> None:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            workflow = await client.get_workflow(workflow_id)
            if workflow.status is desired:
                return
            if self._stop.is_set():
                raise KeyboardInterrupt
            await asyncio.sleep(0.1)
        raise RuntimeError("the live workflow did not enter RUNNING within 15 seconds")

    def _print_browser_targets(
        self,
        *,
        live_id: str,
        mixed_id: str,
        rag_id: str,
        failed_id: str,
    ) -> None:
        frontend_url = f"http://127.0.0.1:{self.ports['frontend']}"
        print(f"Browser URL: {frontend_url}/", flush=True)
        print(f"Running workflow URL: {frontend_url}/workflows/{live_id}", flush=True)
        print(
            f"Mixed-language workflow URL: {frontend_url}/workflows/{mixed_id}",
            flush=True,
        )
        print(f"RAG workflow URL: {frontend_url}/workflows/{rag_id}", flush=True)
        print(f"Failed workflow URL: {frontend_url}/workflows/{failed_id}", flush=True)

    def _wait_for_manual_validation(self) -> None:
        deadline = time.monotonic() + self.wait_minutes * 60
        commands: queue.Queue[str] | None = None
        if self.manual_restart_controls and sys.stdin.isatty():
            commands = queue.Queue()
            reader = threading.Thread(
                target=self._read_manual_commands,
                args=(commands,),
                daemon=True,
                name="m51-manual-controls",
            )
            reader.start()
            print(
                "Controls: type disconnect/reconnect to exercise coordinator "
                "availability, or quit to clean up.",
                flush=True,
            )
        print(
            "Press Ctrl+C to stop; automatic cleanup begins in "
            f"{self.wait_minutes} minutes.",
            flush=True,
        )
        while time.monotonic() < deadline and not self._stop.is_set():
            self._assert_children_alive()
            if commands is not None:
                try:
                    command = commands.get(timeout=0.5)
                except queue.Empty:
                    continue
                action = _manual_action(command, coordinator_down=self.coordinator_down)
                if action is None:
                    print(
                        "Use disconnect while connected, reconnect while "
                        "disconnected, or quit.",
                        flush=True,
                    )
                elif action == "disconnect":
                    self._disconnect_coordinator()
                elif action == "reconnect":
                    self._reconnect_coordinator()
                else:
                    self._stop.set()
            else:
                self._stop.wait(1)
        if not self._stop.is_set():
            print("Manual browser validation window ended.", flush=True)

    @staticmethod
    def _read_manual_commands(commands: queue.Queue[str]) -> None:
        for line in sys.stdin:
            commands.put(line.strip())

    def _disconnect_coordinator(self) -> None:
        import httpx

        self._pre_restart_workers = self._registered_worker_state()
        coordinator = next(
            (child for child in self.children if child[0] == "coordinator"), None
        )
        if coordinator is None:
            raise RuntimeError("the coordinator process was not registered for cleanup")
        _name, process, log = coordinator
        self._stop_process(process)
        log.close()
        self.children.remove(coordinator)
        self.coordinator_down = True

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                httpx.get(
                    f"http://127.0.0.1:{self.ports['coordinator']}/health/live",
                    timeout=1,
                    trust_env=False,
                )
            except httpx.HTTPError:
                print(
                    "Coordinator is disconnected. The browser can now verify "
                    "the unavailable state; type reconnect when ready.",
                    flush=True,
                )
                return
            time.sleep(0.1)
        raise RuntimeError("coordinator remained reachable after process shutdown")

    def _reconnect_coordinator(self) -> None:
        self._start_coordinator()
        self._wait_for_worker_recovery()
        workflow_id = asyncio.run(self._verify_execution_after_restart())
        print(
            "Coordinator reconnected; all three worker heartbeats resumed without "
            f"generation regression and a Python workflow completed: {workflow_id}",
            flush=True,
        )

    def _registered_worker_state(self) -> dict[str, tuple[int, datetime | None]]:
        import httpx

        response = httpx.get(
            f"http://127.0.0.1:{self.ports['coordinator']}"
            "/v1/console/workers?limit=20&offset=0",
            timeout=5,
            trust_env=False,
        )
        response.raise_for_status()
        return {
            item["worker_id"]: (
                int(item["registration_generation"]),
                datetime.fromisoformat(item["last_heartbeat_at"].replace("Z", "+00:00"))
                if item.get("last_heartbeat_at")
                else None,
            )
            for item in response.json().get("items", [])
        }

    def _wait_for_worker_recovery(self) -> None:
        import httpx

        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            self._assert_children_alive()
            try:
                workers = self._registered_worker_state()
                expected_ids = set(self._pre_restart_workers)
                if set(workers) == expected_ids and all(
                    workers[worker_id][0] >= previous_generation
                    and workers[worker_id][1] is not None
                    and (
                        previous_heartbeat is None
                        or workers[worker_id][1] > previous_heartbeat
                    )
                    for worker_id, (
                        previous_generation,
                        previous_heartbeat,
                    ) in self._pre_restart_workers.items()
                ):
                    runtimes = {
                        item["worker_id"]: item["capabilities"]["runtime"]
                        for item in self._console_workers()
                    }
                    if (
                        sum(runtime == "rust" for runtime in runtimes.values()) >= 1
                        and sum(runtime == "python" for runtime in runtimes.values())
                        >= 2
                    ):
                        return
            except (httpx.HTTPError, KeyError, ValueError):
                pass
            if self._stop.wait(0.2):
                raise KeyboardInterrupt
        raise RuntimeError(
            "the original workers did not resume heartbeats after coordinator restart"
        )

    def _console_workers(self) -> list[dict[str, Any]]:
        import httpx

        response = httpx.get(
            f"http://127.0.0.1:{self.ports['coordinator']}"
            "/v1/console/workers?limit=20&offset=0",
            timeout=5,
            trust_env=False,
        )
        response.raise_for_status()
        return response.json().get("items", [])

    async def _verify_execution_after_restart(self) -> UUID:
        from agentrix.durable import (
            AsyncDurableClient,
            DurableRetryPolicy,
            DurableStepInput,
            HandlerRetrySafety,
            WorkflowStatus,
        )

        base_url = f"http://127.0.0.1:{self.ports['coordinator']}"
        retry = DurableRetryPolicy(
            max_attempts=1, handler_safety=HandlerRetrySafety.PURE
        )
        async with AsyncDurableClient(base_url, total_timeout=20) as client:
            workflow = await client.create_workflow(
                name="m51-browser-after-coordinator-restart",
                steps=[
                    DurableStepInput(
                        name="python-after-restart",
                        handler_id="python.agent.echo",
                        input={"value": "reconnected"},
                        retry_policy=retry,
                    )
                ],
            )
            completed = await client.wait_for_workflow(
                workflow.id, timeout=30, poll_interval=0.1
            )
            if completed.status is not WorkflowStatus.COMPLETED:
                raise RuntimeError("post-restart Python workflow did not complete")
            results = await client.list_results(workflow.id)
            if len(results) != 1 or results[0].output != {
                "echo": {"value": "reconnected"}
            }:
                raise RuntimeError("post-restart workflow result was not persisted")
            return workflow.id

    def _assert_children_alive(self) -> None:
        for name, process, _log in self.children:
            if process.poll() is not None:
                raise RuntimeError(f"{name} exited before the acceptance window ended")

    def _binary(self, name: str) -> Path:
        suffix = ".exe" if os.name == "nt" else ""
        path = ROOT / "target" / "debug" / f"{name}{suffix}"
        if not path.is_file():
            raise RuntimeError(f"expected Cargo binary is missing: {path.name}")
        return path

    def _cleanup(self) -> None:
        try:
            for _name, process, _log in reversed(self.children):
                try:
                    self._stop_process(process)
                except OSError:
                    pass
            for _name, _process, log in self.children:
                log.close()
            owns_container = self.container_started
            if not owns_container and shutil.which("docker") is not None:
                try:
                    owns_container = self._container_is_owned()
                except (OSError, subprocess.TimeoutExpired):
                    owns_container = False
            if owns_container:
                try:
                    subprocess.run(
                        ["docker", "stop", "--time", "5", self.container_name],
                        cwd=ROOT,
                        capture_output=True,
                        check=False,
                        timeout=15,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
                try:
                    subprocess.run(
                        ["docker", "rm", "--force", self.container_name],
                        cwd=ROOT,
                        capture_output=True,
                        check=False,
                        timeout=15,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
                self.container_started = False
        finally:
            if self.temp_dir.exists():
                shutil.rmtree(self.temp_dir)

    def _container_is_owned(self) -> bool:
        inspected = subprocess.run(
            [
                "docker",
                "inspect",
                "--format",
                '{{index .Config.Labels "com.agentrix.m51-run"}}',
                self.container_name,
            ],
            cwd=ROOT,
            capture_output=True,
            check=False,
            timeout=10,
        )
        return (
            inspected.returncode == 0
            and inspected.stdout.decode().strip() == self.run_id
        )

    @staticmethod
    def _stop_process(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    check=False,
                    timeout=10,
                )
            else:
                os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _coordinator_port(ports: dict[str, int], reserve_port: Callable[[], int]) -> int:
    if "coordinator" not in ports:
        ports["coordinator"] = reserve_port()
    return ports["coordinator"]


def _platform_command(
    command: list[str], *, is_windows: bool | None = None
) -> list[str]:
    """Route Windows batch shims through cmd.exe; native executables stay direct."""
    windows = os.name == "nt" if is_windows is None else is_windows
    executable = shutil.which(command[0]) or command[0]
    if windows and Path(executable).suffix.lower() in {".bat", ".cmd"}:
        command_line = "call " + subprocess.list2cmdline(
            [Path(executable).name, *command[1:]]
        )
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", command_line]
    return command


def _manual_action(command: str, *, coordinator_down: bool) -> str | None:
    normalized = command.strip().lower()
    if normalized == "quit":
        return "quit"
    if normalized == "disconnect" and not coordinator_down:
        return "disconnect"
    if normalized == "reconnect" and coordinator_down:
        return "reconnect"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--wait-minutes",
        type=int,
        default=10,
        choices=range(1, 61),
        help="bounded manual browser-validation window (1 to 60 minutes; default 10)",
    )
    parser.add_argument(
        "--manual-restart-controls",
        action="store_true",
        help=(
            "enable interactive coordinator disconnect/reconnect controls "
            "for browser acceptance"
        ),
    )
    args = parser.parse_args()
    launcher = LocalStack(args.wait_minutes, args.manual_restart_controls)
    try:
        launcher.run()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print(
            f"Browser acceptance launcher failed: {type(error).__name__}: {error}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
