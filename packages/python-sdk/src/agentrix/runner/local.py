"""Local orchestration for registered sync and async Python agents."""

import asyncio
import copy
import inspect
import time
from collections.abc import Awaitable, Mapping
from typing import Any, cast
from uuid import uuid4

from pydantic import ConfigDict, TypeAdapter, ValidationError

from agentrix.adapters.context import AgentOutput, ExecutionContext, ToolHandle
from agentrix.adapters.registry import AgentNotFoundError, AgentRegistry
from agentrix.runner.models import (
    ExecutionError,
    ExecutionErrorCode,
    ExecutionResult,
    RunStatus,
)
from agentrix.scenarios.models import Scenario

_OUTPUT_ADAPTER: TypeAdapter[AgentOutput] = TypeAdapter(
    cast(Any, AgentOutput), config=ConfigDict(strict=True, allow_inf_nan=False)
)


class LocalRunner:
    """Run an agent once; assertion evaluation and simulation are out of scope."""

    def __init__(self, registry: AgentRegistry) -> None:
        self._registry = registry

    async def run(
        self,
        scenario: Scenario,
        *,
        tool_handles: Mapping[str, ToolHandle] | None = None,
    ) -> ExecutionResult:
        if not isinstance(scenario, Scenario):
            raise TypeError("scenario must be a validated Scenario")

        run_id = str(uuid4())
        started = time.monotonic()
        try:
            agent = self._registry.get(scenario.agent)
        except AgentNotFoundError:
            return self._result(
                scenario,
                run_id,
                started,
                RunStatus.ERROR,
                error=ExecutionError(
                    code=ExecutionErrorCode.AGENT_NOT_FOUND,
                    message="Scenario agent is not registered.",
                ),
            )

        try:
            context = ExecutionContext(
                run_id=run_id,
                agent_name=scenario.agent,
                tool_handles={} if tool_handles is None else tool_handles,
            )
        except (TypeError, ValueError):
            return self._result(
                scenario,
                run_id,
                started,
                RunStatus.ERROR,
                error=ExecutionError(
                    code=ExecutionErrorCode.INVALID_CONTEXT,
                    message=(
                        "Execution context contains an invalid tool handle mapping."
                    ),
                ),
            )

        timeout = scenario.limits.timeout_seconds
        timeout_scope = asyncio.timeout(timeout) if timeout is not None else None
        returned_awaitable = False
        agent_completed = False
        try:
            if timeout_scope is None:
                returned = agent(copy.deepcopy(scenario.input), context)
                returned_awaitable = inspect.isawaitable(returned)
                raw_output = (
                    await cast(Awaitable[object], returned)
                    if returned_awaitable
                    else returned
                )
                agent_completed = True
            else:
                assert timeout is not None
                try:
                    async with timeout_scope:
                        returned = agent(copy.deepcopy(scenario.input), context)
                        returned_awaitable = inspect.isawaitable(returned)
                        raw_output = (
                            await cast(Awaitable[object], returned)
                            if returned_awaitable
                            else returned
                        )
                        agent_completed = True
                except TimeoutError as error:
                    if timeout_scope.expired():
                        return self._timed_out(
                            scenario,
                            run_id,
                            started,
                            cancellation_requested=not agent_completed,
                            agent_returned_awaitable=returned_awaitable,
                            agent_completed=agent_completed,
                        )
                    if time.monotonic() - started >= timeout:
                        return self._timed_out(
                            scenario,
                            run_id,
                            started,
                            cancellation_requested=False,
                            agent_returned_awaitable=returned_awaitable,
                            agent_completed=True,
                        )
                    return self._agent_error(scenario, run_id, started, error)
        except Exception as error:
            agent_completed = True
            if timeout is not None and time.monotonic() - started >= timeout:
                return self._timed_out(
                    scenario,
                    run_id,
                    started,
                    cancellation_requested=(
                        timeout_scope is not None and timeout_scope.expired()
                    ),
                    agent_returned_awaitable=returned_awaitable,
                    agent_completed=agent_completed,
                )
            return self._agent_error(scenario, run_id, started, error)

        try:
            output = _OUTPUT_ADAPTER.validate_python(raw_output, strict=True)
        except ValidationError:
            if timeout_scope is not None and timeout_scope.expired():
                return self._timed_out(
                    scenario,
                    run_id,
                    started,
                    cancellation_requested=False,
                    agent_returned_awaitable=returned_awaitable,
                    agent_completed=agent_completed,
                )
            if timeout is not None and time.monotonic() - started >= timeout:
                return self._timed_out(
                    scenario,
                    run_id,
                    started,
                    cancellation_requested=False,
                    agent_returned_awaitable=returned_awaitable,
                    agent_completed=agent_completed,
                )
            return self._result(
                scenario,
                run_id,
                started,
                RunStatus.ERROR,
                error=ExecutionError(
                    code=ExecutionErrorCode.INVALID_OUTPUT,
                    message="Agent output must be a JSON-compatible object.",
                ),
            )

        if timeout_scope is not None and timeout_scope.expired():
            return self._timed_out(
                scenario,
                run_id,
                started,
                output=output,
                cancellation_requested=True,
                agent_returned_awaitable=returned_awaitable,
                agent_completed=agent_completed,
            )
        if timeout is not None and time.monotonic() - started >= timeout:
            return self._timed_out(
                scenario,
                run_id,
                started,
                output=output,
                cancellation_requested=False,
                agent_returned_awaitable=returned_awaitable,
                agent_completed=agent_completed,
            )
        return self._result(
            scenario,
            run_id,
            started,
            RunStatus.INVOCATION_SUCCEEDED,
            output=output,
        )

    def _agent_error(
        self,
        scenario: Scenario,
        run_id: str,
        started: float,
        error: Exception,
    ) -> ExecutionResult:
        return self._result(
            scenario,
            run_id,
            started,
            RunStatus.ERROR,
            error=ExecutionError(
                code=ExecutionErrorCode.AGENT_EXCEPTION,
                message="Agent raised an exception; details are omitted for safety.",
                exception_type=type(error).__name__,
            ),
        )

    def _timed_out(
        self,
        scenario: Scenario,
        run_id: str,
        started: float,
        *,
        cancellation_requested: bool,
        agent_returned_awaitable: bool = False,
        agent_completed: bool = False,
        output: AgentOutput | None = None,
    ) -> ExecutionResult:
        if agent_completed and agent_returned_awaitable:
            message = (
                "Async agent completed after the timeout; cancellation does not "
                "guarantee that external effects stopped."
            )
        elif agent_completed:
            message = (
                "Synchronous agent finished after the timeout and could not be "
                "stopped safely."
            )
        elif cancellation_requested:
            message = (
                "Agent invocation exceeded the timeout; cancellation was requested."
            )
        elif agent_returned_awaitable:
            message = (
                "Async agent returned after the timeout before cancellation could "
                "be requested."
            )
        else:
            message = (
                "Synchronous agent finished after the timeout and could not be "
                "stopped safely."
            )
        return self._result(
            scenario,
            run_id,
            started,
            RunStatus.TIMED_OUT,
            output=output,
            error=ExecutionError(
                code=ExecutionErrorCode.TIMEOUT,
                message=message,
            ),
        )

    @staticmethod
    def _result(
        scenario: Scenario,
        run_id: str,
        started: float,
        status: RunStatus,
        *,
        output: AgentOutput | None = None,
        error: ExecutionError | None = None,
    ) -> ExecutionResult:
        return ExecutionResult(
            run_id=run_id,
            scenario_id=scenario.id,
            agent_name=scenario.agent,
            status=status,
            output=output,
            error=error,
            elapsed_seconds=max(0.0, time.monotonic() - started),
        )
