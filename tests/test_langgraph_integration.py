import asyncio
import json
from pathlib import Path
from typing import Annotated, TypedDict

import pytest

pytest.importorskip("langgraph", reason="requires agentrix[langgraph]")

from langchain_core.messages import AIMessage, AnyMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, ValidationError

from agentrix import (
    Agentrix,
    ComparisonStatus,
    ExecutionContext,
    FixtureRetriever,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ReplayOutcome,
    RetrievalDocument,
    RetrievalRequest,
    RunStatus,
    read_recording,
)
from agentrix.integrations.langgraph import LangGraphAgent, make_agentrix_tools
from agentrix.recording.models import RecordingCompleteness, RecordingOutcome
from agentrix.replay import ReplayUnavailableError
from agentrix.scenarios import Scenario
from agentrix.simulation.context import ToolExecutionContext
from agentrix.simulation.errors import ToolTimeoutError

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


class RefundState(TypedDict, total=False):
    order_id: str
    intent: str
    order: dict[str, object]
    decision: str
    refund: dict[str, object]
    retried: bool
    response: str


class RagGraphState(TypedDict, total=False):
    query: str
    policy: str
    citations: list[str]
    answer: str


class DiagnosticCollector:
    def __init__(self) -> None:
        self.spans: list[dict[str, object]] = []

    def record(
        self,
        operation: str,
        target: str | None,
        *,
        success: bool,
        duration_ms: int | None = None,
        error_category: str | None = None,
        parent_span_id: str | None = None,
        **_ignored: object,
    ) -> None:
        self.spans.append(
            {
                "operation": operation,
                "target": target,
                "success": success,
                "duration_ms": duration_ms,
                "error_category": error_category,
                "span_id": _ignored.get("span_id"),
                "parent_span_id": parent_span_id,
            }
        )


def _scenario(
    agent_name: str,
    *,
    max_tool_calls: int = 10,
    timeout_seconds: float = 2,
    refund_count: int = 1,
    fault_behavior: str = "timeout_after_commit",
) -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "langgraph-integration",
            "agent": agent_name,
            "input": {"order_id": "123", "intent": "refund"},
            "simulation": {
                "initial_state": {"orders": {"123": {"paid": True, "refunded": False}}},
                "faults": [
                    {
                        "tool": "refund_order",
                        "occurrence": 1,
                        "behavior": fault_behavior,
                    }
                ],
            },
            "assertions": [
                {"type": "max_tool_effects", "tool": "refund_order", "max": 1},
                {
                    "type": "final_state",
                    "path": ["orders", "123", "refund_count"],
                    "equals": refund_count,
                },
            ],
            "limits": {
                "max_tool_calls": max_tool_calls,
                "timeout_seconds": timeout_seconds,
            },
        }
    )


def _build_refund_graph(
    *,
    idempotent: bool,
    response: str = "Refund complete",
    skip_lookup: bool = False,
):
    builder = StateGraph(RefundState, context_schema=ExecutionContext)

    async def intent_node(
        state: RefundState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, object]:
        return {"intent": state.get("intent", "unknown")}

    async def lookup_node(
        state: RefundState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, object]:
        lookup = await runtime.context.tools.call(
            "lookup_order", order_id=state["order_id"]
        )
        return {"order": lookup["order"]}

    async def decision_node(
        state: RefundState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, object]:
        order = state.get("order", {})
        return {
            "decision": (
                "refund"
                if state.get("intent") == "refund" and order.get("paid") is True
                else "respond"
            )
        }

    async def refund_node(
        state: RefundState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, object]:
        arguments: dict[str, object] = {"order_id": state["order_id"]}
        if idempotent:
            arguments["idempotency_key"] = f"refund:{state['order_id']}"
        try:
            result = await runtime.context.tools.call("refund_order", **arguments)
        except ToolTimeoutError:
            result = await runtime.context.tools.call("refund_order", **arguments)
            return {"refund": result, "retried": True}
        return {"refund": result, "retried": False}

    async def response_node(
        state: RefundState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, object]:
        return {"response": response}

    builder.add_node("intent", intent_node)
    builder.add_node("lookup", lookup_node)
    builder.add_node("decide", decision_node)
    builder.add_node("refund", refund_node)
    builder.add_node("respond", response_node)
    builder.add_edge(START, "intent")
    builder.add_edge("intent", "decide" if skip_lookup else "lookup")
    if not skip_lookup:
        builder.add_edge("lookup", "decide")
    builder.add_conditional_edges(
        "decide",
        lambda state: "refund" if state.get("decision") == "refund" else "respond",
        {"refund": "refund", "respond": "respond"},
    )
    builder.add_edge("refund", "respond")
    builder.add_edge("respond", END)
    return builder.compile()


