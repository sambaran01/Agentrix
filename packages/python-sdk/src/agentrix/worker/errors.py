"""Errors raised by the distributed Python worker runtime."""

from __future__ import annotations


class WorkerError(Exception):
    """Base class for worker configuration and protocol failures."""


class WorkerConfigurationError(WorkerError):
    """Worker settings are invalid or incomplete."""


class WorkerProtocolError(WorkerError):
    """The coordinator response does not satisfy worker-protocol/v1."""


class WorkerAuthenticationError(WorkerError):
    """The coordinator rejected the configured worker credential."""


class WorkerHandlerError(WorkerError):
    """A registered Python handler returned a safe, structured failure."""

    def __init__(self, error_code: str = "handler_error") -> None:
        self.error_code = error_code
        super().__init__("registered handler failed")


class DuplicateWorkerHandlerError(WorkerError):
    """A handler identifier has already been registered."""


class InvalidWorkerHandlerError(WorkerError):
    """A handler definition violates the worker safety contract."""


class UnknownWorkerHandlerError(WorkerError):
    """No trusted local handler is registered for an assignment."""


class WorkerLeaseLostError(WorkerError):
    """The coordinator no longer recognizes this attempt lease."""
