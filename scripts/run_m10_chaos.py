"""Restart an isolated coordinator while a protected workflow awaits approval.

The script owns one PostgreSQL schema and one coordinator process at a time. It
never starts, stops, or reconfigures PostgreSQL, Redis, or external providers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit
from uuid import uuid4

import httpx
import psycopg

ROOT = Path(__file__).resolve().parents[1]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class EnvironmentBlocked(RuntimeError):
    """A required isolated local service cannot be reached in this environment."""


class SanitizedLog:
    def __init__(self, pipe: Any, path: Path, secrets: tuple[str, ...]) -> None:
        self.pipe = pipe
        self.path = path
        self.secrets = tuple(value for value in secrets if value)
        self.thread = threading.Thread(target=self._drain, daemon=True)
        self.thread.start()

    def _drain(self) -> None:
        with self.path.open("ab") as output:
            for raw_line in iter(self.pipe.readline, b""):
                line = raw_line.decode("utf-8", errors="replace")
                for secret in self.secrets:
                    line = line.replace(secret, "[REDACTED]")
                line = re.sub(
                    r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[REDACTED]", line
                )
                line = re.sub(r"postgres(?:ql)?://[^\s\"']+", "[REDACTED_DSN]", line)
                output.write(line.encode("utf-8"))
                output.flush()

    def close(self) -> None:
        self.thread.join(timeout=5)
        self.pipe.close()


class OwnedProcess:
    def __init__(
        self,
        command: list[str],
        environment: dict[str, str],
        log_path: Path,
        secrets: tuple[str, ...],
    ) -> None:
        self.process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=NO_WINDOW,
        )
        if self.process.stdout is None:
            raise RuntimeError("coordinator log pipe was not created")
        self.log = SanitizedLog(self.process.stdout, log_path, secrets)
        self.stopped = False

    def stop(self) -> None:
        if self.stopped:
            return
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.log.close()
        self.stopped = True


def schema_url(database_url: str, schema: str) -> str:
    parsed = urlsplit(database_url)
    query = parse_qsl(parsed.query, keep_blank_values=True)
    query.append(("options", f"-c search_path={schema}"))
    rendered_query = "&".join(
        f"{quote(key, safe='')}={quote(value, safe='')}" for key, value in query
    )
    return urlunsplit(parsed._replace(query=rendered_query))


def create_schema(database_url: str, schema: str) -> None:
    with psycopg.connect(database_url, connect_timeout=3) as connection:
        connection.execute(f'CREATE SCHEMA "{schema}"')


def drop_schema(database_url: str, schema: str) -> None:
    with psycopg.connect(database_url, connect_timeout=3) as connection:
        connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_for_coordinator(
    base_url: str, process: OwnedProcess, timeout: float = 30
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.process.poll() is not None:
            raise RuntimeError("coordinator exited before readiness")
        try:
            response = httpx.get(
                f"{base_url}/health/ready", timeout=0.5, trust_env=False
            )
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    raise TimeoutError("coordinator startup exceeded 30 seconds")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def checked_database_url(value: str) -> None:
    parsed = urlsplit(value)
    database = parsed.path.lstrip("/").lower()
    require(
        parsed.scheme in {"postgres", "postgresql"}
        and parsed.hostname in {"127.0.0.1", "localhost", "::1"},
        "database URL must target loopback PostgreSQL",
    )
    require(
        database == "agentrix_test" or database.startswith("agentrix_test_"),
        "database name must be agentrix_test or agentrix_test_*",
    )


def request(
    client: httpx.Client,
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: dict[str, object] | None = None,
    expected: int = 200,
) -> Any:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = client.request(method, path, headers=headers, json=body)
    require(
        response.status_code == expected,
        f"{method} {path}: HTTP {response.status_code}, expected {expected}",
    )
    if expected in (200, 201):
        return response.json()
    return None


def race_request(
    base_url: str,
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: dict[str, object] | None = None,
) -> tuple[int, Any]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with httpx.Client(base_url=base_url, timeout=5, trust_env=False) as client:
        response = client.request(method, path, headers=headers, json=body)
    if response.status_code not in {200, 409}:
        raise RuntimeError(f"raced {method} {path}: HTTP {response.status_code}")
    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, None


def setup_operator(binary: Path, environment: dict[str, str], scoped_url: str) -> str:
    result = subprocess.run(
        [str(binary), "operator-credential", "setup"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        creationflags=NO_WINDOW,
    )
    match = re.search(r"agx_op_v1_[0-9a-f]{64}", result.stdout)
    if result.returncode != 0 or match is None:
        raise RuntimeError(
            "isolated operator credential provisioning failed (details withheld)"
        )
    token = match.group()
    require(
        token not in result.stderr and scoped_url not in result.stderr,
        "credential or DSN unexpectedly echoed",
    )
    return token


def persisted_counts(
    scoped_url: str, workflow_id: str, approval_id: str
) -> dict[str, int]:
    with psycopg.connect(scoped_url, connect_timeout=3) as connection:

        def count(query: str, identifier: str) -> int:
            row = connection.execute(query, (identifier,)).fetchone()
            if row is None:
                raise RuntimeError("count query did not return a row")
            return int(row[0])

        return {
            "workflow_events": count(
                "SELECT count(*) FROM workflow_events WHERE workflow_run_id = %s",
                workflow_id,
            ),
            "approval_events": count(
                "SELECT count(*) FROM workflow_approval_events WHERE approval_id = %s",
                approval_id,
            ),
            "attempts": count(
                "SELECT count(*) FROM workflow_step_attempts "
                "WHERE workflow_run_id = %s",
                workflow_id,
            ),
            "external_operations": count(
                "SELECT count(*) FROM workflow_external_operations "
                "WHERE workflow_run_id = %s",
                workflow_id,
            ),
        }


def events(client: httpx.Client, workflow_id: str) -> list[dict[str, Any]]:
    value = request(client, "GET", f"/v1/workflows/{workflow_id}/events?limit=100")
    if not isinstance(value, list):
        raise RuntimeError("workflow event response is invalid")
    return value


def create_pending_workflow(
    client: httpx.Client, token: str, run_id: str, marker: str, label: str
) -> tuple[str, str, str, dict[str, Any], list[Any], dict[str, Any]]:
    policy = {
        "schema_version": 1,
        "policy_id": f"m10-chaos-{run_id}-{label}",
        "version": 1,
        "default_decision": "DENY",
        "rules": [{"handler_id": "json.identity", "decision": "REQUIRE_APPROVAL"}],
    }
    created = request(
        client,
        "POST",
        "/v1/workflows",
        token=token,
        body={
            "name": f"m10-chaos-{label}-{run_id}",
            "input": {},
            "steps": [
                {
                    "name": "protected-pure-probe",
                    "handler_id": "json.identity",
                    "input": {"marker": marker},
                }
            ],
            "policy": policy,
        },
        expected=201,
    )
    if not isinstance(created, dict) or not isinstance(created.get("id"), str):
        raise RuntimeError("workflow creation response is invalid")
    workflow_id = created["id"]
    deadline = time.monotonic() + 20
    approval: Any = None
    while time.monotonic() < deadline:
        page = request(
            client,
            "GET",
            "/v1/approvals?limit=100&offset=0",
            token=token,
        )
        if not isinstance(page, dict) or not isinstance(page.get("items"), list):
            raise RuntimeError("approval list response is invalid")
        approval = next(
            (
                item
                for item in page["items"]
                if isinstance(item, dict) and item.get("workflow_run_id") == workflow_id
            ),
            None,
        )
        if approval is not None:
            break
        time.sleep(0.05)
    if not isinstance(approval, dict) or not isinstance(approval.get("id"), str):
        raise RuntimeError("approval did not become pending within 20 seconds")
    approval_id = approval["id"]
    workflow_steps = request(client, "GET", f"/v1/workflows/{workflow_id}/steps")
    if (
        not isinstance(workflow_steps, list)
        or len(workflow_steps) != 1
        or workflow_steps[0].get("status") != "WAITING_APPROVAL"
    ):
        raise RuntimeError("workflow did not stop at the approval boundary")
    step_id = workflow_steps[0].get("id")
    if not isinstance(step_id, str):
        raise RuntimeError("workflow step ID is missing")
    attempts = request(
        client,
        "GET",
        f"/v1/workflows/{workflow_id}/steps/{step_id}/attempts?limit=10",
    )
    approval_detail = request(
        client, "GET", f"/v1/approvals/{approval_id}", token=token
    )
    if (
        attempts != []
        or not isinstance(approval_detail, dict)
        or approval_detail.get("approval", {}).get("status") != "PENDING"
        or approval_detail.get("handler_dispatched") is not False
    ):
        raise RuntimeError("protected workflow was not pending and undispatched")
    return workflow_id, step_id, approval_id, created, workflow_steps, approval_detail


def run(database_url: str, binary: Path, output: Path) -> dict[str, Any]:
    checked_database_url(database_url)
    require(binary.is_file(), "coordinator binary does not exist")
    run_id = uuid4().hex[:12]
    schema = f"agentrix_m10_chaos_{run_id}"
    scoped_url = schema_url(database_url, schema)
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    run_directory = output.parent / run_id
    run_directory.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "run_id": run_id,
        "scenario": "coordinator_restart_while_approval_pending_then_cancel",
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "coordinator_binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "database_name": urlsplit(database_url).path.lstrip("/"),
        "schema": schema,
        "coordinator_url": base_url,
        "phases": [],
    }
    owned_processes: list[OwnedProcess] = []
    schema_created = False
    operator_token = ""
    marker = f"m10_chaos_{uuid4().hex}"
    failure: str | None = None

    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(
            (
                "AGENTRIX_",
                "AWS_",
                "OPENAI_",
                "ANTHROPIC_",
                "GOOGLE_",
                "GEMINI_",
                "OPENROUTER_",
            )
        )
    }
    environment.update(
        AGENTRIX_HTTP_ADDR=f"127.0.0.1:{port}",
        AGENTRIX_PERSISTENCE_MODE="postgres",
        AGENTRIX_DATABASE_URL=scoped_url,
        AGENTRIX_DATABASE_MIGRATION_MODE="apply",
        AGENTRIX_EXECUTION_MODE="enabled",
        AGENTRIX_ENVIRONMENT="test",
        AGENTRIX_SHUTDOWN_TIMEOUT_SECS="2",
        AGENTRIX_LOG_LEVEL="info",
        AGENTRIX_LOG_FORMAT="json",
    )

    def start_coordinator(label: str) -> OwnedProcess:
        process = OwnedProcess(
            [str(binary)],
            environment,
            run_directory / f"{label}.log",
            (scoped_url, operator_token, marker),
        )
        owned_processes.append(process)
        wait_for_coordinator(base_url, process, 30)
        return process

    try:
        try:
            create_schema(database_url, schema)
        except psycopg.OperationalError as error:
            raise EnvironmentBlocked(
                "cannot connect to the isolated loopback PostgreSQL service"
            ) from error
        schema_created = True
        operator_token = setup_operator(binary, environment, scoped_url)
        first = start_coordinator("coordinator-first")
        with httpx.Client(base_url=base_url, timeout=5, trust_env=False) as client:
            (
                workflow_id,
                step_id,
                approval_id,
                created,
                workflow_steps,
                approval_detail,
            ) = create_pending_workflow(
                client, operator_token, run_id, marker, "pending"
            )
            attempt_path = (
                f"/v1/workflows/{workflow_id}/steps/{step_id}/attempts?limit=10"
            )
            initial_attempts = request(client, "GET", attempt_path)
            require(initial_attempts == [], "handler attempt exists before approval")
            before_events = events(client, workflow_id)
            before_history = request(
                client,
                "GET",
                f"/v1/approvals/{approval_id}/history?limit=10&offset=0",
                token=operator_token,
            )
            before_counts = persisted_counts(scoped_url, workflow_id, approval_id)
            require(
                before_counts["attempts"] == 0
                and before_counts["external_operations"] == 0,
                "pending workflow created an attempt or external operation",
            )
            report["workflow_id"] = workflow_id
            report["step_id"] = step_id
            report["approval_id"] = approval_id
            report["initial"] = {
                "workflow_status": created.get("status"),
                "step_status": workflow_steps[0].get("status"),
                "approval_status": approval_detail["approval"].get("status"),
                "handler_dispatched": approval_detail.get("handler_dispatched"),
                "workflow_events": before_events,
                "approval_history": before_history,
                "persisted_counts": before_counts,
            }

            stopped_at = time.monotonic()
            first.stop()
            require(first.process.poll() is not None, "first coordinator did not stop")
            restarted = start_coordinator("coordinator-restarted")
            recovery_ms = round((time.monotonic() - stopped_at) * 1000, 2)
            recovered_workflow = request(client, "GET", f"/v1/workflows/{workflow_id}")
            recovered_steps = request(
                client, "GET", f"/v1/workflows/{workflow_id}/steps"
            )
            recovered_approval = request(
                client, "GET", f"/v1/approvals/{approval_id}", token=operator_token
            )
            recovered_history = request(
                client,
                "GET",
                f"/v1/approvals/{approval_id}/history?limit=10&offset=0",
                token=operator_token,
            )
            recovered_events = events(client, workflow_id)
            recovered_attempts = request(client, "GET", attempt_path)
            recovered_counts = persisted_counts(scoped_url, workflow_id, approval_id)
            require(
                isinstance(recovered_workflow, dict)
                and recovered_workflow.get("status") == "RUNNING",
                "workflow status did not recover as active",
            )
            require(
                isinstance(recovered_steps, list)
                and len(recovered_steps) == 1
                and recovered_steps[0].get("status") == "WAITING_APPROVAL",
                "pending step changed across coordinator restart",
            )
            require(
                isinstance(recovered_approval, dict)
                and recovered_approval.get("approval", {}).get("status") == "PENDING"
                and recovered_approval.get("handler_dispatched") is False,
                "pending approval changed or dispatched across restart",
            )
            require(
                recovered_events == before_events
                and recovered_history == before_history,
                "coordinator restart changed persisted workflow or approval history",
            )
            require(recovered_attempts == [], "restart created a handler attempt")
            require(
                recovered_counts["attempts"] == 0
                and recovered_counts["external_operations"] == 0,
                "restart created an attempt or external operation",
            )
            report["restart"] = {
                "process_exit_code": first.process.returncode,
                "new_process_pid": restarted.process.pid,
                "ready_recovery_ms": recovery_ms,
                "workflow_status": recovered_workflow.get("status"),
                "step_status": recovered_steps[0].get("status"),
                "approval_status": recovered_approval["approval"].get("status"),
                "handler_dispatched": recovered_approval.get("handler_dispatched"),
                "workflow_events_unchanged": True,
                "approval_history_unchanged": True,
                "attempts": recovered_counts["attempts"],
                "external_operations": recovered_counts["external_operations"],
            }

            cancel_started = time.monotonic()
            request(client, "POST", f"/v1/workflows/{workflow_id}/cancel")
            cancelled = request(client, "GET", f"/v1/workflows/{workflow_id}")
            cancelled_steps = request(
                client, "GET", f"/v1/workflows/{workflow_id}/steps"
            )
            cancelled_approval = request(
                client, "GET", f"/v1/approvals/{approval_id}", token=operator_token
            )
            final_history = request(
                client,
                "GET",
                f"/v1/approvals/{approval_id}/history?limit=10&offset=0",
                token=operator_token,
            )
            final_events = events(client, workflow_id)
            final_attempts = request(client, "GET", attempt_path)
            final_counts = persisted_counts(scoped_url, workflow_id, approval_id)
            require(
                isinstance(cancelled, dict) and cancelled.get("status") == "CANCELLED",
                "workflow cancellation did not persist",
            )
            require(
                isinstance(cancelled_steps, list)
                and len(cancelled_steps) == 1
                and cancelled_steps[0].get("status") == "CANCELLED",
                "pending step was not cancelled",
            )
            require(
                isinstance(cancelled_approval, dict)
                and cancelled_approval.get("approval", {}).get("status")
                == "SUPERSEDED",
                "cancellation did not supersede pending approval",
            )
            event_types = [item.get("event_type") for item in final_events]
            require(
                event_types.count("workflow.cancelled") == 1
                and event_types.count("step.cancelled") == 1,
                "cancellation event history is incomplete or duplicated",
            )
            sequence_values = [item.get("sequence") for item in final_events]
            if not sequence_values or any(
                not isinstance(value, int) for value in sequence_values
            ):
                raise RuntimeError("workflow event sequence values are invalid")
            sequences = [value for value in sequence_values if isinstance(value, int)]
            require(
                sequences == list(range(sequences[0], sequences[0] + len(sequences))),
                "workflow event sequence contains a gap or duplicate",
            )
            require(
                isinstance(final_history, dict)
                and {item.get("event_type") for item in final_history.get("items", [])}
                == {"REQUESTED", "SUPERSEDED"},
                "approval request/supersession audit history is inconsistent",
            )
            require(
                final_attempts == []
                and final_counts["attempts"] == 0
                and final_counts["external_operations"] == 0,
                "cancelled protected workflow produced an attempt "
                "or external operation",
            )
            report["cancellation"] = {
                "elapsed_ms": round((time.monotonic() - cancel_started) * 1000, 2),
                "workflow_status": cancelled.get("status"),
                "step_status": cancelled_steps[0].get("status"),
                "approval_status": cancelled_approval["approval"].get("status"),
                "workflow_event_types": event_types,
                "workflow_event_sequences": sequences,
                "approval_event_types": [
                    item.get("event_type") for item in final_history["items"]
                ],
                "persisted_counts": final_counts,
            }

            race_workflow, race_step, race_approval, _, _, _ = create_pending_workflow(
                client, operator_token, run_id, marker, "cancel-race"
            )
            race_decision_id = str(uuid4())
            race_started = time.monotonic()
            with ThreadPoolExecutor(max_workers=2) as executor:
                approve_future = executor.submit(
                    race_request,
                    base_url,
                    "POST",
                    f"/v1/approvals/{race_approval}/approve",
                    token=operator_token,
                    body={"decision_id": race_decision_id, "expected_version": 1},
                )
                cancel_future = executor.submit(
                    race_request,
                    base_url,
                    "POST",
                    f"/v1/workflows/{race_workflow}/cancel",
                )
                approve_status, _ = approve_future.result(timeout=8)
                cancel_status, _ = cancel_future.result(timeout=8)
            require(cancel_status == 200, "raced workflow cancellation was rejected")
            require(
                approve_status in {200, 409},
                "raced approval returned an unexpected status",
            )

            race_deadline = time.monotonic() + 15
            race_run: Any = None
            while time.monotonic() < race_deadline:
                race_run = request(client, "GET", f"/v1/workflows/{race_workflow}")
                if isinstance(race_run, dict) and race_run.get("status") in {
                    "CANCELLED",
                    "COMPLETED",
                    "FAILED",
                }:
                    break
                time.sleep(0.05)
            race_steps = request(client, "GET", f"/v1/workflows/{race_workflow}/steps")
            race_detail = request(
                client,
                "GET",
                f"/v1/approvals/{race_approval}",
                token=operator_token,
            )
            race_history = request(
                client,
                "GET",
                f"/v1/approvals/{race_approval}/history?limit=10&offset=0",
                token=operator_token,
            )
            race_attempts = request(
                client,
                "GET",
                f"/v1/workflows/{race_workflow}/steps/{race_step}/attempts?limit=10",
            )
            race_counts = persisted_counts(scoped_url, race_workflow, race_approval)
            require(
                isinstance(race_run, dict)
                and race_run.get("status") in {"CANCELLED", "COMPLETED"},
                "approve/cancel race did not reach a safe terminal workflow state",
            )
            require(
                isinstance(race_steps, list)
                and len(race_steps) == 1
                and race_steps[0].get("status") in {"CANCELLED", "COMPLETED"},
                "approve/cancel race left a nonterminal step",
            )
            require(
                isinstance(race_detail, dict)
                and race_detail.get("approval", {}).get("status")
                in {"SUPERSEDED", "APPROVED"},
                "approve/cancel race left an invalid approval state",
            )
            require(
                isinstance(race_attempts, list)
                and len(race_attempts) <= 1
                and race_counts["attempts"] <= 1
                and race_counts["external_operations"] == 0,
                "approve/cancel race duplicated work or created an external operation",
            )
            if race_detail["approval"]["status"] == "SUPERSEDED":
                require(
                    race_counts["attempts"] == 0
                    and race_detail.get("handler_dispatched") is False,
                    "superseded approval nevertheless dispatched a handler",
                )
            require(
                isinstance(race_history, dict)
                and "REQUESTED"
                in {item.get("event_type") for item in race_history.get("items", [])},
                "approve/cancel race lost the request audit event",
            )
            report["concurrent_approval_cancel"] = {
                "elapsed_ms": round((time.monotonic() - race_started) * 1000, 2),
                "approve_http_status": approve_status,
                "cancel_http_status": cancel_status,
                "workflow_status": race_run.get("status"),
                "step_status": race_steps[0].get("status"),
                "approval_status": race_detail["approval"].get("status"),
                "handler_dispatched": race_detail.get("handler_dispatched"),
                "attempts": race_counts["attempts"],
                "external_operations": race_counts["external_operations"],
                "approval_history_event_types": [
                    item.get("event_type") for item in race_history["items"]
                ],
            }

            duplicate_workflow, duplicate_step, duplicate_approval, _, _, _ = (
                create_pending_workflow(
                    client, operator_token, run_id, marker, "duplicate-decision"
                )
            )
            duplicate_decision = {
                "decision_id": str(uuid4()),
                "expected_version": 1,
            }
            decision_path = f"/v1/approvals/{duplicate_approval}/approve"
            first_decision = request(
                client,
                "POST",
                decision_path,
                token=operator_token,
                body=duplicate_decision,
            )
            duplicate_decision_result = request(
                client,
                "POST",
                decision_path,
                token=operator_token,
                body=duplicate_decision,
            )
            require(
                first_decision == duplicate_decision_result
                and isinstance(first_decision, dict)
                and first_decision.get("status") == "APPROVED",
                "identical approval decision was not safely replayed",
            )
            duplicate_deadline = time.monotonic() + 15
            duplicate_run: Any = None
            while time.monotonic() < duplicate_deadline:
                duplicate_run = request(
                    client, "GET", f"/v1/workflows/{duplicate_workflow}"
                )
                if isinstance(duplicate_run, dict) and duplicate_run.get("status") in {
                    "COMPLETED",
                    "FAILED",
                }:
                    break
                time.sleep(0.05)
            duplicate_steps = request(
                client, "GET", f"/v1/workflows/{duplicate_workflow}/steps"
            )
            duplicate_history = request(
                client,
                "GET",
                f"/v1/approvals/{duplicate_approval}/history?limit=10&offset=0",
                token=operator_token,
            )
            duplicate_counts = persisted_counts(
                scoped_url, duplicate_workflow, duplicate_approval
            )
            require(
                isinstance(duplicate_run, dict)
                and duplicate_run.get("status") == "COMPLETED"
                and isinstance(duplicate_steps, list)
                and duplicate_steps[0].get("status") == "COMPLETED",
                "approved pure handler did not complete",
            )
            require(
                isinstance(duplicate_history, dict)
                and [
                    item.get("event_type")
                    for item in duplicate_history.get("items", [])
                ].count("APPROVED")
                == 1,
                "identical approval decision created duplicate audit events",
            )
            require(
                duplicate_counts["attempts"] == 1
                and duplicate_counts["external_operations"] == 0,
                "identical approval decision duplicated handler work",
            )
            report["duplicate_decision"] = {
                "first_and_replay_responses_equal": True,
                "workflow_status": duplicate_run.get("status"),
                "step_status": duplicate_steps[0].get("status"),
                "approval_event_types": [
                    item.get("event_type") for item in duplicate_history["items"]
                ],
                "attempts": duplicate_counts["attempts"],
                "external_operations": duplicate_counts["external_operations"],
            }
        report["status"] = "PASS"
    except EnvironmentBlocked as error:
        report["status"] = "BLOCKED"
        report["failure"] = str(error)
        failure = report["failure"]
    except Exception as error:
        report["status"] = "FAIL"
        failure_message = str(error).replace(scoped_url, "[REDACTED_DSN]")
        failure_message = failure_message.replace(marker, "[REDACTED]")
        if operator_token:
            failure_message = failure_message.replace(operator_token, "[REDACTED]")
        report["failure"] = failure_message
        failure = report["failure"]
    finally:
        for process in reversed(owned_processes):
            process.stop()
        report["coordinator_processes"] = [
            {
                "pid": process.process.pid,
                "exit_code": process.process.returncode,
                "log": str(process.log.path.relative_to(ROOT)),
            }
            for process in owned_processes
        ]
        if schema_created:
            drop_schema(database_url, schema)
            report["owned_schema_dropped"] = True
        else:
            report["owned_schema_dropped"] = False
        report["finished_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if failure is not None:
        raise RuntimeError(f"M10 chaos scenario failed; evidence: {output}")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("AGENTRIX_DURABLE_TEST_DATABASE_URL"),
        required="AGENTRIX_DURABLE_TEST_DATABASE_URL" not in os.environ,
        help="loopback PostgreSQL URL for an agentrix_test[_suffix] database",
    )
    parser.add_argument("--coordinator-binary", type=Path, required=True)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "target" / "m10-chaos" / "restart-pending-approval.json",
    )
    args = parser.parse_args()
    report = run(
        args.database_url, args.coordinator_binary.resolve(), args.output.resolve()
    )
    print(
        json.dumps(
            {
                "status": report["status"],
                "scenario": report["scenario"],
                "workflow_id": report.get("workflow_id"),
                "approval_id": report.get("approval_id"),
                "output": str(args.output.resolve()),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