def _refund_agent(
    *,
    idempotent: bool,
    response: str = "Refund complete",
    skip_lookup: bool = False,
):
    return LangGraphAgent(
        name="langgraph-refund",
        graph=_build_refund_graph(
            idempotent=idempotent, response=response, skip_lookup=skip_lookup
        ),
        output_mapper=lambda state: {
            "response": state["response"],
            "retried": state.get("retried", False),
        },
    )


def _register_refund_app(
    app: Agentrix, *, idempotent: bool, response: str = "Refund complete"
) -> None:
    app.register_reference_tools(idempotent_refunds=idempotent)
    app.register_agent(
        "langgraph-refund", _refund_agent(idempotent=idempotent, response=response)
    )


def test_langgraph_executes_multi_node_conditional_refund_and_records_effects(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    _register_refund_app(app, idempotent=False)

    result = asyncio.run(
        app.run(_scenario("langgraph-refund", refund_count=2), record=True)
    )

    assert result.status is RunStatus.FAILED
    assert (
        len([effect for effect in result.effects if effect.tool_name == "refund_order"])
        == 2
    )
    assert result.recording_id is not None
    assert result.recording_completeness == "COMPLETE"
    assert result.output == {"response": "Refund complete", "retried": True}


def test_langgraph_safe_retry_commits_once_and_redacted_capture_is_unavailable(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    _register_refund_app(app, idempotent=True)

    result = asyncio.run(app.run(_scenario("langgraph-refund"), record=True))

    assert result.status is RunStatus.PASSED
    assert (
        len([effect for effect in result.effects if effect.tool_name == "refund_order"])
        == 1
    )
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert recording.completeness.status is RecordingCompleteness.COMPLETE
    refund_interactions = [
        interaction
        for interaction in recording.interactions
        if interaction.tool_identifier == "refund_order"
    ]
    assert len(refund_interactions) == 2
    assert refund_interactions[1].idempotency_key is not None
    assert refund_interactions[1].idempotency_key.availability == "redacted"

    replay_app = Agentrix(recording_dir=tmp_path / "recordings")
    replay_app.register_agent("langgraph-refund", _refund_agent(idempotent=True))
    with pytest.raises(ReplayUnavailableError, match="unavailable|redacted"):
        asyncio.run(replay_app.replay(result.recording_id))


def test_langgraph_model_and_retrieval_nodes_share_record_replay_boundaries(
    tmp_path: Path,
) -> None:
    provider_calls: list[str] = []

    class CountingProvider:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            provider_calls.append(request.model)
            return ModelResponse(content="The observed policy supports this answer.")

    builder = StateGraph(RagGraphState, context_schema=ExecutionContext)

    async def retrieve_node(
        state: RagGraphState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, object]:
        response = await runtime.context.retrievers.search(
            "policies", RetrievalRequest(query=state["query"])
        )
        if not response.documents:
            return {"policy": "", "citations": []}
        return {
            "policy": response.documents[0].content,
            "citations": [response.documents[0].document_id],
        }

    async def model_node(
        state: RagGraphState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, object]:
        response = await runtime.context.models.generate(
            "offline",
            ModelRequest(
                model="support-policy-v1",
                messages=(
                    ModelMessage(role="system", content="Use the supplied policy."),
                    ModelMessage(role="user", content=state["policy"]),
                ),
            ),
        )
        return {"answer": response.content}

    builder.add_node("retrieve", retrieve_node)
    builder.add_node("answer", model_node)
    builder.add_edge(START, "retrieve")
    builder.add_edge("retrieve", "answer")
    builder.add_edge("answer", END)
    graph = builder.compile()
    graph_agent = LangGraphAgent(
        name="langgraph-policy-rag",
        graph=graph,
        output_mapper=lambda state: {
            "answer": state["answer"],
            "citations": state["citations"],
        },
    )
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    app.register_agent("langgraph-policy-rag", graph_agent)
    app.register_model_provider("offline", CountingProvider())
    app.register_retriever(
        "policies",
        FixtureRetriever(
            [
                RetrievalDocument(
                    document_id="refund-policy-v1",
                    content="Refunds are allowed within 30 days.",
                    version="v1",
                )
            ]
        ),
    )
    scenario = Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "langgraph-policy-rag",
            "agent": "langgraph-policy-rag",
            "input": {"query": "refund policy"},
            "simulation": {"initial_state": {}, "faults": []},
            "assertions": [
                {
                    "type": "final_output",
                    "path": ["answer"],
                    "equals": "The observed policy supports this answer.",
                },
                {"type": "citations_supported", "path": ["citations"]},
            ],
        }
    )

    run_result = asyncio.run(app.run(scenario, record=True))

    assert run_result.status is RunStatus.PASSED
    assert run_result.recording_id is not None
    recording = read_recording(run_result.recording_id, tmp_path / "recordings")
    assert [interaction.boundary_type for interaction in recording.interactions] == [
        "retriever",
        "model",
    ]
    assert provider_calls == ["support-policy-v1"]
    replay = asyncio.run(app.replay(run_result.recording_id))
    assert replay.outcome is ReplayOutcome.REPLAYED
    assert provider_calls == ["support-policy-v1"]
    regression = asyncio.run(app.regress(run_result.recording_id))
    assert regression.status is ComparisonStatus.MATCH
    assert provider_calls == ["support-policy-v1"]


def test_langgraph_recording_replays_without_simulation_handlers_and_regresses(
    tmp_path: Path,
) -> None:
    recording_dir = tmp_path / "recordings"
    reports_dir = tmp_path / "runs"
    source_app = Agentrix(report_dir=reports_dir, recording_dir=recording_dir)
    _register_refund_app(source_app, idempotent=False)
    source = asyncio.run(
        source_app.run(_scenario("langgraph-refund", refund_count=2), record=True)
    )
    assert source.recording_id is not None

    replay_app = Agentrix(recording_dir=recording_dir, report_dir=reports_dir)
    replay_app.register_agent("langgraph-refund", _refund_agent(idempotent=False))
    replay = asyncio.run(replay_app.replay(source.recording_id))
    regression = asyncio.run(replay_app.regress(source.recording_id))

    assert replay.outcome is ReplayOutcome.REPLAYED
    assert replay.newly_committed_effect_ids == ()
    assert replay.historical_effect_ids == tuple(
        effect.effect_id for effect in source.effects
    )
    assert regression.status is ComparisonStatus.MATCH


def test_langgraph_modified_output_is_reported_as_regression(tmp_path: Path) -> None:
    recording_dir = tmp_path / "recordings"
    reports_dir = tmp_path / "runs"
    source_app = Agentrix(report_dir=reports_dir, recording_dir=recording_dir)
    _register_refund_app(source_app, idempotent=False)
    source = asyncio.run(
        source_app.run(_scenario("langgraph-refund", refund_count=2), record=True)
    )
    assert source.recording_id is not None

    changed_app = Agentrix(recording_dir=recording_dir, report_dir=reports_dir)
    changed_app.register_agent(
        "langgraph-refund", _refund_agent(idempotent=False, response="Changed")
    )
    result = asyncio.run(changed_app.regress(source.recording_id))

    assert result.status is ComparisonStatus.REGRESSION
    assert any(item.path == "/response" for item in result.differences)


