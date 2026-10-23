"""Local orchestration for registered sync and async Python agents."""

import asyncio
import copy
import inspect
import time
from collections.abc import Awaitable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from pydantic import ConfigDict, TypeAdapter, ValidationError

from agentrix.adapters.context import AgentOutput, ExecutionContext, ToolHandle
from agentrix.adapters.registry import AgentNotFoundError, AgentRegistry
from agentrix.evaluation import evaluate_assertions
from agentrix.managed.providers import ModelProviderRegistry
from agentrix.managed.retrieval import RetrieverRegistry
from agentrix.recording.capture import RecordingCapture
from agentrix.recording.errors import RecordingWriteError
from agentrix.recording.models import RecordingCompleteness, RecordingFailure
from agentrix.recording.writer import RecordingWriter
from agentrix.replay.engine import ReplayRunner
from agentrix.replay.models import ReplayResult
from agentrix.runner.models import (
    ExecutionError,
    ExecutionErrorCode,
    ExecutionResult,
    InvocationOutcome,
    RunStatus,
)
from agentrix.scenarios.models import Scenario
from agentrix.simulation.faults import FaultSchedule
from agentrix.simulation.tools import SimulationSession, ToolRegistry

_OUTPUT_ADAPTER: TypeAdapter[AgentOutput] = TypeAdapter(
    cast(Any, AgentOutput), config=ConfigDict(strict=True, allow_inf_nan=False)
)


