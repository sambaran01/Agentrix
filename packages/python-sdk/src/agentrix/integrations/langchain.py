"""Optional LangChain Core Runnable adapter and managed-tool wrappers."""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable, Mapping, Sequence
from time import perf_counter_ns
from typing import Any, cast
from uuid import uuid4

from agentrix.adapters.context import AgentOutput, ExecutionContext
from agentrix.diagnostics import DiagnosticSink
from agentrix.scenarios.models import JsonObject, JsonValue
from agentrix.simulation.tools import ToolRegistry


class LangChainDependencyError(ImportError):
    """Raised when the optional LangChain Core integration is unavailable."""


class LangChainConfigurationError(ValueError):
    """Raised for unsupported runnable or output contracts."""


_SAFE_TARGET = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _safe_target(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = re.sub(r"[^a-z0-9._-]+", "_", value.casefold()).strip("._-")
    if candidate and _SAFE_TARGET.fullmatch(candidate):
        return candidate
    return None


def make_diagnostic_callback_handler(
    diagnostics: DiagnosticSink, *, framework: str
) -> Any:
    """Build an async LangChain callback handler without importing it in core."""
    try:
        from langchain_core.callbacks import AsyncCallbackHandler
    except ImportError:
        raise LangChainDependencyError(
            "LangChain tracing requires `agentrix[langchain]`."
        ) from None
    if framework not in {"langchain", "langgraph"}:
        raise ValueError("framework must be langchain or langgraph")

    class DiagnosticCallbackHandler(AsyncCallbackHandler):
        def __init__(self) -> None:
            self._active: dict[str, tuple[str, str | None, int, str, str | None]] = {}
            self._ignored: set[str] = set()
            self._pending: list[
                tuple[
                    str, str | None, int, str, str | None, bool, str | None, int | None
                ]
            ] = []
            self._root_span_id: str | None = None
            self._emitted: set[str] = set()

        def _start(
            self,
            operation: str,
            target: str | None,
            run_id: object,
            parent_run_id: object | None,
        ) -> None:
            run_key = str(run_id)
            parent = self._active.get(str(parent_run_id)) if parent_run_id else None
            parent_span_id = parent[3] if parent else self._root_span_id
            span_id = uuid4().hex[:16]
            if parent_run_id is None and self._root_span_id is None:
                self._root_span_id = span_id
            self._active[run_key] = (
                operation,
                target,
                perf_counter_ns(),
                span_id,
                parent_span_id,
            )

        def _finish(
            self,
            run_id: object,
            *,
            success: bool,
            error_category: str | None = None,
            result_count: int | None = None,
        ) -> None:
            run_key = str(run_id)
            if run_key in self._ignored:
                self._ignored.discard(run_key)
                return
            pending = self._active.pop(run_key, None)
            if pending is None:
                return
            operation, target, started, span_id, parent_span_id = pending
            finished = (
                operation,
                target,
                max(0, (perf_counter_ns() - started) // 1_000_000),
                span_id,
                parent_span_id,
                success,
                error_category,
                result_count,
            )
            if span_id == self._root_span_id:
                self._emit(finished)
                self._flush_pending()
                return
            self._pending.append(finished)

        def _emit(
            self,
            pending: tuple[
                str, str | None, int, str, str | None, bool, str | None, int | None
            ],
            *,
            parent_span_id: str | None = None,
        ) -> None:
            (
                operation,
                target,
                duration_ms,
                span_id,
                original_parent_span_id,
                success,
                error_category,
                result_count,
            ) = pending
            try:
                diagnostics.record(
                    operation,
                    target,
                    success=success,
                    duration_ms=duration_ms,
                    error_category=error_category,
                    result_count=result_count,
                    span_id=span_id,
                    parent_span_id=(
                        original_parent_span_id
                        if parent_span_id is None
                        else parent_span_id
                    ),
                )
            except Exception:
                mark_incomplete = getattr(diagnostics, "mark_incomplete", None)
                if callable(mark_incomplete):
                    mark_incomplete()
                return
            self._emitted.add(span_id)

        def _flush_pending(self) -> None:
            while self._pending:
                ready = next(
                    (
                        item
                        for item in self._pending
                        if item[4] is None or item[4] in self._emitted
                    ),
                    None,
                )
                if ready is None:
                    ready = self._pending[0]
                    parent_span_id = self._root_span_id
                else:
                    parent_span_id = ready[4]
                self._pending.remove(ready)
                self._emit(ready, parent_span_id=parent_span_id)

        def flush(self) -> None:
            self._flush_pending()
            if self._active:
                mark_incomplete = getattr(diagnostics, "mark_incomplete", None)
                if callable(mark_incomplete):
                    mark_incomplete()
                self._active.clear()

        async def on_chain_start(
            self,
            serialized: dict[str, Any] | None,
            inputs: object,
            *,
            run_id: object,
            parent_run_id: object | None = None,
            tags: list[str] | None = None,
            metadata: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> None:
            del inputs, kwargs
            metadata = metadata or {}
            if framework == "langgraph":
                node = metadata.get("langgraph_node")
                if isinstance(node, str):
                    operation, target = "graph_node", _safe_target(node)
                elif parent_run_id is None:
                    operation, target = "graph", _target(serialized, metadata)
                else:
                    return
            else:
                operation, target = "chain", _target(serialized, metadata)
            if tags and "agentrix.managed" in tags:
                self._ignored.add(str(run_id))
                return
            self._start(operation, target, run_id, parent_run_id)

        async def on_chain_end(
            self,
            outputs: object,
            *,
            run_id: object,
            **kwargs: Any,
        ) -> None:
            del outputs, kwargs
            self._finish(run_id, success=True)

        async def on_chain_error(
            self,
            error: BaseException,
            *,
            run_id: object,
            **kwargs: Any,
        ) -> None:
            del error, kwargs
            self._finish(run_id, success=False, error_category="chain_error")

        async def on_llm_start(
            self,
            serialized: dict[str, Any] | None,
            prompts: list[str],
            *,
            run_id: object,
            parent_run_id: object | None = None,
            tags: list[str] | None = None,
            metadata: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> None:
            del prompts, kwargs
            self._model_start(serialized, run_id, parent_run_id, tags, metadata)

        async def on_chat_model_start(
            self,
            serialized: dict[str, Any] | None,
            messages: object,
            *,
            run_id: object,
            parent_run_id: object | None = None,
            tags: list[str] | None = None,
            metadata: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> None:
            del messages, kwargs
            self._model_start(serialized, run_id, parent_run_id, tags, metadata)

        def _model_start(
            self,
            serialized: dict[str, Any] | None,
            run_id: object,
            parent_run_id: object | None,
            tags: list[str] | None,
            metadata: dict[str, Any] | None,
        ) -> None:
            if tags and "agentrix.managed" in tags:
                self._ignored.add(str(run_id))
                return
            self._start(
                "model", _target(serialized, metadata or {}), run_id, parent_run_id
            )

        async def on_llm_end(
            self, response: object, *, run_id: object, **kwargs: Any
        ) -> None:
            del response, kwargs
            self._finish(run_id, success=True)

        async def on_llm_error(
            self,
            error: BaseException,
            *,
            run_id: object,
            **kwargs: Any,
        ) -> None:
            del error, kwargs
            self._finish(run_id, success=False, error_category="model_error")

        async def on_tool_start(
            self,
            serialized: dict[str, Any] | None,
            input_str: str,
            *,
            run_id: object,
            parent_run_id: object | None = None,
            tags: list[str] | None = None,
            metadata: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> None:
            del input_str, kwargs
            if tags and "agentrix.managed" in tags:
                self._ignored.add(str(run_id))
                return
            self._start(
                "tool", _target(serialized, metadata or {}), run_id, parent_run_id
            )

        async def on_tool_end(
            self, output: object, *, run_id: object, **kwargs: Any
        ) -> None:
            del output, kwargs
            self._finish(run_id, success=True)

        async def on_tool_error(
            self,
            error: BaseException,
            *,
            run_id: object,
            **kwargs: Any,
        ) -> None:
            del error, kwargs
            self._finish(run_id, success=False, error_category="tool_error")

        async def on_retriever_start(
            self,
            serialized: dict[str, Any] | None,
            query: str,
            *,
            run_id: object,
            parent_run_id: object | None = None,
            tags: list[str] | None = None,
            metadata: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> None:
            del query, kwargs
            if tags and "agentrix.managed" in tags:
                self._ignored.add(str(run_id))
                return
            self._start(
                "retrieval", _target(serialized, metadata or {}), run_id, parent_run_id
            )

        async def on_retriever_end(
            self, documents: Sequence[object], *, run_id: object, **kwargs: Any
        ) -> None:
            del kwargs
            self._finish(run_id, success=True, result_count=len(documents))

        async def on_retriever_error(
            self,
            error: BaseException,
            *,
            run_id: object,
            **kwargs: Any,
        ) -> None:
            del error, kwargs
            self._finish(run_id, success=False, error_category="retrieval_error")

    def _target(
        serialized: dict[str, Any] | None, metadata: Mapping[str, Any]
    ) -> str | None:
        name = metadata.get("langgraph_node") or metadata.get("ls_model_name")
        if name is None and serialized:
            name = serialized.get("name")
            if name is None:
                identifier = serialized.get("id")
                if isinstance(identifier, Sequence) and not isinstance(identifier, str):
                    name = identifier[-1] if identifier else None
        return _safe_target(name)

    return DiagnosticCallbackHandler()


def _structured_tool() -> Any:
    try:
        module = importlib.import_module("langchain_core.tools")
        return module.StructuredTool
    except (ImportError, AttributeError):
        raise LangChainDependencyError(
            "LangChain integration requires the optional dependency; "
            "install `agentrix[langchain]`."
        ) from None


class LangChainRunnableAgent:
    """Adapt an async LangChain Runnable, built for this invocation's context."""

    def __init__(
        self,
        name: str,
        runnable_factory: Callable[[ExecutionContext], object],
        *,
        output_mapper: Callable[[object], Mapping[str, object]] | None = None,
    ) -> None:
        _structured_tool()
        if not isinstance(name, str) or not name.strip():
            raise LangChainConfigurationError("agent name must not be blank")
        if not callable(runnable_factory):
            raise LangChainConfigurationError("runnable_factory must be callable")
        self.name = name
        self._runnable_factory = runnable_factory
        self._output_mapper = output_mapper

    async def __call__(
        self, input_data: JsonObject, context: ExecutionContext, /
    ) -> AgentOutput:
        runnable = self._runnable_factory(context)
        invoke = getattr(runnable, "ainvoke", None)
        if not callable(invoke):
            raise LangChainConfigurationError(
                "runnable_factory must return an object with async ainvoke()"
            )
        invoke_config: dict[str, object] | None = None
        if context.diagnostics is not None:
            invoke_config = {
                "callbacks": [
                    make_diagnostic_callback_handler(
                        context.diagnostics, framework="langchain"
                    )
                ]
            }
        try:
            output = await invoke(input_data, config=invoke_config)
        finally:
            if context.diagnostics is not None and invoke_config is not None:
                callbacks = invoke_config.get("callbacks", ())
                for callback in callbacks if isinstance(callbacks, Sequence) else ():
                    flush = getattr(callback, "flush", None)
                    if callable(flush):
                        flush()
        mapped = output if self._output_mapper is None else self._output_mapper(output)
        if not isinstance(mapped, Mapping):
            raise LangChainConfigurationError(
                "runnable output must be a mapping or use output_mapper"
            )
        from agentrix.recording.canonical import canonicalize_json_value

        canonicalize_json_value(dict(mapped))
        return cast(AgentOutput, dict(mapped))


def make_agentrix_langchain_tools(
    registry: ToolRegistry,
    context: ExecutionContext,
    names: Sequence[str] | None = None,
) -> tuple[Any, ...]:
    """Build run-scoped LangChain Core tools that call Agentrix managed tools."""
    structured_tool = _structured_tool()
    selected = registry.names() if names is None else tuple(names)
    if len(set(selected)) != len(selected):
        raise ValueError("tool names must be unique")
    tools: list[Any] = []
    for name in selected:
        definition = registry.get(name)

        def make_invoker(tool_name: str) -> Callable[..., Any]:
            async def invoke(**arguments: JsonValue) -> JsonObject:
                return await context.tools.call(tool_name, **cast(Any, arguments))

            return invoke

        tools.append(
            structured_tool.from_function(
                coroutine=make_invoker(name),
                name=name,
                description=f"Agentrix-managed tool {name}.",
                args_schema=definition.arguments_model,
                infer_schema=False,
                tags=["agentrix.managed"],
            )
        )
    return tuple(tools)
