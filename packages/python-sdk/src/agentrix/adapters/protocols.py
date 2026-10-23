"""Stable callable-agent protocol independent of optional frameworks."""

from collections.abc import Awaitable, Callable
from typing import Protocol

from agentrix.adapters.context import AgentOutput, ExecutionContext
from agentrix.scenarios.models import JsonObject


class Agent(Protocol):
    """Synchronous or asynchronous callable accepted by the local runner."""

    def __call__(
        self, input_data: JsonObject, context: ExecutionContext, /
    ) -> AgentOutput | Awaitable[AgentOutput]: ...


type AgentCallable = Callable[
    [JsonObject, ExecutionContext], AgentOutput | Awaitable[AgentOutput]
]
