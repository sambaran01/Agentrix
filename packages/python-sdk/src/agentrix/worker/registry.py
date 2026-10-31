"""Explicit registry for trusted Python remote step handlers."""

from __future__ import annotations

import asyncio
import inspect
import re
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import cast
from uuid import UUID

from agentrix.recording.canonical import canonicalize_json_value
from agentrix.scenarios.models import JsonValue

from .credentials import ResolvedProviderCredential
from .diagnostics import DiagnosticRecorder
from .errors import (
    DuplicateWorkerHandlerError,
    InvalidWorkerHandlerError,
    UnknownWorkerHandlerError,
    WorkerHandlerError,
)

_HANDLER_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
type WorkerCallable = Callable[
    [JsonValue | None, "WorkerExecutionContext"],
    JsonValue | Awaitable[JsonValue],
]


@dataclass(frozen=True, slots=True)
class InferenceLifecycle:
    reserve: Callable[[], Awaitable[None]]
    mark_dispatched: Callable[[], Awaitable[None]]
    complete: Callable[..., Awaitable[None]]


class HandlerSafety(StrEnum):
    PURE = "pure"
    EFFECTFUL = "effectful"


@dataclass(frozen=True, slots=True)
class WorkerExecutionContext:
    workflow_id: UUID
    step_id: UUID
    attempt_id: UUID
    attempt_number: int
    fencing_token: int
    operation_id: UUID
    lease_expires_at: datetime
    execution_deadline_at: datetime
    worker_id: UUID
    has_input: bool
    cancellation: asyncio.Event
    diagnostics: DiagnosticRecorder | None = None
    provider_credential: ResolvedProviderCredential | None = None
    inference_attempt_id: UUID | None = None
    inference_lifecycle: InferenceLifecycle | None = None


@dataclass(frozen=True, slots=True)
class _RegisteredHandler:
    function: WorkerCallable
    is_async: bool
    safety: HandlerSafety


class WorkerRegistry:
    """Local executable allowlist; workflow JSON can only select an identifier."""

    def __init__(
        self,
        *,
        max_sync_workers: int = 4,
        effectful_handler_allowlist: tuple[str, ...] = (),
    ) -> None:
        if not 1 <= max_sync_workers <= 64:
            raise ValueError("max_sync_workers must be between 1 and 64")
        self._handlers: dict[str, _RegisteredHandler] = {}
        self._effectful_handler_allowlist = frozenset(effectful_handler_allowlist)
        for identifier in self._effectful_handler_allowlist:
            if (
                not isinstance(identifier, str)
                or not _HANDLER_ID.fullmatch(identifier)
                or not identifier.startswith("python.")
            ):
                raise InvalidWorkerHandlerError(
                    "effectful handler allowlist contains an invalid identifier"
                )
        self._sync_executor = ThreadPoolExecutor(
            max_workers=max_sync_workers,
            thread_name_prefix="agentrix-python-handler",
        )
        self._closed = False

    def handler(
        self, identifier: str, *, safety: HandlerSafety | str
    ) -> Callable[[WorkerCallable], WorkerCallable]:
        def decorate(function: WorkerCallable) -> WorkerCallable:
            self.register(identifier, function, safety=safety)
            return function

        return decorate

    def register(
        self,
        identifier: str,
        function: WorkerCallable,
        *,
        safety: HandlerSafety | str,
    ) -> None:
        if not isinstance(identifier, str) or not _HANDLER_ID.fullmatch(identifier):
            raise InvalidWorkerHandlerError("handler identifier is invalid")
        if not identifier.startswith("python."):
            raise InvalidWorkerHandlerError(
                "remote Python handler identifiers must use the python.* namespace"
            )
        try:
            declared_safety = HandlerSafety(safety)
        except ValueError:
            raise InvalidWorkerHandlerError(
                "handler safety declaration is invalid"
            ) from None
        if (
            declared_safety is HandlerSafety.EFFECTFUL
            and identifier not in self._effectful_handler_allowlist
        ):
            raise InvalidWorkerHandlerError(
                "effectful handler is not explicitly allowlisted"
            )
        if identifier in self._handlers:
            raise DuplicateWorkerHandlerError(
                "handler identifier is already registered"
            )
        if not callable(function):
            raise InvalidWorkerHandlerError("handler must be callable")
        try:
            signature = inspect.signature(function)
            signature.bind(object(), object())
        except (TypeError, ValueError):
            raise InvalidWorkerHandlerError(
                "handler must accept payload and execution context"
            ) from None
        self._handlers[identifier] = _RegisteredHandler(
            function=function,
            is_async=inspect.iscoroutinefunction(function),
            safety=declared_safety,
        )

    def identifiers(self) -> tuple[str, ...]:
        return tuple(sorted(self._handlers))

    def pure_identifiers(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                key
                for key, handler in self._handlers.items()
                if handler.safety is HandlerSafety.PURE
            )
        )

    def effectful_identifiers(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                key
                for key, handler in self._handlers.items()
                if handler.safety is HandlerSafety.EFFECTFUL
            )
        )

    def safety_for(self, identifier: str) -> HandlerSafety:
        registered = self._handlers.get(identifier)
        if registered is None:
            raise UnknownWorkerHandlerError("handler is not registered on this worker")
        return registered.safety

    async def execute(
        self,
        identifier: str,
        payload: JsonValue | None,
        context: WorkerExecutionContext,
    ) -> JsonValue:
        if self._closed:
            raise WorkerHandlerError("worker_closed")
        registered = self._handlers.get(identifier)
        if registered is None:
            raise UnknownWorkerHandlerError("handler is not registered on this worker")
        try:
            if registered.is_async:
                result = registered.function(payload, context)
                if not inspect.isawaitable(result):
                    raise WorkerHandlerError("invalid_handler_result")
                output = await result
            else:
                loop = asyncio.get_running_loop()
                output = await loop.run_in_executor(
                    self._sync_executor,
                    cast(
                        Callable[[JsonValue | None, WorkerExecutionContext], JsonValue],
                        registered.function,
                    ),
                    payload,
                    context,
                )
            canonicalize_json_value(output)
            return output
        except asyncio.CancelledError:
            raise
        except WorkerHandlerError:
            raise
        except Exception:
            raise WorkerHandlerError() from None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._sync_executor.shutdown(wait=False, cancel_futures=True)
