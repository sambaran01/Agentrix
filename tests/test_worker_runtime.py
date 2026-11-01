import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx

from agentrix.worker.config import WorkerConfig
from agentrix.worker.registry import (
    HandlerSafety,
    WorkerExecutionContext,
    WorkerRegistry,
)
from agentrix.worker.runtime import Worker


def test_worker_registers_claims_executes_and_submits_over_v1_protocol() -> None:
    worker_id = UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19a4")
    request_log: list[tuple[str, str, dict[str, object] | None]] = []
    worker_ref: list[Worker] = []
    now = datetime.now(UTC)
    lease_expires_at = now + timedelta(seconds=1.5)
    execution_deadline_at = now + timedelta(seconds=30)
    assignment = {
        "status": "assigned",
        "task": {
            "protocol_version": "worker-protocol/v1",
            "worker_id": str(worker_id),
            "registration_generation": 4,
            "workflow_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a5",
            "step_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a6",
            "attempt_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a7",
            "attempt_number": 1,
            "handler_id": "python.agent.echo",
            "input": {"message": "hello"},
            "operation_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a8",
            "fencing_token": 9,
            "lease_expires_at": lease_expires_at.isoformat(),
            "lease_heartbeat_interval_ms": 200,
            "execution_deadline_at": execution_deadline_at.isoformat(),
            "execution_timeout_ms": 30_000,
            "retry_policy": {
                "max_attempts": 3,
                "initial_delay_ms": 1000,
                "max_delay_ms": 60_000,
                "backoff_multiplier_milli": 2000,
                "jitter_percent": 0,
                "retryable_error_categories": [],
                "handler_safety": "PURE",
            },
        },
    }
    claim_count = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal claim_count
        try:
            payload = json.loads(request.content) if request.content else None
        except json.JSONDecodeError:
            payload = None
        request_log.append((request.method, request.url.path, payload))
        if request.url.path == "/v1/workers/register":
            return httpx.Response(
                200,
                json={
                    "protocol_version": "worker-protocol/v1",
                    "worker_id": str(worker_id),
                    "instance_id": payload["instance_id"],
                    "registration_generation": 4,
                    "heartbeat_interval_ms": 10_000,
                    "lease_duration_ms": 30_000,
                    "server_time": "2026-10-24T10:00:00Z",
                    "lease_expires_at": "2026-10-24T10:00:30Z",
                    "status": "REGISTERED",
                },
            )
        if request.url.path.endswith("/tasks/claim"):
            claim_count += 1
            if claim_count == 1:
                return httpx.Response(200, json=assignment)
            worker_ref[0].stop()
            return httpx.Response(
                200,
                json={"status": "no_work_available", "retry_after_ms": 20},
            )
        if request.url.path.endswith("/start"):
            return httpx.Response(204)
        if "/tasks/" in request.url.path and request.url.path.endswith("/heartbeat"):
            return httpx.Response(
                200,
                json={
                    "status": "renewed",
                    "lease_expires_at": (now + timedelta(seconds=30)).isoformat(),
                },
            )
        if request.url.path.endswith("/result"):
            assert payload["outcome"] == {
                "outcome": "succeeded",
                "output": {"echo": {"message": "hello"}},
            }
            return httpx.Response(
                200,
                json={
                    "protocol_version": "worker-protocol/v1",
                    "attempt_id": assignment["task"]["attempt_id"],
                    "accepted": True,
                    "duplicate": False,
                    "retry_decision": None,
                },
            )
        if request.url.path.endswith("/heartbeat"):
            return httpx.Response(
                200,
                json={
                    "protocol_version": "worker-protocol/v1",
                    "worker_id": str(worker_id),
                    "instance_id": payload["instance_id"],
                    "registration_generation": 4,
                    "sequence": payload["sequence"],
                    "duplicate": False,
                    "status": "STOPPED",
                    "last_heartbeat_at": "2026-10-24T10:00:00Z",
                    "lease_expires_at": "2026-10-24T10:00:30Z",
                    "server_time": "2026-10-24T10:00:00Z",
                },
            )
        raise AssertionError(f"unexpected request path: {request.url.path}")

    registry = WorkerRegistry()

    @registry.handler("python.agent.echo", safety=HandlerSafety.PURE)
    async def echo(payload: object, context: WorkerExecutionContext) -> object:
        assert context.fencing_token == 9
        await asyncio.sleep(0.65)
        return {"echo": payload}

    config = WorkerConfig(
        coordinator_url="http://127.0.0.1:8080",
        auth_token="a" * 48,
        worker_id=worker_id,
        concurrency=1,
    )
    worker = Worker(
        registry=registry,
        config=config,
        transport=httpx.MockTransport(handle),
    )
    worker_ref.append(worker)
    asyncio.run(worker.run_async())

    assert request_log[0][1] == "/v1/workers/register"
    assert any(path.endswith("/tasks/claim") for _, path, _ in request_log)
    assert any(path.endswith("/start") for _, path, _ in request_log)
    assert any(
        "/tasks/" in path and path.endswith("/heartbeat") for _, path, _ in request_log
    )
    assert any(path.endswith("/result") for _, path, _ in request_log)
    assert request_log[-1][2]["status"] == "STOPPED"


