"""Public agent adapter contracts and registry."""

from agentrix.adapters.context import (
    AgentOutput,
    ExecutionContext,
    ToolAccess,
    ToolHandle,
)
from agentrix.adapters.protocols import Agent
from agentrix.adapters.registry import (
    AgentNotFoundError,
    AgentRegistrationError,
    AgentRegistry,
    DuplicateAgentError,
    InvalidAgentError,
)

__all__ = [
    "Agent",
    "AgentNotFoundError",
    "AgentOutput",
    "AgentRegistrationError",
    "AgentRegistry",
    "DuplicateAgentError",
    "ExecutionContext",
    "InvalidAgentError",
    "ToolAccess",
    "ToolHandle",
]
