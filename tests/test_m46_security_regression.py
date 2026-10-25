"""Security regression coverage that needs the M4.6 disposable PostgreSQL runner.

Run with the same isolated-container environment as ``test_durable_e2e.py`` and
with a coordinator built using the ``test-support`` feature.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from test_durable_e2e import (
    DATABASE_URL,
    M46_POSTGRES_CONTAINER,
    _coordinator_binary,
    _CoordinatorProcess,
    _schema_database_url,
)


@pytest.mark.skipif(
    DATABASE_URL is None or M46_POSTGRES_CONTAINER is None,
    reason="requires the M4.6 disposable loopback PostgreSQL container runner",
)
def test_diagnostic_secret_shaped_attributes_are_not_returned_in_trace(
    tmp_path: Path,
) -> None:
    """A valid worker must not leak secret-shaped attributes through trace reads."""
    assert DATABASE_URL is not None
    assert M46_POSTGRES_CONTAINER is not None
    database = urlparse(DATABASE_URL)
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert database.path.lstrip("/").lower().startswith("agentrix_test")
    assert M46_POSTGRES_CONTAINER.startswith("agentrix-m46-")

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

    httpx = pytest.importorskip("httpx")
    psycopg = pytest.importorskip("psycopg")

    token = "syntheticsecret0123456789abcdef0"
    assert len(token) == 32
    schema_name = f"agentrix_m46_security_{uuid4().hex[:12]}"
    isolated_url = _schema_database_url(DATABASE_URL, schema_name)
    server = _CoordinatorProcess(
        _coordinator_binary(), isolated_url, tmp_path / "m46-security-coordinator.log"
    )
    schema_created = False

    try:
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute(f'CREATE SCHEMA "{schema_name}"')
        schema_created = True

        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist="python.agent.echo",
        )

        worker_id = uuid4()
        instance_id = uuid4()
        auth = {"Authorization": f"Bearer {token}"}
        registration = httpx.post(
            f"{server.base_url}/v1/workers/register",
            headers=auth,
            json={
                "protocol_version": "worker-protocol/v1",
                "worker_id": str(worker_id),
                "instance_id": str(instance_id),
                "runtime_version": "m46-security-test",
                "capabilities": {
                    "runtime": "python",
                    "handler_ids": ["python.agent.echo"],
                    "protocol_features": [
                        "registration_v1",
                        "heartbeats_v1",
                        "task_execution_v1",
                        "python_execution_v1",
                    ],
                    "max_concurrency": 1,
                },
            },
            timeout=5,
            trust_env=False,
        )
        assert registration.status_code == 200, registration.text
        generation = registration.json()["registration_generation"]

        from agentrix.durable import AsyncDurableClient
        from agentrix.durable.models import (
            DurableRetryPolicy,
            DurableStepInput,
            HandlerRetrySafety,
        )

        async def create_workflow() -> str:
            async with AsyncDurableClient(server.base_url) as client:
                workflow = await client.create_workflow(
                    name="m46-diagnostic-secret-redaction",
                    steps=[
                        DurableStepInput(
                            name="echo",
                            handler_id="python.agent.echo",
                            input={"value": "safe"},
                            retry_policy=DurableRetryPolicy(
                                handler_safety=HandlerRetrySafety.PURE
                            ),
                        )
                    ],
                )
                return str(workflow.id)

        workflow_id = asyncio.run(create_workflow())
        heartbeat = httpx.post(
            f"{server.base_url}/v1/workers/{worker_id}/heartbeat",
            headers=auth,
            json={
                "protocol_version": "worker-protocol/v1",
                "instance_id": str(instance_id),
                "registration_generation": generation,
                "sequence": 1,
                "status": "ACTIVE",
            },
            timeout=5,
            trust_env=False,
        )
        assert heartbeat.status_code == 200, heartbeat.text

        claim = httpx.post(
            f"{server.base_url}/v1/workers/{worker_id}/tasks/claim",
            headers=auth,
            json={
                "protocol_version": "worker-protocol/v1",
                "registration_generation": generation,
                "max_tasks": 1,
            },
            timeout=5,
            trust_env=False,
        )
        assert claim.status_code == 200, claim.text
        assignment = claim.json()["task"]
        assert assignment["workflow_id"] == workflow_id

        start = httpx.post(
            f"{server.base_url}/v1/workers/{worker_id}/tasks/"
            f"{assignment['attempt_id']}/start",
            headers=auth,
            json={
                "protocol_version": "worker-protocol/v1",
                "registration_generation": generation,
                "attempt_id": assignment["attempt_id"],
                "fencing_token": assignment["fencing_token"],
            },
            timeout=5,
            trust_env=False,
        )
        assert start.status_code == 204, start.text

        diagnostic_batch = {
            "protocol_version": "worker-protocol/v1",
            "registration_generation": generation,
            "dropped_count": 0,
            "capture_complete": True,
            "spans": [
                {
                    "event_id": str(uuid4()),
                    "workflow_id": workflow_id,
                    "step_id": assignment["step_id"],
                    "attempt_id": assignment["attempt_id"],
                    "operation_id": assignment["operation_id"],
                    "registration_generation": generation,
                    "fencing_token": assignment["fencing_token"],
                    "trace_id": workflow_id.replace("-", ""),
                    "span_id": assignment["attempt_id"].replace("-", "")[:16],
                    "sequence": 1,
                    "operation": "attempt",
                    "target": token,
                    "status": "ok",
                    "duration_ms": 0,
                    "error_category": token,
                    "fault_injected": False,
                }
            ],
        }
        uploaded = httpx.post(
            f"{server.base_url}/v1/workers/{worker_id}/diagnostics",
            headers=auth,
            json=diagnostic_batch,
            timeout=5,
            trust_env=False,
        )
        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json()["stored"] == 1

        with psycopg.connect(isolated_url) as connection:
            persisted = connection.execute(
                "SELECT target, error_category FROM workflow_diagnostic_spans "
                "WHERE workflow_run_id = %s",
                (workflow_id,),
            ).fetchall()
        assert persisted == [(None, None)]

        trace = httpx.get(
            f"{server.base_url}/v1/workflows/{workflow_id}/trace",
            timeout=5,
            trust_env=False,
        )
        assert trace.status_code == 200, trace.text
        diagnostic_span = trace.json()["spans"][0]
        leaked_fields = [
            field
            for field in ("target", "error_category")
            if diagnostic_span[field] == token
        ]
        assert not leaked_fields, (
            f"diagnostic fields exposed the synthetic token through trace: "
            f"{', '.join(leaked_fields)}"
        )
    finally:
        server.stop()
        if schema_created:
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
