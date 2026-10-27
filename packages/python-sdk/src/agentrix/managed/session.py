"""Per-run model/retrieval boundary with isolated limits, faults, and capture."""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from time import perf_counter_ns
from typing import Any, Protocol, TypeVar, cast
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from agentrix.diagnostics import DiagnosticSink
from agentrix.managed.errors import (
    MalformedModelResponseError,
    MalformedRetrievalResponseError,
    ManagedCallError,
    ManagedCallLimitError,
    ModelProviderError,
    PartialProviderResponseError,
    ProviderContextOverflowError,
    ProviderRateLimitError,
    ProviderRetryExhaustedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RetrievalError,
    RetrievalTimeoutError,
)
from agentrix.managed.models import (
    ModelRequest,
    ModelResponse,
    RetrievalDocument,
    RetrievalRequest,
    RetrievalResponse,
    managed_model_request_payload,
    managed_model_response_payload,
)
from agentrix.managed.providers import ModelProviderRegistry
from agentrix.managed.retrieval import RetrieverRegistry
from agentrix.recording.models import RecordingOutcome
from agentrix.scenarios.models import Fault
from agentrix.simulation.faults import FaultBehavior, FaultSchedule

_ResultT = TypeVar("_ResultT", bound=BaseModel)
_RETRIEVAL_SCHEMA_V3_FAULTS = frozenset(
    {
        "empty_results",
        "partial_results",
        "connection_failure",
        "increased_latency",
        "duplicate_documents",
        "irrelevant_document_injection",
        "contradictory_document_injection",
        "score_perturbation",
        "result_reordering",
        "metadata_omission",
        "missing_citation_identifiers",
        "truncated_document_content",
        "embedding_dimension_mismatch",
    }
)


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
        fault_metadata: Sequence[str] = (),
        fault_seed: int | None = None,
        fault_latency_ms: int | None = None,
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
        diagnostic_sink: DiagnosticSink | None = None,
    ) -> None:
        self._model_providers = model_providers
        self._retrievers = retrievers
        self._faults = fault_schedule or FaultSchedule(faults)
        self._limits = {"model": max_model_calls, "retriever": max_retrieval_calls}
        self._counts = {"model": 0, "retriever": 0}
        self._recording = recording
        self._diagnostic_sink = diagnostic_sink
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

        async def invoke(fault: Fault | None) -> ModelResponse:
            behavior = None if fault is None else FaultBehavior(fault.behavior)
            if behavior is not None:
                if behavior is FaultBehavior.PROVIDER_TIMEOUT:
                    raise ProviderTimeoutError()
                if behavior is FaultBehavior.PROVIDER_UNAVAILABLE:
                    raise ProviderUnavailableError()
                if behavior is FaultBehavior.PARTIAL_PROVIDER_RESPONSE:
                    raise PartialProviderResponseError()
                if behavior is FaultBehavior.RETRY_EXHAUSTION:
                    raise ProviderRetryExhaustedError()
                if behavior is FaultBehavior.CONTEXT_OVERFLOW:
                    raise ProviderContextOverflowError()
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
            request=managed_model_request_payload(request),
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

        async def invoke(fault: Fault | None) -> RetrievalResponse:
            retriever = self._retrievers.get(retriever_name)
            behavior = None if fault is None else FaultBehavior(fault.behavior)
            if behavior is FaultBehavior.RETRIEVAL_TIMEOUT:
                raise RetrievalTimeoutError()
            if behavior is FaultBehavior.BACKEND_ERROR:
                raise RetrievalError("retrieval_backend_error")
            if behavior is FaultBehavior.CONNECTION_FAILURE:
                raise RetrievalError(
                    "retrieval_connection_failure",
                    "A retrieval connection failure was injected.",
                )
            if behavior is FaultBehavior.INCREASED_LATENCY and fault is not None:
                await asyncio.sleep(fault.latency_ms / 1000)
            if behavior is FaultBehavior.EMBEDDING_DIMENSION_MISMATCH:
                raise RetrievalError(
                    "embedding_dimension_mismatch",
                    "The injected query vector has an incompatible dimension.",
                )
            if behavior is FaultBehavior.MISSING_CITATION_IDENTIFIERS:
                raise MalformedRetrievalResponseError()
            if behavior is FaultBehavior.MALFORMED_RESPONSE:
                raise MalformedRetrievalResponseError()
            if behavior is FaultBehavior.EMPTY_RESULTS:
                response = RetrievalResponse(documents=())
            elif behavior is FaultBehavior.STALE_DOCUMENT:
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
            if validated.injected_faults:
                raise MalformedRetrievalResponseError()
            return await _apply_retrieval_faults(retriever, request, validated, fault)

        result = await self._invoke(
            boundary_type="retriever",
            identifier=retriever_name,
            operation="search",
            request=request.model_dump(mode="json", exclude_none=True),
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
        invoke: Callable[[Fault | None], Awaitable[_ResultT]],
        validate: Callable[[object], _ResultT],
    ) -> _ResultT:
        started_ns = perf_counter_ns()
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
            self._emit_diagnostic(
                boundary_type,
                identifier,
                success=False,
                started_ns=started_ns,
                error_category="invocation_limit",
            )
            raise limit_error

        fault = self._faults.begin_attempt_details(
            identifier, target_type=boundary_type
        )
        fault_metadata = (
            tuple(
                item for item in fault.transforms if item in _RETRIEVAL_SCHEMA_V3_FAULTS
            )
            if boundary_type == "retriever" and fault is not None
            else ()
        )
        fault_seed = (
            fault.seed if boundary_type == "retriever" and fault is not None else None
        )
        fault_latency_ms = (
            fault.latency_ms
            if boundary_type == "retriever" and fault is not None
            else None
        )
        self._active[task] = invocation_id
        try:
            async with self._lock:
                raw_result = await invoke(fault)
                result = validate(raw_result)
            if boundary_type == "retriever":
                documents = cast(RetrievalResponse, result).documents
                self._retrieved_document_ids.extend(
                    document.document_id for document in documents
                )
            self._finish_capture(
                invocation_id,
                response=(
                    managed_model_response_payload(cast(ModelResponse, result))
                    if boundary_type == "model"
                    else result.model_dump(mode="json", exclude_none=True)
                ),
                outcome=RecordingOutcome.SUCCESS_RESPONSE,
                fault_behavior=None if fault is None else fault.behavior,
                fault_metadata=fault_metadata,
                fault_seed=fault_seed,
                fault_latency_ms=fault_latency_ms,
            )
            retrieval_response = (
                cast(RetrievalResponse, result)
                if boundary_type == "retriever"
                else None
            )
            request_top_k = None
            if boundary_type == "retriever" and isinstance(request, dict):
                top_k_value = request.get("top_k")
                request_top_k = top_k_value if type(top_k_value) is int else None
            self._emit_diagnostic(
                boundary_type,
                identifier,
                success=True,
                started_ns=started_ns,
                fault_injected=fault is not None,
                result_count=(
                    len(retrieval_response.documents)
                    if retrieval_response is not None
                    else None
                ),
                top_k=request_top_k,
            )
            return result
        except asyncio.CancelledError:
            error = ManagedCallError("cancelled", "Managed call was cancelled.")
            self._finish_capture(
                invocation_id,
                error=error,
                outcome=RecordingOutcome.CANCELLED,
                fault_behavior=None if fault is None else fault.behavior,
                fault_metadata=fault_metadata,
                fault_seed=fault_seed,
                fault_latency_ms=fault_latency_ms,
            )
            self._emit_diagnostic(
                boundary_type,
                identifier,
                success=False,
                started_ns=started_ns,
                error_category="cancelled",
                fault_injected=fault is not None,
                cancelled=True,
            )
            raise
        except ManagedCallError as managed_error:
            self._finish_capture(
                invocation_id,
                error=managed_error,
                outcome=_recording_error_outcome(boundary_type, managed_error),
                fault_behavior=None if fault is None else fault.behavior,
                fault_metadata=fault_metadata,
                fault_seed=fault_seed,
                fault_latency_ms=fault_latency_ms,
            )
            self._emit_diagnostic(
                boundary_type,
                identifier,
                success=False,
                started_ns=started_ns,
                error_category=managed_error.code,
                fault_injected=fault is not None,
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
                fault_behavior=None if fault is None else fault.behavior,
                fault_metadata=fault_metadata,
                fault_seed=fault_seed,
                fault_latency_ms=fault_latency_ms,
            )
            self._emit_diagnostic(
                boundary_type,
                identifier,
                success=False,
                started_ns=started_ns,
                error_category=(
                    "provider_error" if boundary_type == "model" else "retrieval_error"
                ),
                fault_injected=fault is not None,
            )
            raise safe_error from None
        finally:
            self._active.pop(task, None)

    def _emit_diagnostic(
        self,
        boundary_type: str,
        identifier: str,
        *,
        success: bool,
        started_ns: int,
        error_category: str | None = None,
        fault_injected: bool = False,
        result_count: int | None = None,
        top_k: int | None = None,
        cancelled: bool = False,
    ) -> None:
        if self._diagnostic_sink is None:
            return
        try:
            self._diagnostic_sink.record(
                "model" if boundary_type == "model" else "retrieval",
                identifier,
                success=success,
                duration_ms=max(0, (perf_counter_ns() - started_ns) // 1_000_000),
                error_category=error_category,
                fault_injected=fault_injected,
                result_count=result_count,
                top_k=top_k,
                cancelled=cancelled,
            )
        except Exception:
            return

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
        fault_metadata: Sequence[str] = (),
        fault_seed: int | None = None,
        fault_latency_ms: int | None = None,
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
                fault_metadata=fault_metadata,
                fault_seed=fault_seed,
                fault_latency_ms=fault_latency_ms,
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
    if len(set(identifiers)) != len(identifiers) and (
        "duplicate_documents" not in response.injected_faults
    ):
        raise MalformedRetrievalResponseError()
    return response


async def _apply_retrieval_faults(
    retriever: object,
    request: RetrievalRequest,
    response: RetrievalResponse,
    fault: Fault | None,
) -> RetrievalResponse:
    if fault is None:
        return response
    behaviors = (fault.behavior, *fault.transforms)
    documents = list(response.documents)
    injected = list(response.injected_faults)
    for behavior in behaviors:
        if behavior == "empty_results":
            documents = []
        elif behavior == "partial_results":
            documents = documents[: len(documents) // 2]
        elif behavior == "stale_document":
            pass
        elif behavior in {
            "irrelevant_document_injection",
            "contradictory_document_injection",
        }:
            fixture = getattr(retriever, "fault_documents", None)
            if not callable(fixture):
                raise RetrievalError(
                    "injected_fixture_unavailable",
                    "The requested retrieval fault has no registered fixture.",
                )
            try:
                added = await fixture(behavior, request)
            except asyncio.CancelledError:
                raise
            except Exception:
                raise RetrievalError(
                    "injected_fixture_unavailable",
                    "The requested retrieval fault has no registered fixture.",
                ) from None
            documents.extend(added)
        elif behavior == "duplicate_documents" and documents:
            documents.insert(1, documents[0].model_copy(deep=True))
        elif behavior == "score_perturbation":
            perturbed: list[RetrievalDocument] = []
            for index, document in enumerate(documents):
                value = document.raw_score
                if value is None:
                    value = document.score
                if value is None:
                    perturbed.append(document)
                    continue
                digest = hashlib.sha256(
                    f"{fault.seed}\0{document.document_id}\0{index}".encode()
                ).digest()
                unit = int.from_bytes(digest[:8], "big") / (2**64 - 1)
                changed = value + (unit - 0.5) * 0.2
                perturbed.append(
                    document.model_copy(update={"score": changed, "raw_score": changed})
                )
            documents = perturbed
        elif behavior == "result_reordering":
            ordered_documents = sorted(
                enumerate(documents),
                key=lambda pair: hashlib.sha256(
                    f"{fault.seed}\0{pair[1].document_id}\0{pair[0]}".encode()
                ).digest(),
            )
            documents = [document for _, document in ordered_documents]
        elif behavior == "metadata_omission":
            documents = [
                document.model_copy(update={"metadata": {}}) for document in documents
            ]
        elif behavior == "truncated_document_content":
            documents = [
                document.model_copy(update={"content": document.content[:128]})
                for document in documents
            ]
        elif behavior == "missing_citation_identifiers":
            raise MalformedRetrievalResponseError()
        elif behavior == "embedding_dimension_mismatch":
            raise RetrievalError(
                "embedding_dimension_mismatch",
                "The injected query vector has an incompatible dimension.",
            )
        if behavior not in injected:
            injected.append(behavior)
    return RetrievalResponse(
        documents=tuple(documents[: request.top_k]), injected_faults=tuple(injected)
    )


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