class LocalRunner:
    """Run an agent once with isolated simulation and deterministic assertions."""

    def __init__(
        self,
        registry: AgentRegistry,
        tool_registry: ToolRegistry | None = None,
        model_provider_registry: ModelProviderRegistry | None = None,
        retriever_registry: RetrieverRegistry | None = None,
        *,
        report_dir: str | Path = Path(".agentrix/runs"),
        recording_dir: str | Path = Path(".agentrix/recordings"),
    ) -> None:
        from agentrix.reports.writer import RunReportWriter

        self._registry = registry
        self._tool_registry = ToolRegistry() if tool_registry is None else tool_registry
        self._model_provider_registry = (
            ModelProviderRegistry()
            if model_provider_registry is None
            else model_provider_registry
        )
        self._retriever_registry = (
            RetrieverRegistry() if retriever_registry is None else retriever_registry
        )
        self._report_writer = RunReportWriter(report_dir)
        self._recording_writer = RecordingWriter(recording_dir)
        self._replay_runner = ReplayRunner(registry, recording_dir)

    async def replay(self, recording_id: str) -> ReplayResult:
        """Replay a recording through a managed boundary with no live tools."""
        return await self._replay_runner.replay(recording_id)

    async def run(
        self,
        scenario: Scenario,
        *,
        tool_handles: Mapping[str, ToolHandle] | None = None,
        record: bool = False,
    ) -> ExecutionResult:
        if not isinstance(scenario, Scenario):
            raise TypeError("scenario must be a validated Scenario")
        if type(record) is not bool:
            raise TypeError("record must be a boolean")

        run_id = str(uuid4())
        started = time.monotonic()
        started_at = datetime.now(UTC)
        recording = (
            RecordingCapture(
                recording_id=str(uuid4()),
                source_run_id=run_id,
                scenario_identifier=scenario.id,
                scenario_schema_version=scenario.schema_version,
                agent_identifier=scenario.agent,
                agent_input=scenario.input,
            )
            if record
            else None
        )
        fault_schedule = FaultSchedule(scenario.simulation.faults)
        simulation = SimulationSession(
            run_id,
            scenario.simulation.initial_state,
            self._tool_registry,
            faults=scenario.simulation.faults,
            max_tool_calls=scenario.limits.max_tool_calls,
            max_model_calls=scenario.limits.max_model_calls,
            max_retrieval_calls=scenario.limits.max_retrieval_calls,
            model_providers=self._model_provider_registry,
            retrievers=self._retriever_registry,
            fault_schedule=fault_schedule,
            recording=recording,
        )
        try:
            agent = self._registry.get(scenario.agent)
        except AgentNotFoundError:
            return self._result(
                scenario,
                run_id,
                started,
                started_at,
                simulation,
                RunStatus.ERROR,
                invocation_outcome=InvocationOutcome.NOT_STARTED,
                recording=recording,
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
                tools=simulation.client,
                models=simulation.models,
                retrievers=simulation.retrievers,
            )
        except (TypeError, ValueError):
            return self._result(
                scenario,
                run_id,
                started,
                started_at,
                simulation,
                RunStatus.ERROR,
                invocation_outcome=InvocationOutcome.NOT_STARTED,
                recording=recording,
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
                            started_at,
                            simulation,
                            recording=recording,
                            cancellation_requested=not agent_completed,
                            agent_returned_awaitable=returned_awaitable,
                            agent_completed=agent_completed,
                        )
                    if time.monotonic() - started >= timeout:
                        return self._timed_out(
                            scenario,
                            run_id,
                            started,
                            started_at,
                            simulation,
                            recording=recording,
                            cancellation_requested=False,
                            agent_returned_awaitable=returned_awaitable,
                            agent_completed=True,
                        )
                    return self._agent_error(
                        scenario,
                        run_id,
                        started,
                        started_at,
                        simulation,
                        recording,
                        error,
                    )
        except asyncio.CancelledError as cancellation:
            simulation.close()
            if recording is not None:
                ended_at = datetime.now(UTC)
                try:
                    recording_model = recording.build_recording(
                        run_status=RunStatus.ERROR.value,
                        invocation_outcome=InvocationOutcome.ERROR.value,
                        started_at=started_at,
                        ended_at=ended_at,
                        duration_seconds=max(0.0, time.monotonic() - started),
                    )
                    self._recording_writer.write(recording_model)
                except Exception:
                    cancellation.add_note(
                        "The requested recording could not be finalized after "
                        "cancellation."
                    )
                else:
                    cancellation.add_note(
                        f"Requested recording {recording.recording_id} was saved "
                        f"with {recording_model.completeness.status.value} capture "
                        "completeness."
                    )
            raise
        except Exception as error:
            agent_completed = True
            if timeout is not None and time.monotonic() - started >= timeout:
                return self._timed_out(
                    scenario,
                    run_id,
                    started,
                    started_at,
                    simulation,
                    recording=recording,
                    cancellation_requested=(
                        timeout_scope is not None and timeout_scope.expired()
                    ),
                    agent_returned_awaitable=returned_awaitable,
                    agent_completed=agent_completed,
                )
            return self._agent_error(
                scenario,
                run_id,
                started,
                started_at,
                simulation,
                recording,
                error,
            )

        try:
            output = _OUTPUT_ADAPTER.validate_python(raw_output, strict=True)
        except ValidationError:
            if timeout_scope is not None and timeout_scope.expired():
                return self._timed_out(
                    scenario,
                    run_id,
                    started,
                    started_at,
                    simulation,
                    recording=recording,
                    cancellation_requested=False,
                    agent_returned_awaitable=returned_awaitable,
                    agent_completed=agent_completed,
                )
            if timeout is not None and time.monotonic() - started >= timeout:
                return self._timed_out(
                    scenario,
                    run_id,
                    started,
                    started_at,
                    simulation,
                    recording=recording,
                    cancellation_requested=False,
                    agent_returned_awaitable=returned_awaitable,
                    agent_completed=agent_completed,
                )
            return self._result(
                scenario,
                run_id,
                started,
                started_at,
                simulation,
                RunStatus.ERROR,
                recording=recording,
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
                started_at,
                simulation,
                recording=recording,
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
                started_at,
                simulation,
                recording=recording,
                output=output,
                cancellation_requested=False,
                agent_returned_awaitable=returned_awaitable,
                agent_completed=agent_completed,
            )
        return self._result(
            scenario,
            run_id,
            started,
            started_at,
            simulation,
            RunStatus.PASSED,
            recording=recording,
            invocation_outcome=InvocationOutcome.SUCCEEDED,
            output=output,
        )

    def _agent_error(
        self,
        scenario: Scenario,
        run_id: str,
        started: float,
        started_at: datetime,
        simulation: SimulationSession,
        recording: RecordingCapture | None,
        error: Exception,
    ) -> ExecutionResult:
        return self._result(
            scenario,
            run_id,
            started,
            started_at,
            simulation,
            RunStatus.ERROR,
            recording=recording,
            invocation_outcome=InvocationOutcome.ERROR,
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
        started_at: datetime,
        simulation: SimulationSession,
        *,
        recording: RecordingCapture | None = None,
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
            started_at,
            simulation,
            RunStatus.TIMED_OUT,
            recording=recording,
            invocation_outcome=InvocationOutcome.TIMED_OUT,
            output=output,
            error=ExecutionError(
                code=ExecutionErrorCode.TIMEOUT,
                message=message,
            ),
        )

    def _result(
        self,
        scenario: Scenario,
        run_id: str,
        started: float,
        started_at: datetime,
        simulation: SimulationSession,
        status: RunStatus,
        *,
        recording: RecordingCapture | None = None,
        invocation_outcome: InvocationOutcome | None = None,
        output: AgentOutput | None = None,
        error: ExecutionError | None = None,
    ) -> ExecutionResult:
        if invocation_outcome is None:
            invocation_outcome = {
                RunStatus.ERROR: InvocationOutcome.ERROR,
                RunStatus.TIMED_OUT: InvocationOutcome.TIMED_OUT,
            }.get(status, InvocationOutcome.NOT_STARTED)
        unfinished_tool_calls = simulation.close()
        if unfinished_tool_calls and invocation_outcome is InvocationOutcome.SUCCEEDED:
            status = RunStatus.ERROR
            invocation_outcome = InvocationOutcome.ERROR
            error = ExecutionError(
                code=ExecutionErrorCode.UNFINISHED_TOOL_CALLS,
                message=(
                    "Agent returned while registered tool calls were unfinished; "
                    "they were cancelled and their results are not included."
                ),
            )
        final_state = simulation.snapshot_state()
        effects = simulation.snapshot_effects()
        events = simulation.snapshot_events()
        assertions = evaluate_assertions(
            scenario.assertions,
            final_state,
            effects,
            events,
            output=output,
            retrieved_document_ids=simulation.retrieved_document_ids,
        )
        if invocation_outcome is InvocationOutcome.SUCCEEDED:
            status = (
                RunStatus.PASSED
                if all(assertion.passed for assertion in assertions)
                else RunStatus.FAILED
            )
        ended_at = datetime.now(UTC)
        result = ExecutionResult(
            run_id=run_id,
            scenario_id=scenario.id,
            agent_name=scenario.agent,
            status=status,
            invocation_outcome=invocation_outcome,
            started_at=started_at,
            ended_at=ended_at,
            output=output,
            error=error,
            assertions=assertions,
            elapsed_seconds=max(0.0, time.monotonic() - started),
            simulation_state=final_state,
            effects=effects,
            events=events,
            managed_call_counts=simulation.managed_invocation_counts,
            retrieved_document_ids=simulation.retrieved_document_ids,
        )
        from agentrix.reports.builder import build_run_report
        from agentrix.reports.writer import ReportWriteError

        report = build_run_report(result, scenario)
        try:
            report_path = self._report_writer.write(report)
        except ReportWriteError:
            report_error = ExecutionError(
                code=ExecutionErrorCode.REPORT_WRITE_FAILED,
                message="Run report could not be persisted.",
            )
            if result.status in (RunStatus.PASSED, RunStatus.FAILED):
                result = result.model_copy(
                    update={
                        "status": RunStatus.ERROR,
                        "error": report_error,
                        "report_error": report_error,
                    }
                )
            else:
                result = result.model_copy(update={"report_error": report_error})
        else:
            result = result.model_copy(update={"report_path": str(report_path)})

        if recording is None:
            return result
        try:
            recording_model = recording.build_recording(
                run_status=result.status.value,
                invocation_outcome=result.invocation_outcome.value,
                started_at=result.started_at,
                ended_at=result.ended_at,
                duration_seconds=result.elapsed_seconds,
            )
            recording_path = self._recording_writer.write(recording_model)
        except RecordingWriteError:
            return result.model_copy(
                update={
                    "recording_id": recording.recording_id,
                    "recording_path": None,
                    "recording_completeness": RecordingCompleteness.FAILED,
                    "recording_error": RecordingFailure(
                        code="write_failed",
                        message="Recording could not be persisted.",
                    ),
                }
            )
        except Exception:
            return result.model_copy(
                update={
                    "recording_id": recording.recording_id,
                    "recording_path": None,
                    "recording_completeness": RecordingCompleteness.FAILED,
                    "recording_error": RecordingFailure(
                        code="capture_failed",
                        message="Recording could not be finalized safely.",
                    ),
                }
            )
        return result.model_copy(
            update={
                "recording_id": recording.recording_id,
                "recording_path": str(recording_path),
                "recording_completeness": recording_model.completeness.status,
                "recording_error": recording.failure,
            }
        )
