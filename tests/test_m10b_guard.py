"""Guard boundaries are tested without starting load or services."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks.performance.run_campaign import MIB, safety_reason  # noqa: E402


def sample(**overrides):
    return {
        "available_ram_bytes": 600 * MIB,
        "disk_free_bytes": 4000 * MIB,
        "child_tree_rss_bytes": 300 * MIB,
        **overrides,
    }


def test_single_transient_breach_does_not_stop_but_repeated_breach_does():
    low = sample(available_ram_bytes=383 * MIB)
    assert safety_reason(low, cpu_streak=0, breach_streak=1) is None
    assert (
        safety_reason(low, cpu_streak=0, breach_streak=2)
        == "available RAM below 384 MiB"
    )


def test_exact_resource_boundaries_are_allowed_and_below_or_above_stops():
    boundary = sample(
        available_ram_bytes=384 * MIB,
        disk_free_bytes=2048 * MIB,
        child_tree_rss_bytes=1024 * MIB,
    )
    assert safety_reason(boundary, cpu_streak=29, breach_streak=2) is None
    assert (
        safety_reason(
            sample(disk_free_bytes=2048 * MIB - 1), cpu_streak=0, breach_streak=2
        )
        == "disk free below 2 GiB"
    )
    assert (
        safety_reason(
            sample(child_tree_rss_bytes=1024 * MIB + 1), cpu_streak=0, breach_streak=2
        )
        == "owned process-tree RSS above 1 GiB"
    )


def test_sustained_cpu_stops_and_normal_sample_does_not():
    assert (
        safety_reason(sample(), cpu_streak=30, breach_streak=0)
        == "host CPU at least 90 percent for 30 samples"
    )
    assert safety_reason(sample(), cpu_streak=0, breach_streak=0) is None


def test_artifact_failure_releases_measurement_lock(tmp_path, monkeypatch):
    import argparse
    import io
    import os

    from benchmarks.performance import run_campaign

    binary = tmp_path / "synthetic-binary"
    binary.write_bytes(b"not executed")
    args = argparse.Namespace(
        database_url="postgres://127.0.0.1/agentrix_test",
        name="artifact-failure",
        output_dir=tmp_path,
        coordinator=binary,
        worker=binary,
        concurrency=1,
        workflows=1,
        rust_workers=1,
        python_workers=1,
        worker_concurrency=1,
        timeout=60,
        duration=None,
        redis_url=None,
        redis_container=None,
        fault=None,
    )

    class CompletedChild:
        pid = os.getpid()
        returncode = 0
        stdout = io.BytesIO()
        stderr = io.BytesIO()

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(
        run_campaign.subprocess, "Popen", lambda *a, **kw: CompletedChild()
    )
    original_write = Path.write_text

    def fail_report(path, *args, **kwargs):
        if path.name == "guard.json":
            raise OSError("synthetic artifact persistence failure")
        return original_write(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_report)
    import pytest

    with pytest.raises(OSError, match="synthetic artifact"):
        run_campaign.monitored_run(args)
    assert not (tmp_path / "measurement.lock").exists()
