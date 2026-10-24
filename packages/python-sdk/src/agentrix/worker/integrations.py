"""Adapters that run trusted framework graphs inside a worker attempt."""

from __future__ import annotations

import asyncio
from time import perf_counter_ns
from typing import cast

from agentrix.adapters.context import ExecutionContext
from agentrix.integrations.langchain import LangChainRunnableAgent
from agentrix.integrations.langgraph import LangGraphAgent
from agentrix.managed.providers import ModelProviderRegistry
from agentrix.managed.retrieval import RetrieverRegistry
from agentrix.scenarios.models import Fault, JsonObject
from agentrix.simulation.tools import SimulationSession, ToolRegistry

from .registry import WorkerCallable, WorkerExecutionContext


def make_langgraph_worker_handler(
    agent: LangGraphAgent,
    tools: ToolRegistry,
    *,
    retrievers: RetrieverRegistry | None = None,
    model_providers: ModelProviderRegistry | None = None,
    faults: tuple[Fault, ...] = (),
) -> WorkerCallable:
    """Adapt a trusted LangGraphAgent with fresh, in-memory tools per attempt.

    Simulated effects are deliberately local to this invocation and are not
    represented as durable coordinator external-effect evidence.
    """

    async def invoke(payload: object, worker_context: WorkerExecutionContext) -> object:
        input_data = _agent_input(payload)
        session = SimulationSession(
            str(worker_context.attempt_id),
            {},
            tools,
            faults=faults,
            max_tool_calls=64,
            model_providers=model_providers,
            retrievers=retrievers,
            max_model_calls=16,
            max_retrieval_calls=16,
            diagnostic_sink=worker_context.diagnostics,
        )
        agent_context = ExecutionContext(
            run_id=str(worker_context.attempt_id),
            agent_name=agent.name,
            tools=session.client,
            models=session.models,
            retrievers=session.retrievers,
            diagnostics=worker_context.diagnostics,
        )
        graph_task = asyncio.create_task(agent(input_data, agent_context))
        cancel_task = asyncio.create_task(worker_context.cancellation.wait())
        try:
            done, _ = await asyncio.wait(
                {graph_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if cancel_task in done:
                graph_task.cancel()
                await asyncio.gather(graph_task, return_exceptions=True)
                raise asyncio.CancelledError
            return await _observed_framework_call(
                agent.name, None, graph_task, worker_context
            )
        finally:
            cancel_task.cancel()
            await asyncio.gather(cancel_task, return_exceptions=True)
            session.close()

    return cast(WorkerCallable, invoke)


def make_langchain_worker_handler(
    agent: LangChainRunnableAgent,
    tools: ToolRegistry,
    *,
    retrievers: RetrieverRegistry | None = None,
    model_providers: ModelProviderRegistry | None = None,
    faults: tuple[Fault, ...] = (),
) -> WorkerCallable:
    """Adapt a trusted LangChain runnable with fresh simulated tools per attempt."""

    async def invoke(payload: object, worker_context: WorkerExecutionContext) -> object:
        input_data = _agent_input(payload)
        session = SimulationSession(
            str(worker_context.attempt_id),
            {},
            tools,
            faults=faults,
            max_tool_calls=64,
            model_providers=model_providers,
            retrievers=retrievers,
            max_model_calls=16,
            max_retrieval_calls=16,
            diagnostic_sink=worker_context.diagnostics,
        )
        agent_context = ExecutionContext(
            run_id=str(worker_context.attempt_id),
            agent_name=agent.name,
            tools=session.client,
            models=session.models,
            retrievers=session.retrievers,
            diagnostics=worker_context.diagnostics,
        )
        task = asyncio.create_task(agent(input_data, agent_context))
        cancel_task = asyncio.create_task(worker_context.cancellation.wait())
        try:
            done, _ = await asyncio.wait(
                {task, cancel_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if cancel_task in done:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise asyncio.CancelledError
            return await _observed_framework_call(
                agent.name, None, task, worker_context
            )
        finally:
            cancel_task.cancel()
            await asyncio.gather(cancel_task, return_exceptions=True)
            session.close()

    return cast(WorkerCallable, invoke)


async def _observed_framework_call(
    name: str,
    operation: str | None,
    task: asyncio.Task[object],
    worker_context: WorkerExecutionContext,
) -> object:
    started_ns = perf_counter_ns()
    try:
        result = await task
    except asyncio.CancelledError:
        if worker_context.diagnostics is not None and operation is not None:
            worker_context.diagnostics.record(
                operation,
                name,
                success=False,
                duration_ms=max(0, (perf_counter_ns() - started_ns) // 1_000_000),
                error_category="cancelled",
                cancelled=True,
            )
        raise
    except Exception:
        if worker_context.diagnostics is not None and operation is not None:
            worker_context.diagnostics.record(
                operation,
                name,
                success=False,
                duration_ms=max(0, (perf_counter_ns() - started_ns) // 1_000_000),
                error_category="framework_error",
            )
        raise
    if worker_context.diagnostics is not None and operation is not None:
        worker_context.diagnostics.record(
            operation,
            name,
            success=True,
            duration_ms=max(0, (perf_counter_ns() - started_ns) // 1_000_000),
        )
    return result


def _agent_input(value: object) -> JsonObject:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError("framework worker input must be a JSON object")
    return cast(JsonObject, value)
