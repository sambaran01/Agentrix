"""Explicit agent registration and lookup."""

import inspect

from agentrix.adapters.protocols import Agent, AgentCallable


class AgentRegistrationError(ValueError):
    """Base error for invalid agent registration requests."""


class DuplicateAgentError(AgentRegistrationError):
    """Raised when an agent name is already registered."""


class InvalidAgentError(AgentRegistrationError):
    """Raised when a callable does not match the agent protocol."""


class AgentNotFoundError(LookupError):
    """Raised when an agent name has not been registered."""


class AgentRegistry:
    """In-memory registry for sync and async Python agent callables."""

    def __init__(self) -> None:
        self._agents: dict[str, AgentCallable] = {}

    def register(self, name: str, agent: Agent) -> None:
        if not name.strip():
            raise InvalidAgentError("Agent name must not be blank.")
        if name in self._agents:
            raise DuplicateAgentError(f"Agent {name!r} is already registered.")
        if not callable(agent):
            raise InvalidAgentError(
                "Agent must be a callable accepting input and context."
            )
        try:
            inspect.signature(agent).bind({}, object())
        except (TypeError, ValueError) as error:
            raise InvalidAgentError(
                "Agent must accept input and execution context as positional arguments."
            ) from error
        self._agents[name] = agent

    def get(self, name: str) -> AgentCallable:
        try:
            return self._agents[name]
        except KeyError:
            raise AgentNotFoundError(f"Agent {name!r} is not registered.") from None
