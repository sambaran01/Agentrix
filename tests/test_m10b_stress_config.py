from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

pytest.importorskip(
    "psycopg", reason="distributed stress tests require the pgvector extra"
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks.distributed.run_stress import (  # noqa: E402
    SampleResult,
    _build_metrics,
    _invariants,
    _workflow_evidence,
    parse_args,
)

DATABASE_URL = "postgresql://127.0.0.1/agentrix_test"


def test_stress_configuration_defaults_preserve_existing_profile() -> None:
    args = parse_args(["--database-url", DATABASE_URL, "--workflows", "1"])

    assert args.database_pool_size == 32
    assert args.log_level == "error"
    assert args.duration_seconds is None
    assert args.rust_workers == 2
    assert args.python_workers == 2
    assert args.run_id is None
    assert args.preserve_logs is False


def test_stress_configuration_accepts_small_topology_and_thirty_minute_soak() -> None:
    args = parse_args(
        [
            "--database-url",
            DATABASE_URL,
            "--duration-seconds",
            "1800",
            "--rust-workers",
            "1",
            "--python-workers",
            "1",
            "--database-pool-size",
            "8",
            "--log-level",
            "info",
            "--run-id",
            "012345abcdef",
            "--retain-logs",
        ]
    )

    assert args.duration_seconds == 1800
    assert args.rust_workers == args.python_workers == 1
    assert args.database_pool_size == 8
    assert args.log_level == "info"
    assert args.run_id == "012345abcdef"
    assert args.preserve_logs is True


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--duration-seconds", "599"),
        ("--duration-seconds", "1801"),
        ("--rust-workers", "0"),
        ("--python-workers", "0"),
        ("--database-pool-size", "0"),
        ("--database-pool-size", "101"),
        ("--log-level", "off"),
        ("--run-id", "../cleanup"),
    ],
)
def test_stress_configuration_rejects_out_of_bounds_values(
    option: str, value: str
) -> None:
    with pytest.raises(SystemExit) as error:
        parse_args(["--database-url", DATABASE_URL, option, value])

    assert error.value.code == 2


def test_small_topology_invariants_use_the_requested_worker_sets() -> None:
    rust_id = "00000000-0000-0000-0000-000000000001"
    python_id = "00000000-0000-0000-0000-000000000002"
    evidence = {
        "worker_attempts": {rust_id: {}, python_id: {}},
        "retry_count": 0,
        "duplicate_successful_results": 0,
        "diagnostic_attempt_identity_mismatches": 0,
        "trace_operations": {},
    }

    checks = _invariants(
        evidence,
        worker_ids={UUID(rust_id), UUID(python_id)},
        rust_ids={UUID(rust_id)},
        python_ids={UUID(python_id)},
        workflow_results=[],
    )

    participation = checks["all_requested_workers_registered_and_claimed"]
    assert participation["passed"] is True
    assert participation["expected_worker_count"] == 2
    assert participation["used_worker_count"] == 2
    assert (
        _invariants(
            {**evidence, "worker_attempts": {rust_id: {}}},
            worker_ids={UUID(rust_id), UUID(python_id)},
            rust_ids={UUID(rust_id)},
            python_ids={UUID(python_id)},
            workflow_results=[],
        )["all_requested_workers_registered_and_claimed"]["passed"]
        is False
    )


def test_workflow_latency_cohorts_separate_success_and_failure() -> None:
    accepted_id = uuid4()
    samples = [
        SampleResult(None, "pure", 90.0, "execution_error", 1, "submit_failed"),
        SampleResult(accepted_id, "pure", 70.0, "FAILED", 1, "workflow_failed"),
        SampleResult(uuid4(), "pure", 10.0, "COMPLETED", 1),
    ]
    evidence = {
        "attempt_latency_ms": [],
        "handler_start_to_commit_ms": [],
        "claim_to_handler_start_ms": [],
        "first_step_queue_wait_ms": [],
        "lease_expired_attempt_count": 0,
        "attempt_count": 0,
        "worker_attempts": {},
        "retry_count": 0,
        "successful_attempt_count": 0,
        "trace_operations": {},
    }

    metrics = _build_metrics(
        samples,
        evidence,
        {},
        database_url=DATABASE_URL,
        measured_duration_seconds=1.0,
        timing_paths=[],
    )

    assert (
        metrics["workflow_end_to_end_latency_by_workload"]["pure"]["sample_count"] == 1
    )
    assert metrics["workflow_end_to_end_latency_by_workload"]["pure"]["mean"] == 10.0
    assert metrics["failed_elapsed_latency_by_workload"]["pure"]["mean"] == 80.0
    assert metrics["workflow_submission_attempt_count"] == 3
    assert metrics["accepted_workflow_count"] == 2
    assert metrics["submission_outcome_unknown_count"] == 1
    assert metrics["failed_accepted_workflow_count"] == 1
    assert metrics["no_observed_workflow_id_rate"] == pytest.approx(1 / 3)
    assert metrics["accepted_workflow_failure_rate"] == 0.5


def test_persisted_queue_wait_uses_only_first_step_first_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import benchmarks.distributed.run_stress as stress

    now = datetime.now(UTC)
    workflow_id = uuid4()
    worker_id = uuid4()
    step_id = uuid4()
    rows = [
        (
            workflow_id,
            step_id,
            "json.identity",
            1,
            worker_id,
            "SUCCEEDED",
            now + timedelta(milliseconds=100),
            now + timedelta(milliseconds=120),
            now + timedelta(milliseconds=105),
            1,
            1,
            None,
            now,
            0,
        ),
        (
            workflow_id,
            step_id,
            "python.agent.echo",
            1,
            worker_id,
            "SUCCEEDED",
            now + timedelta(milliseconds=900),
            now + timedelta(milliseconds=920),
            now + timedelta(milliseconds=905),
            1,
            1,
            None,
            now,
            1,
        ),
        (
            workflow_id,
            step_id,
            "json.identity",
            2,
            worker_id,
            "ABANDONED",
            now + timedelta(milliseconds=500),
            now + timedelta(milliseconds=600),
            None,
            2,
            1,
            "LEASE_EXPIRED",
            now,
            0,
        ),
    ]

    class Result:
        def __init__(self, values: list[tuple[object, ...]]) -> None:
            self.values = values

        def fetchall(self) -> list[tuple[object, ...]]:
            return self.values

        def fetchone(self) -> tuple[int]:
            return (0,)

    class Connection:
        def __enter__(self) -> Connection:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, query: str, _params: tuple[object, ...]) -> Result:
            if "SELECT a.workflow_run_id" in query:
                return Result(rows)
            if "SELECT d.workflow_run_id" in query:
                return Result([])
            return Result([])

    monkeypatch.setattr(
        stress.psycopg,
        "connect",
        lambda *_args, **_kwargs: Connection(),
    )

    evidence = _workflow_evidence(str(DATABASE_URL), {workflow_id: "mixed"})

    assert evidence["first_step_queue_wait_ms"] == pytest.approx([100.0])
    assert evidence["lease_expired_attempt_count"] == 1
