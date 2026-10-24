from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import httpx

from agentrix.durable.client import AsyncDurableClient
from agentrix.durable.errors import CoordinatorProtocolError, WorkerInspectionAuthError


def _worker_payload(worker_id: str) -> dict[str, object]:
    timestamp = datetime.now(UTC).isoformat()
    return {
        "worker_id": worker_id,
        "instance_id": str(uuid4()),
        "protocol_version": "worker-protocol/v1",
        "runtime_version": "0.1.0",
        "capabilities": {
            "runtime": "python",
            "handler_ids": ["python.agent.echo"],
            "protocol_features": ["registration_v1", "task_execution_v1"],
            "max_concurrency": 2,
        },
        "registration_generation": 3,
        "heartbeat_sequence": 8,
        "active_attempt_count": 1,
        "status": "ACTIVE",
        "available": True,
        "registered_at": timestamp,
        "last_heartbeat_at": timestamp,
        "lease_expires_at": timestamp,
        "metadata": {"api_token": "must-not-appear-in-the-model"},
    }


def test_worker_inspection_requires_explicit_authentication() -> None:
    async def scenario() -> None:
        async with AsyncDurableClient(
            transport=httpx.MockTransport(lambda _: None)
        ) as client:
            try:
                await client.list_workers()
            except WorkerInspectionAuthError:
                return
            raise AssertionError("unauthenticated worker inspection was accepted")

    asyncio.run(scenario())


def test_worker_inspection_parses_safe_registration_fields() -> None:
    worker_id = str(uuid4())
    observed_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed_headers.append(request.headers.get("authorization"))
        if request.url.path == "/v1/workers":
            body = {"items": [_worker_payload(worker_id)], "limit": 10, "offset": 0}
        else:
            body = _worker_payload(worker_id)
        return httpx.Response(200, json=body)

    async def scenario() -> None:
        async with AsyncDurableClient(
            worker_auth_token="worker-auth-token-with-more-than-32-bytes",
            transport=httpx.MockTransport(handler),
        ) as client:
            page = await client.list_workers(limit=10)
            worker = await client.get_worker(worker_id)
            assert page.items[0].worker_id == worker.worker_id
            assert worker.status == "ACTIVE"
            assert worker.registration_generation == 3
            assert worker.active_attempt_count == 1
            assert "metadata" not in worker.model_dump()

    asyncio.run(scenario())
    assert observed_headers == [
        "Bearer worker-auth-token-with-more-than-32-bytes",
        "Bearer worker-auth-token-with-more-than-32-bytes",
    ]


def test_worker_inspection_rejects_unknown_status_and_bad_uuid() -> None:
    worker_id = str(uuid4())
    payload = _worker_payload(worker_id)
    payload["status"] = "SUSPICIOUS"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async def scenario() -> None:
        async with AsyncDurableClient(
            worker_auth_token="worker-auth-token-with-more-than-32-bytes",
            transport=httpx.MockTransport(handler),
        ) as client:
            try:
                await client.get_worker(str(uuid4()))
            except CoordinatorProtocolError:
                pass
            else:
                raise AssertionError("unknown worker state was accepted")
            try:
                await client.get_worker("../invalid")
            except ValueError:
                pass
            else:
                raise AssertionError("unsafe worker ID was accepted")

    asyncio.run(scenario())


def test_older_worker_response_does_not_invent_active_attempt_count() -> None:
    worker_id = str(uuid4())
    payload = _worker_payload(worker_id)
    payload.pop("active_attempt_count")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async def scenario() -> None:
        async with AsyncDurableClient(
            worker_auth_token="worker-auth-token-with-more-than-32-bytes",
            transport=httpx.MockTransport(handler),
        ) as client:
            worker = await client.get_worker(worker_id)
            assert worker.active_attempt_count is None

    asyncio.run(scenario())
