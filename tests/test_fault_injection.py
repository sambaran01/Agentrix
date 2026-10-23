import asyncio
from typing import cast

from pydantic import BaseModel, ConfigDict

from agentrix import (
    Agent,
    Agentrix,
    ExecutionContext,
    RunStatus,
    SimulatedServiceError,
    ToolCallLimitError,
    ToolExecutionContext,
    ToolExecutionError,
    ToolTimeoutError,
)
from agentrix.scenarios import Scenario


def scenario(
    *,
    faults: list[dict[str, object]] | None = None,
    max_tool_calls: int | None = None,
    initial_state: dict[str, object] | None = None,
) -> Scenario:
    limits: dict[str, object] = {"timeout_seconds": 2}
    if max_tool_calls is not None:
        limits["max_tool_calls"] = max_tool_calls
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "fault-injection-test",
            "agent": "support-agent",
            "input": {},
            "simulation": {
                "initial_state": initial_state or {},
                "faults": [] if faults is None else faults,
            },
            "assertions": [
                {"type": "max_tool_effects", "tool": "refund_order", "max": 10}
            ],
            "limits": limits,
        }
    )


def order_state() -> dict[str, object]:
    return {"orders": {"123": {"paid": True, "refunded": False}}}


def run(app: Agentrix, agent: object, test_scenario: Scenario):
    app.register_agent("support-agent", cast("Agent", agent))
    return asyncio.run(app.run(test_scenario))


def test_fault_matches_the_configured_per_tool_attempt_occurrence() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        await context.tools.call("lookup_order", order_id="123")
        outcomes: list[str] = []
        for _ in range(3):
            try:
                await context.tools.call("refund_order", order_id="123")
            except ToolExecutionError as error:
                outcomes.append(error.code)
            else:
                outcomes.append("success")
        return {"outcomes": outcomes}

    result = run(
        app,
        agent,
        scenario(
            initial_state=order_state(),
            faults=[
                {
                    "tool": "refund_order",
                    "occurrence": 2,
                    "behavior": "timeout_before_execution",
                }
            ],
        ),
    )

    assert result.output == {"outcomes": ["success", "injected_timeout", "success"]}
    assert len(result.effects) == 2
    assert result.simulation_state["orders"]["123"]["refund_count"] == 2
    assert (
        sum(
            event.event_type == "tool.attempt_started"
            and event.tool_name == "refund_order"
            for event in result.events
        )
        == 3
    )
    assert [
        event.metadata["fault_behavior"]
        for event in result.events
        if "fault_behavior" in event.metadata
    ] == ["timeout_before_execution"]


def test_fault_occurrence_counters_reset_for_each_run() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("refund_order", order_id="123")
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"code": "success"}

    app.register_agent("support-agent", agent)
    test_scenario = scenario(
        initial_state=order_state(),
        faults=[
            {
                "tool": "refund_order",
                "occurrence": 1,
                "behavior": "error_response",
            }
        ],
    )

    first = asyncio.run(app.run(test_scenario))
    second = asyncio.run(app.run(test_scenario))

    assert first.output == second.output == {"code": "simulated_service_error"}
    assert first.run_id != second.run_id
    assert first.effects == second.effects == ()
    assert [event.error_code for event in first.events if event.error_code] == [
        "simulated_service_error"
    ]
    assert [event.error_code for event in second.events if event.error_code] == [
        "simulated_service_error"
    ]


def test_timeout_and_service_faults_use_distinct_typed_errors() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("refund_order", order_id="123")
        except ToolTimeoutError:
            return {"error_type": "timeout"}
        except SimulatedServiceError:
            return {"error_type": "service"}
        return {"error_type": "none"}

    app.register_agent("support-agent", agent)
    timeout_result = asyncio.run(
        app.run(
            scenario(
                initial_state=order_state(),
                faults=[
                    {
                        "tool": "refund_order",
                        "occurrence": 1,
                        "behavior": "timeout_before_execution",
                    }
                ],
            )
        )
    )
    service_error_result = asyncio.run(
        app.run(
            scenario(
                initial_state=order_state(),
                faults=[
                    {
                        "tool": "refund_order",
                        "occurrence": 1,
                        "behavior": "error_response",
                    }
                ],
            )
        )
    )

    assert timeout_result.output == {"error_type": "timeout"}
    assert service_error_result.output == {"error_type": "service"}


def test_timeout_before_execution_skips_handler_and_effects() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("refund_order", order_id="123")
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = run(
        app,
        agent,
        scenario(
            initial_state=order_state(),
            faults=[
                {
                    "tool": "refund_order",
                    "occurrence": 1,
                    "behavior": "timeout_before_execution",
                }
            ],
        ),
    )

    assert result.status is RunStatus.PASSED
    assert result.output == {"code": "injected_timeout"}
    assert result.simulation_state == order_state()
    assert result.effects == ()
    assert [event.event_type for event in result.events] == [
        "tool.invoked",
        "tool.attempt_started",
        "tool.error",
    ]


