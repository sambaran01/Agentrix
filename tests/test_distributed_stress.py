from __future__ import annotations

import asyncio
import importlib
import sys
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

pytest.importorskip(
    "psycopg", reason="distributed stress tests require the pgvector extra"
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks.distributed.provider import AuditProvider  # noqa: E402
from benchmarks.distributed.run_stress import (  # noqa: E402
    PYTHON_HANDLER_IDS,
    ProcessResourceSampler,
    SampleResult,
    _all_invariants_passed,
    _build_metrics,
    _parse_redis_client_count,
    _read_resp,
    _stop_m62_redis_container,
    _submission_notifier,
    _wait_for_post_outage_attempt,
    _wait_for_running_attempt,
    parse_args,
    summarize_redis_samples,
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


def test_running_attempt_probe_preserves_schema_scoped_database_url(
    monkeypatch: object,
) -> None:
    import benchmarks.distributed.run_stress as run_stress

    calls: list[tuple[str, tuple[object, ...]]] = []

    class Connection:
        def __enter__(self) -> Connection:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, query: str, params: tuple[object, ...] = ()) -> object:
            calls.append((query, params))
            if query.lstrip().startswith("SELECT id::text"):
                return SimpleNamespace(fetchone=lambda: ("attempt-1",))
            return SimpleNamespace(fetchone=lambda: None)

    connect_kwargs: dict[str, object] = {}

    def connect(_database_url: str, **kwargs: object) -> Connection:
        connect_kwargs.update(kwargs)
        return Connection()

    monkeypatch.setattr(run_stress.psycopg, "connect", connect)  # type: ignore[attr-defined]

    attempt_id = _wait_for_running_attempt(
        "postgresql://localhost/agentrix_test?options=-c+search_path%3Dtest_schema",
        None,
    )

    assert attempt_id == "attempt-1"
    assert "options" not in connect_kwargs
    assert calls[0][0] == "SET statement_timeout = '1s'"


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


def test_empty_redis_environment_value_disables_redis_for_polling_profile(
    monkeypatch: object,
) -> None:
    monkeypatch.setenv(  # type: ignore[attr-defined]
        "AGENTRIX_DURABLE_TEST_DATABASE_URL", "postgresql://127.0.0.1/agentrix_test"
    )
    monkeypatch.setenv("AGENTRIX_REDIS_URL", "")  # type: ignore[attr-defined]

    args = parse_args(["--workflows", "1"])

    assert args.redis_url is None


def test_redis_outage_only_targets_verified_m62_disposable_container(
    monkeypatch: object,
) -> None:
    calls: list[list[str]] = []
    container_name = "agentrix-m62-redis-" + "b" * 32
    label = "b" * 32

    def fake_run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(command)
        return SimpleNamespace(
            returncode=0,
            stdout=f"/{container_name}|{label}",
            stderr="",
        )

    monkeypatch.setattr(  # type: ignore[attr-defined]
        "benchmarks.distributed.run_stress.subprocess.run", fake_run
    )

    try:
        _stop_m62_redis_container("unrelated-container")
    except ValueError:
        pass
    else:
        raise AssertionError("Redis outage accepted a non-M6 disposable container")

    assert calls == []
    _stop_m62_redis_container(container_name)
    assert len(calls) == 2
    assert calls[0][1] == "inspect"
    assert calls[1][1:4] == ["stop", "--time", "5"]

    calls.clear()
    label = "c" * 32
    try:
        _stop_m62_redis_container(container_name)
    except RuntimeError:
        pass
    else:
        raise AssertionError("Redis outage accepted a mismatched container label")
    assert len(calls) == 1


def test_redis_outage_requires_explicit_required_redis_mode(
    monkeypatch: object,
) -> None:
    monkeypatch.setenv(  # type: ignore[attr-defined]
        "AGENTRIX_DURABLE_TEST_DATABASE_URL", "postgresql://127.0.0.1/agentrix_test"
    )
    arguments = [
        "--workflows",
        "2",
        "--redis-url",
        "redis://127.0.0.1:6379/0",
        "--redis-outage-after",
        "1",
    ]
    try:
        parse_args(arguments)
    except SystemExit as error:
        assert error.code == 2
    else:
        raise AssertionError("Redis outage accepted a run without --require-redis")

    args = parse_args([*arguments, "--require-redis"])
    assert args.redis_outage_after == 1


def test_post_outage_fallback_requires_persisted_worker_attempt(
    monkeypatch: object,
) -> None:
    import benchmarks.distributed.run_stress as run_stress

    outage_started_at = datetime.now(UTC)
    row = ("attempt-1", "workflow-1", "worker-1", 3, outage_started_at)
    queries: list[tuple[str, tuple[object, ...]]] = []

    class Connection:
        def __enter__(self) -> Connection:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, query: str, params: tuple[object, ...] = ()) -> object:
            queries.append((query, params))
            if query.lstrip().startswith("SELECT clock_timestamp"):
                return SimpleNamespace(fetchone=lambda: (outage_started_at,))
            if "FROM workflow_step_attempts" in query:
                return SimpleNamespace(fetchone=lambda: row)
            return SimpleNamespace(fetchone=lambda: None)

    def connect(_database_url: str, **_kwargs: object) -> Connection:
        return Connection()

    monkeypatch.setattr(run_stress.psycopg, "connect", connect)  # type: ignore[attr-defined]

    evidence = _wait_for_post_outage_attempt(
        "postgresql://localhost/test", {"worker-1"}
    )

    assert evidence["attempt_id"] == "attempt-1"
    assert evidence["workflow_run_id"] == "workflow-1"
    assert evidence["worker_id"] == "worker-1"
    assert evidence["fencing_token"] == 3
    assert queries[2][1] == (outage_started_at,)
    assert "started_at >= %s" in queries[2][0]


