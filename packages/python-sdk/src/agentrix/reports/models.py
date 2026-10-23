"""Versioned JSON contract for completed local scenario runs."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentrix.adapters.context import AgentOutput
from agentrix.evaluation.models import AssertionResult
from agentrix.runner.models import ExecutionError, InvocationOutcome, RunStatus
from agentrix.scenarios.models import JsonObject
from agentrix.simulation.effects import EffectRecord
from agentrix.simulation.events import SimulationEvent


class ReportExecutionLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    max_tool_calls: int | None = None
    max_model_calls: int | None = None
    max_retrieval_calls: int | None = None
    timeout_seconds: int | float | None = None


class RunReport(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False
    )

    report_schema_version: Literal[1, 2] = 1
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
    managed_call_counts: dict[str, int] | None = None
    retrieved_document_ids: tuple[str, ...] | None = None
    execution_limits: ReportExecutionLimits
    error: ExecutionError | None = None

    @model_validator(mode="after")
    def lifecycle_fields_must_be_consistent(self) -> "RunReport":
        if self.report_schema_version == 1 and (
            self.execution_limits.max_model_calls is not None
            or self.execution_limits.max_retrieval_calls is not None
            or self.managed_call_counts is not None
            or self.retrieved_document_ids is not None
            or any(
                assertion.assertion_type in ("final_output", "citations_supported")
                for assertion in self.assertions
            )
        ):
            raise ValueError("schema-v1 reports cannot contain managed model evidence")
        if self.status in (RunStatus.CREATED, RunStatus.RUNNING):
            raise ValueError("run reports must contain a terminal status")
        if self.status in (RunStatus.PASSED, RunStatus.FAILED):
            if self.invocation_outcome is not InvocationOutcome.SUCCEEDED:
                raise ValueError(
                    "completed assertion statuses require a successful invocation"
                )
            if self.error is not None or self.agent_output is None:
                raise ValueError(
                    "completed assertion statuses require valid agent output"
                )
            if not self.assertions:
                raise ValueError(
                    "completed assertion statuses require assertion results"
                )
            if self.status is RunStatus.PASSED and not all(
                assertion.passed for assertion in self.assertions
            ):
                raise ValueError("passed reports require all assertions to pass")
            if self.status is RunStatus.FAILED and all(
                assertion.passed for assertion in self.assertions
            ):
                raise ValueError("failed reports require a failed assertion")
        elif self.status is RunStatus.ERROR:
            if (
                self.invocation_outcome
                not in (
                    InvocationOutcome.NOT_STARTED,
                    InvocationOutcome.ERROR,
                )
                or self.error is None
            ):
                raise ValueError("error reports require a matching invocation error")
        elif self.status is RunStatus.TIMED_OUT:
            if (
                self.invocation_outcome is not InvocationOutcome.TIMED_OUT
                or self.error is None
                or self.error.code.value != "timeout"
            ):
                raise ValueError("timed-out reports require a matching timeout error")
        return self
