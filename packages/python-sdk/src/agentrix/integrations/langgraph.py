"""Optional LangGraph adapter backed by Agentrix's per-run tool boundary."""

from __future__ import annotations

import copy
import importlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field, create_model

from agentrix.adapters.context import AgentOutput, ExecutionContext
from agentrix.integrations.langchain import make_diagnostic_callback_handler
from agentrix.scenarios.models import JsonObject
from agentrix.simulation.tools import ToolRegistry


class LangGraphDependencyError(ImportError):
    """Raised when the optional LangGraph integration is not installed."""


class LangGraphConfigurationError(ValueError):
    """Raised for graph configuration incompatible with run isolation."""


class LangGraphOutputError(ValueError):
    """Raised when graph output cannot be mapped to an Agentrix JSON object."""


class LangGraphToolContextError(RuntimeError):
    """Raised when a managed LangGraph tool has no run-scoped context."""


type StateMapper = Callable[[JsonObject], Mapping[str, object]]
type OutputMapper = Callable[[object], Mapping[str, object]]


def _make_tool_invoker(
    tool_name: str, runtime_type: Any
) -> Callable[..., Awaitable[AgentOutput]]:
    async def invoke_tool(runtime: object, **arguments: object) -> AgentOutput:
        run_context = getattr(runtime, "context", None)
        if not isinstance(run_context, ExecutionContext):
            raise LangGraphToolContextError(
                "Managed tools can only run inside an Agentrix graph invocation."
            )
        return await run_context.tools.call(
            tool_name, **cast(dict[str, Any], arguments)
        )

    annotations = dict(invoke_tool.__annotations__)
    annotations["runtime"] = cast(Any, runtime_type)[ExecutionContext]
    invoke_tool.__annotations__ = annotations
    return invoke_tool


def _load_framework() -> tuple[Any, Any]:
    try:
        runtime_type = importlib.import_module("langgraph.prebuilt").__dict__[
            "ToolRuntime"
        ]
        tools_module = importlib.import_module("langchain_core.tools")
        structured_tool_name = "StructuredTool"
        structured_tool = getattr(tools_module, structured_tool_name)
    except (ImportError, AttributeError):
        raise LangGraphDependencyError(
            "LangGraph integration requires the optional dependencies; "
            "install them with `pip install 'agentrix[langgraph]'`."
        ) from None
    return runtime_type, structured_tool


class LangGraphAgent:
    """Adapt a compiled graph to Agentrix's existing async agent protocol.

    Graphs must be compiled without a checkpointer. Every invocation receives a
    deep-copied state and config; run-scoped Agentrix tools are supplied through
    LangGraph's public ``context`` parameter.
    """

    def __init__(
        self,
        name: str,
        graph: object,
        *,
        input_mapper: StateMapper | None = None,
        output_mapper: OutputMapper | None = None,
        initial_state: Mapping[str, object] | None = None,
        config: Mapping[str, object] | None = None,
    ) -> None:
        _load_framework()
        if not isinstance(name, str) or not name.strip():
            raise LangGraphConfigurationError("Agent name must not be blank.")
        ainvoke = getattr(graph, "ainvoke", None)
        if not callable(ainvoke):
            raise LangGraphConfigurationError(
                "LangGraphAgent requires a compiled graph with async ainvoke()."
            )
        if getattr(graph, "checkpointer", None) is not None:
            raise LangGraphConfigurationError(
                "Checkpointed graphs are not supported; compile without a "
                "checkpointer to keep state isolated between Agentrix runs."
            )
        if initial_state is not None and not isinstance(initial_state, Mapping):
            raise LangGraphConfigurationError("initial_state must be a mapping.")
        if config is not None and not isinstance(config, Mapping):
            raise LangGraphConfigurationError("config must be a mapping.")
        self.name = name
        self._graph = graph
        self._input_mapper = input_mapper
        self._output_mapper = output_mapper
        self._initial_state = copy.deepcopy(dict(initial_state or {}))
        self._config = copy.deepcopy(dict(config or {}))

    async def __call__(
        self, input_data: JsonObject, context: ExecutionContext, /
    ) -> AgentOutput:
        """Run one graph invocation with isolated initial state and config."""
        if not isinstance(context, ExecutionContext):
            raise LangGraphToolContextError(
                "LangGraphAgent requires the Agentrix run execution context."
            )
        mapped_input = (
            copy.deepcopy(input_data)
            if self._input_mapper is None
            else self._input_mapper(copy.deepcopy(input_data))
        )
        if not isinstance(mapped_input, Mapping):
            raise LangGraphConfigurationError(
                "input_mapper must return a mapping that initializes graph state."
            )
        state = copy.deepcopy(self._initial_state)
        state.update(copy.deepcopy(dict(mapped_input)))
        config = copy.deepcopy(self._config) or None
        if context.diagnostics is not None:
            config = dict(config or {})
            callbacks = config.get("callbacks")
            if isinstance(callbacks, Sequence) and not isinstance(callbacks, str):
                callback_list = list(callbacks)
            elif callbacks is None:
                callback_list = []
            else:
                callback_list = [callbacks]
            callback_list.append(
                make_diagnostic_callback_handler(
                    context.diagnostics, framework="langgraph"
                )
            )
            config["callbacks"] = callback_list
        graph_call = cast(
            Callable[..., Awaitable[object]], cast(Any, self._graph).ainvoke
        )
        try:
            output = await graph_call(state, config=config, context=context)
        finally:
            callbacks = (config or {}).get("callbacks", ())
            for callback in callbacks if isinstance(callbacks, Sequence) else ():
                flush = getattr(callback, "flush", None)
                if callable(flush):
                    flush()
        mapped_output = (
            output if self._output_mapper is None else self._output_mapper(output)
        )
        if not isinstance(mapped_output, Mapping):
            raise LangGraphOutputError(
                "Graph output must be a mapping or output_mapper must return one."
            )
        return cast(AgentOutput, dict(mapped_output))


def make_agentrix_tools(
    registry: ToolRegistry,
    names: Sequence[str] | None = None,
) -> tuple[Any, ...]:
    """Create LangChain Core tools using injected per-run Agentrix context.

    Each returned tool is safe to place in a compiled ``ToolNode``: LangGraph
    injects the current graph invocation's ``ExecutionContext`` at call time.
    The wrapper never closes over an execution context or handler.
    """
    runtime_type, structured_tool = _load_framework()
    if not isinstance(registry, ToolRegistry):
        raise TypeError("registry must be an Agentrix ToolRegistry")
    selected_names = registry.names() if names is None else tuple(names)
    if len(set(selected_names)) != len(selected_names):
        raise ValueError("Tool names must be unique.")

    tools: list[Any] = []
    for index, name in enumerate(selected_names):
        definition = registry.get(name)
        runtime_config = cast(ConfigDict, dict(definition.arguments_model.model_config))
        runtime_config["arbitrary_types_allowed"] = True
        runtime_base = type(
            f"AgentrixRuntimeBase{index}",
            (definition.arguments_model,),
            {"model_config": runtime_config},
        )
        runtime_arguments: type[BaseModel] = create_model(
            f"AgentrixRuntimeArguments{index}",
            __base__=runtime_base,
            runtime=(
                cast(Any, runtime_type)[object],
                Field(default=None, exclude=True),
            ),
        )

        invoke_tool = _make_tool_invoker(name, runtime_type)
        tools.append(
            structured_tool.from_function(
                coroutine=invoke_tool,
                name=name,
                description=f"Agentrix-managed tool {name}.",
                args_schema=runtime_arguments,
                infer_schema=False,
            )
        )
    return tuple(tools)