def test_worker_survives_lost_start_acknowledgment_at_concurrency_limit() -> None:
    worker_id = UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19b9")
    worker_ref: list[Worker] = []
    claim_count = 0
    start_count = 0
    handler_invocations: list[int] = []
    lease_expires_at = datetime.now(UTC) + timedelta(seconds=30)
    assignment = {
        "status": "assigned",
        "task": {
            "protocol_version": "worker-protocol/v1",
            "worker_id": str(worker_id),
            "registration_generation": 1,
            "workflow_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19c1",
            "step_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19c2",
            "attempt_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19c3",
            "attempt_number": 1,
            "handler_id": "python.agent.noop",
            "input": {},
            "operation_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19c4",
            "fencing_token": 1,
            "lease_expires_at": lease_expires_at.isoformat(),
            "lease_heartbeat_interval_ms": 1000,
            "execution_deadline_at": (
                lease_expires_at + timedelta(seconds=30)
            ).isoformat(),
            "execution_timeout_ms": 30_000,
            "retry_policy": {
                "max_attempts": 1,
                "initial_delay_ms": 50,
                "max_delay_ms": 50,
                "backoff_multiplier_milli": 1000,
                "jitter_percent": 0,
                "retryable_error_categories": [],
                "handler_safety": "PURE",
            },
        },
    }

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal claim_count, start_count
        payload = json.loads(request.content) if request.content else None
        if request.url.path == "/v1/workers/register":
            return httpx.Response(
                200,
                json={
                    "protocol_version": "worker-protocol/v1",
                    "worker_id": str(worker_id),
                    "instance_id": payload["instance_id"],
                    "registration_generation": 1,
                    "heartbeat_interval_ms": 10_000,
                    "lease_duration_ms": 30_000,
                    "server_time": "2026-10-26T10:00:00Z",
                    "lease_expires_at": "2026-10-26T10:00:30Z",
                    "status": "REGISTERED",
                },
            )
        if request.url.path.endswith("/tasks/claim"):
            claim_count += 1
            if claim_count == 1:
                return httpx.Response(200, json=assignment)
            worker_ref[0].stop()
            return httpx.Response(
                200,
                json={"status": "no_work_available", "retry_after_ms": 20},
            )
        if request.url.path.endswith("/start"):
            start_count += 1
            raise httpx.ReadError("coordinator restarted before start acknowledgment")
        if request.url.path.endswith("/heartbeat"):
            return httpx.Response(
                200,
                json={
                    "protocol_version": "worker-protocol/v1",
                    "worker_id": str(worker_id),
                    "instance_id": payload["instance_id"],
                    "registration_generation": 1,
                    "sequence": payload["sequence"],
                    "duplicate": False,
                    "status": payload["status"],
                    "last_heartbeat_at": "2026-10-26T10:00:00Z",
                    "lease_expires_at": "2026-10-26T10:00:30Z",
                    "server_time": "2026-10-26T10:00:00Z",
                },
            )
        if request.url.path.endswith("/result"):
            raise AssertionError("handler must not run without a start acknowledgment")
        raise AssertionError(f"unexpected request path: {request.url.path}")

    registry = WorkerRegistry()

    @registry.handler("python.agent.noop", safety=HandlerSafety.PURE)
    async def noop(_payload: object, _context: WorkerExecutionContext) -> object:
        handler_invocations.append(1)
        return {"ok": True}

    worker = Worker(
        registry=registry,
        config=WorkerConfig(
            coordinator_url="http://127.0.0.1:8080",
            auth_token="a" * 48,
            worker_id=worker_id,
            concurrency=1,
        ),
        transport=httpx.MockTransport(handle),
    )
    worker_ref.append(worker)

    asyncio.run(worker.run_async())

    assert claim_count == 2
    assert start_count == 1
    assert handler_invocations == []