def test_graph_interaction_divergence_is_fail_closed(tmp_path: Path) -> None:
    recording_dir = tmp_path / "recordings"
    source_app = Agentrix(report_dir=tmp_path / "runs", recording_dir=recording_dir)
    _register_refund_app(source_app, idempotent=False)
    source = asyncio.run(
        source_app.run(_scenario("langgraph-refund", refund_count=2), record=True)
    )
    assert source.recording_id is not None

    changed_app = Agentrix(recording_dir=recording_dir)
    changed_app.register_agent(
        "langgraph-refund", _refund_agent(idempotent=False, skip_lookup=True)
    )
    result = asyncio.run(changed_app.replay(source.recording_id))

    assert result.outcome is ReplayOutcome.DIVERGED
    assert result.newly_committed_effect_ids == ()


def test_graph_state_is_fresh_for_each_agentrix_run() -> None:
    class CounterState(TypedDict, total=False):
        count: int
        increment: int
        final: int

    builder = StateGraph(CounterState, context_schema=ExecutionContext)

    async def increment_node(
        state: CounterState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, int]:
        return {"final": state["count"] + state["increment"]}

    builder.add_node("increment", increment_node)
    builder.add_edge(START, "increment")
    builder.add_edge("increment", END)
    agent = LangGraphAgent(
        name="counter",
        graph=builder.compile(),
        initial_state={"count": 0},
        output_mapper=lambda state: {"final": state["final"]},
    )
    app = Agentrix()
    app.register_agent("counter", agent)
    scenario = _scenario("counter").model_copy(update={"input": {"increment": 1}})

    first, second = asyncio.run(_run_pair(app, scenario, scenario))

    assert first.output == second.output == {"final": 1}
    assert first.run_id != second.run_id


async def _run_pair(app: Agentrix, first: Scenario, second: Scenario):
    return await asyncio.gather(app.run(first), app.run(second))


class LookupArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    order_id: str


class ToolState(TypedDict):
    order_id: str
    messages: Annotated[list[AnyMessage], add_messages]


def test_langchain_tool_node_wrapper_uses_current_run_tool_boundary(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    app.register_reference_tools()
    tools = make_agentrix_tools(app.tools, names=("lookup_order",))
    assert len(tools) == 1
    assert tools[0].name == "lookup_order"
    assert "order_id" in tools[0].get_input_schema().model_fields

    builder = StateGraph(ToolState, context_schema=ExecutionContext)

    async def request_lookup(
        state: ToolState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, list[AIMessage]]:
        return {
            "messages": [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "lookup_order",
                            "args": {"order_id": state["order_id"]},
                            "id": "lookup-call",
                            "type": "tool_call",
                        }
                    ],
                )
            ]
        }

    builder.add_node("request", request_lookup)
    builder.add_node("tools", ToolNode(list(tools)))
    builder.add_edge(START, "request")
    builder.add_edge("request", "tools")
    builder.add_edge("tools", END)
    agent = LangGraphAgent(
        name="tool-node-agent",
        graph=builder.compile(),
        input_mapper=lambda value: {"order_id": value["order_id"], "messages": []},
        output_mapper=lambda state: {"tool_result": state["messages"][-1].content},
    )
    app.register_agent("tool-node-agent", agent)
    scenario = Scenario.model_validate(
        {
            **_scenario("tool-node-agent").model_dump(mode="python"),
            "input": {"order_id": "123"},
            "simulation": {
                "initial_state": {"orders": {"123": {"paid": True, "refunded": False}}},
                "faults": [],
            },
            "assertions": [
                {"type": "max_tool_effects", "tool": "lookup_order", "max": 0}
            ],
        }
    )

    result = asyncio.run(app.run(scenario, record=True))

    assert result.status is RunStatus.PASSED
    assert result.events[0].tool_name == "lookup_order"
    assert result.effects == ()
    assert result.output is not None and "paid" in str(result.output["tool_result"])

    assert set(tools[0].tool_call_schema.model_fields) == {"order_id"}
    with pytest.raises(ValidationError):
        tools[0].tool_call_schema.model_validate({"order_id": 123}, strict=True)


