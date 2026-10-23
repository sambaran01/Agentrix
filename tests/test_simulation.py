import asyncio
from typing import cast

import pytest
from pydantic import BaseModel, ConfigDict, Field

from agentrix import (
    Agent,
    Agentrix,
    DuplicateToolError,
    EffectProposal,
    ExecutionContext,
    RunStatus,
    StateUpdate,
    ToolAccess,
    ToolExecutionContext,
    ToolExecutionError,
    ToolOutcome,
)
from agentrix.scenarios import Scenario


def simulation_scenario(
    *,
    initial_state: dict[str, object] | None = None,
    faults: list[dict[str, object]] | None = None,
    timeout: float = 2,
) -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "simulation-test",
            "agent": "support-agent",
            "input": {},
            "simulation": {
                "initial_state": initial_state or {},
                "faults": [] if faults is None else faults,
            },
            "assertions": [
                {"type": "max_tool_effects", "tool": "refund_order", "max": 10}
            ],
            "limits": {"timeout_seconds": timeout},
        }
    )


def orders_state() -> dict[str, object]:
    return {
        "orders": {
            "123": {"paid": True, "refunded": False},
            "unpaid": {"paid": False, "refunded": False},
        }
    }


def execute(app: Agentrix, agent: object, state: dict[str, object] | None = None):
    app.register_agent("support-agent", cast("Agent", agent))
    return asyncio.run(app.run(simulation_scenario(initial_state=state)))


def test_reference_order_lookup_is_read_only() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        return await context.tools.call("lookup_order", order_id="123")

    result = execute(app, agent, orders_state())

    assert result.status is RunStatus.PASSED
    assert result.output == {"order": {"paid": True, "refunded": False}}
    assert result.simulation_state == orders_state()
    assert result.effects == ()
    assert [event.event_type for event in result.events] == [
        "tool.invoked",
        "tool.attempt_started",
        "tool.response",
    ]


def test_successful_refund_mutates_state_and_records_one_effect() -> None:
    app = Agentrix()
    app.register_reference_tools()

    def agent(input_data: dict[str, object], context: ExecutionContext):
        return context.tools.call_sync("refund_order", order_id="123")

    result = execute(app, agent, orders_state())

    assert result.status is RunStatus.PASSED
    assert result.simulation_state["orders"]["123"]["refunded"] is True
    assert result.simulation_state["orders"]["123"]["refund_count"] == 1
    assert len(result.effects) == 1
    effect = result.effects[0]
    assert effect.run_id == result.run_id
    assert effect.tool_name == "refund_order"
    assert effect.invocation_id
    assert effect.attempt_id
    assert effect.idempotency_key is None
    assert effect.metadata == {"kind": "refund", "order_id": "123", "refund_number": 1}
    assert effect.sequence == 3
    assert result.events[2].event_type == "tool.effect_committed"
    assert result.events[2].effect_id == effect.effect_id
    assert result.events[-1].event_type == "tool.response"


def test_two_non_idempotent_refunds_create_two_effects() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        first = await context.tools.call("refund_order", order_id="123")
        second = await context.tools.call("refund_order", order_id="123")
        return {"first": first, "second": second}

    result = execute(app, agent, orders_state())

    assert len(result.effects) == 2
    assert [effect.metadata["refund_number"] for effect in result.effects] == [1, 2]
    assert len({effect.effect_id for effect in result.effects}) == 2
    assert len({effect.invocation_id for effect in result.effects}) == 2
    assert len({effect.attempt_id for effect in result.effects}) == 2
    assert result.simulation_state["orders"]["123"]["refund_count"] == 2
    assert result.simulation_state["orders"]["123"]["refunded"] is True


def test_repeated_idempotent_refund_key_reuses_result_without_second_effect() -> None:
    app = Agentrix()
    app.register_reference_tools(idempotent_refunds=True)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        first = await context.tools.call(
            "refund_order", order_id="123", idempotency_key="refund-123"
        )
        second = await context.tools.call(
            "refund_order", order_id="123", idempotency_key="refund-123"
        )
        return {"first": first, "second": second}

    result = execute(app, agent, orders_state())

    assert result.output is not None
    assert result.output["first"] == result.output["second"]
    assert len(result.effects) == 1
    assert result.effects[0].idempotency_key == "refund-123"
    assert result.simulation_state["orders"]["123"]["refund_count"] == 1
    assert (
        sum(event.event_type == "tool.attempt_started" for event in result.events) == 1
    )
    assert result.events[-1].event_type == "tool.response"
    assert result.events[-1].metadata == {"idempotent_replay": True}


def test_different_idempotency_keys_create_distinct_effects() -> None:
    app = Agentrix()
    app.register_reference_tools(idempotent_refunds=True)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        await context.tools.call(
            "refund_order", order_id="123", idempotency_key="intent-a"
        )
        await context.tools.call(
            "refund_order", order_id="123", idempotency_key="intent-b"
        )
        return {"ok": True}

    result = execute(app, agent, orders_state())

    assert len(result.effects) == 2
    assert {effect.idempotency_key for effect in result.effects} == {
        "intent-a",
        "intent-b",
    }


