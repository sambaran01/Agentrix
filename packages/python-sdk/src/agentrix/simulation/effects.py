"""Committed effect records and proposals for simulated state changes."""

import copy
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from agentrix.scenarios.models import JsonObject, JsonValue


class StateUpdate(BaseModel):
    """One JSON state path update committed with an effect."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    path: tuple[str, ...] = Field(min_length=1)
    value: JsonValue


class EffectRecord(BaseModel):
    """Immutable evidence of one committed simulated external effect."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    effect_id: str
    run_id: str
    tool_name: str
    invocation_id: str
    attempt_id: str
    idempotency_key: str | None = None
    metadata: JsonObject
    sequence: int = Field(gt=0)


@dataclass(frozen=True, slots=True)
class EffectProposal:
    """A handler's state changes and metadata, applied atomically by a session."""

    metadata: JsonObject
    state_updates: tuple[StateUpdate, ...] = ()


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """Structured response and zero or more committed effect proposals."""

    output: JsonObject
    effects: tuple[EffectProposal, ...] = ()


class EffectLedger:
    """Append-only committed effects for one simulation run."""

    def __init__(self) -> None:
        self._records: list[EffectRecord] = []

    def append(self, record: EffectRecord) -> None:
        self._records.append(record)

    def snapshot(self) -> tuple[EffectRecord, ...]:
        return tuple(copy.deepcopy(self._records))
