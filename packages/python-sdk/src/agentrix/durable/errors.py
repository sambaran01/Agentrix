"""Sanitized errors raised by the optional durable coordinator client."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentrix.durable.models import DurableWorkflow


class DurableError(Exception):
    """Base class for coordinator client failures."""


class DurableDependencyError(DurableError):
    def __init__(self) -> None:
        super().__init__(
            "The durable client requires HTTPX; install it with "
            "`pip install 'agentrix[durable]'`."
        )


class CoordinatorUnavailableError(DurableError):
    def __init__(self) -> None:
        super().__init__("The coordinator could not be reached.")


class CoordinatorTimeoutError(DurableError):
    def __init__(self) -> None:
        super().__init__("The coordinator request exceeded its client timeout.")


class AmbiguousMutationError(CoordinatorTimeoutError):
    def __init__(self) -> None:
        DurableError.__init__(
            self,
            "The coordinator mutation outcome is unknown; inspect workflow state "
            "before submitting or resolving it again.",
        )


class AmbiguousWorkflowSubmissionError(AmbiguousMutationError):
    def __init__(self) -> None:
        DurableError.__init__(
            self,
            "Workflow submission outcome is unknown; the coordinator may have "
            "created it. Inspect the coordinator before submitting again.",
        )


class AmbiguousMutationCancelledError(asyncio.CancelledError):
    def __init__(self) -> None:
        self.operation_may_have_committed = True
        super().__init__(
            "The cancelled coordinator mutation may have committed; inspect state "
            "before submitting or resolving it again."
        )


class AmbiguousWorkflowSubmissionCancelledError(AmbiguousMutationCancelledError):
    def __init__(self) -> None:
        self.submission_may_have_committed = True
        asyncio.CancelledError.__init__(
            self,
            "Workflow submission was cancelled after it may have reached the "
            "coordinator; inspect state before submitting again.",
        )


class CoordinatorApiError(DurableError):
    def __init__(self, status_code: int, code: str) -> None:
        self.status_code = status_code
        self.code = code
        super().__init__(
            f"Coordinator request failed with HTTP {status_code} ({code})."
        )


class CoordinatorProtocolError(DurableError):
    def __init__(self) -> None:
        super().__init__("Coordinator returned an invalid or oversized response.")


class WorkerInspectionAuthError(DurableError):
    def __init__(self) -> None:
        super().__init__(
            "Worker inspection requires AGENTRIX_WORKER_AUTH_TOKEN or an "
            "explicit worker_auth_token."
        )


class WorkflowWaitTimeoutError(DurableError):
    def __init__(self, timeout: float, last_workflow: DurableWorkflow | None) -> None:
        self.timeout = timeout
        self.last_workflow = last_workflow
        state = (
            f"workflow state remains {last_workflow.status.value}"
            if last_workflow is not None
            else "workflow state could not be read"
        )
        super().__init__(f"Client wait timed out after {timeout:g}s; {state}.")
