from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from runpy import run_path
from typing import Any

import pytest

from agentrix.telemetry import Telemetry, TelemetryConfig, configure_telemetry


class _TrackingProvider:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def force_flush(self, timeout_millis: int) -> bool:
        assert timeout_millis > 0
        self.calls.append("force_flush")
        return True

    def shutdown(self) -> None:
        self.calls.append("shutdown")


class _UnflushedProvider(_TrackingProvider):
    def force_flush(self, timeout_millis: int) -> bool:
        assert timeout_millis > 0
        self.calls.append("force_flush")
        return False


def _receiver_type():
    return run_path(
        str(
            Path(__file__).resolve().parents[1]
            / "benchmarks"
            / "observability"
            / "otel_receiver.py"
        )
    )["OtlpReceiver"]


def _finish_attempt(telemetry: Telemetry) -> None:
    started = telemetry.start_attempt(
        trace_id="a" * 32,
        parent_span_id="b" * 16,
    )
    assert started is not None
    span, _span_id = started
    telemetry.finish_attempt(
        span,
        success=True,
        duration_ms=1,
        error_category=None,
        cancelled=False,
    )


class _DisconnectingReceiver:
    def __init__(self) -> None:
        import grpc
        from opentelemetry.proto.collector.trace.v1 import (
            trace_service_pb2,
            trace_service_pb2_grpc,
        )

        self._grpc = grpc
        self.export_started = threading.Event()
        self._release_export = threading.Event()
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._server = grpc.server(self._executor)
        self._trace_service_pb2 = trace_service_pb2
        receiver = self

        class TraceService(trace_service_pb2_grpc.TraceServiceServicer):
            def Export(self, _request: Any, context: Any) -> Any:
                receiver.export_started.set()
                if not receiver._release_export.wait(timeout=3):
                    context.abort(
                        grpc.StatusCode.DEADLINE_EXCEEDED, "test receiver timed out"
                    )
                context.abort(grpc.StatusCode.UNAVAILABLE, "test receiver disconnected")

        trace_service_pb2_grpc.add_TraceServiceServicer_to_server(
            TraceService(), self._server
        )
        self._port = self._server.add_insecure_port("127.0.0.1:0")
        if not self._port:
            raise RuntimeError("could not bind the disconnect test receiver")

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def start(self) -> None:
        self._server.start()

    def disconnect(self) -> None:
        self._release_export.set()
        self._server.stop(grace=0).wait(timeout=2)

    def stop(self) -> None:
        self._release_export.set()
        self._server.stop(grace=0).wait(timeout=2)
        self._executor.shutdown(wait=True, cancel_futures=True)


def test_shutdown_flushes_then_shuts_down_provider_once() -> None:
    provider = _TrackingProvider()
    telemetry = Telemetry(
        provider,
        object(),
        timeout_seconds=0.2,
    )

    async def shutdown_twice() -> None:
        await telemetry.shutdown()
        await telemetry.shutdown()

    asyncio.run(shutdown_twice())

    assert provider.calls == ["force_flush", "shutdown"]


def test_shutdown_stops_unflushed_provider_within_the_remaining_budget() -> None:
    provider = _UnflushedProvider()
    telemetry = Telemetry(provider, object(), timeout_seconds=0.2)

    asyncio.run(telemetry.shutdown())

    assert provider.calls == ["force_flush", "shutdown"]


def test_shutdown_flushes_to_healthy_local_receiver_within_bound() -> None:
    pytest.importorskip("grpc")
    receiver_type = _receiver_type()
    receiver = receiver_type()
    receiver.start()
    telemetry = configure_telemetry(
        TelemetryConfig(
            exporter="otlp",
            endpoint=receiver.grpc_endpoint,
            max_queue_size=16,
            max_batch_size=16,
            timeout_seconds=1,
        )
    )
    assert telemetry is not None
    try:
        _finish_attempt(telemetry)
        started = time.perf_counter()
        asyncio.run(telemetry.shutdown(timeout_seconds=1))
        shutdown_ms = (time.perf_counter() - started) * 1000

        snapshot = receiver.snapshot()
        assert snapshot["grpc_success"] >= 1
        assert snapshot["spans"] >= 1
        assert shutdown_ms < 1500
        print(f"M46_OTLP_HEALTHY_SHUTDOWN_MS={shutdown_ms:.3f}")
    finally:
        receiver.stop()


def test_shutdown_suppresses_unreachable_collector_failure_within_bound() -> None:
    pytest.importorskip("grpc")
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    telemetry = configure_telemetry(
        TelemetryConfig(
            exporter="otlp",
            endpoint=f"http://127.0.0.1:{port}",
            max_queue_size=16,
            max_batch_size=1,
            timeout_seconds=0.5,
        )
    )
    assert telemetry is not None
    _finish_attempt(telemetry)

    started = time.perf_counter()
    asyncio.run(telemetry.shutdown(timeout_seconds=0.5))
    shutdown_ms = (time.perf_counter() - started) * 1000

    assert shutdown_ms < 1000
    print(f"M46_OTLP_UNREACHABLE_SHUTDOWN_MS={shutdown_ms:.3f}")


def test_shutdown_is_bounded_when_receiver_disconnects_under_queue_pressure() -> None:
    pytest.importorskip("grpc")
    receiver = _DisconnectingReceiver()
    receiver.start()
    telemetry = configure_telemetry(
        TelemetryConfig(
            exporter="otlp",
            endpoint=receiver.endpoint,
            max_queue_size=16,
            max_batch_size=1,
            timeout_seconds=0.5,
        )
    )
    assert telemetry is not None
    provider = telemetry._provider
    original_force_flush = provider.force_flush
    original_provider_shutdown = provider.shutdown

    def measured_force_flush(timeout_millis: int = 30_000) -> bool:
        force_started = time.perf_counter()
        result = original_force_flush(timeout_millis=timeout_millis)
        print(
            "M46_OTLP_BLOCKED_FORCE_FLUSH_MS="
            f"{(time.perf_counter() - force_started) * 1000:.3f}; result={result}"
        )
        return result

    def measured_provider_shutdown() -> None:
        provider_shutdown_started = time.perf_counter()
        original_provider_shutdown()
        print(
            "M46_OTLP_PROVIDER_SHUTDOWN_MS="
            f"{(time.perf_counter() - provider_shutdown_started) * 1000:.3f}"
        )

    provider.force_flush = measured_force_flush
    provider.shutdown = measured_provider_shutdown
    try:
        for index in range(64):
            telemetry.record(
                trace_id=f"{index + 1:032x}",
                parent_span_id=None,
                operation="attempt",
                target="python.agent.echo",
                success=True,
                duration_ms=1,
                error_category=None,
                fault_injected=False,
                result_count=None,
                top_k=None,
                cancelled=False,
            )

        async def shutdown_after_export_starts() -> None:
            shutdown_task = asyncio.create_task(telemetry.shutdown(timeout_seconds=0.5))
            started = await asyncio.to_thread(receiver.export_started.wait, 2)
            assert started, "bounded queue flush should initiate one OTLP export"
            receiver.disconnect()
            await shutdown_task

        started = time.perf_counter()
        asyncio.run(shutdown_after_export_starts())
        shutdown_ms = (time.perf_counter() - started) * 1000
        assert shutdown_ms < 1500
        print(f"M46_OTLP_DISCONNECT_QUEUE_PRESSURE_SHUTDOWN_MS={shutdown_ms:.3f}")
    finally:
        receiver.stop()


def test_worker_process_exits_within_bound_during_otlp_outage() -> None:
    pytest.importorskip("grpc")
    receiver = _DisconnectingReceiver()
    receiver.start()
    child_code = f"""\
import asyncio
import time
from agentrix.telemetry import TelemetryConfig, configure_telemetry

telemetry = configure_telemetry(TelemetryConfig(
    exporter="otlp",
    endpoint={receiver.endpoint!r},
    max_queue_size=16,
    max_batch_size=1,
    timeout_seconds=0.5,
))
assert telemetry is not None
for index in range(64):
    telemetry.record(
        trace_id=f"{{index + 1:032x}}",
        parent_span_id=None,
        operation="attempt",
        target="python.agent.echo",
        success=True,
        duration_ms=1,
        error_category=None,
        fault_injected=False,
        result_count=None,
        top_k=None,
        cancelled=False,
    )
print("WORKER_READY", flush=True)
started = time.perf_counter()
asyncio.run(telemetry.shutdown(timeout_seconds=0.5))
print(f"WORKER_SHUTDOWN_MS={{(time.perf_counter() - started) * 1000:.3f}}", flush=True)
"""
    worker = subprocess.Popen(
        [sys.executable, "-c", child_code],
        env=os.environ.copy(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        if not receiver.export_started.wait(timeout=15):
            try:
                output, _ = worker.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                worker.kill()
                output, _ = worker.communicate(timeout=2)
                pytest.fail(
                    "worker neither exported nor exited after 5 seconds; "
                    f"child output: {output}"
                )
            pytest.fail(
                "worker exited without starting an export; "
                f"exit={worker.returncode}; child output: {output}"
            )
        receiver.disconnect()
        try:
            output, _ = worker.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            worker.kill()
            output, _ = worker.communicate(timeout=2)
            pytest.fail(f"worker process did not exit after OTLP outage: {output}")

        assert worker.returncode == 0, output
        shutdown_line = next(
            line
            for line in output.splitlines()
            if line.startswith("WORKER_SHUTDOWN_MS=")
        )
        shutdown_ms = float(shutdown_line.partition("=")[2])
        assert shutdown_ms < 1000
        print(f"M46_OTLP_WORKER_PROCESS_SHUTDOWN_MS={shutdown_ms:.3f}")
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=2)
        receiver.stop()