def test_redis_resp2_parser_reads_expected_scalar_and_array_types() -> None:
    assert _read_resp(BytesIO(b"+PONG\r\n")) == "PONG"
    assert _read_resp(BytesIO(b":17\r\n")) == 17
    assert _read_resp(BytesIO(b"$3\r\nabc\r\n")) == b"abc"
    assert _read_resp(BytesIO(b"*-1\r\n")) is None
    assert _read_resp(BytesIO(b"*2\r\n:2\r\n$1\r\nx\r\n")) == [2, b"x"]


def test_redis_resp2_parser_rejects_oversized_bulk_response() -> None:
    try:
        _read_resp(BytesIO(b"$1048577\r\n"))
    except RuntimeError as error:
        assert "limit" in str(error)
    else:
        raise AssertionError("unbounded Redis bulk response was accepted")


def test_redis_resp2_parser_rejects_oversized_response_line() -> None:
    try:
        _read_resp(BytesIO(b"+" + b"x" * (64 * 1024 + 1) + b"\r\n"))
    except RuntimeError as error:
        assert "oversized" in str(error)
    else:
        raise AssertionError("unbounded Redis response line was accepted")


def test_redis_usage_summary_reports_partial_measurement_and_scope() -> None:
    report = summarize_redis_samples(
        [(1.0, 3, 10), (1.25, 5, 14), (1.5, 4, 12)], collection_errors=1
    )

    assert report["status"] == "partial"
    assert report["sample_count"] == 3
    assert report["collection_errors"] == 1
    assert report["connected_clients"] == {
        "unit": "clients",
        "includes_harness_sampler_connection": True,
        "initial": 3,
        "peak": 5,
        "final": 4,
    }
    assert report["wake_stream_length"]["initial"] == 10
    assert report["wake_stream_length"]["peak"] == 14
    assert report["wake_stream_length"]["final"] == 12
    assert report["wake_stream_length"]["delta"] == 2
    assert "server-wide" in report["scope"]


def test_redis_usage_summary_marks_missing_samples_unavailable() -> None:
    report = summarize_redis_samples([], collection_errors=2)

    assert report["status"] == "unavailable"
    assert report["sample_count"] == 0
    assert report["collection_errors"] == 2
    assert report["connected_clients"] is None
    assert report["wake_stream_length"] is None


def test_redis_info_client_count_is_parsed_from_clients_section() -> None:
    info = b"# Clients\r\nconnected_clients:12\r\nblocked_clients:0\r\n"

    assert _parse_redis_client_count(info) == 12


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