def test_timeout_after_commit_preserves_effect_and_orders_commit_before_error() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("refund_order", order_id="123")
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = run(
        app,
        agent,
        scenario(
            initial_state=order_state(),
            faults=[
                {
                    "tool": "refund_order",
                    "occurrence": 1,
                    "behavior": "timeout_after_commit",
                }
            ],
        ),
    )

    assert result.status is RunStatus.PASSED
    assert result.output == {"code": "injected_timeout"}
    assert result.simulation_state["orders"]["123"]["refunded"] is True
    assert result.simulation_state["orders"]["123"]["refund_count"] == 1
    assert len(result.effects) == 1
    assert [event.event_type for event in result.events] == [
        "tool.invoked",
        "tool.attempt_started",
        "tool.effect_committed",
        "tool.error",
    ]
    assert result.effects[0].sequence < result.events[-1].sequence
    assert result.events[-1].error_code == "injected_timeout"
    assert result.events[-1].metadata == {"fault_behavior": "timeout_after_commit"}


def test_non_idempotent_retry_after_commit_timeout_records_second_effect() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("refund_order", order_id="123")
        except ToolExecutionError:
            pass
        await context.tools.call("refund_order", order_id="123")
        return {"retried": True}

    result = run(
        app,
        agent,
        scenario(
            initial_state=order_state(),
            faults=[
                {
                    "tool": "refund_order",
                    "occurrence": 1,
                    "behavior": "timeout_after_commit",
                }
            ],
        ),
    )

    assert result.output == {"retried": True}
    assert len(result.effects) == 2
    assert [effect.metadata["refund_number"] for effect in result.effects] == [1, 2]
    assert result.simulation_state["orders"]["123"]["refund_count"] == 2


def test_idempotent_retry_after_commit_timeout_reuses_committed_result() -> None:
    app = Agentrix()
    app.register_reference_tools(idempotent_refunds=True)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call(
                "refund_order", order_id="123", idempotency_key="refund-123"
            )
        except ToolExecutionError:
            pass
        return await context.tools.call(
            "refund_order", order_id="123", idempotency_key="refund-123"
        )

    result = run(
        app,
        agent,
        scenario(
            initial_state=order_state(),
            faults=[
                {
                    "tool": "refund_order",
                    "occurrence": 1,
                    "behavior": "timeout_after_commit",
                }
            ],
        ),
    )

    assert result.output == {
        "order_id": "123",
        "refunded": True,
        "refund_number": 1,
    }
    assert len(result.effects) == 1
    assert result.simulation_state["orders"]["123"]["refund_count"] == 1
    assert (
        sum(event.event_type == "tool.attempt_started" for event in result.events) == 1
    )
    assert [event.error_code for event in result.events if event.error_code] == [
        "injected_timeout"
    ]
    assert result.events[-1].sequence > next(
        event.sequence
        for event in result.events
        if event.error_code == "injected_timeout"
    )
    assert result.events[-1].event_type == "tool.response"
    assert result.events[-1].metadata == {"idempotent_replay": True}


def test_after_commit_timeout_does_not_fabricate_effect_when_handler_fails() -> None:
    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

        value: int

    def handler(arguments: Arguments, context: ToolExecutionContext):
        raise RuntimeError("private provider detail")

    app = Agentrix()
    app.register_tool("broken", Arguments, handler)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("broken", value=1)
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = run(
        app,
        agent,
        scenario(
            faults=[
                {
                    "tool": "broken",
                    "occurrence": 1,
                    "behavior": "timeout_after_commit",
                }
            ]
        ),
    )

    assert result.output == {"code": "handler_error"}
    assert result.effects == ()
    assert result.simulation_state == {}
    assert [event.event_type for event in result.events] == [
        "tool.invoked",
        "tool.attempt_started",
        "tool.error",
    ]
    assert result.events[-1].error_code == "handler_error"


def test_after_execution_timeout_on_read_only_tool_does_not_add_effect() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("lookup_order", order_id="123")
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = run(
        app,
        agent,
        scenario(
            initial_state=order_state(),
            faults=[
                {
                    "tool": "lookup_order",
                    "occurrence": 1,
                    "behavior": "timeout_after_commit",
                }
            ],
        ),
    )

    assert result.output == {"code": "injected_timeout"}
    assert result.effects == ()
    assert result.simulation_state == order_state()
    assert result.events[-1].error_code == "injected_timeout"
    assert result.events[-1].event_type == "tool.error"


