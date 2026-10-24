"""Deterministic benchmark-only handler registry for distributed stress runs."""

from __future__ import annotations

import asyncio
import json
import os
from time import perf_counter_ns
from typing import cast

from agentrix.examples.observability_worker import (
    build_observability_benchmark_worker_registry,
)
from agentrix.scenarios.models import JsonValue
from agentrix.worker.registry import (
    HandlerSafety,
    WorkerExecutionContext,
    WorkerRegistry,
)

RETRY_FIRST_ATTEMPT_SECONDS = 5.0


def build_distributed_stress_registry() -> WorkerRegistry:
    """Build existing deterministic handlers plus a bounded timeout/retry case."""
    registry = build_observability_benchmark_worker_registry()

    async def retry_after_timeout(
        payload: JsonValue | None, context: WorkerExecutionContext
    ) -> JsonValue:
        started = perf_counter_ns()
        try:
            if context.attempt_number == 1:
                await asyncio.sleep(RETRY_FIRST_ATTEMPT_SECONDS)
            return {"attempt_number": context.attempt_number, "input": payload}
        finally:
            timing_path = os.environ.get("AGENTRIX_BENCHMARK_TIMING_FILE")
            if timing_path is not None:
                measurement = {
                    "attempt_id": str(context.attempt_id),
                    "handler_id": "python.agent.retry_after_timeout",
                    "duration_ms": (perf_counter_ns() - started) / 1_000_000,
                }
                with open(timing_path, "a", encoding="utf-8") as output:
                    output.write(json.dumps(measurement, sort_keys=True) + "\n")

    registry.register(
        "python.agent.retry_after_timeout",
        retry_after_timeout,
        safety=HandlerSafety.PURE,
    )
    return cast(WorkerRegistry, registry)
