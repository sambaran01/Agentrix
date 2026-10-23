"""Execution context passed explicitly to registered agents."""

from collections.abc import Awaitable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol

from agentrix.scenarios.models import JsonObject

type AgentOutput = JsonObject


class ToolHandle(Protocol):
    """Callable tool boundary reserved for explicit future integrations."""

    def __call__(
        self, arguments: JsonObject, /
    ) -> AgentOutput | Awaitable[AgentOutput]: ...


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    """Immutable run metadata and explicitly supplied tool handles."""

    run_id: str
    agent_name: str
    tool_handles: Mapping[str, ToolHandle] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ValueError("run_id must not be blank")
        if not isinstance(self.agent_name, str) or not self.agent_name.strip():
            raise ValueError("agent_name must not be blank")
        if not isinstance(self.tool_handles, Mapping):
            raise ValueError("tool_handles must be a mapping of names to callables")

        handles = dict(self.tool_handles)
        if any(
            not isinstance(name, str) or not name.strip() or not callable(handle)
            for name, handle in handles.items()
        ):
            raise ValueError("tool_handles must map non-empty names to callables")
        object.__setattr__(self, "tool_handles", MappingProxyType(handles))
