import asyncio

import pytest

from agentrix.worker.registry import (
    DuplicateWorkerHandlerError,
    HandlerSafety,
    InvalidWorkerHandlerError,
    WorkerExecutionContext,
    WorkerHandlerError,
    WorkerRegistry,
)


def _context() -> WorkerExecutionContext:
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    return WorkerExecutionContext(
        workflow_id=uuid4(),
        step_id=uuid4(),
        attempt_id=uuid4(),
        attempt_number=1,
        fencing_token=1,
        operation_id=uuid4(),
        lease_expires_at=datetime.now(UTC) + timedelta(seconds=30),
        execution_deadline_at=datetime.now(UTC) + timedelta(seconds=30),
        worker_id=uuid4(),
        has_input=True,
        cancellation=asyncio.Event(),
    )


def test_registry_registers_async_and_sync_python_handlers() -> None:
    registry = WorkerRegistry()

    @registry.handler("python.agent.async", safety=HandlerSafety.PURE)
    async def async_handler(payload: object, context: WorkerExecutionContext) -> object:
        assert context.attempt_number == 1
        return {"value": payload}

    @registry.handler("python.agent.sync", safety="pure")
    def sync_handler(payload: object, context: WorkerExecutionContext) -> object:
        assert not context.cancellation.is_set()
        return {"value": payload}

    assert registry.identifiers() == ("python.agent.async", "python.agent.sync")
    assert registry.pure_identifiers() == registry.identifiers()


def test_registry_rejects_duplicates_bad_ids_and_effectful_handlers() -> None:
    registry = WorkerRegistry()

    @registry.handler("python.agent.echo", safety="pure")
    async def echo(payload: object, context: WorkerExecutionContext) -> object:
        return payload

    with pytest.raises(DuplicateWorkerHandlerError):
        registry.register("python.agent.echo", echo, safety="pure")
    with pytest.raises(InvalidWorkerHandlerError):
        registry.register("../../execute", echo, safety="pure")
    with pytest.raises(InvalidWorkerHandlerError):
        registry.register("python.agent.effect", echo, safety="effectful")


def test_registry_invokes_handler_and_sanitizes_unexpected_errors() -> None:
    registry = WorkerRegistry()

    @registry.handler("python.agent.echo", safety="pure")
    async def echo(payload: object, context: WorkerExecutionContext) -> object:
        return {"echo": payload}

    @registry.handler("python.agent.failure", safety="pure")
    async def failure(payload: object, context: WorkerExecutionContext) -> object:
        raise RuntimeError("private payload text")

    async def run() -> None:
        output = await registry.execute("python.agent.echo", {"v": 2}, _context())
        assert output == {"echo": {"v": 2}}
        with pytest.raises(WorkerHandlerError) as error:
            await registry.execute("python.agent.failure", {}, _context())
        assert error.value.error_code == "handler_error"
        assert "private payload text" not in str(error.value)

    asyncio.run(run())
