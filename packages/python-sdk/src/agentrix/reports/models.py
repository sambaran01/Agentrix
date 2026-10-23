"""Versioned JSON contract for completed local scenario runs."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agentrix.adapters.context import AgentOutput
from agentrix.evaluation.models import AssertionResult
from agentrix.runner.models import ExecutionError, InvocationOutcome, RunStatus
from agentrix.scenarios.models import JsonObject
from agentrix.simulation.effects import EffectRecord
from agentrix.simulation.events import SimulationEvent


class ReportExecutionLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    max_tool_calls: int | None = None
    timeout_seconds: int | float | None = None


class RunReport(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False
    )

    report_schema_version: Literal[1] = 1
    run_id: str
    scenario_id: str
    scenario_schema_version: int
    agent_name: str
    status: RunStatus
    invocation_outcome: InvocationOutcome
    started_at: datetime
    ended_at: datetime
    duration_seconds: float = Field(ge=0)
    agent_output: AgentOutput | None = None
    final_state: JsonObject
    events: tuple[SimulationEvent, ...]
    effects: tuple[EffectRecord, ...]
    assertions: tuple[AssertionResult, ...]
    execution_limits: ReportExecutionLimits
    error: ExecutionError | None = None
