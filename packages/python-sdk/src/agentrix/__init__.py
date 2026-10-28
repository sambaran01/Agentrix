"""Public Agentrix Python SDK."""

__version__ = "0.1.0"

from collections.abc import Collection, Mapping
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
from agentrix.managed import (
    AnthropicProvider,
    BedrockInvocationAPI,
    BedrockModelAvailability,
    BedrockModelCapabilities,
    BedrockProvider,
    BedrockStreamEvent,
    DeterministicFakeProvider,
    DuplicateModelProviderError,
    DuplicateRetrieverError,
    FixtureRetriever,
    GeminiProvider,
    GenerationParameters,
    MalformedModelResponseError,
    MalformedRetrievalResponseError,
    ManagedCallError,
    ManagedCallLimitError,
    ModelMessage,
    ModelProvider,
    ModelProviderError,
    ModelProviderRegistry,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ModelToolDefinition,
    OllamaProvider,
    OpenAIProvider,
    OpenRouterProvider,
    OptionalProviderDependencyError,
    PartialProviderResponseError,
    ProviderAuthenticationError,
    ProviderCapabilities,
    ProviderCapabilityError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderContextOverflowError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderRetryExhaustedError,
    ProviderSafetyBlockedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RetrievalDocument,
    RetrievalError,
    RetrievalRequest,
    RetrievalResponse,
    RetrievalTimeoutError,
    Retriever,
    RetrieverConfigurationError,
    RetrieverRegistry,
    StructuredOutputSpec,
    TokenUsage,
    bedrock_model_capabilities,
    provider_capabilities,
    require_provider_capabilities,
)
from agentrix.recording import (
    CapturedPayload,
    Recording,
    RecordingCompleteness,
    RecordingErrorDetails,
    RecordingExecutionMetadata,
    RecordingFailure,
    RecordingInteraction,
    RecordingInvocationOutcome,
    RecordingOutcome,
    RecordingReadError,
    RecordingRunStatus,
    RecordingWriteError,
)
from agentrix.recording.reader import read_recording
from agentrix.regression import (
    ComparisonStatus,
    EvidenceCategory,
    EvidenceComparison,
    EvidenceStatus,
    RegressionDiagnostic,
    RegressionDifference,
    RegressionError,
    RegressionResult,
    RegressionRunner,
)
from agentrix.replay import (
    ReplayError,
    ReplayFailure,
    ReplayIncompleteError,
    ReplayMismatch,
    ReplayMismatchError,
    ReplayOutcome,
    ReplayRecordedServiceError,
    ReplayRecordedTimeoutError,
    ReplayRecordedToolError,
    ReplayResult,
    ReplayUnavailableError,
)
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

    def __init__(
        self,
        *,
        report_dir: str | Path = Path(".agentrix/runs"),
        recording_dir: str | Path = Path(".agentrix/recordings"),
    ) -> None:
        self.agents = AgentRegistry()
        self.tools = ToolRegistry()
        self.model_providers = ModelProviderRegistry()
        self.retrievers = RetrieverRegistry()
        self.runner = LocalRunner(
            self.agents,
            self.tools,
            self.model_providers,
            self.retrievers,
            report_dir=report_dir,
            recording_dir=recording_dir,
        )
        self.regression_runner = RegressionRunner(
            self.agents, recording_dir=recording_dir, report_dir=report_dir
        )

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

    def register_model_provider(self, name: str, provider: ModelProvider) -> None:
        """Register one explicitly selected model provider implementation."""
        self.model_providers.register(name, provider)

    def register_retriever(self, name: str, retriever: Retriever) -> None:
        """Register one explicitly selected retrieval implementation."""
        self.retrievers.register(name, retriever)

    def register_reference_tools(self, *, idempotent_refunds: bool = False) -> None:
        """Register deterministic order lookup and refund tools."""
        _register_reference_tools(self.tools, idempotent_refunds=idempotent_refunds)

    async def run(
        self,
        scenario: Scenario,
        *,
        tool_handles: Mapping[str, ToolHandle] | None = None,
        record: bool = False,
    ) -> ExecutionResult:
        """Run a scenario; optionally capture managed tool interactions."""
        return await self.runner.run(scenario, tool_handles=tool_handles, record=record)

    async def replay(self, recording_id: str) -> ReplayResult:
        """Replay the recorded agent using only captured managed interactions."""
        return await self.runner.replay(recording_id)

    async def regress(
        self,
        recording_id: str,
        *,
        required_categories: Collection[EvidenceCategory] | None = None,
    ) -> RegressionResult:
        """Strictly replay and compare available evidence with the source run."""
        return await self.regression_runner.regress(
            recording_id, required_categories=required_categories
        )


