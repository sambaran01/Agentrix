import asyncio
import json
import time
from collections.abc import Awaitable
from pathlib import Path
from typing import cast

import pytest
from pydantic import BaseModel, ConfigDict

from agentrix import Agentrix, EffectProposal, ToolExecutionContext, ToolOutcome
from agentrix.adapters import (
    AgentNotFoundError,
    DuplicateAgentError,
    InvalidAgentError,
)
from agentrix.runner import ExecutionContext, InvocationOutcome, RunStatus
from agentrix.scenarios import Scenario, load_scenario
from agentrix.simulation.tools import SimulationSession


def scenario_with_agent(agent: str = "support-agent", timeout: float = 1) -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "runner-test",
            "agent": agent,
            "input": {"message": "hello"},
            "simulation": {"initial_state": {}},
            "assertions": [{"type": "max_tool_effects", "tool": "x", "max": 0}],
            "limits": {"timeout_seconds": timeout},
        }
    )


def test_sync_agent_execution_returns_passed_scenario() -> None:
    app = Agentrix()

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        return {"reply": input_data["message"], "run_id": str(context.run_id)}

    app.register_agent("support-agent", agent)
    result = asyncio.run(app.run(scenario_with_agent()))

    assert result.status is RunStatus.PASSED
    assert result.invocation_outcome is InvocationOutcome.SUCCEEDED
    assert result.output == {"reply": "hello", "run_id": str(result.run_id)}
    assert result.error is None


def test_async_agent_execution() -> None:
    app = Agentrix()

    async def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        await asyncio.sleep(0)
        return {"reply": input_data["message"]}

    app.register_agent("support-agent", agent)
    result = asyncio.run(app.run(scenario_with_agent()))

    assert result.status is RunStatus.PASSED
    assert result.output == {"reply": "hello"}


def test_registry_registers_and_looks_up_agent() -> None:
    app = Agentrix()

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        return {"ok": True}

    app.register_agent("support-agent", agent)

    assert app.get_agent("support-agent") is agent


def test_duplicate_agent_registration_is_rejected() -> None:
    app = Agentrix()

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        return {"ok": True}

    app.register_agent("support-agent", agent)

    with pytest.raises(DuplicateAgentError, match="already registered"):
        app.register_agent("support-agent", agent)


def test_unregistered_agent_returns_structured_error() -> None:
    app = Agentrix()

    result = asyncio.run(app.run(scenario_with_agent("missing-agent")))

    assert result.status is RunStatus.ERROR
    assert result.error is not None
    assert result.error.code == "agent_not_found"

    with pytest.raises(AgentNotFoundError, match="not registered"):
        app.get_agent("missing-agent")


def test_invalid_agent_signature_is_rejected() -> None:
    app = Agentrix()

    def agent(input_data: dict[str, object]) -> dict[str, object]:
        return {"ok": True}

    with pytest.raises(InvalidAgentError, match="input and execution context"):
        app.register_agent("support-agent", agent)


@pytest.mark.parametrize("asynchronous", [False, True])
def test_agent_exception_is_redacted_and_classified(asynchronous: bool) -> None:
    app = Agentrix()

    def sync_agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        raise RuntimeError("secret-token-value")

    async def async_agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        raise RuntimeError("secret-token-value")

    app.register_agent("support-agent", async_agent if asynchronous else sync_agent)
    result = asyncio.run(app.run(scenario_with_agent()))

    assert result.status is RunStatus.ERROR
    assert result.error is not None
    assert result.error.code == "agent_exception"
    assert "secret-token-value" not in result.error.model_dump_json()


def test_async_timeout_requests_cancellation() -> None:
    app = Agentrix()
    cancellation_observed: list[bool] = []

    async def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancellation_observed.append(True)
            raise
        return {"late": True}

    app.register_agent("support-agent", agent)
    result = asyncio.run(app.run(scenario_with_agent(timeout=0.01)))

    assert result.status is RunStatus.TIMED_OUT
    assert cancellation_observed == [True]
    assert result.error is not None
    assert result.error.code == "timeout"


def test_async_agent_that_suppresses_cancellation_is_still_timed_out() -> None:
    app = Agentrix()

    async def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            return {"completed_after_cancel": True}
        return {"completed": True}

    app.register_agent("support-agent", agent)
    result = asyncio.run(app.run(scenario_with_agent(timeout=0.01)))

    assert result.status is RunStatus.TIMED_OUT
    assert result.output == {"completed_after_cancel": True}


def test_async_agent_blocking_the_event_loop_is_not_claimed_cancelled() -> None:
    app = Agentrix()

    async def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        time.sleep(0.03)
        return {"finished": True}

    app.register_agent("support-agent", agent)
    result = asyncio.run(app.run(scenario_with_agent(timeout=0.005)))

    assert result.status is RunStatus.TIMED_OUT
    assert result.error is not None
    assert "cancellation was requested" not in result.error.message


def test_sync_timeout_is_reported_without_claiming_interruption() -> None:
    app = Agentrix()

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        time.sleep(0.03)
        return {"finished": True}

    app.register_agent("support-agent", agent)
    result = asyncio.run(app.run(scenario_with_agent(timeout=0.005)))

    assert result.status is RunStatus.TIMED_OUT
    assert result.output == {"finished": True}
    assert result.error is not None
    assert "could not be stopped" in result.error.message


def test_non_json_output_is_rejected() -> None:
    app = Agentrix()

    def agent(input_data: dict[str, object], context: ExecutionContext) -> object:
        return {"unsupported": object()}

    app.register_agent("support-agent", agent)
    result = asyncio.run(app.run(scenario_with_agent()))

    assert result.status is RunStatus.ERROR
    assert result.output is None
    assert result.error is not None
    assert result.error.code == "invalid_output"


def test_run_ids_are_unique() -> None:
    app = Agentrix()

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        return {"ok": True}

    app.register_agent("support-agent", agent)
    scenario = scenario_with_agent()

    first = asyncio.run(app.run(scenario))
    second = asyncio.run(app.run(scenario))

    assert first.run_id != second.run_id


def test_runner_initializes_execution_context() -> None:
    app = Agentrix()
    observed: list[ExecutionContext] = []

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        observed.append(context)
        return {"ok": True}

    app.register_agent("support-agent", agent)
    result = asyncio.run(app.run(scenario_with_agent()))

    assert len(observed) == 1
    assert observed[0].run_id == result.run_id
    assert observed[0].agent_name == "support-agent"
    assert observed[0].tool_handles == {}


def test_runner_passes_explicit_tool_handles_in_context() -> None:
    app = Agentrix()
    observed: list[ExecutionContext] = []
    handle_calls: list[dict[str, object]] = []

    def lookup(arguments: dict[str, object]) -> dict[str, object]:
        handle_calls.append(arguments)
        return {"found": True}

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        observed.append(context)
        return {"handle_available": "lookup" in context.tool_handles}

    app.register_agent("support-agent", agent)
    result = asyncio.run(
        app.run(scenario_with_agent(), tool_handles={"lookup": lookup})
    )

    assert result.output == {"handle_available": True}
    assert observed[0].tool_handles["lookup"] is lookup
    assert handle_calls == []
    with pytest.raises(TypeError):
        observed[0].tool_handles["other"] = lookup


def test_agent_input_mutation_does_not_change_validated_scenario() -> None:
    app = Agentrix()
    scenario = scenario_with_agent()

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        input_data["message"] = "changed"
        return {"message": input_data["message"]}

    app.register_agent("support-agent", agent)
    result = asyncio.run(app.run(scenario))

    assert result.output == {"message": "changed"}
    assert scenario.input == {"message": "hello"}


def test_successful_invocation_can_fail_scenario_assertions() -> None:
    app = Agentrix()

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        return {"ok": True}

    app.register_agent("support-agent", agent)
    scenario = Scenario.model_validate(
        {
            **scenario_with_agent().model_dump(exclude_none=True),
            "assertions": [
                {"type": "final_state", "path": ["missing"], "equals": None}
            ],
        }
    )
    result = asyncio.run(app.run(scenario))

    assert result.status is RunStatus.FAILED
    assert result.invocation_outcome is InvocationOutcome.SUCCEEDED
    assert result.assertions[0].passed is False


