"""Deterministic order lookup and refund tools for local scenarios."""

import copy
from typing import cast

from pydantic import BaseModel, ConfigDict, field_validator

from agentrix.scenarios.models import JsonObject
from agentrix.simulation.context import ToolExecutionContext
from agentrix.simulation.effects import EffectProposal, StateUpdate, ToolOutcome
from agentrix.simulation.errors import (
    InvalidToolError,
    ToolErrorCode,
    ToolExecutionError,
)
from agentrix.simulation.tools import ToolRegistry


class OrderArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    order_id: str

    @field_validator("order_id")
    @classmethod
    def order_id_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


def lookup_order(
    arguments: OrderArguments, context: ToolExecutionContext
) -> JsonObject:
    orders = context.state.get("orders")
    if not isinstance(orders, dict):
        raise ToolExecutionError(
            "Order was not found.", code=ToolErrorCode.TOOL_REJECTED
        )
    order = orders.get(arguments.order_id)
    if not isinstance(order, dict):
        raise ToolExecutionError(
            "Order was not found.", code=ToolErrorCode.TOOL_REJECTED
        )
    return cast("JsonObject", {"order": copy.deepcopy(order)})


def refund_order(
    arguments: OrderArguments, context: ToolExecutionContext
) -> ToolOutcome:
    orders = context.state.get("orders")
    order = orders.get(arguments.order_id) if isinstance(orders, dict) else None
    if not isinstance(order, dict):
        raise ToolExecutionError(
            "Order was not found.", code=ToolErrorCode.TOOL_REJECTED
        )
    if order.get("paid") is not True:
        raise ToolExecutionError(
            "Only paid orders can be refunded.", code=ToolErrorCode.TOOL_REJECTED
        )
    if not isinstance(order.get("refunded"), bool):
        raise ToolExecutionError(
            "Order refund state is invalid.", code=ToolErrorCode.TOOL_REJECTED
        )
    refund_count = order.get("refund_count", 0)
    if type(refund_count) is not int or refund_count < 0:
        raise ToolExecutionError(
            "Order refund count is invalid.", code=ToolErrorCode.TOOL_REJECTED
        )
    next_refund_count = refund_count + 1
    return ToolOutcome(
        output={
            "order_id": arguments.order_id,
            "refunded": True,
            "refund_number": next_refund_count,
        },
        effects=(
            EffectProposal(
                metadata={
                    "kind": "refund",
                    "order_id": arguments.order_id,
                    "refund_number": next_refund_count,
                },
                state_updates=(
                    StateUpdate(
                        path=("orders", arguments.order_id, "refunded"), value=True
                    ),
                    StateUpdate(
                        path=("orders", arguments.order_id, "refund_count"),
                        value=next_refund_count,
                    ),
                ),
            ),
        ),
    )


def register_reference_tools(
    registry: ToolRegistry, *, idempotent_refunds: bool = False
) -> None:
    """Register deterministic order tools; refund idempotency is opt-in."""
    if type(idempotent_refunds) is not bool:
        raise InvalidToolError("idempotent_refunds must be a boolean.")
    registry.register("lookup_order", OrderArguments, lookup_order)
    registry.register(
        "refund_order",
        OrderArguments,
        refund_order,
        idempotent=idempotent_refunds,
    )
