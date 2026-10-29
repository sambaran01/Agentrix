"""A crash injection must stop the entire captured owned launcher tree."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmarks.distributed.run_stress import _crash_process  # noqa: E402
from benchmarks.observability.run_baseline import Process  # noqa: E402


@pytest.mark.parametrize("shutdown", [_crash_process, Process.stop])
def test_crash_injection_stops_launcher_and_owned_descendants(shutdown):
    code = (
        "import subprocess,sys,time; "
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
        "print(p.pid,flush=True); time.sleep(60)"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert process.stdout is not None
    owned = []
    try:
        assert process.stdout.readline().strip().isdigit()
        owned = psutil.Process(process.pid).children(recursive=True)
        assert owned
        wrapper = SimpleNamespace(
            process=process, log=SimpleNamespace(close=lambda: None), stopped=False
        )
        shutdown(wrapper)
        survivors = [p.pid for p in owned if p.is_running()]
        assert not survivors, f"owned descendants survived injected crash: {survivors}"
        assert wrapper.stopped
    finally:
        for child in reversed(owned):
            try:
                child.kill()
                child.wait(timeout=5)
            except (psutil.NoSuchProcess, psutil.TimeoutExpired):
                pass
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()
