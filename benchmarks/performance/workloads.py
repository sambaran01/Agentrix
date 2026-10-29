"""Deterministic workload inputs shared by the M10B campaign runner."""

from __future__ import annotations

import random
from uuid import UUID, uuid5

from agentrix.durable.models import (
    DurablePolicyDecision,
    DurablePolicyRule,
    DurableRetryPolicy,
    DurableStepInput,
    DurableWorkflowInput,
    DurableWorkflowPolicy,
    ErrorCategory,
    HandlerRetrySafety,
)

SEED = 10_2026
WORKLOADS = (
    "noop",
    "single",
    "sequential",
    "parallel_dag",
    "python",
    "rust",
    "mixed",
    "retry",
    "approval",
    "record_replay",
    "retrieval",
    "local_fake_provider",
)

_DAG_NAMESPACE = UUID("f9c71882-6592-46d6-9004-0a9a20ab90a4")


def make_steps(workload: str, sample_index: int) -> list[DurableStepInput]:
    """Build deterministic durable-handler steps for a supported workload."""
    if workload not in WORKLOADS:
        raise ValueError(f"unknown performance workload: {workload}")
    if workload in {"record_replay", "retrieval", "local_fake_provider"}:
        raise ValueError(
            f"{workload} is a standalone microbenchmark, not a durable workflow"
        )

    rng = random.Random(SEED + sample_index)
    payload = {"sample": sample_index, "value": rng.randrange(1, 1_000_000)}
    pure_retry = DurableRetryPolicy(handler_safety=HandlerRetrySafety.PURE)

    if workload in {"noop", "rust"}:
        return [
            DurableStepInput(
                name=workload,
                handler_id="json.identity",
                input={} if workload == "noop" else payload,
                retry_policy=pure_retry,
            )
        ]
    if workload in {"single", "python"}:
        return [
            DurableStepInput(
                name=workload,
                handler_id="python.agent.echo",
                input=payload,
                retry_policy=pure_retry,
            )
        ]
    if workload == "sequential":
        return [
            DurableStepInput(
                name=f"step-{ordinal}",
                handler_id="python.agent.echo",
                input={**payload, "ordinal": ordinal},
                retry_policy=pure_retry,
            )
            for ordinal in range(1, 4)
        ]
    if workload == "parallel_dag":
        step_ids = [
            uuid5(_DAG_NAMESPACE, f"{sample_index}-{ordinal}") for ordinal in range(3)
        ]
        return [
            DurableStepInput(
                id=step_ids[ordinal],
                name=f"dag-root-{ordinal}",
                handler_id="python.agent.echo",
                input={**payload, "ordinal": ordinal},
                retry_policy=pure_retry,
                depends_on=[],
            )
            for ordinal in range(3)
        ]
    if workload == "mixed":
        return [
            DurableStepInput(
                name="rust-identity",
                handler_id="json.identity",
                input=payload,
                retry_policy=pure_retry,
            ),
            DurableStepInput(
                name="python-echo",
                handler_id="python.agent.echo",
                input=payload,
                retry_policy=pure_retry,
            ),
        ]
    if workload == "retry":
        return [
            DurableStepInput(
                name="timeout-then-retry",
                handler_id="python.agent.retry_after_timeout",
                input=payload,
                retry_policy=DurableRetryPolicy(
                    max_attempts=2,
                    initial_delay_ms=50,
                    max_delay_ms=50,
                    retryable_error_categories=[ErrorCategory.TIMEOUT],
                    handler_safety=HandlerRetrySafety.PURE,
                ),
            )
        ]
    if workload == "approval":
        return [
            DurableStepInput(
                name="approval-gated-identity",
                handler_id="json.identity",
                input=payload,
                retry_policy=pure_retry,
            )
        ]
    raise AssertionError("workload dispatch is incomplete")


def make_workflow(workload: str, sample_index: int) -> DurableWorkflowInput:
    """Return the durable workflow request for a durable workload fixture."""
    steps = make_steps(workload, sample_index)
    policy = None
    if workload == "approval":
        policy = DurableWorkflowPolicy(
            policy_id="m10b-approval",
            version=1,
            default_decision=DurablePolicyDecision.DENY,
            rules=[
                DurablePolicyRule(
                    handler_id="json.identity",
                    decision=DurablePolicyDecision.REQUIRE_APPROVAL,
                )
            ],
        )
    return DurableWorkflowInput(
        name=f"m10b-{workload}-{sample_index}",
        steps=steps,
        policy=policy,
    )
