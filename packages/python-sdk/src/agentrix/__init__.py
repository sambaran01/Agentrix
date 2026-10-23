"""Public Agentrix Python SDK."""

__version__ = "0.1.0"

from collections.abc import Mapping

from agentrix.adapters import (
    Agent,
    AgentNotFoundError,
    AgentOutput,
    AgentRegistrationError,
    AgentRegistry,
    DuplicateAgentError,
    ExecutionContext,
    InvalidAgentError,
    ToolHandle,
)
from agentrix.adapters.protocols import AgentCallable
from agentrix.runner import (
    ExecutionError,
    ExecutionErrorCode,
    ExecutionResult,
    LocalRunner,
    RunStatus,
)
from agentrix.scenarios import Scenario, ScenarioValidationError, load_scenario
from agentrix.scenarios.models import JsonObject, JsonValue


class Agentrix:
    """Composable facade for registered agents and local scenario runs."""

    def __init__(self) -> None:
        self.agents = AgentRegistry()
        self.runner = LocalRunner(self.agents)

    def register_agent(self, name: str, agent: Agent) -> None:
        """Register a synchronous or asynchronous Python agent by unique name."""
        self.agents.register(name, agent)

    def get_agent(self, name: str) -> AgentCallable:
        """Look up a previously registered agent."""
        return self.agents.get(name)

    async def run(
        self,
        scenario: Scenario,
        *,
        tool_handles: Mapping[str, ToolHandle] | None = None,
    ) -> ExecutionResult:
        """Invoke the scenario's agent; assertions are not evaluated in M1.3."""
        return await self.runner.run(scenario, tool_handles=tool_handles)


__all__ = [
    "Agent",
    "AgentNotFoundError",
    "AgentOutput",
    "AgentRegistrationError",
    "AgentRegistry",
    "Agentrix",
    "DuplicateAgentError",
    "ExecutionContext",
    "ExecutionError",
    "ExecutionErrorCode",
    "ExecutionResult",
    "InvalidAgentError",
    "JsonObject",
    "JsonValue",
    "LocalRunner",
    "RunStatus",
    "Scenario",
    "ScenarioValidationError",
    "ToolHandle",
    "__version__",
    "load_scenario",
]
