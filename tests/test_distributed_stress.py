from __future__ import annotations

import asyncio
import importlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks.distributed.provider import AuditProvider  # noqa: E402
from benchmarks.distributed.run_stress import (  # noqa: E402
    PYTHON_HANDLER_IDS,
    ProcessResourceSampler,
    SampleResult,
    _all_invariants_passed,
    _build_metrics,
    _submission_notifier,
    validate_redis_url,
)
from benchmarks.distributed.workers import (  # noqa: E402
    build_distributed_stress_registry,
)
from benchmarks.distributed.workloads import (  # noqa: E402
    WORKLOADS,
    make_steps,
    summarize_samples,
)

from agentrix.durable.models import WorkflowStatus  # noqa: E402
from agentrix.worker.registry import WorkerExecutionContext  # noqa: E402


def test_resource_sampler_reports_simultaneous_peak_not_sum_of_pid_peaks(
    monkeypatch: object,
) -> None:
    class StopAfterTwoSamples:
        sample = 0

        def is_set(self) -> bool:
            return self.sample >= 2

        def wait(self, _interval: float) -> None:
            self.sample += 1

    stop = StopAfterTwoSamples()

    class FakeProcess:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def memory_info(self) -> SimpleNamespace:
            values = {0: {1: 100, 2: 20}, 1: {1: 20, 2: 100}}
            return SimpleNamespace(rss=values[stop.sample][self.pid])

        def cpu_times(self) -> tuple[float, float]:
            return (float(stop.sample), 0.0)

    original_import = importlib.import_module

    def fake_import(name: str) -> object:
        return (
            SimpleNamespace(Process=FakeProcess)
            if name == "psutil"
            else original_import(name)
        )

    monkeypatch.setattr(importlib, "import_module", fake_import)  # type: ignore[attr-defined]
    wrappers = [
        ("worker", SimpleNamespace(process=SimpleNamespace(pid=1))),
        ("worker", SimpleNamespace(process=SimpleNamespace(pid=2))),
    ]
    sampler = ProcessResourceSampler(wrappers)  # type: ignore[arg-type]
    sampler.stop_event = stop  # type: ignore[assignment]
    sampler._run()

    assert sampler.samples == 2
    assert sampler.peak_aggregate_rss_by_role["worker"] == 120
    assert sampler.peak_rss_by_role["worker"] == {1: 100, 2: 100}


def test_provider_audit_counts_commits_separately_from_idempotent_replays(
    tmp_path: Path,
) -> None:
    provider = AuditProvider.__new__(AuditProvider)
    provider.audit_path = tmp_path / "provider-audit.jsonl"
    provider.commits = []
    provider.by_key = {}
    provider.replays = 0
    _status, first = provider.commit("op-1", "idem-1")
    _status, replay = provider.commit("op-1", "idem-1")
    _status, unsafe = provider.commit("op-2", None)
    _status, duplicate_unsafe = provider.commit("op-2", None)
    audit = provider.snapshot()

    assert first["committed"] is True
    assert replay == {"effect_id": first["effect_id"], "committed": False}
    assert unsafe["committed"] is True
    assert duplicate_unsafe["committed"] is True
    assert audit["committed_effect_count"] == 3
    assert audit["duplicate_committed_effect_count"] == 1
    assert audit["idempotent_replay_count"] == 1
    assert len((tmp_path / "provider-audit.jsonl").read_text().splitlines()) == 3


def test_fault_trigger_waits_for_all_batch_submissions() -> None:
    event = asyncio.Event()
    submitted = _submission_notifier(3, event)

    submitted()
    submitted()
    assert not event.is_set()
    submitted()
    assert event.is_set()


def test_stress_workloads_are_deterministic_and_cover_required_classes() -> None:
    assert WORKLOADS == ("pure", "mixed", "langgraph", "rag", "retry", "diagnostic")

    for workload in WORKLOADS:
        assert make_steps(workload, 17) == make_steps(workload, 17)
        assert make_steps(workload, 17) != make_steps(workload, 18)