def test_idempotency_keys_are_scoped_to_tool_and_run() -> None:
    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

        value: int

    def first_tool(arguments: Arguments, context: ToolExecutionContext):
        return ToolOutcome(
            output={"tool": "first"},
            effects=(EffectProposal(metadata={"tool": "first"}),),
        )

    def second_tool(arguments: Arguments, context: ToolExecutionContext):
        return ToolOutcome(
            output={"tool": "second"},
            effects=(EffectProposal(metadata={"tool": "second"}),),
        )

    app = Agentrix()
    app.register_tool("first", Arguments, first_tool, idempotent=True)
    app.register_tool("second", Arguments, second_tool, idempotent=True)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        for name in ("first", "first", "second", "second"):
            await context.tools.call(name, value=1, idempotency_key="same-key")
        return {"ok": True}

    first_run = execute(app, agent)
    second_run = asyncio.run(app.run(simulation_scenario()))

    assert len(first_run.effects) == 2
    assert {effect.tool_name for effect in first_run.effects} == {"first", "second"}
    assert len(second_run.effects) == 2
    assert first_run.run_id != second_run.run_id
    assert {effect.run_id for effect in second_run.effects} == {second_run.run_id}


def test_reusing_idempotency_key_with_different_arguments_is_rejected() -> None:
    app = Agentrix()
    app.register_reference_tools(idempotent_refunds=True)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        await context.tools.call(
            "refund_order", order_id="123", idempotency_key="same-intent"
        )
        try:
            await context.tools.call(
                "refund_order", order_id="unpaid", idempotency_key="same-intent"
            )
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = execute(app, agent, orders_state())

    assert result.output == {"code": "idempotency_key_conflict"}
    assert len(result.effects) == 1
    assert result.events[-1].attempt_id is None
    assert result.events[-1].error_code == "idempotency_key_conflict"


@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        ("lookup_order", {"order_id": "missing"}),
        ("refund_order", {"order_id": "unpaid"}),
    ],
)
def test_missing_or_ineligible_order_is_a_tool_error_without_effect(
    tool_name: str, arguments: dict[str, object]
) -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call(tool_name, **arguments)
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = execute(app, agent, orders_state())

    assert result.output == {"code": "tool_rejected"}
    assert result.effects == ()
    assert result.events[-1].event_type == "tool.error"


def test_unknown_tool_is_reported_without_attempt_or_effect() -> None:
    app = Agentrix()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("not_registered")
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = execute(app, agent)

    assert result.output == {"code": "unknown_tool"}
    assert result.effects == ()
    assert [event.event_type for event in result.events] == [
        "tool.invoked",
        "tool.error",
    ]


def test_duplicate_tool_registration_is_rejected() -> None:
    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

        value: int

    def handler(arguments: Arguments, context: ToolExecutionContext):
        return {"value": arguments.value}

    app = Agentrix()
    app.register_tool("example", Arguments, handler)

    with pytest.raises(DuplicateToolError, match="already registered"):
        app.register_tool("example", Arguments, handler)


def test_execution_context_rejects_invalid_tool_access() -> None:
    with pytest.raises(ValueError, match="call and call_sync"):
        ExecutionContext(
            run_id="run-id",
            agent_name="support-agent",
            tools=cast("ToolAccess", object()),
        )


def test_handler_exception_is_redacted_and_does_not_commit() -> None:
    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

        value: int

    def handler(arguments: Arguments, context: ToolExecutionContext):
        raise RuntimeError("sensitive value")

    app = Agentrix()
    app.register_tool("broken", Arguments, handler)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("broken", value=1)
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = execute(app, agent, {"counter": 0})

    assert result.output == {"code": "handler_error"}
    assert result.effects == ()
    assert result.simulation_state == {"counter": 0}
    assert result.events[-1].exception_type == "RuntimeError"
    assert "sensitive value" not in result.model_dump_json()


def test_invalid_arguments_are_reported_without_leaking_values() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("refund_order", order_id=123)
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = execute(app, agent, orders_state())

    assert result.output == {"code": "invalid_arguments"}
    assert result.effects == ()
    assert result.events[-1].event_type == "tool.error"
    assert result.events[-1].attempt_id is None


def test_invalid_idempotency_key_is_structured_and_does_not_leak_into_events() -> None:
    app = Agentrix()
    app.register_reference_tools(idempotent_refunds=True)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call(
                "refund_order", order_id="123", idempotency_key=cast("str", 7)
            )
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = execute(app, agent, orders_state())

    assert result.output == {"code": "invalid_idempotency_key"}
    assert result.effects == ()
    assert result.events[-1].event_type == "tool.error"
    assert result.events[-1].idempotency_key is None


