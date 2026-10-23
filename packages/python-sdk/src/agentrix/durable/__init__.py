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
    WorkflowWaitTimeoutError,
)
from agentrix.durable.models import (
    AttemptOutcomeCategory,
    AttemptStatus,
    DurableAttempt,
    DurableEvent,
    DurableExternalOperation,
    DurableRetryPolicy,
    DurableStep,
    DurableStepInput,
    DurableStepResolution,
    DurableStepResult,
    DurableWorkflow,
    DurableWorkflowInput,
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
    "DurableRetryPolicy",
    "DurableStep",
    "DurableStepInput",
    "DurableStepResolution",
    "DurableStepResult",
    "DurableWorkflow",
    "DurableWorkflowInput",
    "ErrorCategory",
    "ExternalOperationStatus",
    "HandlerRetrySafety",
    "RetryDecision",
    "StepStatus",
    "WorkflowStatus",
    "WorkflowWaitTimeoutError",
]
