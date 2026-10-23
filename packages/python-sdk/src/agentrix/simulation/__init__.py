"""In-memory tool simulation primitives and typed contracts."""

from agentrix.adapters.context import ToolAccess
from agentrix.simulation.context import (
    SimulationToolClient,
    ToolExecutionContext,
    ToolHandler,
)
from agentrix.simulation.effects import (
    EffectProposal,
    EffectRecord,
    StateUpdate,
    ToolOutcome,
)
from agentrix.simulation.errors import (
    DuplicateToolError,
    InvalidToolError,
    SimulatedServiceError,
    ToolCallLimitError,
    ToolErrorCode,
    ToolExecutionError,
    ToolTimeoutError,
)
from agentrix.simulation.events import SimulationEvent, SimulationEventType
from agentrix.simulation.reference_tools import register_reference_tools
from agentrix.simulation.state import SimulationState, StatePathError
from agentrix.simulation.tools import SimulationSession, ToolRegistry

__all__ = [
    "DuplicateToolError",
    "EffectProposal",
    "EffectRecord",
    "InvalidToolError",
    "SimulatedServiceError",
    "SimulationEvent",
    "SimulationEventType",
    "SimulationSession",
    "SimulationState",
    "SimulationToolClient",
    "StatePathError",
    "StateUpdate",
    "ToolAccess",
    "ToolCallLimitError",
    "ToolErrorCode",
    "ToolExecutionContext",
    "ToolExecutionError",
    "ToolTimeoutError",
    "ToolHandler",
    "ToolOutcome",
    "ToolRegistry",
    "register_reference_tools",
]
