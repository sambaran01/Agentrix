from __future__ import annotations

import asyncio
from typing import cast

import pytest

pytest.importorskip("langchain_core.runnables", reason="requires agentrix[langchain]")

from langchain_core.runnables import RunnableLambda

from agentrix import ExecutionContext
from agentrix.integrations.langchain import LangChainRunnableAgent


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


def test_langchain_async_callback_records_nested_runnable_spans() -> None:
    diagnostics = DiagnosticCollector()
    context = ExecutionContext(
        run_id="langchain-callback-trace",
        agent_name="chain-trace",
        diagnostics=diagnostics,
    )
    runnable = RunnableLambda(lambda value: value).pipe(
        RunnableLambda(lambda value: {"value": value["value"] + 1})
    )
    agent = LangChainRunnableAgent(
        "chain-trace", lambda _context: cast(object, runnable)
    )

    result = asyncio.run(agent({"value": 4}, context))

    assert result == {"value": 5}
    chain_spans = [span for span in diagnostics.spans if span["operation"] == "chain"]
    assert len(chain_spans) >= 2
    assert any(span["parent_span_id"] is not None for span in chain_spans)
    assert all(span["success"] is True for span in chain_spans)
    span_ids = {span["span_id"] for span in diagnostics.spans}
    assert all(
        span["parent_span_id"] in span_ids
        for span in diagnostics.spans
        if span["parent_span_id"] is not None
    )
