"""Structured errors raised by the local simulation boundary."""

from enum import StrEnum


class ToolErrorCode(StrEnum):
    UNKNOWN_TOOL = "unknown_tool"
    INVALID_ARGUMENTS = "invalid_arguments"
    TOOL_REJECTED = "tool_rejected"
    HANDLER_ERROR = "handler_error"
    INVALID_OUTPUT = "invalid_output"
    INVALID_EFFECT = "invalid_effect"
    INVALID_TOOL_NAME = "invalid_tool_name"
    IDEMPOTENCY_KEY_CONFLICT = "idempotency_key_conflict"
    INVALID_IDEMPOTENCY_KEY = "invalid_idempotency_key"
    ASYNC_HANDLER_IN_SYNC_CALL = "async_handler_in_sync_call"
    CONCURRENT_SYNC_CALL = "concurrent_sync_call"
    WRONG_EXECUTION_CONTEXT = "wrong_execution_context"
    CANCELLED = "cancelled"
    INJECTED_TIMEOUT = "injected_timeout"
    SIMULATED_SERVICE_ERROR = "simulated_service_error"
    TOOL_CALL_LIMIT_EXCEEDED = "tool_call_limit_exceeded"
    SESSION_CLOSED = "session_closed"


class ToolExecutionError(RuntimeError):
    """Safe, structured tool error surfaced to the calling agent."""

    def __init__(
        self,
        message: str,
        *,
        code: ToolErrorCode,
        exception_type: str | None = None,
        fault_injected: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code.value
        self.exception_type = exception_type
        self.fault_injected = fault_injected


class ToolTimeoutError(ToolExecutionError):
    """A scenario-injected timeout observed by an agent tool call."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code=ToolErrorCode.INJECTED_TIMEOUT)


class SimulatedServiceError(ToolExecutionError):
    """A scenario-injected service error observed by an agent tool call."""

    def __init__(self) -> None:
        super().__init__(
            "Simulated service returned an error response.",
            code=ToolErrorCode.SIMULATED_SERVICE_ERROR,
        )


class ToolCallLimitError(ToolExecutionError):
    """The scenario's registered-tool invocation budget has been exhausted."""

    def __init__(self, *, limit: int, invocation_number: int) -> None:
        self.limit = limit
        self.invocation_number = invocation_number
        super().__init__(
            "Scenario max_tool_calls limit exceeded.",
            code=ToolErrorCode.TOOL_CALL_LIMIT_EXCEEDED,
        )


class DuplicateToolError(ValueError):
    """Raised when a tool name has already been registered."""


class InvalidToolError(ValueError):
    """Raised when a tool definition does not match the handler contract."""