def test_tool_node_wrapper_replays_without_original_registry_handlers(
    tmp_path: Path,
) -> None:
    recording_dir = tmp_path / "recordings"
    reports_dir = tmp_path / "runs"
    source_app = Agentrix(report_dir=reports_dir, recording_dir=recording_dir)
    source_app.register_reference_tools()
    tools = make_agentrix_tools(source_app.tools, names=("lookup_order",))
    builder = StateGraph(ToolState, context_schema=ExecutionContext)

    async def request_lookup(
        state: ToolState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, list[AIMessage]]:
        return {
            "messages": [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "lookup_order",
                            "args": {"order_id": state["order_id"]},
                            "id": "lookup-call",
                            "type": "tool_call",
                        }
                    ],
                )
            ]
        }

    builder.add_node("request", request_lookup)
    builder.add_node("tools", ToolNode(list(tools)))
    builder.add_edge(START, "request")
    builder.add_edge("request", "tools")
    builder.add_edge("tools", END)
    agent = LangGraphAgent(
        name="tool-node-agent",
        graph=builder.compile(),
        input_mapper=lambda value: {"order_id": value["order_id"], "messages": []},
        output_mapper=lambda state: {"tool_result": state["messages"][-1].content},
    )
    source_app.register_agent("tool-node-agent", agent)
    scenario = Scenario.model_validate(
        {
            **_scenario("tool-node-agent").model_dump(mode="python"),
            "input": {"order_id": "123"},
            "simulation": {
                "initial_state": {"orders": {"123": {"paid": True, "refunded": False}}},
                "faults": [],
            },
            "assertions": [
                {"type": "max_tool_effects", "tool": "lookup_order", "max": 0}
            ],
        }
    )
    source = asyncio.run(source_app.run(scenario, record=True))
    assert source.recording_id is not None

    replay_app = Agentrix(recording_dir=recording_dir, report_dir=reports_dir)
    replay_app.register_agent("tool-node-agent", agent)
    replay, regression = asyncio.run(
        _replay_and_regress(replay_app, source.recording_id)
    )

    assert replay.outcome is ReplayOutcome.REPLAYED
    assert replay.newly_committed_effect_ids == ()
    assert regression.status is ComparisonStatus.MATCH


async def _replay_and_regress(app: Agentrix, recording_id: str):
    replay = await app.replay(recording_id)
    regression = await app.regress(recording_id)
    return replay, regression


def test_concurrent_tool_node_runs_use_their_own_execution_context() -> None:
    class EchoArguments(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")

        value: str

    class EchoState(TypedDict):
        value: str
        messages: Annotated[list[AnyMessage], add_messages]

    app = Agentrix()

    async def echo(
        arguments: EchoArguments, context: ToolExecutionContext
    ) -> dict[str, object]:
        return {"run_id": context.run_id, "value": arguments.value}

    app.register_tool("echo", EchoArguments, echo)
    tools = make_agentrix_tools(app.tools, names=("echo",))
    builder = StateGraph(EchoState, context_schema=ExecutionContext)

    async def request_echo(
        state: EchoState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, list[AIMessage]]:
        return {
            "messages": [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "echo",
                            "args": {"value": state["value"]},
                            "id": "echo-call",
                            "type": "tool_call",
                        }
                    ],
                )
            ]
        }

    builder.add_node("request", request_echo)
    builder.add_node("tools", ToolNode(list(tools)))
    builder.add_edge(START, "request")
    builder.add_edge("request", "tools")
    builder.add_edge("tools", END)
    app.register_agent(
        "echo-agent",
        LangGraphAgent(
            name="echo-agent",
            graph=builder.compile(),
            input_mapper=lambda value: {"value": value["value"], "messages": []},
            output_mapper=lambda state: {
                "result": json.loads(state["messages"][-1].content)
            },
        ),
    )

    def echo_scenario(value: str) -> Scenario:
        return Scenario.model_validate(
            {
                "schema_version": 1,
                "id": "concurrent-langgraph-tool",
                "agent": "echo-agent",
                "input": {"value": value},
                "simulation": {"initial_state": {}, "faults": []},
                "assertions": [{"type": "max_tool_effects", "tool": "echo", "max": 0}],
                "limits": {"max_tool_calls": 2, "timeout_seconds": 2},
            }
        )

    first, second = asyncio.run(
        _run_pair(app, echo_scenario("first"), echo_scenario("second"))
    )

    assert first.output == {"result": {"run_id": first.run_id, "value": "first"}}
    assert second.output == {"result": {"run_id": second.run_id, "value": "second"}}


