"""Public Agentrix Python SDK."""

__version__ = "0.1.0"

from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel

from agentrix.adapters import (
    Agent,
    AgentNotFoundError,
    AgentOutput,
    AgentRegistrationError,
    AgentRegistry,
    DuplicateAgentError,
    ExecutionContext,
    InvalidAgentError,
    ToolAccess,
    ToolHandle,
)
from agentrix.adapters.protocols import AgentCallable
from agentrix.evaluation import AssertionResult
from agentrix.reports import RunReport
from agentrix.runner import (
    ExecutionError,
    ExecutionErrorCode,
    ExecutionResult,
    InvocationOutcome,
    LocalRunner,
    RunStatus,
)
from agentrix.scenarios import Scenario, ScenarioValidationError, load_scenario
from agentrix.scenarios.models import JsonObject, JsonValue
from agentrix.simulation import (
    DuplicateToolError,
    EffectProposal,
    EffectRecord,
    InvalidToolError,
    SimulatedServiceError,
    SimulationEvent,
    SimulationEventType,
    SimulationState,
    StatePathError,
    StateUpdate,
    ToolCallLimitError,
    ToolErrorCode,
    ToolExecutionContext,
    ToolExecutionError,
    ToolHandler,
    ToolOutcome,
    ToolRegistry,
    ToolTimeoutError,
)
from agentrix.simulation.reference_tools import (
    register_reference_tools as _register_reference_tools,
)


class Agentrix:
    """Composable facade for registered agents and local scenario runs."""

    def __init__(self, *, report_dir: str | Path = Path(".agentrix/runs")) -> None:
        self.agents = AgentRegistry()
        self.tools = ToolRegistry()
        self.runner = LocalRunner(self.agents, self.tools, report_dir=report_dir)

    def register_agent(self, name: str, agent: Agent) -> None:
        """Register a synchronous or asynchronous Python agent by unique name."""
        self.agents.register(name, agent)

    def get_agent(self, name: str) -> AgentCallable:
        """Look up a previously registered agent."""
        return self.agents.get(name)

    def register_tool[ArgumentsT: BaseModel](
        self,
        name: str,
        arguments_model: type[ArgumentsT],
        handler: ToolHandler[ArgumentsT],
        *,
        idempotent: bool = False,
    ) -> None:
        """Register a strict Pydantic-validated simulated tool handler."""
        self.tools.register(name, arguments_model, handler, idempotent=idempotent)

    def register_reference_tools(self, *, idempotent_refunds: bool = False) -> None:
        """Register deterministic order lookup and refund tools."""
        _register_reference_tools(self.tools, idempotent_refunds=idempotent_refunds)

    async def run(
        self,
        scenario: Scenario,
        *,
        tool_handles: Mapping[str, ToolHandle] | None = None,
    ) -> ExecutionResult:
        """Run the agent, evaluate assertions, and persist a versioned report."""
        return await self.runner.run(scenario, tool_handles=tool_handles)


__all__ = [
    "Agent",
    "AgentNotFoundError",
    "AgentOutput",
    "AgentRegistrationError",
    "AgentRegistry",
    "Agentrix",
    "AssertionResult",
    "DuplicateAgentError",
    "DuplicateToolError",
    "EffectProposal",
    "EffectRecord",
    "ExecutionContext",
    "ExecutionError",
    "ExecutionErrorCode",
    "ExecutionResult",
    "InvocationOutcome",
    "InvalidAgentError",
    "InvalidToolError",
    "JsonObject",
    "JsonValue",
    "LocalRunner",
    "RunStatus",
    "RunReport",
    "SimulatedServiceError",
    "Scenario",
    "ScenarioValidationError",
    "SimulationEvent",
    "SimulationEventType",
    "SimulationState",
    "StatePathError",
    "StateUpdate",
    "ToolAccess",
    "ToolCallLimitError",
    "ToolErrorCode",
    "ToolExecutionContext",
    "ToolExecutionError",
    "ToolHandler",
    "ToolOutcome",
    "ToolRegistry",
    "ToolHandle",
    "ToolTimeoutError",
    "__version__",
    "load_scenario",
]
