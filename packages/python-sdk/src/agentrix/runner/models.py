"""Typed outcomes for a local agent invocation."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from agentrix.adapters.context import AgentOutput


class RunStatus(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    INVOCATION_SUCCEEDED = "INVOCATION_SUCCEEDED"
    PASSED = "PASSED"
    FAILED = "FAILED"
    ERROR = "ERROR"
    TIMED_OUT = "TIMED_OUT"


class ExecutionErrorCode(StrEnum):
    AGENT_NOT_FOUND = "agent_not_found"
    INVALID_CONTEXT = "invalid_context"
    AGENT_EXCEPTION = "agent_exception"
    INVALID_OUTPUT = "invalid_output"
    TIMEOUT = "timeout"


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
    output: AgentOutput | None = None
    error: ExecutionError | None = None
    elapsed_seconds: float = Field(ge=0)
