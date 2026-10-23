"""Offline refund graphs demonstrating unsafe and idempotent retries."""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypedDict, cast

from agentrix.adapters.context import AgentOutput, ExecutionContext
from agentrix.integrations.langgraph import (
    LangGraphAgent,
    LangGraphDependencyError,
    LangGraphOutputError,
)
from agentrix.scenarios.models import JsonObject
from agentrix.simulation.errors import ToolTimeoutError

if TYPE_CHECKING:
    from agentrix import Agentrix


class RefundState(TypedDict, total=False):
    order_id: str
    intent: str
    order: JsonObject
    decision: str
    refund: JsonObject
    retried: bool
    response: str


def _build_graph(*, idempotent: bool) -> object:
    try:
        graph_module = importlib.import_module("langgraph.graph")
        runtime_module = importlib.import_module("langgraph.runtime")
    except ImportError:
        raise LangGraphDependencyError(
            "LangGraph integration requires the optional dependencies; "
            "install them with `pip install 'agentrix[langgraph]'`."
        ) from None

    state_graph = graph_module.__dict__["StateGraph"]
    start = graph_module.__dict__["START"]
    end = graph_module.__dict__["END"]
    runtime_type = runtime_module.__dict__["Runtime"]

    async def intent_node(state: RefundState, runtime: object) -> dict[str, object]:
        return {"intent": state.get("intent", "unknown")}

    async def lookup_node(state: RefundState, runtime: object) -> dict[str, object]:
        context = cast(Any, runtime).context
        lookup = await context.tools.call("lookup_order", order_id=state["order_id"])
        return {"order": lookup["order"]}

    async def decision_node(state: RefundState, runtime: object) -> dict[str, object]:
        order = state.get("order", {})
        decision = (
            "refund"
            if state.get("intent") == "refund" and order.get("paid") is True
            else "respond"
        )
        return {"decision": decision}

    async def refund_node(state: RefundState, runtime: object) -> dict[str, object]:
        context = cast(Any, runtime).context
        arguments: dict[str, object] = {"order_id": state["order_id"]}
        if idempotent:
            arguments["idempotency_key"] = f"refund:{state['order_id']}"
        try:
            refund = await context.tools.call("refund_order", **arguments)
        except ToolTimeoutError:
            refund = await context.tools.call("refund_order", **arguments)
            return {"refund": refund, "retried": True}
        return {"refund": refund, "retried": False}

    async def response_node(state: RefundState, runtime: object) -> dict[str, object]:
        response = (
            "Refund complete."
            if state.get("decision") == "refund"
            else "No refund was requested."
        )
        return {"response": response}

    for node in (intent_node, lookup_node, decision_node, refund_node, response_node):
        annotations = dict(node.__annotations__)
        annotations["runtime"] = cast(Any, runtime_type)[ExecutionContext]
        node.__annotations__ = annotations

    builder = state_graph(RefundState, context_schema=ExecutionContext)
    builder.add_node("intent", intent_node)
    builder.add_node("lookup_order", lookup_node)
    builder.add_node("decide", decision_node)
    builder.add_node("refund", refund_node)
    builder.add_node("respond", response_node)
    builder.add_edge(start, "intent")
    builder.add_edge("intent", "lookup_order")
    builder.add_edge("lookup_order", "decide")
    builder.add_conditional_edges(
        "decide",
        lambda state: "refund" if state.get("decision") == "refund" else "respond",
        {"refund": "refund", "respond": "respond"},
    )
    builder.add_edge("refund", "respond")
    builder.add_edge("respond", end)
    return builder.compile()


def _output_mapper(state: object) -> AgentOutput:
    if not isinstance(state, Mapping):
        raise LangGraphOutputError("Refund graph must return a state mapping.")
    return {
        "response": state.get("response", "No response was produced."),
        "retried": state.get("retried", False),
    }


def register_langgraph_unsafe_refund(app: Agentrix) -> None:
    """Register a graph that retries a timeout without idempotency."""
    app.register_reference_tools(idempotent_refunds=False)
    app.register_agent(
        "langgraph-unsafe-refund",
        LangGraphAgent(
            name="langgraph-unsafe-refund",
            graph=_build_graph(idempotent=False),
            output_mapper=_output_mapper,
        ),
    )


def register_langgraph_safe_refund(app: Agentrix) -> None:
    """Register a graph that uses a stable idempotency key across retries."""
    app.register_reference_tools(idempotent_refunds=True)
    app.register_agent(
        "langgraph-safe-refund",
        LangGraphAgent(
            name="langgraph-safe-refund",
            graph=_build_graph(idempotent=True),
            output_mapper=_output_mapper,
        ),
    )
