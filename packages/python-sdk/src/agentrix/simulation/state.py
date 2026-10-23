"""Isolated JSON simulation state with atomic path updates."""

import copy
from typing import Any, cast

from pydantic import ConfigDict, TypeAdapter, ValidationError

from agentrix.scenarios.models import JsonObject, JsonValue
from agentrix.simulation.effects import StateUpdate

_STATE_ADAPTER: TypeAdapter[JsonObject] = TypeAdapter(
    cast(Any, JsonObject), config=ConfigDict(strict=True, allow_inf_nan=False)
)


class StatePathError(ValueError):
    """Raised when a proposed update cannot be applied to the JSON state."""


class SimulationState:
    """Mutable state owned by one run; external reads return deep copies."""

    def __init__(self, initial_state: JsonObject) -> None:
        try:
            validated = _STATE_ADAPTER.validate_python(initial_state, strict=True)
        except ValidationError as error:
            raise ValueError(
                "initial_state must be a JSON-compatible object"
            ) from error
        self._value = copy.deepcopy(validated)

    def snapshot(self) -> JsonObject:
        return copy.deepcopy(self._value)

    def prepare_updates(self, updates: tuple[StateUpdate, ...]) -> JsonObject:
        candidate = self.snapshot()
        for update in updates:
            parent: dict[str, JsonValue] = candidate
            for key in update.path[:-1]:
                child = parent.get(key)
                if not isinstance(child, dict):
                    raise StatePathError("effect state update path does not exist")
                parent = child
            parent[update.path[-1]] = copy.deepcopy(update.value)
        try:
            return _STATE_ADAPTER.validate_python(candidate, strict=True)
        except ValidationError as error:
            raise StatePathError("effect update is not JSON-compatible") from error

    def _replace(self, value: JsonObject) -> None:
        self._value = copy.deepcopy(value)
