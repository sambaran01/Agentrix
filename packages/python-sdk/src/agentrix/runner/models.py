"""Typed outcomes for a local agent invocation."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from agentrix.adapters.context import AgentOutput
from agentrix.evaluation.models import AssertionResult
from agentrix.recording.models import RecordingCompleteness, RecordingFailure
from agentrix.scenarios.models import JsonObject
from agentrix.simulation.effects import EffectRecord
from agentrix.simulation.events import SimulationEvent


class RunStatus(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    ERROR = "ERROR"
    TIMED_OUT = "TIMED_OUT"


class InvocationOutcome(StrEnum):
    NOT_STARTED = "not_started"
    SUCCEEDED = "succeeded"
    ERROR = "error"
    TIMED_OUT = "timed_out"


class ExecutionErrorCode(StrEnum):
    AGENT_NOT_FOUND = "agent_not_found"
    INVALID_CONTEXT = "invalid_context"
    AGENT_EXCEPTION = "agent_exception"
    INVALID_OUTPUT = "invalid_output"
    TIMEOUT = "timeout"
    REPORT_WRITE_FAILED = "report_write_failed"
    UNFINISHED_TOOL_CALLS = "unfinished_tool_calls"


class ExecutionError(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    code: ExecutionErrorCode
    message: str
    exception_type: str | None = None


class ExecutionResult(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False
    )

    run_id: str
    scenario_id: str
    agent_name: str
    status: RunStatus
    invocation_outcome: InvocationOutcome
    started_at: datetime
    ended_at: datetime
    output: AgentOutput | None = None
    error: ExecutionError | None = None
    assertions: tuple[AssertionResult, ...] = ()
    elapsed_seconds: float = Field(ge=0)
    simulation_state: JsonObject = Field(default_factory=dict)
    effects: tuple[EffectRecord, ...] = ()
    events: tuple[SimulationEvent, ...] = ()
    managed_call_counts: dict[str, int] = Field(default_factory=dict)
    retrieved_document_ids: tuple[str, ...] = ()
    report_path: str | None = None
    report_error: ExecutionError | None = None
    recording_id: str | None = None
    recording_path: str | None = None
    recording_completeness: RecordingCompleteness | None = None
    recording_error: RecordingFailure | None = None