def test_worker_surfaces_heartbeat_lease_loss_before_clean_shutdown() -> None:
    import pytest

    from agentrix.worker.errors import WorkerLeaseLostError

    worker_id = UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19b4")

    async def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content) if request.content else None
        if request.url.path == "/v1/workers/register":
            return httpx.Response(
                200,
                json={
                    "protocol_version": "worker-protocol/v1",
                    "worker_id": str(worker_id),
                    "instance_id": payload["instance_id"],
                    "registration_generation": 1,
                    "heartbeat_interval_ms": 10,
                    "lease_duration_ms": 30_000,
                    "server_time": "2026-10-24T10:00:00Z",
                    "lease_expires_at": "2026-10-24T10:00:30Z",
                    "status": "REGISTERED",
                },
            )
        if request.url.path.endswith("/tasks/claim"):
            return httpx.Response(
                200,
                json={"status": "no_work_available", "retry_after_ms": 1000},
            )
        if request.url.path.endswith("/heartbeat"):
            if payload["status"] == "ACTIVE":
                return httpx.Response(
                    409,
                    json={
                        "error": {
                            "code": "worker_registration_expired",
                            "message": "registration is no longer active",
                        }
                    },
                )
            return httpx.Response(
                200,
                json={
                    "protocol_version": "worker-protocol/v1",
                    "worker_id": str(worker_id),
                    "instance_id": payload["instance_id"],
                    "registration_generation": 1,
                    "sequence": payload["sequence"],
                    "duplicate": False,
                    "status": "STOPPED",
                    "last_heartbeat_at": "2026-10-24T10:00:00Z",
                    "lease_expires_at": "2026-10-24T10:00:30Z",
                    "server_time": "2026-10-24T10:00:00Z",
                },
            )
        raise AssertionError(f"unexpected request path: {request.url.path}")

    worker = Worker(
        registry=WorkerRegistry(),
        config=WorkerConfig(
            coordinator_url="http://127.0.0.1:8080",
            auth_token="a" * 48,
            worker_id=worker_id,
        ),
        transport=httpx.MockTransport(handle),
    )

    with pytest.raises(WorkerLeaseLostError):
        asyncio.run(worker.run_async())