def test_sync_agent_rejects_async_tool_handler_without_leaking_coroutine() -> None:
    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

        value: int

    async def handler(arguments: Arguments, context: ToolExecutionContext):
        return {"value": arguments.value}

    app = Agentrix()
    app.register_tool("async_only", Arguments, handler)

    def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            context.tools.call_sync("async_only", value=1)
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = execute(app, agent)

    assert result.output == {"code": "async_handler_in_sync_call"}
    assert result.effects == ()
    assert result.events[-1].event_type == "tool.error"


def test_async_timeout_cancels_handler_without_committing_effect() -> None:
    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

        value: int

    async def handler(arguments: Arguments, context: ToolExecutionContext):
        await asyncio.sleep(2)
        return ToolOutcome(
            output={"value": arguments.value},
            effects=(EffectProposal(metadata={"value": arguments.value}),),
        )

    app = Agentrix()
    app.register_tool("slow", Arguments, handler)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        return await context.tools.call("slow", value=1)

    app.register_agent("support-agent", agent)
    result = asyncio.run(
        app.run(simulation_scenario(initial_state={"value": 0}, timeout=0.01))
    )

    assert result.status is RunStatus.TIMED_OUT
    assert result.simulation_state == {"value": 0}
    assert result.effects == ()
    assert result.events[-1].event_type == "tool.error"
    assert result.events[-1].error_code == "cancelled"


def test_state_and_effect_commit_are_atomic_when_update_path_is_invalid() -> None:
    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

        value: int

    def handler(arguments: Arguments, context: ToolExecutionContext):
        return ToolOutcome(
            output={"ok": True},
            effects=(
                EffectProposal(
                    metadata={"kind": "invalid"},
                    state_updates=(StateUpdate(path=("missing", "value"), value=1),),
                ),
            ),
        )

    app = Agentrix()
    app.register_tool("invalid_update", Arguments, handler)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("invalid_update", value=1)
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = execute(app, agent, {"counter": 0})

    assert result.output == {"code": "invalid_effect"}
    assert result.simulation_state == {"counter": 0}
    assert result.effects == ()
    assert result.events[-1].event_type == "tool.error"


def test_async_tool_calls_are_serialized_and_event_sequences_are_ordered() -> None:
    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

        amount: int = Field(gt=0)

    active_handlers = 0
    maximum_active_handlers = 0

    async def handler(arguments: Arguments, context: ToolExecutionContext):
        nonlocal active_handlers, maximum_active_handlers
        active_handlers += 1
        maximum_active_handlers = max(maximum_active_handlers, active_handlers)
        await asyncio.sleep(0)
        current = cast("int", context.state["counter"])
        active_handlers -= 1
        return ToolOutcome(
            output={"counter": current + arguments.amount},
            effects=(
                EffectProposal(
                    metadata={"amount": arguments.amount},
                    state_updates=(
                        StateUpdate(
                            path=("counter",), value=current + arguments.amount
                        ),
                    ),
                ),
            ),
        )

    app = Agentrix()
    app.register_tool("increment", Arguments, handler)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        results = await asyncio.gather(
            *(context.tools.call("increment", amount=1) for _ in range(10))
        )
        return {"calls": len(results)}

    result = execute(app, agent, {"counter": 0})

    assert result.status is RunStatus.PASSED
    assert result.simulation_state["counter"] == 10
    assert len(result.effects) == 10
    assert maximum_active_handlers == 1
    assert [event.sequence for event in result.events] == list(
        range(1, len(result.events) + 1)
    )
    assert [event.event_type for event in result.events].count("tool.invoked") == 10
    for effect in result.effects:
        invocation_events = [
            event
            for event in result.events
            if event.invocation_id == effect.invocation_id
        ]
        assert [event.event_type for event in invocation_events] == [
            "tool.invoked",
            "tool.attempt_started",
            "tool.effect_committed",
            "tool.response",
        ]
        assert invocation_events[2].sequence == effect.sequence


def test_synchronous_agent_can_call_simulated_tool_and_each_run_is_isolated() -> None:
    app = Agentrix()
    app.register_reference_tools()

    def agent(input_data: dict[str, object], context: ExecutionContext):
        return context.tools.call_sync("refund_order", order_id="123")

    initial_state = orders_state()
    scenario = simulation_scenario(initial_state=initial_state)
    app.register_agent("support-agent", agent)
    first = asyncio.run(app.run(scenario))
    second = asyncio.run(app.run(scenario))

    assert first.status is RunStatus.PASSED
    assert first.simulation_state["orders"]["123"]["refund_count"] == 1
    assert second.status is RunStatus.PASSED
    assert second.simulation_state["orders"]["123"]["refund_count"] == 1
    assert second.effects[0].run_id == second.run_id
    assert initial_state["orders"]["123"]["refunded"] is False
    assert scenario.simulation.initial_state["orders"]["123"]["refunded"] is False


def test_async_agent_can_call_simulated_tool_and_reports_scenario_status() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        order = await context.tools.call("lookup_order", order_id="123")
        return {"order": order["order"]}

    result = execute(app, agent, orders_state())

    assert result.status is RunStatus.PASSED
    assert result.invocation_outcome == "succeeded"
    assert result.output == {"order": {"paid": True, "refunded": False}}
