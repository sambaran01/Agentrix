"""Offline checks for the bounded M10B durable-case runner."""

from __future__ import annotations

import pytest
from benchmarks.performance.run_cases import (
    CAPACITY_CONCURRENCIES,
    CAPACITY_PROFILES,
    CAPACITY_SAMPLES,
    SAMPLES,
    WARMUPS,
    WORKLOADS,
    _assert_loopback_url,
    percentiles,
)
from benchmarks.performance.workloads import make_workflow


def test_campaign_case_set_and_observation_counts_are_fixed() -> None:
    assert WORKLOADS == (
        "noop",
        "single",
        "sequential",
        "parallel_dag",
        "python",
        "rust",
        "mixed",
        "retry",
        "approval",
    )
    assert (WARMUPS, SAMPLES) == (2, 10)


def test_bounded_throughput_cohorts_are_fixed_and_small() -> None:
    assert CAPACITY_PROFILES == {
        "noop": "noop",
        "python_echo": "python",
        "mixed_2step": "mixed",
    }
    assert CAPACITY_CONCURRENCIES == (1, 10)
    assert CAPACITY_SAMPLES == 40


@pytest.mark.parametrize(
    ("name", "step_count"),
    [
        ("noop", 1),
        ("single", 1),
        ("sequential", 3),
        ("parallel_dag", 3),
        ("python", 1),
        ("rust", 1),
        ("mixed", 2),
        ("retry", 1),
        ("approval", 1),
    ],
)
def test_durable_cases_construct_expected_number_of_steps(
    name: str, step_count: int
) -> None:
    assert len(make_workflow(name, 17).steps) == step_count


def test_latency_percentiles_include_sample_count_and_interpolate() -> None:
    assert percentiles([1, 2, 3, 4, 5]) == {
        "sample_count": 5,
        "p50_ms": 3.0,
        "p95_ms": 4.8,
        "p99_ms": 4.96,
    }
    assert percentiles([]) == {
        "sample_count": 0,
        "p50_ms": None,
        "p95_ms": None,
        "p99_ms": None,
    }


def test_runner_refuses_non_loopback_or_non_test_database() -> None:
    with pytest.raises(ValueError, match="loopback"):
        _assert_loopback_url("postgresql://user:pass@example.com/agentrix_test_m10b")
    with pytest.raises(ValueError, match="agentrix_test"):
        _assert_loopback_url("postgresql://user:pass@127.0.0.1/agentrix")


def test_runner_accepts_owned_loopback_test_database() -> None:
    _assert_loopback_url("postgresql://user:pass@127.0.0.1:33559/agentrix_test_m10b")
