"""Authenticated Python worker runtime and protocol contracts."""

from .errors import (
    DuplicateWorkerHandlerError,
    InvalidWorkerHandlerError,
    WorkerAuthenticationError,
    WorkerConfigurationError,
    WorkerError,
    WorkerHandlerError,
    WorkerLeaseLostError,
    WorkerProtocolError,
)
from .protocol import WorkerFeature, WorkerRegisterRequest
from .registry import HandlerSafety, WorkerExecutionContext, WorkerRegistry

__all__ = [
    "DuplicateWorkerHandlerError",
    "HandlerSafety",
    "InvalidWorkerHandlerError",
    "WorkerAuthenticationError",
    "WorkerConfigurationError",
    "WorkerError",
    "WorkerExecutionContext",
    "WorkerFeature",
    "WorkerHandlerError",
    "WorkerLeaseLostError",
    "WorkerProtocolError",
    "Worker",
    "WorkerConfig",
    "WorkerRegisterRequest",
    "WorkerRegistry",
    "make_langchain_worker_handler",
    "make_langgraph_worker_handler",
]


def __getattr__(name: str) -> object:
    if name in {"make_langchain_worker_handler", "make_langgraph_worker_handler"}:
        from . import integrations

        return getattr(integrations, name)
    if name == "Worker":
        from .runtime import Worker

        return Worker
    if name == "WorkerConfig":
        from .config import WorkerConfig

        return WorkerConfig
    raise AttributeError(name)
