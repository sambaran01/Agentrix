"""Trusted deterministic handler registries for the M4.5 process suite."""

from __future__ import annotations

import asyncio
import json
import os
from time import monotonic_ns, perf_counter_ns

from agentrix.examples.langgraph_support_policy_rag import (
    create_policy_rag_acceptance_worker_registry,
)
from agentrix.examples.python_worker import (
    build_crash_recovery_registry,
    build_langchain_registry,
    build_langgraph_registry,
    build_registry,
)
from agentrix.scenarios.models import JsonValue
from agentrix.worker.protocol import DiagnosticOperation
from agentrix.worker.registry import (
    HandlerSafety,
    WorkerExecutionContext,
    WorkerRegistry,
)


def build_observability_worker_a() -> WorkerRegistry:
    """Support shared concurrency handlers, LangGraph, RAG, and recovery."""
    rag_registry = _instrument_rag_evaluations(
        create_policy_rag_acceptance_worker_registry()
    )
    return _compose(
        build_registry(),
        build_langgraph_registry(),
        rag_registry,
        build_crash_recovery_registry(),
    )


def build_observability_worker_b() -> WorkerRegistry:
    """Support shared concurrency handlers, LangChain, and recovery."""
    registry = _compose(
        build_registry(),
        build_langchain_registry(),
        build_crash_recovery_registry(),
    )

    async def otlp_delay(
        payload: JsonValue | None, context: WorkerExecutionContext
    ) -> JsonValue:
        duration_ms = (
            payload.get("duration_ms", 5_000) if isinstance(payload, dict) else 5_000
        )
        if not isinstance(duration_ms, int) or not 1_000 <= duration_ms <= 30_000:
            raise ValueError("duration_ms must be between 1000 and 30000")
        await asyncio.sleep(duration_ms / 1000)
        return {"worker_id": str(context.worker_id), "elapsed_ms": duration_ms}

    registry.register("python.agent.otlp_delay", otlp_delay, safety=HandlerSafety.PURE)
    return registry


def build_observability_benchmark_worker_registry() -> WorkerRegistry:
    """Build the same benchmark allowlist and emit local per-attempt timings."""
    source = _compose(
        build_observability_worker_a(),
        build_observability_worker_b(),
    )
    registry = WorkerRegistry()

    for identifier in source.identifiers():

        async def timed(
            payload: JsonValue | None,
            context: WorkerExecutionContext,
            *,
            selected_identifier: str = identifier,
        ) -> JsonValue:
            started = perf_counter_ns()
            try:
                return await source.execute(selected_identifier, payload, context)
            finally:
                timing_path = os.environ.get("AGENTRIX_BENCHMARK_TIMING_FILE")
                if timing_path is not None:
                    measurement = {
                        "attempt_id": str(context.attempt_id),
                        "handler_id": selected_identifier,
                        "duration_ms": (perf_counter_ns() - started) / 1_000_000,
                    }
                    with open(timing_path, "a", encoding="utf-8") as output:
                        output.write(json.dumps(measurement, sort_keys=True) + "\n")

        registry.register(identifier, timed, safety=HandlerSafety.PURE)

    return registry


def _compose(*sources: WorkerRegistry) -> WorkerRegistry:
    registry = WorkerRegistry()
    seen: set[str] = set()
    for source in sources:
        for identifier in source.identifiers():
            if identifier in seen:
                continue

            async def forward(
                payload: JsonValue | None,
                context: WorkerExecutionContext,
                *,
                selected_registry: WorkerRegistry = source,
                selected_identifier: str = identifier,
            ) -> JsonValue:
                return await selected_registry.execute(
                    selected_identifier, payload, context
                )

            registry.register(identifier, forward, safety=HandlerSafety.PURE)
            seen.add(identifier)

    async def delay(
        payload: JsonValue | None, context: WorkerExecutionContext
    ) -> JsonValue:
        duration_ms = (
            payload.get("duration_ms", 500) if isinstance(payload, dict) else 500
        )
        if not isinstance(duration_ms, int) or not 50 <= duration_ms <= 30_000:
            raise ValueError("duration_ms must be between 50 and 30000")
        await asyncio.sleep(duration_ms / 1000)
        return {
            "worker_id": str(context.worker_id),
            "attempt_number": context.attempt_number,
            "value": payload.get("value") if isinstance(payload, dict) else None,
        }

    async def wait_for_cancel(
        payload: JsonValue | None, context: WorkerExecutionContext
    ) -> JsonValue:
        await context.cancellation.wait()
        return {"cancelled": True, "input": payload}

    if "python.agent.delay" not in seen:
        registry.register("python.agent.delay", delay, safety=HandlerSafety.PURE)
    if "python.agent.wait_for_cancel" not in seen:
        registry.register(
            "python.agent.wait_for_cancel", wait_for_cancel, safety=HandlerSafety.PURE
        )
    return registry


def _instrument_rag_evaluations(source: WorkerRegistry) -> WorkerRegistry:
    """Record payload-free evaluation summaries for deterministic RAG handlers."""
    registry = WorkerRegistry()
    for identifier in source.identifiers():

        async def evaluated(
            payload: JsonValue | None,
            context: WorkerExecutionContext,
            *,
            selected_identifier: str = identifier,
        ) -> JsonValue:
            started = monotonic_ns()
            output = await source.execute(selected_identifier, payload, context)
            passed = _rag_answer_passes(selected_identifier, output)
            if context.diagnostics is not None:
                context.diagnostics.record(
                    DiagnosticOperation.EVALUATION,
                    "policy.answer",
                    success=passed,
                    duration_ms=max(0, (monotonic_ns() - started) // 1_000_000),
                    error_category=None if passed else "evaluation_failed",
                )
            return output

        registry.register(identifier, evaluated, safety=HandlerSafety.PURE)
    return registry


def _rag_answer_passes(identifier: str, output: JsonValue) -> bool:
    from agentrix.rag.datasets import POLICY_DOCUMENTS
    from agentrix.rag.evaluation import AnswerEvaluationSpec, evaluate_answer

    if not isinstance(output, dict):
        return False
    document_ids = output.get("retrieved_document_ids", [])
    if not isinstance(document_ids, list) or any(
        not isinstance(document_id, str) for document_id in document_ids
    ):
        return False
    documents = tuple(
        document
        for document in POLICY_DOCUMENTS
        if document.document_id in set(document_ids)
    )
    is_abstention = identifier.endswith(".timeout")
    spec = AnswerEvaluationSpec(
        required_fields=("answer", "citations", "decision"),
        required_citations=not is_abstention,
        expected_citation_ids=(
            ("refund-policy-current-v2",) if not is_abstention else ()
        ),
        required_facts=("30 days", "unopened") if not is_abstention else (),
        expected_abstention=True if is_abstention else False,
    )
    return evaluate_answer(output, documents, spec).passed
