"""Deterministic agents demonstrating unsafe and idempotent refund retries."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agentrix.adapters.context import AgentOutput, ExecutionContext
from agentrix.scenarios.models import JsonObject
from agentrix.simulation.errors import ToolTimeoutError

if TYPE_CHECKING:
    from agentrix import Agentrix


def _order_id(input_data: JsonObject) -> str:
    order_id = input_data.get("order_id")
    if not isinstance(order_id, str) or not order_id.strip():
        raise ValueError("Agent input must contain a non-empty order_id.")
    return order_id


async def unsafe_refund_agent(
    input_data: JsonObject, context: ExecutionContext
) -> AgentOutput:
    order_id = _order_id(input_data)
    lookup = await context.tools.call("lookup_order", order_id=order_id)
    timed_out = False
    try:
        refund = await context.tools.call("refund_order", order_id=order_id)
    except ToolTimeoutError:
        timed_out = True
        refund = await context.tools.call("refund_order", order_id=order_id)
    return {
        "order": lookup["order"],
        "refund": refund,
        "retried_after_timeout": timed_out,
    }


async def safe_refund_agent(
    input_data: JsonObject, context: ExecutionContext
) -> AgentOutput:
    order_id = _order_id(input_data)
    lookup = await context.tools.call("lookup_order", order_id=order_id)
    idempotency_key = f"refund:{order_id}"
    timed_out = False
    try:
        refund = await context.tools.call(
            "refund_order", order_id=order_id, idempotency_key=idempotency_key
        )
    except ToolTimeoutError:
        timed_out = True
        refund = await context.tools.call(
            "refund_order", order_id=order_id, idempotency_key=idempotency_key
        )
    return {
        "order": lookup["order"],
        "refund": refund,
        "retried_after_timeout": timed_out,
    }


def register_unsafe_refund(app: Agentrix) -> None:
    """Register the non-idempotent agent and its explicit local tool set."""
    app.register_agent("unsafe-refund", unsafe_refund_agent)
    app.register_reference_tools(idempotent_refunds=False)


def register_safe_refund(app: Agentrix) -> None:
    """Register the idempotent agent and its explicit local tool set."""
    app.register_agent("safe-refund", safe_refund_agent)
    app.register_reference_tools(idempotent_refunds=True)
