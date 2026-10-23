"""Typed failures for strict replay and captured tool outcomes."""

from agentrix.recording.models import RecordingOutcome
from agentrix.replay.models import ReplayMismatch
from agentrix.simulation.errors import (
    SimulatedServiceError,
    ToolErrorCode,
    ToolExecutionError,
    ToolTimeoutError,
)


class ReplayError(Exception):
    """Base error for recording replay failures."""


class ReplayUnavailableError(ReplayError):
    """A recording cannot supply the data required for exact replay."""


class ReplayIncompleteError(ReplayUnavailableError):
    """An incomplete recording cannot be used for strict replay."""


class ReplayMismatchError(ReplayError):
    """An observed tool request does not match the next recorded interaction."""

    def __init__(self, mismatch: ReplayMismatch) -> None:
        self.mismatch = mismatch
        super().__init__("Replay interaction did not match the recording.")


class ReplayRecordedTimeoutError(ToolTimeoutError):
    """A timeout observed in the recording, raised without executing a tool."""

    def __init__(self, outcome: RecordingOutcome) -> None:
        message = (
            "Recorded tool timed out before execution."
            if outcome is RecordingOutcome.TIMEOUT_BEFORE_EXECUTION
            else "Recorded tool timed out after execution; response was suppressed."
        )
        super().__init__(message)
        self.recorded_outcome = outcome


class ReplayRecordedServiceError(SimulatedServiceError):
    """A service error observed in the recording."""

    def __init__(self, outcome: RecordingOutcome) -> None:
        super().__init__()
        self.recorded_outcome = outcome


class ReplayRecordedToolError(ToolExecutionError):
    """A structured non-timeout tool error observed in the recording."""

    def __init__(
        self,
        *,
        outcome: RecordingOutcome,
        recorded_code: str,
        error_code: ToolErrorCode,
        exception_type: str | None,
    ) -> None:
        super().__init__(
            "Recorded tool interaction failed.",
            code=error_code,
            exception_type=exception_type,
        )
        self.recorded_outcome = outcome
        self.recorded_code = recorded_code
