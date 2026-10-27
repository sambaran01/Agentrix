"""Explicit tool registry and per-run invocation/session orchestration."""

import asyncio
import copy
import inspect
import json
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from time import perf_counter_ns
from typing import Any, NoReturn, Protocol, cast
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from agentrix.diagnostics import DiagnosticSink
from agentrix.managed.providers import ModelProviderRegistry
from agentrix.managed.retrieval import RetrieverRegistry
from agentrix.managed.session import ManagedServicesSession
from agentrix.recording.models import RecordingOutcome
from agentrix.scenarios.models import Fault, JsonObject, JsonValue
from agentrix.simulation.context import (
    SimulationToolClient,
    ToolExecutionContext,
    ToolHandler,
)
from agentrix.simulation.effects import (
    EffectLedger,
    EffectProposal,
    EffectRecord,
    StateUpdate,
    ToolOutcome,
)
from agentrix.simulation.errors import (
    DuplicateToolError,
    InvalidToolError,
    SimulatedServiceError,
    ToolCallLimitError,
    ToolErrorCode,
    ToolExecutionError,
    ToolTimeoutError,
)
from agentrix.simulation.events import (
    EventLog,
    SimulationEvent,
    SimulationEventType,
)
from agentrix.simulation.faults import FaultBehavior, FaultSchedule
from agentrix.simulation.state import SimulationState, StatePathError

_JSON_OBJECT_ADAPTER: TypeAdapter[JsonObject] = TypeAdapter(
    cast(Any, JsonObject), config=ConfigDict(strict=True, allow_inf_nan=False)
)


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    arguments_model: type[BaseModel]
    handler: ToolHandler[Any]
    idempotent: bool


@dataclass(slots=True)
class _ActiveToolCall:
    name: str
    invocation_id: str
    idempotency_key: str | None
    attempt_id: str | None = None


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
        events: Sequence[SimulationEvent],
        effects: Sequence[EffectRecord],
        unfinished: bool = False,
        outcome: RecordingOutcome | None = None,
        fault_behavior: str | None = None,
        fault_metadata: Sequence[str] = (),
        fault_seed: int | None = None,
        fault_latency_ms: int | None = None,
    ) -> None: ...


