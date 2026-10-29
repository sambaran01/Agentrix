from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks.performance.workloads import (  # noqa: E402
    WORKLOADS,
    make_steps,
    make_workflow,
)


def test_workloads_are_named_and_deterministic() -> None:
    assert len(WORKLOADS) == 12
    assert len(set(WORKLOADS)) == 12
    for workload in WORKLOADS:
        if workload in {"record_replay", "retrieval", "local_fake_provider"}:
            continue
        assert make_steps(workload, 17) == make_steps(workload, 17)
        if workload == "noop":
            assert make_steps(workload, 17)[0].input == {}
        else:
            assert make_steps(workload, 17) != make_steps(workload, 18)


def test_parallel_dag_is_explicit_graph_fixture() -> None:
    workflow = make_workflow("parallel_dag", 7)

    assert all(step.id is not None for step in workflow.steps)
    assert all("depends_on" in step.model_fields_set for step in workflow.steps)
    assert all(step.depends_on == [] for step in workflow.steps)


def test_approval_workflow_uses_existing_require_approval_policy() -> None:
    workflow = make_workflow("approval", 3)

    assert workflow.policy is not None
    assert workflow.policy.default_decision.value == "DENY"
    assert workflow.policy.rules[0].handler_id == "json.identity"
    assert workflow.policy.rules[0].decision.value == "REQUIRE_APPROVAL"


def test_retry_workload_uses_bounded_timeout_policy() -> None:
    step = make_steps("retry", 4)[0]

    assert step.handler_id == "python.agent.retry_after_timeout"
    assert step.retry_policy.max_attempts == 2
    assert step.retry_policy.retryable_error_categories[0].value == "TIMEOUT"


@pytest.mark.parametrize(
    "workload", ["record_replay", "retrieval", "local_fake_provider"]
)
def test_standalone_microbenchmarks_are_not_misrepresented_as_durable(
    workload: str,
) -> None:
    with pytest.raises(ValueError, match="standalone microbenchmark"):
        make_steps(workload, 0)


def test_unknown_workload_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown performance workload"):
        make_steps("missing", 0)
