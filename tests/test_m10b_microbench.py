"""Offline safety and bounds checks for the M10-B microbench harness."""

from __future__ import annotations

import sys
from types import ModuleType

import pytest
from benchmarks.performance import microbench
from benchmarks.performance.microbench import (
    validate_loopback_test_dsn,
    validate_sample_counts,
)


@pytest.mark.parametrize(
    ("samples", "warmups"),
    [(20, 3), (30, 0), (25, 10)],
)
def test_sample_counts_accept_bounded_cohorts(samples: int, warmups: int) -> None:
    validate_sample_counts(samples, warmups)


@pytest.mark.parametrize(
    ("samples", "warmups"),
    [(19, 3), (31, 3), (20, -1), (20, 11), (True, 0), (20, False)],
)
def test_sample_counts_reject_out_of_bounds_values(samples: int, warmups: int) -> None:
    with pytest.raises(ValueError):
        validate_sample_counts(samples, warmups)


def _install_conninfo_parser(
    monkeypatch: pytest.MonkeyPatch, parsed: dict[str, str]
) -> None:
    psycopg = ModuleType("psycopg")
    conninfo = ModuleType("psycopg.conninfo")
    conninfo.conninfo_to_dict = lambda _: parsed  # type: ignore[attr-defined]
    psycopg.conninfo = conninfo  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.conninfo", conninfo)


def test_dsn_requires_loopback_and_test_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_conninfo_parser(
        monkeypatch,
        {"host": "127.0.0.1", "dbname": "agentrix_test_m10b"},
    )
    validate_loopback_test_dsn("test dsn")

    _install_conninfo_parser(
        monkeypatch,
        {"host": "db.example.invalid", "dbname": "agentrix_test_m10b"},
    )
    with pytest.raises(ValueError, match="loopback"):
        validate_loopback_test_dsn("remote dsn")


def test_dsn_requires_explicit_value_without_loading_driver() -> None:
    with pytest.raises(ValueError, match="required"):
        validate_loopback_test_dsn("  ")


def test_existing_report_is_not_overwritten_or_measured(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _install_conninfo_parser(
        monkeypatch,
        {"host": "127.0.0.1", "dbname": "agentrix_test_m10b"},
    )
    report = tmp_path / "report.json"
    report.write_text("preserve", encoding="utf-8")

    def unexpected_measurement(**_: object) -> dict[str, object]:
        pytest.fail("an existing report must be rejected before workload execution")

    monkeypatch.setattr(microbench, "_record_replay_benchmark", unexpected_measurement)
    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        microbench.run_microbench("test dsn", report)

    assert report.read_text(encoding="utf-8") == "preserve"
