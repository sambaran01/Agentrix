"""Tool-call interfaces shared by agents and simulation handlers."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel

from agentrix.scenarios.models import JsonObject, JsonValue
from agentrix.simulation.effects import ToolOutcome


@dataclass(frozen=True, slots=True)
class ToolExecutionContext:
    """Per-attempt data passed to a registered simulated tool handler."""

    run_id: str
    invocation_id: str
    attempt_id: str
    idempotency_key: str | None
    state: JsonObject


type ToolHandlerResult = JsonObject | ToolOutcome
type ToolHandler[ArgumentsT: BaseModel] = Callable[
    [ArgumentsT, ToolExecutionContext],
    ToolHandlerResult | Awaitable[ToolHandlerResult],
]


class ToolSession(Protocol):
    async def call(
        self, name: str, /, *, idempotency_key: str | None, **arguments: JsonValue
    ) -> JsonObject: ...

    def call_sync(
        self, name: str, /, *, idempotency_key: str | None, **arguments: JsonValue
    ) -> JsonObject: ...


class SimulationToolClient:
    """Agent-facing handle that delegates calls to one run's tool session."""

    def __init__(self, session: ToolSession) -> None:
        self._session = session

    async def call(
        self,
        name: str,
        /,
        *,
        idempotency_key: str | None = None,
        **arguments: JsonValue,
    ) -> JsonObject:
        return await self._session.call(
            name, idempotency_key=idempotency_key, **arguments
        )

    def call_sync(
        self,
        name: str,
        /,
        *,
        idempotency_key: str | None = None,
        **arguments: JsonValue,
    ) -> JsonObject:
        return self._session.call_sync(
            name, idempotency_key=idempotency_key, **arguments
        )