def test_worker_reports_sanitized_claim_rejection_code() -> None:
    import pytest

    from agentrix.worker.errors import WorkerProtocolError

    worker_id = UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19b6")

    async def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content) if request.content else None
        if request.url.path == "/v1/workers/register":
            return httpx.Response(
                200,
                json={
                    "protocol_version": "worker-protocol/v1",
                    "worker_id": str(worker_id),
                    "instance_id": payload["instance_id"],
                    "registration_generation": 1,
                    "heartbeat_interval_ms": 1000,
                    "lease_duration_ms": 30_000,
                    "server_time": "2026-10-24T10:00:00Z",
                    "lease_expires_at": "2026-10-24T10:00:30Z",
                    "status": "REGISTERED",
                },
            )
        if request.url.path.endswith("/tasks/claim"):
            return httpx.Response(
                409,
                json={
                    "error": {
                        "code": "inference_recovery_required",
                        "message": "blocked",
                    }
                },
            )
        if request.url.path.endswith("/heartbeat"):
            return httpx.Response(200, json={})
        raise AssertionError(f"unexpected request path: {request.url.path}")

    worker = Worker(
        registry=WorkerRegistry(),
        config=WorkerConfig(
            coordinator_url="http://127.0.0.1:8080",
            auth_token="a" * 48,
            worker_id=worker_id,
        ),
        transport=httpx.MockTransport(handle),
    )
    with pytest.raises(
        WorkerProtocolError, match="HTTP 409.*inference_recovery_required"
    ):
        asyncio.run(worker.run_async())


def test_worker_reuses_heartbeat_sequence_after_lost_acknowledgement() -> None:
    worker_id = UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19b5")
    worker_ref: list[Worker] = []
    active_sequences: list[int] = []
    acknowledged_sequence = 0
    lost_first_acknowledgement = False

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal acknowledged_sequence, lost_first_acknowledgement
        payload = json.loads(request.content) if request.content else None
        if request.url.path == "/v1/workers/register":
            return httpx.Response(
                200,
                json={
                    "protocol_version": "worker-protocol/v1",
                    "worker_id": str(worker_id),
                    "instance_id": payload["instance_id"],
                    "registration_generation": 1,
                    "heartbeat_interval_ms": 10,
                    "lease_duration_ms": 30_000,
                    "server_time": "2026-10-24T10:00:00Z",
                    "lease_expires_at": "2026-10-24T10:00:30Z",
                    "status": "REGISTERED",
                },
            )
        if request.url.path.endswith("/tasks/claim"):
            return httpx.Response(
                200,
                json={"status": "no_work_available", "retry_after_ms": 1000},
            )
        if request.url.path.endswith("/heartbeat"):
            sequence = payload["sequence"]
            if payload["status"] == "ACTIVE":
                active_sequences.append(sequence)
                if not lost_first_acknowledgement:
                    lost_first_acknowledgement = True
                    raise httpx.ReadTimeout("simulated heartbeat acknowledgment loss")
                if sequence == acknowledged_sequence:
                    duplicate = True
                elif sequence == acknowledged_sequence + 1:
                    acknowledged_sequence = sequence
                    duplicate = False
                    if sequence == 2:
                        worker_ref[0].stop()
                else:
                    return httpx.Response(
                        409,
                        json={
                            "error": {
                                "code": "heartbeat_sequence_stale",
                                "message": "heartbeat sequence is not current",
                            }
                        },
                    )
            else:
                duplicate = False
            return httpx.Response(
                200,
                json={
                    "protocol_version": "worker-protocol/v1",
                    "worker_id": str(worker_id),
                    "instance_id": payload["instance_id"],
                    "registration_generation": 1,
                    "sequence": sequence,
                    "duplicate": duplicate,
                    "status": payload["status"],
                    "last_heartbeat_at": "2026-10-24T10:00:00Z",
                    "lease_expires_at": "2026-10-24T10:00:30Z",
                    "server_time": "2026-10-24T10:00:00Z",
                },
            )
        raise AssertionError(f"unexpected request path: {request.url.path}")

    worker = Worker(
        registry=WorkerRegistry(),
        config=WorkerConfig(
            coordinator_url="http://127.0.0.1:8080",
            auth_token="a" * 48,
            worker_id=worker_id,
        ),
        transport=httpx.MockTransport(handle),
    )
    worker_ref.append(worker)

    asyncio.run(worker.run_async())

    assert active_sequences[:3] == [1, 1, 2]
