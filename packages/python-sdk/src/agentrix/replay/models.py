"""Typed outcomes and evidence returned by strict offline replay."""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ReplayOutcome(StrEnum):
    REPLAYED = "REPLAYED"
    DIVERGED = "DIVERGED"
    AGENT_ERROR = "AGENT_ERROR"


class ReplayModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ReplayMismatch(ReplayModel):
    code: str = Field(min_length=1, max_length=64)
    sequence: int = Field(gt=0)
    message: str = Field(min_length=1, max_length=512)


class ReplayFailure(ReplayModel):
    code: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=512)
    exception_type: str | None = Field(default=None, max_length=128)


class ReplayResult(ReplayModel):
    replay_id: str
    source_recording_id: str
    source_run_id: str
    scenario_identifier: str
    agent_identifier: str
    outcome: ReplayOutcome
    consumed_interaction_count: int = Field(ge=0)
    expected_interaction_count: int = Field(ge=0)
    mismatch: ReplayMismatch | None = None
    error: ReplayFailure | None = None
    started_at: datetime
    ended_at: datetime
    duration_seconds: float = Field(ge=0)
    historical_effect_ids: tuple[str, ...] = ()
    newly_committed_effect_ids: tuple[str, ...] = ()
    final_state_reconstructed: Literal[False] = False
    assertions_evaluated: Literal[False] = False
    limitations: tuple[str, ...] = (
        "Historical effect IDs are evidence from the source run, not new commits.",
        "The recording does not contain state transitions; final state is unavailable.",
        "Scenario assertions are not reevaluated during replay.",
        "Only Agentrix-managed tool calls are intercepted; direct agent network calls "
        "are not sandboxed.",
    )
