"""Optional Python client for Rust-backed durable workflows."""

from typing import TYPE_CHECKING

from agentrix.durable.errors import (
    AmbiguousMutationCancelledError,
    AmbiguousMutationError,
    AmbiguousWorkflowSubmissionCancelledError,
    AmbiguousWorkflowSubmissionError,
    CoordinatorApiError,
    CoordinatorProtocolError,
    CoordinatorTimeoutError,
    CoordinatorUnavailableError,
    DurableDependencyError,
    DurableError,
    WorkerInspectionAuthError,
    WorkflowWaitTimeoutError,
)
from agentrix.durable.models import (
    AttemptOutcomeCategory,
    AttemptStatus,
    DurableAttempt,
    DurableEvent,
    DurableExternalOperation,
    DurablePolicyDecision,
    DurablePolicyRule,
    DurableRetryPolicy,
    DurableStep,
    DurableStepInput,
    DurableStepResolution,
    DurableStepResult,
    DurableTimelineEntry,
    DurableTimelinePage,
    DurableTracePage,
    DurableTraceSpan,
    DurableWorker,
    DurableWorkerCapabilities,
    DurableWorkerPage,
    DurableWorkflow,
    DurableWorkflowExplanation,
    DurableWorkflowInput,
    DurableWorkflowMetrics,
    DurableWorkflowMetricsResponse,
    DurableWorkflowPolicy,
    ErrorCategory,
    ExternalOperationStatus,
    HandlerRetrySafety,
    RetryDecision,
    StepStatus,
    WorkflowStatus,
)

if TYPE_CHECKING:
    from agentrix.durable.client import AsyncDurableClient


def __getattr__(name: str) -> object:
    if name == "AsyncDurableClient":
        from agentrix.durable.client import AsyncDurableClient

        return AsyncDurableClient
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AmbiguousMutationCancelledError",
    "AmbiguousMutationError",
    "AmbiguousWorkflowSubmissionCancelledError",
    "AmbiguousWorkflowSubmissionError",
    "AttemptOutcomeCategory",
    "AttemptStatus",
    "AsyncDurableClient",
    "CoordinatorApiError",
    "CoordinatorProtocolError",
    "CoordinatorTimeoutError",
    "CoordinatorUnavailableError",
    "DurableAttempt",
    "DurableDependencyError",
    "DurableError",
    "DurableEvent",
    "DurableExternalOperation",
    "DurableTimelineEntry",
    "DurableTimelinePage",
    "DurableTracePage",
    "DurableTraceSpan",
    "DurableRetryPolicy",
    "DurableStep",
    "DurableStepInput",
    "DurableStepResolution",
    "DurableStepResult",
    "DurableWorkflow",
    "DurableWorkflowExplanation",
    "DurableWorkflowInput",
    "DurableWorkflowMetrics",
    "DurableWorkflowMetricsResponse",
    "DurableWorkflowPolicy",
    "DurablePolicyDecision",
    "DurablePolicyRule",
    "DurableWorker",
    "DurableWorkerCapabilities",
    "DurableWorkerPage",
    "ErrorCategory",
    "ExternalOperationStatus",
    "HandlerRetrySafety",
    "RetryDecision",
    "StepStatus",
    "WorkflowStatus",
    "WorkflowWaitTimeoutError",
    "WorkerInspectionAuthError",
]
