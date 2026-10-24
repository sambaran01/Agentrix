"""Optional LangChain Core Runnable adapter and managed-tool wrappers."""

from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from agentrix.adapters.context import AgentOutput, ExecutionContext
from agentrix.scenarios.models import JsonObject, JsonValue
from agentrix.simulation.tools import ToolRegistry


class LangChainDependencyError(ImportError):
    """Raised when the optional LangChain Core integration is unavailable."""


class LangChainConfigurationError(ValueError):
    """Raised for unsupported runnable or output contracts."""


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
        output = await invoke(input_data)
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
            )
        )
    return tuple(tools)