def test_runner_accepts_scenario_from_yaml_loader() -> None:
    app = Agentrix()

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        return {"message": input_data["message"]}

    app.register_agent("support-agent", agent)
    scenario = load_scenario(
        Path(__file__).parents[1] / "scenarios" / "examples" / "refund-timeout.yaml"
    )
    scenario = scenario.model_copy(update={"agent": "support-agent"})
    result = asyncio.run(app.run(scenario))

    assert result.status is RunStatus.FAILED
    assert result.scenario_id == scenario.id


def test_invalid_execution_context_is_reported() -> None:
    app = Agentrix()

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        return {"ok": True}

    app.register_agent("support-agent", agent)
    result = asyncio.run(
        app.run(
            scenario_with_agent(),
            tool_handles=cast("dict[str, object]", {"invalid": "not-callable"}),
        )
    )

    assert result.status is RunStatus.ERROR
    assert result.error is not None
    assert result.error.code == "invalid_context"


def test_context_rejects_invalid_tool_handle_mapping() -> None:
    with pytest.raises(ValueError, match="callable"):
        ExecutionContext(run_id="run-id", agent_name="agent", tool_handles={"bad": 1})


def test_context_rejects_invalid_run_metadata() -> None:
    with pytest.raises(ValueError, match="run_id"):
        ExecutionContext(run_id=cast("str", None), agent_name="agent")


def test_detached_tool_call_cannot_commit_after_run_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Arguments(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

        value: int

    app = Agentrix(report_dir=tmp_path)
    started = asyncio.Event()
    cancellation_seen = asyncio.Event()
    release = asyncio.Event()
    tool_tasks: list[asyncio.Task[dict[str, object]]] = []
    sessions: list[SimulationSession] = []
    original_snapshot_effects = SimulationSession.snapshot_effects

    def capture_session(
        session: SimulationSession,
    ) -> tuple[object, ...]:
        sessions.append(session)
        return original_snapshot_effects(session)

    monkeypatch.setattr(SimulationSession, "snapshot_effects", capture_session)

    async def slow_tool(
        arguments: Arguments, context: ToolExecutionContext
    ) -> ToolOutcome:
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancellation_seen.set()
            await release.wait()
        return ToolOutcome(
            output={"ok": True},
            effects=(EffectProposal(metadata={"value": arguments.value}),),
        )

    async def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> dict[str, object]:
        tool_tasks.append(asyncio.create_task(context.tools.call("slow_tool", value=1)))
        await started.wait()
        return {"scheduled": True}

    app.register_tool("slow_tool", Arguments, slow_tool)
    app.register_agent("support-agent", agent)

    async def run_and_release() -> None:
        result = await app.run(scenario_with_agent())

        assert result.status is RunStatus.ERROR
        assert result.invocation_outcome is InvocationOutcome.ERROR
        assert result.error is not None
        assert result.error.code == "unfinished_tool_calls"
        assert result.effects == ()
        assert result.events[-1].error_code == "session_closed"
        assert result.report_path is not None
        report = json.loads(Path(result.report_path).read_text(encoding="utf-8"))
        assert report["status"] == "ERROR"
        assert report["effects"] == []
        assert len(sessions) == 1

        await asyncio.sleep(0)
        assert cancellation_seen.is_set()
        release.set()
        outcomes = await asyncio.gather(*tool_tasks, return_exceptions=True)
        assert isinstance(outcomes[0], BaseException)
        assert sessions[0].snapshot_effects() == ()

    asyncio.run(run_and_release())


def test_sync_agent_can_return_an_awaitable() -> None:
    app = Agentrix()

    def agent(
        input_data: dict[str, object], context: ExecutionContext
    ) -> Awaitable[dict[str, object]]:
        async def result() -> dict[str, object]:
            return {"ok": True}

        return result()

    app.register_agent("support-agent", agent)
    result = asyncio.run(app.run(scenario_with_agent()))

    assert result.status is RunStatus.PASSED
    assert result.output == {"ok": True}