__all__ = [
    "AnthropicProvider",
    "BedrockInvocationAPI",
    "BedrockModelAvailability",
    "BedrockModelCapabilities",
    "BedrockProvider",
    "BedrockStreamEvent",
    "bedrock_model_capabilities",
    "provider_capabilities",
    "require_provider_capabilities",
    "OllamaProvider",
    "ProviderModelNotFoundError",
    "ProviderConnectionError",
    "ProviderCapabilities",
    "Agent",
    "AgentNotFoundError",
    "AgentOutput",
    "AgentRegistrationError",
    "AgentRegistry",
    "Agentrix",
    "GeminiProvider",
    "DeterministicFakeProvider",
    "DuplicateModelProviderError",
    "DuplicateRetrieverError",
    "FixtureRetriever",
    "GenerationParameters",
    "MalformedModelResponseError",
    "MalformedRetrievalResponseError",
    "AssertionResult",
    "CapturedPayload",
    "ComparisonStatus",
    "DuplicateAgentError",
    "DuplicateToolError",
    "EffectProposal",
    "EffectRecord",
    "EvidenceCategory",
    "EvidenceComparison",
    "EvidenceStatus",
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
    "ManagedCallError",
    "ManagedCallLimitError",
    "ModelMessage",
    "ModelProvider",
    "ModelProviderError",
    "ModelProviderRegistry",
    "ModelRequest",
    "ModelResponse",
    "ModelToolCall",
    "ModelToolDefinition",
    "OpenAIProvider",
    "OpenRouterProvider",
    "OptionalProviderDependencyError",
    "PartialProviderResponseError",
    "RunStatus",
    "RunReport",
    "Recording",
    "RecordingCompleteness",
    "RecordingErrorDetails",
    "RecordingExecutionMetadata",
    "RecordingFailure",
    "RecordingInvocationOutcome",
    "RecordingInteraction",
    "RecordingOutcome",
    "RecordingRunStatus",
    "RecordingReadError",
    "RecordingWriteError",
    "ReplayError",
    "ReplayFailure",
    "ReplayIncompleteError",
    "ReplayMismatch",
    "ReplayMismatchError",
    "ReplayOutcome",
    "ReplayRecordedServiceError",
    "ReplayRecordedTimeoutError",
    "ReplayRecordedToolError",
    "ReplayResult",
    "ReplayUnavailableError",
    "ProviderConfigurationError",
    "ProviderAuthenticationError",
    "ProviderCapabilityError",
    "ProviderSafetyBlockedError",
    "ProviderRateLimitError",
    "ProviderContextOverflowError",
    "ProviderRetryExhaustedError",
    "ProviderTimeoutError",
    "ProviderUnavailableError",
    "RetrievalDocument",
    "RetrievalError",
    "RetrievalRequest",
    "RetrievalResponse",
    "RetrieverConfigurationError",
    "RetrievalTimeoutError",
    "Retriever",
    "RetrieverRegistry",
    "RegressionDiagnostic",
    "RegressionDifference",
    "RegressionError",
    "RegressionResult",
    "RegressionRunner",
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
    "TokenUsage",
    "StructuredOutputSpec",
    "__version__",
    "load_scenario",
    "read_recording",
]