def test_workloads_route_to_expected_independent_worker_languages() -> None:
    pure = make_steps("pure", 0)
    mixed = make_steps("mixed", 0)
    graph = make_steps("langgraph", 0)
    rag = make_steps("rag", 0)
    diagnostic = make_steps("diagnostic", 0)

    assert len(pure) == 3
    assert {step.handler_id for step in pure} == {"python.agent.echo"}
    assert [step.handler_id for step in mixed] == [
        "json.identity",
        "python.agent.echo",
    ]
    assert graph[0].handler_id == "python.agent.langgraph_echo"
    assert rag[0].handler_id == "python.langgraph.support-policy-rag"
    assert len(diagnostic) >= 10
    assert {step.handler_id for step in diagnostic} == {"python.agent.langgraph_echo"}


def test_retry_workload_has_bounded_timeout_retry_policy() -> None:
    step = make_steps("retry", 4)[0]

    assert step.handler_id == "python.agent.retry_after_timeout"
    assert step.retry_policy is not None
    assert step.retry_policy.max_attempts == 2
    assert step.retry_policy.handler_safety.value == "PURE"


def test_percentile_summary_uses_linear_interpolation_and_reports_sample_count() -> (
    None
):
    summary = summarize_samples([float(value) for value in range(1, 101)], "ms")

    assert summary == {
        "sample_count": 100,
        "unit": "ms",
        "p50": 50.5,
        "p95": 95.05,
        "p99": 99.01,
        "mean": 50.5,
    }


def test_percentile_summary_marks_empty_measurements_unavailable() -> None:
    assert summarize_samples([], "ms") == {
        "sample_count": 0,
        "unit": "ms",
        "p50": None,
        "p95": None,
        "p99": None,
        "mean": None,
    }


def test_retry_benchmark_handler_completes_deterministically_after_first_attempt() -> (
    None
):
    registry = build_distributed_stress_registry()
    now = datetime.now(UTC)
    context = WorkerExecutionContext(
        workflow_id=uuid4(),
        step_id=uuid4(),
        attempt_id=uuid4(),
        attempt_number=2,
        fencing_token=2,
        operation_id=uuid4(),
        lease_expires_at=now + timedelta(seconds=30),
        execution_deadline_at=now + timedelta(seconds=30),
        worker_id=uuid4(),
        has_input=True,
        cancellation=asyncio.Event(),
    )

    try:
        output = asyncio.run(
            registry.execute("python.agent.retry_after_timeout", {"value": 4}, context)
        )
    finally:
        registry.close()

    assert output == {"attempt_number": 2, "input": {"value": 4}}


def test_coordinator_allowlist_covers_only_registered_python_handlers() -> None:
    registry = build_distributed_stress_registry()
    try:
        assert set(registry.identifiers()) <= set(PYTHON_HANDLER_IDS)
    finally:
        registry.close()


def test_report_passes_only_when_every_invariant_passes() -> None:
    assert _all_invariants_passed({"fencing": {"passed": True}})
    assert not _all_invariants_passed(
        {"fencing": {"passed": True}, "attribution": {"passed": False}}
    )
    assert not _all_invariants_passed({"fencing": {"status": "unknown"}})


def test_redis_benchmark_target_is_loopback_only() -> None:
    assert validate_redis_url("redis://127.0.0.1:6379/0") == ("127.0.0.1", 6379)
    assert validate_redis_url("redis://localhost/") == ("localhost", 6379)
    for url in (
        "rediss://127.0.0.1:6379/0",
        "redis://redis.example:6379/0",
        "redis://127.0.0.1:6379/not-a-database",
        "redis://127.0.0.1:6379/0?option=value",
    ):
        try:
            validate_redis_url(url)
        except ValueError:
            continue
        raise AssertionError(f"unsafe Redis benchmark URL accepted: {url}")


def test_throughput_uses_total_measurement_window_not_longest_sample() -> None:
    samples = [
        SampleResult(uuid4(), "pure", 1_000, WorkflowStatus.COMPLETED.value, 1),
        SampleResult(uuid4(), "pure", 2_000, WorkflowStatus.COMPLETED.value, 1),
    ]

    metrics = _build_metrics(
        samples,
        {
            "attempt_count": 0,
            "retry_count": 0,
            "successful_attempt_count": 0,
            "worker_attempts": {},
            "attempt_latency_ms": [],
            "handler_start_to_commit_ms": [],
            "claim_to_handler_start_ms": [],
            "trace_operations": {},
        },
        {},
        database_url="postgresql://127.0.0.1/unused",
        measured_duration_seconds=10,
        timing_paths=[],
    )

    assert metrics["completed_workflows_per_second"] == 0.2
