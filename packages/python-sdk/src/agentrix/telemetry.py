"""Optional, bounded OpenTelemetry span export for Agentrix workers."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from threading import Event, Thread
from time import monotonic, time_ns
from typing import Any
from urllib.parse import urlsplit


@dataclass(frozen=True, slots=True)
class TelemetryConfig:
    exporter: str = "none"
    endpoint: str | None = None
    max_queue_size: int = 2048
    max_batch_size: int = 512
    timeout_seconds: float = 3.0

    @classmethod
    def from_env(cls) -> TelemetryConfig:
        exporter = os.environ.get("AGENTRIX_OTEL_EXPORTER", "none")
        endpoint = os.environ.get("AGENTRIX_OTEL_ENDPOINT")
        queue_size = _bounded_int("AGENTRIX_OTEL_MAX_QUEUE_SIZE", 2048, 16, 16_384)
        batch_size = _bounded_int(
            "AGENTRIX_OTEL_MAX_BATCH_SIZE", min(512, queue_size), 1, queue_size
        )
        timeout_seconds = _bounded_float(
            "AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS", 3.0, 0.1, 30.0
        )
        config = cls(
            exporter=exporter,
            endpoint=endpoint,
            max_queue_size=queue_size,
            max_batch_size=batch_size,
            timeout_seconds=timeout_seconds,
        )
        config.validate()
        return config

    def validate(self) -> None:
        if self.exporter not in {"none", "otlp"}:
            raise ValueError("AGENTRIX_OTEL_EXPORTER must be none or otlp")
        if not 16 <= self.max_queue_size <= 16_384:
            raise ValueError("OpenTelemetry queue size is outside supported bounds")
        if not 1 <= self.max_batch_size <= self.max_queue_size:
            raise ValueError("OpenTelemetry batch size exceeds the configured queue")
        if not 0.1 <= self.timeout_seconds <= 30:
            raise ValueError("OpenTelemetry timeout is outside supported bounds")
        if self.exporter == "otlp":
            parsed_endpoint = (
                urlsplit(self.endpoint) if self.endpoint is not None else None
            )
            if (
                self.endpoint is None
                or len(self.endpoint) > 2048
                or parsed_endpoint is None
                or parsed_endpoint.scheme not in {"http", "https"}
                or not parsed_endpoint.hostname
                or parsed_endpoint.username is not None
                or parsed_endpoint.password is not None
                or parsed_endpoint.query
                or parsed_endpoint.fragment
            ):
                raise ValueError(
                    "AGENTRIX_OTEL_ENDPOINT must be a bounded HTTP(S) endpoint"
                )


class Telemetry:
    """Owns an SDK provider; export errors never propagate to execution."""

    def __init__(self, provider: Any, tracer: Any, *, timeout_seconds: float) -> None:
        self._provider = provider
        self._tracer = tracer
        self._timeout_seconds = timeout_seconds
        self._closed = False

    def start_attempt(
        self, *, trace_id: str, parent_span_id: str
    ) -> tuple[Any, str] | None:
        try:
            from opentelemetry import trace
            from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

            parent = NonRecordingSpan(
                SpanContext(
                    trace_id=int(trace_id, 16),
                    span_id=int(parent_span_id, 16),
                    is_remote=True,
                    trace_flags=TraceFlags(TraceFlags.SAMPLED),
                )
            )
            span = self._tracer.start_span(
                "agentrix.attempt", context=trace.set_span_in_context(parent)
            )
            return span, f"{span.get_span_context().span_id:016x}"
        except Exception:
            return None

    def finish_attempt(
        self,
        span: Any,
        *,
        success: bool,
        duration_ms: int,
        error_category: str | None,
        cancelled: bool,
    ) -> None:
        try:
            from opentelemetry.trace import Status, StatusCode

            span.set_attribute("agentrix.operation", "attempt")
            span.set_attribute(
                "agentrix.status",
                "cancelled" if cancelled else "ok" if success else "error",
            )
            span.set_attribute("agentrix.duration_ms", duration_ms)
            if error_category is not None:
                span.set_attribute("agentrix.error_category", error_category[:64])
            if not success and not cancelled:
                span.set_status(Status(StatusCode.ERROR))
            span.end()
        except Exception:
            return

    def record(
        self,
        *,
        trace_id: str,
        parent_span_id: str | None,
        operation: str,
        target: str | None,
        success: bool,
        duration_ms: int | None,
        error_category: str | None,
        fault_injected: bool,
        result_count: int | None,
        top_k: int | None,
        cancelled: bool,
    ) -> str | None:
        if self._closed:
            return None
        try:
            from opentelemetry import trace
            from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

            parent_context = None
            if parent_span_id is not None:
                parent_context = trace.set_span_in_context(
                    NonRecordingSpan(
                        SpanContext(
                            trace_id=int(trace_id, 16),
                            span_id=int(parent_span_id, 16),
                            is_remote=True,
                            trace_flags=TraceFlags(TraceFlags.SAMPLED),
                        )
                    )
                )
            ended_ns = time_ns()
            started_ns = ended_ns - max(0, duration_ms or 0) * 1_000_000
            with self._tracer.start_as_current_span(
                f"agentrix.{operation}", context=parent_context, start_time=started_ns
            ) as span:
                span.set_attribute("agentrix.operation", operation)
                span.set_attribute(
                    "agentrix.status",
                    "cancelled" if cancelled else "ok" if success else "error",
                )
                if target is not None:
                    span.set_attribute("agentrix.target", target[:64])
                if duration_ms is not None:
                    span.set_attribute("agentrix.duration_ms", duration_ms)
                if error_category is not None:
                    span.set_attribute("agentrix.error_category", error_category[:64])
                span.set_attribute("agentrix.fault_injected", fault_injected)
                if result_count is not None:
                    span.set_attribute("agentrix.result_count", result_count)
                if top_k is not None:
                    span.set_attribute("agentrix.top_k", top_k)
                span_context = span.get_span_context()
                if not success and not cancelled:
                    from opentelemetry.trace import Status, StatusCode

                    span.set_status(Status(StatusCode.ERROR))
                return f"{span_context.span_id:016x}"
        except Exception:
            return None

    async def shutdown(self, timeout_seconds: float | None = None) -> None:
        if self._closed:
            return
        self._closed = True
        timeout = min(self._timeout_seconds, timeout_seconds or self._timeout_seconds)
        deadline = monotonic() + timeout
        try:
            flush_budget = timeout * 0.7
            _call_bounded(
                lambda: self._provider.force_flush(timeout_millis=int(timeout * 1000)),
                flush_budget,
            )
        except Exception:
            pass
        remaining = max(0.0, deadline - monotonic())
        try:
            if remaining > 0:
                _call_bounded(self._provider.shutdown, remaining)
            else:
                Thread(
                    target=self._provider.shutdown,
                    name="agentrix-otel-provider-shutdown",
                    daemon=True,
                ).start()
        except Exception:
            return


def configure_telemetry(config: TelemetryConfig | None = None) -> Telemetry | None:
    selected = config or TelemetryConfig.from_env()
    if selected.exporter == "none":
        return None
    try:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        raise RuntimeError("OTLP export requires `agentrix[otel]`.") from None

    assert selected.endpoint is not None
    exporter = OTLPSpanExporter(
        endpoint=selected.endpoint, timeout=selected.timeout_seconds
    )
    provider = TracerProvider(
        resource=Resource.create({"service.name": "agentrix-python-worker"})
    )
    processor = BatchSpanProcessor(
        exporter,
        max_queue_size=selected.max_queue_size,
        max_export_batch_size=selected.max_batch_size,
        export_timeout_millis=int(selected.timeout_seconds * 1000),
    )
    provider.add_span_processor(processor)
    return Telemetry(
        provider,
        provider.get_tracer("agentrix.worker"),
        timeout_seconds=selected.timeout_seconds,
    )


def _bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    try:
        value = default if raw is None else int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer") from None
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _bounded_float(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.environ.get(name)
    try:
        value = default if raw is None else float(raw)
    except ValueError:
        raise ValueError(f"{name} must be numeric") from None
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _call_bounded[T](
    operation: Callable[[], T], timeout_seconds: float
) -> tuple[bool, T | None]:
    """Run a blocking SDK call on a daemon thread with a caller-owned deadline."""
    finished = Event()
    results: list[T] = []
    errors: list[Exception] = []

    def run() -> None:
        try:
            results.append(operation())
        except Exception as error:
            errors.append(error)
        finally:
            finished.set()

    Thread(target=run, name="agentrix-otel-shutdown", daemon=True).start()
    if not finished.wait(timeout_seconds):
        return False, None
    if errors:
        raise errors[0]
    return True, results[0]
