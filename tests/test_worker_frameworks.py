import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from agentrix.examples.python_worker import (
    build_langchain_registry,
    build_langgraph_registry,
)
from agentrix.worker.registry import WorkerExecutionContext


def _context() -> WorkerExecutionContext:
    now = datetime.now(UTC)
    return WorkerExecutionContext(
        workflow_id=uuid4(),
        step_id=uuid4(),
        attempt_id=uuid4(),
        attempt_number=1,
        fencing_token=1,
        operation_id=uuid4(),
        lease_expires_at=now + timedelta(minutes=1),
        execution_deadline_at=now + timedelta(minutes=1),
        worker_id=uuid4(),
        has_input=True,
        cancellation=asyncio.Event(),
    )


def test_langgraph_worker_adapter_uses_per_attempt_managed_tool_context() -> None:
    pytest.importorskip("langgraph")
    registry = build_langgraph_registry()

    async def run() -> None:
        result = await registry.execute(
            "python.agent.langgraph_echo", {"value": 42}, _context()
        )
        assert result == {"result": 42}

    asyncio.run(run())


def test_langchain_runnable_worker_adapter_uses_managed_tools() -> None:
    pytest.importorskip("langchain_core")
    registry = build_langchain_registry()

    async def run() -> None:
        result = await registry.execute(
            "python.agent.langchain_echo", {"value": 17}, _context()
        )
        assert result == {"value": 17}

    asyncio.run(run())
