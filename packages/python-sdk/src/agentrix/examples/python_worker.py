"""Trusted example registries for standalone Python worker processes."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, NotRequired, TypedDict, cast

from pydantic import BaseModel, ConfigDict

from agentrix.adapters.context import ExecutionContext
from agentrix.integrations.langchain import LangChainRunnableAgent
from agentrix.integrations.langgraph import LangGraphAgent
from agentrix.scenarios.models import JsonObject, JsonValue
from agentrix.simulation.context import ToolExecutionContext
from agentrix.simulation.tools import ToolRegistry
from agentrix.worker.integrations import (
    make_langchain_worker_handler,
    make_langgraph_worker_handler,
)
from agentrix.worker.registry import (
    HandlerSafety,
    WorkerExecutionContext,
    WorkerRegistry,
)


class _EchoArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    value: JsonValue


class _GraphState(TypedDict):
    value: JsonValue
    tool_result: NotRequired[JsonObject]
    result: NotRequired[JsonValue]


class _WaitingGraphState(TypedDict):
    value: JsonValue


def _tool_registry() -> ToolRegistry:
    tools = ToolRegistry()

    async def echo_tool(
        arguments: _EchoArguments, context: ToolExecutionContext
    ) -> JsonObject:
        return {"value": arguments.value}

    tools.register("worker_echo", _EchoArguments, echo_tool)
    return tools


def build_registry() -> WorkerRegistry:
    """Return the dependency-free pure echo worker registry."""
    registry = WorkerRegistry()

    async def echo(
        payload: JsonValue | None, context: WorkerExecutionContext
    ) -> JsonValue:
        return {"echo": payload}

    registry.register("python.agent.echo", echo, safety=HandlerSafety.PURE)
    return registry


def build_crash_recovery_registry() -> WorkerRegistry:
    """Build a pure handler that completes only after its first attempt is lost."""
    registry = WorkerRegistry()

    async def recover(
        payload: JsonValue | None, context: WorkerExecutionContext
    ) -> JsonValue:
        if context.attempt_number == 1 and payload == {"wait_for_recovery": True}:
            await asyncio.Event().wait()
        return {"attempt": context.attempt_number, "input": payload}

    registry.register(
        "python.agent.recover_after_crash", recover, safety=HandlerSafety.PURE
    )
    return registry


def build_langgraph_registry() -> WorkerRegistry:
    """Build a deterministic graph handler using the per-attempt tool boundary."""
    try:
        from langgraph.graph import END, START, StateGraph
        from langgraph.runtime import Runtime
    except ImportError:
        from agentrix.integrations.langgraph import LangGraphDependencyError

        raise LangGraphDependencyError(
            "Install `agentrix[langgraph]` to run this worker example."
        ) from None

    async def plan(state: _GraphState) -> dict[str, object]:
        return {"value": state["value"]}

    async def invoke_tool(state: _GraphState, runtime: object) -> dict[str, object]:
        runtime_context = cast(Any, runtime)
        context = runtime_context.context
        result = await context.tools.call("worker_echo", value=state["value"])
        return {"tool_result": result}

    async def finish(state: _GraphState) -> dict[str, object]:
        return {"result": state["tool_result"]["value"]}

    annotations = dict(invoke_tool.__annotations__)
    annotations["runtime"] = cast(Any, Runtime)[ExecutionContext]
    invoke_tool.__annotations__ = annotations

    graph = StateGraph(_GraphState, context_schema=ExecutionContext)
    graph.add_node("plan", plan)
    graph.add_node("managed_tool", invoke_tool)
    graph.add_node("finish", finish)
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "managed_tool")
    graph.add_edge("managed_tool", "finish")
    graph.add_edge("finish", END)

    def output_mapper(output: object) -> Mapping[str, object]:
        if not isinstance(output, Mapping):
            raise ValueError("LangGraph worker must return a mapping")
        return {"result": output.get("result")}

    agent = LangGraphAgent(
        "python-langgraph-example",
        graph.compile(),
        output_mapper=output_mapper,
    )
    registry = WorkerRegistry()

    async def echo(
        payload: JsonValue | None, context: WorkerExecutionContext
    ) -> JsonValue:
        return {"echo": payload}

    registry.register("python.agent.echo", echo, safety=HandlerSafety.PURE)
    registry.register(
        "python.agent.langgraph_echo",
        make_langgraph_worker_handler(agent, _tool_registry()),
        safety=HandlerSafety.PURE,
    )
    return registry


def build_cancellable_langgraph_registry() -> WorkerRegistry:
    """Build a graph handler that waits cooperatively for worker cancellation."""
    try:
        from langgraph.graph import END, START, StateGraph
    except ImportError:
        from agentrix.integrations.langgraph import LangGraphDependencyError

        raise LangGraphDependencyError(
            "Install `agentrix[langgraph]` to run this worker example."
        ) from None

    async def wait_for_cancel(state: _WaitingGraphState) -> dict[str, JsonValue]:
        await asyncio.Event().wait()
        return {"value": state["value"]}

    graph = StateGraph(_WaitingGraphState)
    graph.add_node("wait", wait_for_cancel)
    graph.add_edge(START, "wait")
    graph.add_edge("wait", END)
    agent = LangGraphAgent("python-langgraph-cancellable", graph.compile())
    registry = WorkerRegistry()
    registry.register(
        "python.agent.langgraph_cancel",
        make_langgraph_worker_handler(agent, ToolRegistry()),
        safety=HandlerSafety.PURE,
    )

    async def echo(
        payload: JsonValue | None, context: WorkerExecutionContext
    ) -> JsonValue:
        return {"echo": payload}

    registry.register("python.agent.echo", echo, safety=HandlerSafety.PURE)
    return registry


def build_langchain_registry() -> WorkerRegistry:
    """Build a deterministic Runnable handler using Agentrix simulated tools."""
    try:
        from langchain_core.runnables import RunnableLambda
    except ImportError:
        from agentrix.integrations.langchain import LangChainDependencyError

        raise LangChainDependencyError(
            "Install `agentrix[langchain]` to run this worker example."
        ) from None

    def make_runnable(context: ExecutionContext) -> object:
        async def invoke(payload: object) -> JsonObject:
            if not isinstance(payload, dict) or "value" not in payload:
                raise ValueError("worker runnable requires a value field")
            return await context.tools.call("worker_echo", value=payload["value"])

        return RunnableLambda(invoke)

    agent = LangChainRunnableAgent("python-langchain-example", make_runnable)
    registry = WorkerRegistry()
    registry.register(
        "python.agent.langchain_echo",
        make_langchain_worker_handler(agent, _tool_registry()),
        safety=HandlerSafety.PURE,
    )
    return registry
