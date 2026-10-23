"""Per-run model/retrieval boundary with isolated limits, faults, and capture."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol, TypeVar, cast
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from agentrix.managed.errors import (
    MalformedModelResponseError,
    MalformedRetrievalResponseError,
    ManagedCallError,
    ManagedCallLimitError,
    ModelProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    RetrievalError,
    RetrievalTimeoutError,
)
from agentrix.managed.models import (
    ModelRequest,
    ModelResponse,
    RetrievalRequest,
    RetrievalResponse,
)
from agentrix.managed.providers import ModelProviderRegistry
from agentrix.managed.retrieval import RetrieverRegistry
from agentrix.recording.models import RecordingOutcome
from agentrix.scenarios.models import Fault
from agentrix.simulation.faults import FaultBehavior, FaultSchedule

_ResultT = TypeVar("_ResultT", bound=BaseModel)


class InteractionCapture(Protocol):
    def begin_interaction(
        self,
        *,
        tool_identifier: str,
        invocation_id: str,
        invocation_event_id: str,
        arguments: object,
        idempotency_key: str | None,
        boundary_type: str | None = None,
        operation: str | None = None,
    ) -> None: ...

    def finish_interaction(
        self,
        invocation_id: str,
        *,
        response: object | None,
        error: object | None,
        events: Sequence[Any],
        effects: Sequence[Any],
        unfinished: bool = False,
        outcome: RecordingOutcome | None = None,
        fault_behavior: str | None = None,
    ) -> None: ...


class ModelClient:
    def __init__(self, session: "ManagedServicesSession") -> None:
        self._session = session

    async def generate(
        self, provider_name: str, request: ModelRequest, /
    ) -> ModelResponse:
        return await self._session.generate(provider_name, request)


class RetrievalClient:
    def __init__(self, session: "ManagedServicesSession") -> None:
        self._session = session

    async def search(
        self, retriever_name: str, request: RetrievalRequest, /
    ) -> RetrievalResponse:
        return await self._session.search(retriever_name, request)


class ManagedServicesSession:
    """One run's managed model and retrieval calls; no external effects are tracked."""

    def __init__(
        self,
        *,
        model_providers: ModelProviderRegistry,
        retrievers: RetrieverRegistry,
        faults: Sequence[Fault] = (),
        fault_schedule: FaultSchedule | None = None,
        max_model_calls: int | None = None,
        max_retrieval_calls: int | None = None,
        recording: InteractionCapture | None = None,
    ) -> None:
        self._model_providers = model_providers
        self._retrievers = retrievers
        self._faults = fault_schedule or FaultSchedule(faults)
        self._limits = {"model": max_model_calls, "retriever": max_retrieval_calls}
        self._counts = {"model": 0, "retriever": 0}
        self._recording = recording
        self._lock = asyncio.Lock()
        self._active: dict[asyncio.Task[Any], str] = {}
        self._closed = False
        self._retrieved_document_ids: list[str] = []
        self.models = ModelClient(self)
        self.retrievers = RetrievalClient(self)

    @property
    def retrieved_document_ids(self) -> tuple[str, ...]:
        return tuple(self._retrieved_document_ids)

    @property
    def invocation_counts(self) -> dict[str, int]:
        return dict(self._counts)

    async def generate(
        self, provider_name: str, request: ModelRequest
    ) -> ModelResponse:
        self._counts["model"] += 1
        invocation_number = self._counts["model"]

        async def invoke(behavior: FaultBehavior | None) -> ModelResponse:
            if behavior is not None:
                if behavior is FaultBehavior.PROVIDER_TIMEOUT:
                    raise ProviderTimeoutError()
                if behavior is FaultBehavior.RATE_LIMIT:
                    raise ProviderRateLimitError()
                if behavior is FaultBehavior.MALFORMED_OUTPUT:
                    raise MalformedModelResponseError()
                if behavior is FaultBehavior.PROVIDER_ERROR:
                    raise ModelProviderError()
                if behavior is FaultBehavior.EMPTY_RESPONSE:
                    return ModelResponse(content="")
            try:
                provider = self._model_providers.get(provider_name)
                response = await provider.generate(request)
                return ModelResponse.model_validate(response, strict=True)
            except ValidationError:
                raise MalformedModelResponseError() from None
            except asyncio.CancelledError:
                raise
            except ManagedCallError:
                raise
            except Exception as error:
                raise ModelProviderError(exception_type=type(error).__name__) from None

        result = await self._invoke(
            boundary_type="model",
            identifier=provider_name,
            operation="generate",
            request=request.model_dump(mode="json"),
            invocation_number=invocation_number,
            invoke=invoke,
            validate=_validate_model_response,
        )
        return result

    async def search(
        self, retriever_name: str, request: RetrievalRequest
    ) -> RetrievalResponse:
        self._counts["retriever"] += 1
        invocation_number = self._counts["retriever"]

        async def invoke(behavior: FaultBehavior | None) -> RetrievalResponse:
            retriever = self._retrievers.get(retriever_name)
            if behavior is FaultBehavior.RETRIEVAL_TIMEOUT:
                raise RetrievalTimeoutError()
            if behavior is FaultBehavior.BACKEND_ERROR:
                raise RetrievalError("retrieval_backend_error")
            if behavior is FaultBehavior.MALFORMED_RESPONSE:
                raise MalformedRetrievalResponseError()
            if behavior is FaultBehavior.EMPTY_RESULTS:
                return RetrievalResponse(documents=())
            if behavior is FaultBehavior.STALE_DOCUMENT:
                stale_search = getattr(retriever, "search_stale", None)
                if not callable(stale_search):
                    raise RetrievalError(
                        "stale_fixture_unavailable",
                        "This retriever has no explicitly registered stale fixture.",
                    )
                try:
                    response = await stale_search(request)
                except Exception as error:
                    raise RetrievalError(exception_type=type(error).__name__) from None
            else:
                try:
                    response = await retriever.search(request)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    raise RetrievalError(exception_type=type(error).__name__) from None
            try:
                validated = RetrievalResponse.model_validate(response, strict=True)
            except ValidationError:
                raise MalformedRetrievalResponseError() from None
            if behavior is FaultBehavior.PARTIAL_RESULTS:
                validated = RetrievalResponse(
                    documents=validated.documents[: len(validated.documents) // 2]
                )
            return validated

        result = await self._invoke(
            boundary_type="retriever",
            identifier=retriever_name,
            operation="search",
            request=request.model_dump(mode="json"),
            invocation_number=invocation_number,
            invoke=invoke,
            validate=_validate_retrieval_response,
        )
        return result

    async def _invoke(
        self,
        *,
        boundary_type: str,
        identifier: str,
        operation: str,
        request: object,
        invocation_number: int,
        invoke: Callable[[FaultBehavior | None], Awaitable[_ResultT]],
        validate: Callable[[object], _ResultT],
    ) -> _ResultT:
        if self._closed:
            raise ManagedCallError("session_closed", "Managed run session is closed.")
        task = asyncio.current_task()
        if task is None:
            raise ManagedCallError(
                "invalid_context", "Managed call requires an asyncio task."
            )
        invocation_id = str(uuid4())
        invocation_event_id = str(uuid4())
        self._begin_capture(
            boundary_type,
            identifier,
            operation,
            request,
            invocation_id,
            invocation_event_id,
        )
        limit = self._limits[boundary_type]
        if limit is not None and invocation_number > limit:
            limit_error = ManagedCallLimitError(
                boundary_type=boundary_type,
                limit=limit,
                invocation_number=invocation_number,
            )
            self._finish_capture(
                invocation_id,
                error=limit_error,
                outcome=RecordingOutcome.MANAGED_CALL_LIMIT,
            )
            raise limit_error

        behavior = self._faults.begin_attempt(identifier, target_type=boundary_type)
        self._active[task] = invocation_id
        try:
            async with self._lock:
                raw_result = await invoke(behavior)
                result = validate(raw_result)
            if boundary_type == "retriever":
                documents = cast(RetrievalResponse, result).documents
                self._retrieved_document_ids.extend(
                    document.document_id for document in documents
                )
            self._finish_capture(
                invocation_id,
                response=result.model_dump(mode="json"),
                outcome=RecordingOutcome.SUCCESS_RESPONSE,
                fault_behavior=None if behavior is None else behavior.value,
            )
            return result
        except asyncio.CancelledError:
            error = ManagedCallError("cancelled", "Managed call was cancelled.")
            self._finish_capture(
                invocation_id,
                error=error,
                outcome=RecordingOutcome.CANCELLED,
                fault_behavior=None if behavior is None else behavior.value,
            )
            raise
        except ManagedCallError as managed_error:
            self._finish_capture(
                invocation_id,
                error=managed_error,
                outcome=_recording_error_outcome(boundary_type, managed_error),
                fault_behavior=None if behavior is None else behavior.value,
            )
            raise
        except Exception as error:
            safe_error = (
                ModelProviderError(exception_type=type(error).__name__)
                if boundary_type == "model"
                else RetrievalError(exception_type=type(error).__name__)
            )
            self._finish_capture(
                invocation_id,
                error=safe_error,
                outcome=_recording_error_outcome(boundary_type, safe_error),
                fault_behavior=None if behavior is None else behavior.value,
            )
            raise safe_error from None
        finally:
            self._active.pop(task, None)

    def close(self) -> int:
        if self._closed:
            return 0
        self._closed = True
        active_calls = tuple(self._active.items())
        for task, invocation_id in active_calls:
            error = ManagedCallError(
                "unfinished_managed_interaction",
                "Managed interaction was unfinished when the run ended.",
            )
            self._finish_capture(
                invocation_id,
                error=error,
                outcome=RecordingOutcome.CANCELLED,
                unfinished=True,
            )
            if not task.done():
                task.add_done_callback(_consume_task_outcome)
                task.cancel()
        return len(active_calls)

    def _begin_capture(
        self,
        boundary_type: str,
        identifier: str,
        operation: str,
        request: object,
        invocation_id: str,
        invocation_event_id: str,
    ) -> None:
        if self._recording is not None:
            self._recording.begin_interaction(
                tool_identifier=identifier,
                boundary_type=boundary_type,
                operation=operation,
                invocation_id=invocation_id,
                invocation_event_id=invocation_event_id,
                arguments=request,
                idempotency_key=None,
            )

    def _finish_capture(
        self,
        invocation_id: str,
        *,
        response: object | None = None,
        error: ManagedCallError | None = None,
        outcome: RecordingOutcome,
        fault_behavior: str | None = None,
        unfinished: bool = False,
    ) -> None:
        if self._recording is not None:
            self._recording.finish_interaction(
                invocation_id,
                response=response,
                error=error,
                events=(),
                effects=(),
                outcome=outcome,
                fault_behavior=fault_behavior,
                unfinished=unfinished,
            )


def _validate_model_response(value: object) -> ModelResponse:
    try:
        return ModelResponse.model_validate(value, strict=True)
    except ValidationError:
        raise MalformedModelResponseError() from None


def _validate_retrieval_response(value: object) -> RetrievalResponse:
    try:
        response = RetrievalResponse.model_validate(value, strict=True)
    except ValidationError:
        raise MalformedRetrievalResponseError() from None
    identifiers = [document.document_id for document in response.documents]
    if len(set(identifiers)) != len(identifiers):
        raise MalformedRetrievalResponseError()
    return response


def _recording_error_outcome(
    boundary_type: str, error: ManagedCallError
) -> RecordingOutcome:
    if error.code in ("provider_timeout", "retrieval_timeout"):
        return (
            RecordingOutcome.PROVIDER_TIMEOUT
            if boundary_type == "model"
            else RecordingOutcome.RETRIEVAL_TIMEOUT
        )
    if error.code == "provider_rate_limit":
        return RecordingOutcome.RATE_LIMIT
    if error.code == "malformed_model_response":
        return RecordingOutcome.MALFORMED_MODEL_RESPONSE
    if error.code == "malformed_retrieval_response":
        return RecordingOutcome.MALFORMED_RETRIEVAL_RESPONSE
    return (
        RecordingOutcome.PROVIDER_ERROR
        if boundary_type == "model"
        else RecordingOutcome.RETRIEVAL_ERROR
    )


def _consume_task_outcome(task: asyncio.Task[Any]) -> None:
    try:
        task.exception()
    except asyncio.CancelledError:
        pass
    except Exception:
        pass
