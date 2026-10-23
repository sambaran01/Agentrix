"""Ordered, in-memory tool lifecycle events for a simulation run."""

import copy
from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from agentrix.scenarios.models import JsonObject


class SimulationEventType(StrEnum):
    TOOL_INVOKED = "tool.invoked"
    ATTEMPT_STARTED = "tool.attempt_started"
    EFFECT_COMMITTED = "tool.effect_committed"
    RESPONSE = "tool.response"
    ERROR = "tool.error"


class SimulationEvent(BaseModel):
    """One sequence-numbered tool lifecycle event."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    event_id: str
    run_id: str
    sequence: int = Field(gt=0)
    event_type: SimulationEventType
    tool_name: str
    invocation_id: str
    attempt_id: str | None = None
    effect_id: str | None = None
    idempotency_key: str | None = None
    error_code: str | None = None
    exception_type: str | None = None
    metadata: JsonObject = Field(default_factory=dict)


class EventLog:
    """Append-only event journal whose sequence defines run-local order."""

    def __init__(self, run_id: str) -> None:
        self._run_id = run_id
        self._events: list[SimulationEvent] = []

    @property
    def next_sequence(self) -> int:
        return len(self._events) + 1

    def append(
        self,
        event_type: SimulationEventType,
        *,
        tool_name: str,
        invocation_id: str,
        attempt_id: str | None = None,
        effect_id: str | None = None,
        idempotency_key: str | None = None,
        error_code: str | None = None,
        exception_type: str | None = None,
        metadata: JsonObject | None = None,
    ) -> SimulationEvent:
        event = SimulationEvent(
            event_id=str(uuid4()),
            run_id=self._run_id,
            sequence=self.next_sequence,
            event_type=event_type,
            tool_name=tool_name,
            invocation_id=invocation_id,
            attempt_id=attempt_id,
            effect_id=effect_id,
            idempotency_key=idempotency_key,
            error_code=error_code,
            exception_type=exception_type,
            metadata={} if metadata is None else metadata,
        )
        self._events.append(event)
        return event

    def append_record(self, event: SimulationEvent) -> None:
        if event.run_id != self._run_id or event.sequence != self.next_sequence:
            raise ValueError("event record does not continue this run's sequence")
        self._events.append(event)

    def snapshot(self) -> tuple[SimulationEvent, ...]:
        return tuple(copy.deepcopy(self._events))