class ToolRegistry:
    """Python-only tool definitions shared by runs; state is never shared."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}

    def register[ArgumentsT: BaseModel](
        self,
        name: str,
        arguments_model: type[ArgumentsT],
        handler: ToolHandler[ArgumentsT],
        *,
        idempotent: bool = False,
    ) -> None:
        if not isinstance(name, str) or not name.strip():
            raise InvalidToolError("Tool name must not be blank.")
        if name in self._tools:
            raise DuplicateToolError(f"Tool {name!r} is already registered.")
        if not isinstance(arguments_model, type) or not issubclass(
            arguments_model, BaseModel
        ):
            raise InvalidToolError("Tool arguments must use a Pydantic model.")
        if (
            arguments_model.model_config.get("strict") is not True
            or arguments_model.model_config.get("extra") != "forbid"
        ):
            raise InvalidToolError(
                "Tool argument models must enable strict validation and forbid extras."
            )
        if not callable(handler):
            raise InvalidToolError("Tool handler must be callable.")
        try:
            inspect.signature(handler).bind(object(), object())
        except (TypeError, ValueError) as error:
            raise InvalidToolError(
                "Tool handler must accept arguments and execution context."
            ) from error
        if type(idempotent) is not bool:
            raise InvalidToolError("idempotent must be a boolean.")
        self._tools[name] = ToolDefinition(
            name=name,
            arguments_model=arguments_model,
            handler=cast("ToolHandler[Any]", handler),
            idempotent=idempotent,
        )

    def get(self, name: str) -> ToolDefinition:
        if not isinstance(name, str) or not name.strip():
            raise ToolExecutionError(
                "Tool name must be a non-empty string.",
                code=ToolErrorCode.INVALID_TOOL_NAME,
            )
        try:
            return self._tools[name]
        except KeyError:
            raise ToolExecutionError(
                f"Tool {name!r} is not registered.", code=ToolErrorCode.UNKNOWN_TOOL
            ) from None

    def names(self) -> tuple[str, ...]:
        """Return tool identifiers in their explicit registration order."""
        return tuple(self._tools)


class SimulationSession:
    """Isolated state, effect ledger, events, and calls for one run."""

    def __init__(
        self,
        run_id: str,
        initial_state: JsonObject,
        tools: ToolRegistry,
        *,
        faults: Sequence[Fault] = (),
        max_tool_calls: int | None = None,
        max_model_calls: int | None = None,
        max_retrieval_calls: int | None = None,
        model_providers: ModelProviderRegistry | None = None,
        retrievers: RetrieverRegistry | None = None,
        fault_schedule: FaultSchedule | None = None,
        recording: InteractionCapture | None = None,
        diagnostic_sink: DiagnosticSink | None = None,
    ) -> None:
        self.run_id = run_id
        self._tools = tools
        self._state = SimulationState(initial_state)
        self._ledger = EffectLedger()
        self._events = EventLog(run_id)
        self._idempotency_cache: dict[tuple[str, str], tuple[str, JsonObject]] = {}
        self._faults = fault_schedule or FaultSchedule(faults)
        self._max_tool_calls = max_tool_calls
        self._recording = recording
        self._diagnostic_sink = diagnostic_sink
        self._tool_call_count = 0
        self._loop = asyncio.get_running_loop()
        self._owner_thread_id = threading.get_ident()
        self._lock = asyncio.Lock()
        self._closed = False
        self._active_calls: dict[asyncio.Task[Any], _ActiveToolCall] = {}
        self._closed_call_ids: set[str] = set()
        self.client = SimulationToolClient(self)
        services = ManagedServicesSession(
            model_providers=(model_providers or ModelProviderRegistry()),
            retrievers=(retrievers or RetrieverRegistry()),
            faults=faults,
            fault_schedule=self._faults,
            max_model_calls=max_model_calls,
            max_retrieval_calls=max_retrieval_calls,
            recording=recording,
            diagnostic_sink=diagnostic_sink,
        )
        self.models = services.models
        self.retrievers = services.retrievers
        self._services = services

    @property
    def retrieved_document_ids(self) -> tuple[str, ...]:
        return self._services.retrieved_document_ids

    @property
    def managed_invocation_counts(self) -> dict[str, int]:
        return self._services.invocation_counts

    async def call(
        self,
        name: str,
        /,
        *,
        idempotency_key: str | None = None,
        **arguments: JsonValue,
    ) -> JsonObject:
        if asyncio.get_running_loop() is not self._loop:
            raise ToolExecutionError(
                "A simulation session can only be used on its run event loop.",
                code=ToolErrorCode.WRONG_EXECUTION_CONTEXT,
            )
        self._ensure_open()
        self._validate_name(name)
        started_ns = perf_counter_ns()
        invocation_id = self._start_invocation(name, idempotency_key, arguments)
        task = asyncio.current_task()
        if task is None:
            error = ToolExecutionError(
                "Tool calls require an active asyncio task.",
                code=ToolErrorCode.WRONG_EXECUTION_CONTEXT,
            )
            self._record_error(name, invocation_id, None, idempotency_key, error)
            self._finish_capture(invocation_id, error=error)
            raise error
        self._active_calls[task] = _ActiveToolCall(name, invocation_id, idempotency_key)
        lock_acquired = False
        try:
            async with self._lock:
                lock_acquired = True
                response = await self._invoke_async(
                    name, idempotency_key, arguments, invocation_id
                )
        except asyncio.CancelledError:
            if not lock_acquired:
                cancellation_error = ToolExecutionError(
                    "Tool invocation was cancelled before an attempt started.",
                    code=ToolErrorCode.CANCELLED,
                )
                self._record_error(
                    name, invocation_id, None, idempotency_key, cancellation_error
                )
            self._finish_capture(
                invocation_id,
                error=ToolExecutionError(
                    "Tool invocation was cancelled.", code=ToolErrorCode.CANCELLED
                ),
            )
            self._emit_diagnostic(
                name,
                success=False,
                started_ns=started_ns,
                error_category="cancelled",
                cancelled=True,
            )
            raise
        except Exception as error:
            self._finish_capture(invocation_id, error=error)
            self._emit_diagnostic(
                name,
                success=False,
                started_ns=started_ns,
                error_category=_tool_error_category(error),
                fault_injected=(
                    isinstance(error, ToolExecutionError) and error.fault_injected
                ),
            )
            raise
        else:
            self._finish_capture(invocation_id, response=response)
            self._emit_diagnostic(name, success=True, started_ns=started_ns)
            return response
        finally:
            self._active_calls.pop(task, None)

    def call_sync(
        self,
        name: str,
        /,
        *,
        idempotency_key: str | None = None,
        **arguments: JsonValue,
    ) -> JsonObject:
        if threading.get_ident() != self._owner_thread_id:
            raise ToolExecutionError(
                "Synchronous tool calls must run on the owning runner thread.",
                code=ToolErrorCode.WRONG_EXECUTION_CONTEXT,
            )
        self._ensure_open()
        self._validate_name(name)
        started_ns = perf_counter_ns()
        invocation_id = self._start_invocation(name, idempotency_key, arguments)
        if self._lock.locked():
            error = ToolExecutionError(
                "A synchronous tool call cannot overlap an active async tool call.",
                code=ToolErrorCode.CONCURRENT_SYNC_CALL,
            )
            self._record_error(name, invocation_id, None, idempotency_key, error)
            self._finish_capture(invocation_id, error=error)
            raise error
        try:
            response = self._invoke_sync(
                name, idempotency_key, arguments, invocation_id
            )
        except Exception as error:
            self._finish_capture(invocation_id, error=error)
            self._emit_diagnostic(
                name,
                success=False,
                started_ns=started_ns,
                error_category=_tool_error_category(error),
                fault_injected=(
                    isinstance(error, ToolExecutionError) and error.fault_injected
                ),
            )
            raise
        self._finish_capture(invocation_id, response=response)
        self._emit_diagnostic(name, success=True, started_ns=started_ns)
        return response

    def _emit_diagnostic(
        self,
        name: str,
        *,
        success: bool,
        started_ns: int,
        error_category: str | None = None,
        fault_injected: bool = False,
        cancelled: bool = False,
    ) -> None:
        if self._diagnostic_sink is None:
            return
        try:
            self._diagnostic_sink.record(
                "tool",
                name,
                success=success,
                duration_ms=max(0, (perf_counter_ns() - started_ns) // 1_000_000),
                error_category=error_category,
                fault_injected=fault_injected,
                cancelled=cancelled,
            )
        except Exception:
            return

    def snapshot_state(self) -> JsonObject:
        return self._state.snapshot()

    def snapshot_effects(self) -> tuple[EffectRecord, ...]:
        return self._ledger.snapshot()

    def snapshot_events(self) -> tuple[SimulationEvent, ...]:
        return self._events.snapshot()

    def close(self) -> int:
        """Seal the run and cancel unfinished registered tool calls."""
        if self._closed:
            return 0
        self._closed = True
        active_calls = tuple(self._active_calls.items())
        for task, active in active_calls:
            error = ToolExecutionError(
                "Tool call was still running when agent execution ended.",
                code=ToolErrorCode.SESSION_CLOSED,
            )
            self._record_error(
                active.name,
                active.invocation_id,
                active.attempt_id,
                active.idempotency_key,
                error,
            )
            self._finish_capture(active.invocation_id, error=error, unfinished=True)
            self._closed_call_ids.add(active.invocation_id)
            if not task.done():
                task.add_done_callback(self._consume_task_outcome)
                task.cancel()
        return len(active_calls) + self._services.close()

    @staticmethod
    def _consume_task_outcome(task: asyncio.Task[Any]) -> None:
        try:
            task.exception()
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    def _ensure_open(self) -> None:
        if self._closed:
            raise ToolExecutionError(
                "Simulation session is closed.", code=ToolErrorCode.SESSION_CLOSED
            )

    def _mark_active_attempt(self, invocation_id: str, attempt_id: str) -> None:
        task = asyncio.current_task()
        if task is not None:
            active = self._active_calls.get(task)
            if active is not None and active.invocation_id == invocation_id:
                active.attempt_id = attempt_id

    @staticmethod
    def _validate_name(name: object) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ToolExecutionError(
                "Tool name must be a non-empty string.",
                code=ToolErrorCode.INVALID_TOOL_NAME,
            )

    @staticmethod
    def _event_key(key: object) -> str | None:
        return key if isinstance(key, str) else None

    def _start_invocation(
        self, name: str, key: str | None, arguments: JsonObject
    ) -> str:
        invocation_id = str(uuid4())
        self._tool_call_count += 1
        invocation_event = self._record_invocation(name, invocation_id, key)
        if self._recording is not None:
            self._recording.begin_interaction(
                tool_identifier=name,
                invocation_id=invocation_id,
                invocation_event_id=invocation_event.event_id,
                arguments=arguments,
                idempotency_key=key,
            )
        if (
            self._max_tool_calls is not None
            and self._tool_call_count > self._max_tool_calls
        ):
            error = ToolCallLimitError(
                limit=self._max_tool_calls,
                invocation_number=self._tool_call_count,
            )
            self._record_error(
                name,
                invocation_id,
                None,
                key,
                error,
                metadata={
                    "invocation_number": self._tool_call_count,
                    "max_tool_calls": self._max_tool_calls,
                },
            )
            self._finish_capture(invocation_id, error=error)
            raise error
        return invocation_id

    def _finish_capture(
        self,
        invocation_id: str,
        *,
        response: JsonObject | None = None,
        error: object | None = None,
        unfinished: bool = False,
    ) -> None:
        if self._recording is not None:
            self._recording.finish_interaction(
                invocation_id,
                response=response,
                error=error,
                events=self._events.snapshot(),
                effects=self._ledger.snapshot(),
                unfinished=unfinished,
            )

    def _raise_scheduled_fault(
        self,
        behavior: FaultBehavior,
        name: str,
        invocation_id: str,
        attempt_id: str,
        key: str | None,
    ) -> NoReturn:
        error: ToolExecutionError
        if behavior is FaultBehavior.TIMEOUT_BEFORE_EXECUTION:
            error = ToolTimeoutError("Simulated tool timed out before execution.")
        elif behavior is FaultBehavior.TIMEOUT_AFTER_COMMIT:
            error = ToolTimeoutError(
                "Simulated tool timed out after execution; response was suppressed."
            )
        elif behavior is FaultBehavior.INVALID_TOOL_CALL:
            error = ToolExecutionError(
                "The injected tool call was rejected before execution.",
                code=ToolErrorCode.TOOL_REJECTED,
            )
        elif behavior is FaultBehavior.INVALID_TOOL_ARGUMENTS:
            error = ToolExecutionError(
                "Injected invalid tool arguments were rejected before execution.",
                code=ToolErrorCode.INVALID_ARGUMENTS,
            )
        else:
            error = SimulatedServiceError()
        error.fault_injected = True
        self._record_error(
            name,
            invocation_id,
            attempt_id,
            key,
            error,
            metadata={"fault_behavior": behavior.value},
        )
        raise error

    async def _invoke_async(
        self,
        name: str,
        key: str | None,
        arguments: JsonObject,
        invocation_id: str,
    ) -> JsonObject:
        try:
            definition, parsed_arguments, fingerprint = self._prepare(
                name, key, arguments
            )
            cached = self._cached_response(definition, key, fingerprint)
        except ToolExecutionError as error:
            self._record_error(name, invocation_id, None, key, error)
            raise
        if cached is not None:
            self._record_response(name, invocation_id, None, key, replay=True)
            return cached
        behavior = self._faults.begin_attempt(name)
        attempt_id = str(uuid4())
        self._mark_active_attempt(invocation_id, attempt_id)
        self._record_attempt(name, invocation_id, attempt_id, key)
        if behavior in (
            FaultBehavior.TIMEOUT_BEFORE_EXECUTION,
            FaultBehavior.ERROR_RESPONSE,
            FaultBehavior.INVALID_TOOL_CALL,
            FaultBehavior.INVALID_TOOL_ARGUMENTS,
        ):
            self._raise_scheduled_fault(behavior, name, invocation_id, attempt_id, key)
        context = ToolExecutionContext(
            run_id=self.run_id,
            invocation_id=invocation_id,
            attempt_id=attempt_id,
            idempotency_key=key,
            state=self._state.snapshot(),
        )
        try:
            returned = definition.handler(parsed_arguments, context)
            raw_outcome = (
                await cast("Any", returned)
                if inspect.isawaitable(returned)
                else returned
            )
            output = self._commit_outcome(
                raw_outcome, definition, invocation_id, attempt_id, key
            )
        except asyncio.CancelledError:
            cancellation_error = ToolExecutionError(
                "Tool execution was cancelled.", code=ToolErrorCode.CANCELLED
            )
            self._record_error(name, invocation_id, attempt_id, key, cancellation_error)
            raise
        except ToolExecutionError as error:
            self._record_error(name, invocation_id, attempt_id, key, error)
            raise
        except Exception as error:
            wrapped = ToolExecutionError(
                "Tool handler failed; details are omitted for safety.",
                code=ToolErrorCode.HANDLER_ERROR,
                exception_type=type(error).__name__,
            )
            self._record_error(name, invocation_id, attempt_id, key, wrapped)
            raise wrapped from None
        self._cache_response(definition, key, fingerprint, output)
        if behavior is FaultBehavior.TIMEOUT_AFTER_COMMIT:
            self._raise_scheduled_fault(behavior, name, invocation_id, attempt_id, key)
        self._record_response(name, invocation_id, attempt_id, key)
        return copy.deepcopy(output)

    def _invoke_sync(
        self,
        name: str,
        key: str | None,
        arguments: JsonObject,
        invocation_id: str,
    ) -> JsonObject:
        try:
            definition, parsed_arguments, fingerprint = self._prepare(
                name, key, arguments
            )
            cached = self._cached_response(definition, key, fingerprint)
        except ToolExecutionError as error:
            self._record_error(name, invocation_id, None, key, error)
            raise
        if cached is not None:
            self._record_response(name, invocation_id, None, key, replay=True)
            return cached
        behavior = self._faults.begin_attempt(name)
        attempt_id = str(uuid4())
        self._mark_active_attempt(invocation_id, attempt_id)
        self._record_attempt(name, invocation_id, attempt_id, key)
        if behavior in (
            FaultBehavior.TIMEOUT_BEFORE_EXECUTION,
            FaultBehavior.ERROR_RESPONSE,
            FaultBehavior.INVALID_TOOL_CALL,
            FaultBehavior.INVALID_TOOL_ARGUMENTS,
        ):
            self._raise_scheduled_fault(behavior, name, invocation_id, attempt_id, key)
        context = ToolExecutionContext(
            run_id=self.run_id,
            invocation_id=invocation_id,
            attempt_id=attempt_id,
            idempotency_key=key,
            state=self._state.snapshot(),
        )
        try:
            returned = definition.handler(parsed_arguments, context)
            if inspect.isawaitable(returned):
                if inspect.iscoroutine(returned):
                    returned.close()
                else:
                    cancel = getattr(returned, "cancel", None)
                    if callable(cancel):
                        cancel()
                raise ToolExecutionError(
                    "Async tool handler cannot be used by call_sync.",
                    code=ToolErrorCode.ASYNC_HANDLER_IN_SYNC_CALL,
                )
            output = self._commit_outcome(
                returned, definition, invocation_id, attempt_id, key
            )
        except ToolExecutionError as error:
            self._record_error(name, invocation_id, attempt_id, key, error)
            raise
        except Exception as error:
            wrapped = ToolExecutionError(
                "Tool handler failed; details are omitted for safety.",
                code=ToolErrorCode.HANDLER_ERROR,
                exception_type=type(error).__name__,
            )
            self._record_error(name, invocation_id, attempt_id, key, wrapped)
            raise wrapped from None
        self._cache_response(definition, key, fingerprint, output)
        if behavior is FaultBehavior.TIMEOUT_AFTER_COMMIT:
            self._raise_scheduled_fault(behavior, name, invocation_id, attempt_id, key)
        self._record_response(name, invocation_id, attempt_id, key)
        return copy.deepcopy(output)

    def _prepare(
        self, name: str, key: str | None, arguments: JsonObject
    ) -> tuple[ToolDefinition, BaseModel, str]:
        definition = self._tools.get(name)
        if key is not None and (not isinstance(key, str) or not key.strip()):
            raise ToolExecutionError(
                "idempotency_key must be a non-empty string when provided.",
                code=ToolErrorCode.INVALID_IDEMPOTENCY_KEY,
            )
        try:
            normalized = _JSON_OBJECT_ADAPTER.validate_python(arguments, strict=True)
        except ValidationError:
            raise ToolExecutionError(
                "Tool arguments must be a JSON-compatible object.",
                code=ToolErrorCode.INVALID_ARGUMENTS,
            ) from None
        unexpected = set(normalized).difference(definition.arguments_model.model_fields)
        if unexpected:
            fields = ", ".join(sorted(unexpected))
            raise ToolExecutionError(
                f"Tool {name!r} received unknown argument fields: {fields}.",
                code=ToolErrorCode.INVALID_ARGUMENTS,
            )
        try:
            parsed = definition.arguments_model.model_validate(normalized, strict=True)
        except ValidationError as error:
            failures = error.errors(
                include_url=False, include_input=False, include_context=False
            )
            fields = "; ".join(
                f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                for item in failures
            )
            raise ToolExecutionError(
                f"Tool {name!r} arguments are invalid: {fields}.",
                code=ToolErrorCode.INVALID_ARGUMENTS,
            ) from None
        try:
            serialized = json.dumps(
                parsed.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError):
            raise ToolExecutionError(
                "Tool arguments must resolve to JSON-compatible values.",
                code=ToolErrorCode.INVALID_ARGUMENTS,
            ) from None
        return definition, parsed, serialized

    def _cached_response(
        self, definition: ToolDefinition, key: str | None, fingerprint: str
    ) -> JsonObject | None:
        if not definition.idempotent or key is None:
            return None
        previous = self._idempotency_cache.get((definition.name, key))
        if previous is None:
            return None
        previous_fingerprint, previous_output = previous
        if previous_fingerprint != fingerprint:
            raise ToolExecutionError(
                "Idempotency key was already used with different arguments.",
                code=ToolErrorCode.IDEMPOTENCY_KEY_CONFLICT,
            )
        return copy.deepcopy(previous_output)

    def _cache_response(
        self,
        definition: ToolDefinition,
        key: str | None,
        fingerprint: str,
        output: JsonObject,
    ) -> None:
        if definition.idempotent and key is not None:
            self._idempotency_cache[(definition.name, key)] = (
                fingerprint,
                copy.deepcopy(output),
            )

    def _commit_outcome(
        self,
        returned: object,
        definition: ToolDefinition,
        invocation_id: str,
        attempt_id: str,
        key: str | None,
    ) -> JsonObject:
        self._ensure_open()
        if isinstance(returned, ToolOutcome):
            outcome = returned
        elif isinstance(returned, dict):
            outcome = ToolOutcome(cast(JsonObject, returned))
        else:
            raise ToolExecutionError(
                "Tool output must be a JSON-compatible object.",
                code=ToolErrorCode.INVALID_OUTPUT,
            )
        try:
            output = _JSON_OBJECT_ADAPTER.validate_python(outcome.output, strict=True)
        except (ValidationError, TypeError):
            raise ToolExecutionError(
                "Tool output must be a JSON-compatible object.",
                code=ToolErrorCode.INVALID_OUTPUT,
            ) from None
        if not isinstance(outcome.effects, tuple) or any(
            not isinstance(proposal, EffectProposal) for proposal in outcome.effects
        ):
            raise ToolExecutionError(
                "Tool effects must use EffectProposal values.",
                code=ToolErrorCode.INVALID_EFFECT,
            )
        if any(
            not isinstance(proposal.state_updates, tuple)
            for proposal in outcome.effects
        ):
            raise ToolExecutionError(
                "Effect state updates must be a tuple.",
                code=ToolErrorCode.INVALID_EFFECT,
            )
        if any(
            not isinstance(update, StateUpdate)
            for proposal in outcome.effects
            for update in proposal.state_updates
        ):
            raise ToolExecutionError(
                "Effect state updates must use StateUpdate values.",
                code=ToolErrorCode.INVALID_EFFECT,
            )
        updates = tuple(
            update for proposal in outcome.effects for update in proposal.state_updates
        )
        try:
            candidate = self._state.prepare_updates(updates)
            proposals = [
                (
                    _JSON_OBJECT_ADAPTER.validate_python(
                        proposal.metadata, strict=True
                    ),
                    proposal,
                )
                for proposal in outcome.effects
            ]
        except (StatePathError, ValidationError, TypeError):
            raise ToolExecutionError(
                "Tool effect metadata or state updates are invalid.",
                code=ToolErrorCode.INVALID_EFFECT,
            ) from None
        effects: list[EffectRecord] = []
        events: list[SimulationEvent] = []
        for offset, (metadata, _) in enumerate(proposals):
            effect_id = str(uuid4())
            sequence = self._events.next_sequence + offset
            event = SimulationEvent(
                event_id=str(uuid4()),
                run_id=self.run_id,
                sequence=sequence,
                event_type=SimulationEventType.EFFECT_COMMITTED,
                tool_name=definition.name,
                invocation_id=invocation_id,
                attempt_id=attempt_id,
                effect_id=effect_id,
                idempotency_key=key,
            )
            record = EffectRecord(
                effect_id=effect_id,
                run_id=self.run_id,
                tool_name=definition.name,
                invocation_id=invocation_id,
                attempt_id=attempt_id,
                idempotency_key=key,
                metadata=copy.deepcopy(metadata),
                sequence=sequence,
            )
            effects.append(record)
            events.append(event)
        self._state._replace(candidate)
        for effect, event in zip(effects, events, strict=True):
            self._ledger.append(effect)
            self._events.append_record(event)
        return copy.deepcopy(output)

    def _record_invocation(
        self, name: str, invocation_id: str, key: str | None
    ) -> SimulationEvent:
        return self._events.append(
            SimulationEventType.TOOL_INVOKED,
            tool_name=name,
            invocation_id=invocation_id,
            idempotency_key=self._event_key(key),
        )

    def _record_attempt(
        self, name: str, invocation_id: str, attempt_id: str, key: str | None
    ) -> None:
        self._events.append(
            SimulationEventType.ATTEMPT_STARTED,
            tool_name=name,
            invocation_id=invocation_id,
            attempt_id=attempt_id,
            idempotency_key=self._event_key(key),
        )

    def _record_response(
        self,
        name: str,
        invocation_id: str,
        attempt_id: str | None,
        key: str | None,
        *,
        replay: bool = False,
    ) -> None:
        self._events.append(
            SimulationEventType.RESPONSE,
            tool_name=name,
            invocation_id=invocation_id,
            attempt_id=attempt_id,
            idempotency_key=self._event_key(key),
            metadata={"idempotent_replay": True} if replay else {},
        )

    def _record_error(
        self,
        name: str,
        invocation_id: str,
        attempt_id: str | None,
        key: str | None,
        error: ToolExecutionError,
        *,
        metadata: JsonObject | None = None,
    ) -> None:
        if invocation_id in self._closed_call_ids:
            return
        self._events.append(
            SimulationEventType.ERROR,
            tool_name=name,
            invocation_id=invocation_id,
            attempt_id=attempt_id,
            idempotency_key=self._event_key(key),
            error_code=error.code,
            exception_type=error.exception_type or type(error).__name__,
            metadata=metadata,
        )


def _tool_error_category(error: Exception) -> str:
    code = getattr(error, "code", None)
    candidate = getattr(code, "value", code)
    if isinstance(candidate, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", candidate):
        return candidate
    return "tool_error"