def test_graph_call_limit_and_tool_faults_reuse_simulator_contract() -> None:
    limited = Agentrix()
    _register_refund_app(limited, idempotent=False)
    limit_result = asyncio.run(
        limited.run(_scenario("langgraph-refund", max_tool_calls=1))
    )
    assert limit_result.status is RunStatus.ERROR
    assert any(
        event.error_code == "tool_call_limit_exceeded" for event in limit_result.events
    )

    faulted = Agentrix()
    _register_refund_app(faulted, idempotent=False)
    fault_result = asyncio.run(
        faulted.run(_scenario("langgraph-refund", refund_count=2))
    )
    refund_events = [
        event for event in fault_result.events if event.tool_name == "refund_order"
    ]
    assert [event.event_type for event in refund_events] == [
        "tool.invoked",
        "tool.attempt_started",
        "tool.effect_committed",
        "tool.error",
        "tool.invoked",
        "tool.attempt_started",
        "tool.effect_committed",
        "tool.response",
    ]


def test_timeout_before_execution_does_not_fabricate_effects(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    _register_refund_app(app, idempotent=False)

    result = asyncio.run(
        app.run(
            _scenario(
                "langgraph-refund",
                refund_count=1,
                fault_behavior="timeout_before_execution",
            ),
            record=True,
        )
    )

    refunds = [
        effect for effect in result.effects if effect.tool_name == "refund_order"
    ]
    assert result.status is RunStatus.PASSED
    assert len(refunds) == 1
    assert result.recording_completeness is RecordingCompleteness.COMPLETE
    refund_events = [
        event for event in result.events if event.tool_name == "refund_order"
    ]
    assert [event.event_type for event in refund_events] == [
        "tool.invoked",
        "tool.attempt_started",
        "tool.error",
        "tool.invoked",
        "tool.attempt_started",
        "tool.effect_committed",
        "tool.response",
    ]
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    refund_interactions = [
        interaction
        for interaction in recording.interactions
        if interaction.tool_identifier == "refund_order"
    ]
    assert refund_interactions[0].outcome is RecordingOutcome.TIMEOUT_BEFORE_EXECUTION
    assert refund_interactions[0].effect_ids == ()
    assert refund_interactions[1].effect_ids == (refunds[0].effect_id,)


def test_handler_failure_through_graph_is_recorded_without_an_effect(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    def fail_handler(
        arguments: LookupArguments, context: ToolExecutionContext
    ) -> dict[str, object]:
        raise ValueError("private handler detail")

    app.register_tool("lookup_order", LookupArguments, fail_handler)
    builder = StateGraph(RefundState, context_schema=ExecutionContext)

    async def lookup_node(
        state: RefundState, runtime: Runtime[ExecutionContext]
    ) -> dict[str, object]:
        return await runtime.context.tools.call(
            "lookup_order", order_id=state["order_id"]
        )

    builder.add_node("lookup", lookup_node)
    builder.add_edge(START, "lookup")
    builder.add_edge("lookup", END)
    app.register_agent(
        "handler-error",
        LangGraphAgent(name="handler-error", graph=builder.compile()),
    )
    scenario = Scenario.model_validate(
        {
            **_scenario("handler-error").model_dump(mode="python"),
            "simulation": {
                "initial_state": {"orders": {"123": {"paid": True}}},
                "faults": [],
            },
            "assertions": [
                {"type": "max_tool_effects", "tool": "lookup_order", "max": 0}
            ],
        }
    )

    result = asyncio.run(app.run(scenario, record=True))

    assert result.status is RunStatus.ERROR
    assert result.effects == ()
    assert result.recording_id is not None
    assert result.recording_completeness is RecordingCompleteness.COMPLETE
    assert result.error is not None
    assert "private handler detail" not in result.error.message
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert len(recording.interactions) == 1
    assert recording.interactions[0].outcome is RecordingOutcome.HANDLER_FAILURE
    assert recording.interactions[0].effect_ids == ()


def test_checkpointed_graph_is_rejected_to_preserve_run_isolation() -> None:
    from langgraph.checkpoint.memory import InMemorySaver

    from agentrix.integrations.langgraph import LangGraphConfigurationError

    builder = StateGraph(RefundState, context_schema=ExecutionContext)
    builder.add_node("intent", lambda state: state)
    builder.add_edge(START, "intent")
    builder.add_edge("intent", END)

    with pytest.raises(LangGraphConfigurationError, match="without a checkpointer"):
        LangGraphAgent(
            name="checkpointed", graph=builder.compile(checkpointer=InMemorySaver())
        )


def test_graph_exception_and_cancellation_propagate() -> None:
    class State(TypedDict, total=False):
        started: bool

    started = asyncio.Event()
    never = asyncio.Event()
    builder = StateGraph(State, context_schema=ExecutionContext)

    async def blocked_node(
        state: State, runtime: Runtime[ExecutionContext]
    ) -> dict[str, bool]:
        started.set()
        await never.wait()
        return {"started": True}

    builder.add_node("blocked", blocked_node)
    builder.add_edge(START, "blocked")
    builder.add_edge("blocked", END)
    app = Agentrix()
    app.register_agent(
        "blocked", LangGraphAgent(name="blocked", graph=builder.compile())
    )

    async def cancel_run() -> None:
        task = asyncio.create_task(app.run(_scenario("blocked")))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_run())


def test_unmanaged_graph_exception_is_classified_as_agent_error() -> None:
    class State(TypedDict, total=False):
        failed: bool

    builder = StateGraph(State, context_schema=ExecutionContext)

    async def failing_node(
        state: State, runtime: Runtime[ExecutionContext]
    ) -> dict[str, bool]:
        raise RuntimeError("private graph detail")

    builder.add_node("fail", failing_node)
    builder.add_edge(START, "fail")
    builder.add_edge("fail", END)
    app = Agentrix()
    app.register_agent(
        "failing", LangGraphAgent(name="failing", graph=builder.compile())
    )

    result = asyncio.run(app.run(_scenario("failing")))

    assert result.status is RunStatus.ERROR
    assert result.error is not None and result.error.code == "agent_exception"
    assert "private graph detail" not in result.error.message


def test_langgraph_records_actual_node_callbacks() -> None:
    class State(TypedDict, total=False):
        count: int

    async def increment(state: State) -> dict[str, int]:
        return {"count": state["count"] + 1}

    builder = StateGraph(State)
    builder.add_node("increment", increment)
    builder.add_edge(START, "increment")
    builder.add_edge("increment", END)
    diagnostics = DiagnosticCollector()
    context = ExecutionContext(
        run_id="langgraph-node-trace",
        agent_name="node-trace",
        diagnostics=diagnostics,
    )

    output = asyncio.run(
        LangGraphAgent("node-trace", builder.compile())({"count": 4}, context)
    )

    assert output == {"count": 5}
    node_spans = [
        span for span in diagnostics.spans if span["operation"] == "graph_node"
    ]
    assert len(node_spans) == 1
    assert node_spans[0]["target"] == "increment"
    assert node_spans[0]["success"] is True
    graph_span = next(
        span for span in diagnostics.spans if span["operation"] == "graph"
    )
    assert node_spans[0]["parent_span_id"] == graph_span["span_id"]
