"""Execution context passed explicitly to registered agents."""

from collections.abc import Awaitable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol

from agentrix.diagnostics import DiagnosticSink
from agentrix.managed.models import (
    ModelRequest,
    ModelResponse,
    RetrievalRequest,
    RetrievalResponse,
)
from agentrix.scenarios.models import JsonObject, JsonValue

type AgentOutput = JsonObject


class ToolHandle(Protocol):
    """Callable tool boundary reserved for explicit future integrations."""

    def __call__(
        self, arguments: JsonObject, /
    ) -> AgentOutput | Awaitable[AgentOutput]: ...


class ToolAccess(Protocol):
    """Explicit async and sync interfaces exposed to agent callables."""

    async def call(
        self,
        name: str,
        /,
        *,
        idempotency_key: str | None = None,
        **arguments: JsonValue,
    ) -> AgentOutput: ...

    def call_sync(
        self,
        name: str,
        /,
        *,
        idempotency_key: str | None = None,
        **arguments: JsonValue,
    ) -> AgentOutput: ...


class ModelAccess(Protocol):
    async def generate(
        self, provider_name: str, request: ModelRequest, /
    ) -> ModelResponse: ...


class RetrievalAccess(Protocol):
    async def search(
        self, retriever_name: str, request: RetrievalRequest, /
    ) -> RetrievalResponse: ...


class ToolAccessUnavailableError(RuntimeError):
    """Raised when a context was created without a simulation session."""


class _UnavailableToolAccess:
    async def call(
        self, name: str, /, *, idempotency_key: str | None = None, **arguments: object
    ) -> AgentOutput:
        raise ToolAccessUnavailableError(
            "No simulation tool session is attached to this context."
        )

    def call_sync(
        self, name: str, /, *, idempotency_key: str | None = None, **arguments: object
    ) -> AgentOutput:
        raise ToolAccessUnavailableError(
            "No simulation tool session is attached to this context."
        )


class _UnavailableModelAccess:
    async def generate(
        self, provider_name: str, request: ModelRequest, /
    ) -> ModelResponse:
        raise ToolAccessUnavailableError(
            "No managed model provider is attached to this context."
        )


class _UnavailableRetrievalAccess:
    async def search(
        self, retriever_name: str, request: RetrievalRequest, /
    ) -> RetrievalResponse:
        raise ToolAccessUnavailableError(
            "No managed retriever is attached to this context."
        )


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    """Immutable run metadata, legacy handles, and explicit tool access."""

    run_id: str
    agent_name: str
    tool_handles: Mapping[str, ToolHandle] = field(default_factory=dict)
    tools: ToolAccess = field(default_factory=_UnavailableToolAccess)
    models: ModelAccess = field(default_factory=_UnavailableModelAccess)
    retrievers: RetrievalAccess = field(default_factory=_UnavailableRetrievalAccess)
    diagnostics: DiagnosticSink | None = None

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
        if not callable(getattr(self.tools, "call", None)) or not callable(
            getattr(self.tools, "call_sync", None)
        ):
            raise ValueError("tools must provide call and call_sync methods")
        if not callable(getattr(self.models, "generate", None)):
            raise ValueError("models must provide a generate method")
        if not callable(getattr(self.retrievers, "search", None)):
            raise ValueError("retrievers must provide a search method")
        if self.diagnostics is not None and not callable(
            getattr(self.diagnostics, "record", None)
        ):
            raise ValueError("diagnostics must provide a record method")
        object.__setattr__(self, "tool_handles", MappingProxyType(handles))