def test_error_response_skips_handler_and_commits_no_effect() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("refund_order", order_id="123")
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = run(
        app,
        agent,
        scenario(
            initial_state=order_state(),
            faults=[
                {
                    "tool": "refund_order",
                    "occurrence": 1,
                    "behavior": "error_response",
                }
            ],
        ),
    )

    assert result.output == {"code": "simulated_service_error"}
    assert result.effects == ()
    assert result.simulation_state == order_state()
    assert [event.event_type for event in result.events] == [
        "tool.invoked",
        "tool.attempt_started",
        "tool.error",
    ]
    assert result.events[-1].error_code == "simulated_service_error"


def test_sync_agent_observes_after_commit_timeout_with_committed_effect() -> None:
    app = Agentrix()
    app.register_reference_tools()

    def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            context.tools.call_sync("refund_order", order_id="123")
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = run(
        app,
        agent,
        scenario(
            initial_state=order_state(),
            faults=[
                {
                    "tool": "refund_order",
                    "occurrence": 1,
                    "behavior": "timeout_after_commit",
                }
            ],
        ),
    )

    assert result.output == {"code": "injected_timeout"}
    assert result.status is RunStatus.PASSED
    assert len(result.effects) == 1
    assert result.simulation_state["orders"]["123"]["refund_count"] == 1
    assert [event.event_type for event in result.events][-2:] == [
        "tool.effect_committed",
        "tool.error",
    ]


def test_concurrent_calls_receive_faults_by_serialized_attempt_order() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        async def call_refund() -> str:
            try:
                await context.tools.call("refund_order", order_id="123")
            except ToolExecutionError as error:
                return error.code
            return "success"

        return {"outcomes": await asyncio.gather(*(call_refund() for _ in range(5)))}

    result = run(
        app,
        agent,
        scenario(
            initial_state=order_state(),
            faults=[
                {
                    "tool": "refund_order",
                    "occurrence": 2,
                    "behavior": "timeout_before_execution",
                }
            ],
        ),
    )

    attempts = [
        event for event in result.events if event.event_type == "tool.attempt_started"
    ]
    injected_errors = [
        event for event in result.events if event.error_code == "injected_timeout"
    ]
    assert result.output == {
        "outcomes": ["success", "injected_timeout", "success", "success", "success"]
    }
    assert len(result.effects) == 4
    assert len(attempts) == 5
    assert len(injected_errors) == 1
    assert injected_errors[0].invocation_id == attempts[1].invocation_id


def test_unknown_tool_does_not_consume_a_fault_attempt() -> None:
    app = Agentrix()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        try:
            await context.tools.call("missing_tool")
        except ToolExecutionError as error:
            return {"code": error.code}
        return {"unexpected": True}

    result = run(
        app,
        agent,
        scenario(
            faults=[
                {
                    "tool": "missing_tool",
                    "occurrence": 1,
                    "behavior": "error_response",
                }
            ]
        ),
    )

    assert result.output == {"code": "unknown_tool"}
    assert result.effects == ()
    assert [event.event_type for event in result.events] == [
        "tool.invoked",
        "tool.error",
    ]


def test_max_tool_calls_counts_successful_faulted_and_failed_invocations() -> None:
    app = Agentrix()
    app.register_reference_tools()

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        outcomes: list[str] = []
        calls = (
            ("lookup_order", {"order_id": "123"}),
            ("refund_order", {"order_id": "123"}),
            ("unknown_tool", {}),
            ("refund_order", {"order_id": "123"}),
        )
        for name, arguments in calls:
            try:
                await context.tools.call(name, **arguments)
            except ToolExecutionError as error:
                outcomes.append(error.code)
                if error.code == "tool_call_limit_exceeded":
                    assert isinstance(error, ToolCallLimitError)
            else:
                outcomes.append("success")
        return {"outcomes": outcomes}

    result = run(
        app,
        agent,
        scenario(
            initial_state=order_state(),
            max_tool_calls=3,
            faults=[
                {
                    "tool": "refund_order",
                    "occurrence": 1,
                    "behavior": "error_response",
                }
            ],
        ),
    )

    assert result.output == {
        "outcomes": [
            "success",
            "simulated_service_error",
            "unknown_tool",
            "tool_call_limit_exceeded",
        ]
    }
    assert result.effects == ()
    assert sum(event.event_type == "tool.invoked" for event in result.events) == 4
    assert (
        sum(event.event_type == "tool.attempt_started" for event in result.events) == 2
    )
    assert result.events[-1].event_type == "tool.error"
    assert result.events[-1].error_code == "tool_call_limit_exceeded"
    assert result.events[-1].metadata == {
        "invocation_number": 4,
        "max_tool_calls": 3,
    }
