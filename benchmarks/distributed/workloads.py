"""Fixed-seed workflow fixtures and descriptive latency summaries."""

from __future__ import annotations

import random
import statistics
from collections.abc import Sequence

from agentrix.durable.models import (
    DurableRetryPolicy,
    DurableStepInput,
    ErrorCategory,
    HandlerRetrySafety,
)

SEED = 46_2026
WORKLOADS = ("pure", "mixed", "langgraph", "rag", "retry", "diagnostic")
DIAGNOSTIC_STEP_COUNT = 12


def make_steps(workload: str, sample_index: int) -> list[DurableStepInput]:
    """Create a deterministic workflow fixture for the selected workload."""
    if workload not in WORKLOADS:
        raise ValueError(f"unknown stress workload: {workload}")
    rng = random.Random(SEED + sample_index)
    value = rng.randrange(1, 1_000_000)
    pure_retry = DurableRetryPolicy(handler_safety=HandlerRetrySafety.PURE)

    if workload == "pure":
        return [
            DurableStepInput(
                name=f"echo-{ordinal}",
                handler_id="python.agent.echo",
                input={"sample": sample_index, "value": value, "ordinal": ordinal},
                retry_policy=pure_retry,
            )
            for ordinal in range(1, 4)
        ]
    if workload == "mixed":
        return [
            DurableStepInput(
                name="rust-identity",
                handler_id="json.identity",
                input={"sample": sample_index, "value": value},
                retry_policy=pure_retry,
            ),
            DurableStepInput(
                name="python-echo",
                handler_id="python.agent.echo",
                input={"sample": sample_index, "value": value},
                retry_policy=pure_retry,
            ),
        ]
    if workload == "langgraph":
        return [
            DurableStepInput(
                name="langgraph-managed-tool",
                handler_id="python.agent.langgraph_echo",
                input={"sample": sample_index, "value": value},
                retry_policy=pure_retry,
            )
        ]
    if workload == "rag":
        return [
            DurableStepInput(
                name="deterministic-rag",
                handler_id="python.langgraph.support-policy-rag",
                input={
                    "query": "Can an unopened item be refunded?",
                    "expected_policy_version": "v2",
                    "sample": sample_index,
                },
                retry_policy=pure_retry,
            )
        ]
    if workload == "retry":
        return [
            DurableStepInput(
                name="timeout-then-retry",
                handler_id="python.agent.retry_after_timeout",
                input={"sample": sample_index, "value": value},
                retry_policy=DurableRetryPolicy(
                    max_attempts=2,
                    initial_delay_ms=50,
                    max_delay_ms=50,
                    retryable_error_categories=[ErrorCategory.TIMEOUT],
                    handler_safety=HandlerRetrySafety.PURE,
                ),
            )
        ]
    return [
        DurableStepInput(
            name=f"diagnostic-graph-{ordinal}",
            handler_id="python.agent.langgraph_echo",
            input={"sample": sample_index, "value": value, "ordinal": ordinal},
            retry_policy=pure_retry,
        )
        for ordinal in range(DIAGNOSTIC_STEP_COUNT)
    ]


def summarize_samples(
    samples: Sequence[float], unit: str
) -> dict[str, int | float | None | str]:
    """Return sample count, mean, and linearly interpolated p50/p95/p99."""
    ordered = sorted(samples)
    return {
        "sample_count": len(ordered),
        "unit": unit,
        "p50": _percentile(ordered, 50),
        "p95": _percentile(ordered, 95),
        "p99": _percentile(ordered, 99),
        "mean": statistics.fmean(ordered) if ordered else None,
    }


def _percentile(ordered: Sequence[float], percentile: float) -> float | None:
    if not ordered:
        return None
    position = (len(ordered) - 1) * percentile / 100
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight
