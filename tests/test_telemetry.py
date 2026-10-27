from __future__ import annotations

import pytest

pytest.importorskip("opentelemetry.sdk", reason="requires agentrix[otel]")

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agentrix.telemetry import Telemetry, TelemetryConfig
from agentrix.worker.diagnostics import DiagnosticRecorder
from agentrix.worker.protocol import DiagnosticOperation, TaskAssignment


def _assignment() -> TaskAssignment:
    return TaskAssignment.model_validate(
        {
            "protocol_version": "worker-protocol/v1",
            "worker_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a4",
            "registration_generation": 2,
            "workflow_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a5",
            "step_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a6",
            "attempt_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a7",
            "attempt_number": 1,
            "handler_id": "python.agent.echo",
            "operation_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a8",
            "fencing_token": 3,
            "lease_expires_at": "2026-10-24T10:00:30Z",
            "execution_deadline_at": "2026-10-24T10:01:00Z",
            "execution_timeout_ms": 30_000,
            "retry_policy": {
                "max_attempts": 3,
                "initial_delay_ms": 1_000,
                "max_delay_ms": 60_000,
                "backoff_multiplier_milli": 2_000,
                "jitter_percent": 0,
                "retryable_error_categories": [],
                "handler_safety": "PURE",
            },
        }
    )


def test_otlp_configuration_is_opt_in_and_bounded() -> None:
    TelemetryConfig().validate()
    TelemetryConfig(
        exporter="otlp",
        endpoint="http://127.0.0.1:4317",
        max_queue_size=64,
        max_batch_size=8,
    ).validate()

    try:
        TelemetryConfig(
            exporter="otlp", endpoint="https://user:secret@example.test"
        ).validate()
    except ValueError as error:
        assert "endpoint" in str(error)
    else:
        raise AssertionError("credential-bearing endpoint was accepted")

    try:
        TelemetryConfig(exporter="otlp", endpoint="not-an-url").validate()
    except ValueError as error:
        assert "endpoint" in str(error)
    else:
        raise AssertionError("malformed endpoint was accepted")


def test_otlp_queue_batch_and_timeout_limits_are_enforced() -> None:
    TelemetryConfig(
        exporter="otlp",
        endpoint="http://127.0.0.1:4317",
        max_queue_size=16,
        max_batch_size=16,
        timeout_seconds=30,
    ).validate()
    for config in (
        TelemetryConfig(max_queue_size=15),
        TelemetryConfig(max_queue_size=16_385),
        TelemetryConfig(max_queue_size=16, max_batch_size=17),
        TelemetryConfig(timeout_seconds=30.1),
    ):
        try:
            config.validate()
        except ValueError:
            continue
        raise AssertionError("an out-of-bounds telemetry resource limit was accepted")


def test_exported_worker_spans_share_attempt_trace_and_safe_attributes() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    telemetry = Telemetry(
        provider,
        provider.get_tracer("agentrix.test"),
        timeout_seconds=1,
    )
    recorder = DiagnosticRecorder(
        _assignment(), registration_generation=2, telemetry=telemetry
    )
    recorder.record(
        DiagnosticOperation.RETRIEVAL,
        "qdrant.search",
        success=False,
        duration_ms=17,
        error_category="timeout",
        result_count=None,
        top_k=5,
    )
    recorder.add_attempt(success=False, duration_ms=21, error_category="timeout")

    spans = exporter.get_finished_spans()
    assert len(spans) == 2
    attempt = next(span for span in spans if span.name == "agentrix.attempt")
    retrieval = next(span for span in spans if span.name == "agentrix.retrieval")
    assert attempt.context.trace_id == retrieval.context.trace_id
    assert retrieval.parent.span_id == attempt.context.span_id
    assert attempt.status.status_code.name == "ERROR"
    assert retrieval.attributes["agentrix.error_category"] == "timeout"
    assert "prompt" not in retrieval.attributes
    assert "document" not in retrieval.attributes
    provider.shutdown()


def test_exporter_failure_is_suppressed_from_worker_execution() -> None:
    class FailingExporter(SpanExporter):
        def export(self, spans):
            raise RuntimeError("collector unavailable")

        def shutdown(self):
            return None

        def force_flush(self, timeout_millis=30000):
            return True

    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(FailingExporter()))
    telemetry = Telemetry(
        provider,
        provider.get_tracer("agentrix.test"),
        timeout_seconds=0.1,
    )
    recorder = DiagnosticRecorder(
        _assignment(), registration_generation=2, telemetry=telemetry
    )
    recorder.record(
        DiagnosticOperation.TOOL,
        "orders.lookup",
        success=True,
        duration_ms=1,
    )
    recorder.add_attempt(success=True, duration_ms=2, error_category=None)
    batch = recorder.batch()
    assert batch is not None
    assert len(batch.spans) == 2
    provider.shutdown()
