from uuid import UUID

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
            "trace_id": "c0e5f34f444f4e85b2b9d31a433a19a5",
            "traceparent": "00-c0e5f34f444f4e85b2b9d31a433a19a5-c0e5f34f444f4e85-01",
        }
    )


def test_diagnostic_spans_are_attempt_scoped_and_payload_free() -> None:
    recorder = DiagnosticRecorder(_assignment(), registration_generation=2)
    recorder.record(
        DiagnosticOperation.RETRIEVAL,
        "qdrant.search",
        success=True,
        duration_ms=18,
        result_count=4,
        top_k=5,
        fault_injected=True,
    )
    recorder.add_attempt(success=True, duration_ms=25, error_category=None)

    batch = recorder.batch()
    assert batch is not None
    assert batch.spans[0].operation == DiagnosticOperation.ATTEMPT
    assert batch.spans[0].span_id == "c0e5f34f444f4e85"
    assert batch.spans[1].parent_span_id == batch.spans[0].span_id
    assert batch.spans[1].trace_id == _assignment().effective_trace_id
    assert batch.spans[1].fault_injected
    serialized = str(batch.model_dump(mode="json"))
    assert "qdrant.search" in serialized
    assert "document text" not in serialized
    assert "prompt" not in serialized
    assert batch.spans[0].attempt_id == UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19a7")


def test_diagnostic_batch_is_bounded_and_reports_drops() -> None:
    recorder = DiagnosticRecorder(_assignment(), registration_generation=2)
    recorder.add_attempt(success=True, duration_ms=1, error_category=None)
    for _ in range(140):
        recorder.record("tool", "orders.lookup", success=True, duration_ms=1)

    batch = recorder.batch()
    assert batch is not None
    assert len(batch.spans) <= 128
    assert batch.dropped_count > 0


def test_disabled_diagnostics_do_not_collect_or_submit_spans() -> None:
    recorder = DiagnosticRecorder(
        _assignment(), registration_generation=2, enabled=False
    )
    recorder.record("retrieval", "fixture.search", success=True, duration_ms=1)
    recorder.add_attempt(success=True, duration_ms=1, error_category=None)

    assert recorder.batch() is None


def test_secret_shaped_diagnostic_labels_are_removed_before_recording() -> None:
    secret = "syntheticsecret0123456789abcdef0"
    telemetry = _CapturingTelemetry()
    assignment = _assignment().model_copy(update={"handler_id": secret})
    recorder = DiagnosticRecorder(
        assignment, registration_generation=2, telemetry=telemetry
    )
    recorder.record(
        "tool",
        secret,
        success=False,
        duration_ms=1,
        error_category=secret,
    )

    batch = recorder.batch()
    assert batch is not None
    recorded = batch.spans[-1]
    assert recorded.target is None
    assert recorded.error_category == "operation_error"
    assert secret not in str(batch.model_dump(mode="json"))
    recorder.add_attempt(success=False, duration_ms=1, error_category=secret)
    attempt_batch = recorder.batch()
    assert attempt_batch is not None
    attempt = attempt_batch.spans[0]
    assert attempt.target is None
    assert attempt.error_category == "operation_error"
    assert secret not in repr(telemetry.attributes)


def test_underscore_bearing_key_shaped_labels_are_removed_before_recording() -> None:
    secret = "sk_live_abcd1234"
    telemetry = _CapturingTelemetry()
    assignment = _assignment().model_copy(update={"handler_id": secret})
    recorder = DiagnosticRecorder(
        assignment, registration_generation=2, telemetry=telemetry
    )
    recorder.add_attempt(success=False, duration_ms=1, error_category=secret)
    recorder.record(
        "tool",
        secret,
        success=False,
        duration_ms=1,
        error_category=secret,
    )

    batch = recorder.batch()
    assert batch is not None
    attempt, tool = batch.spans
    assert attempt.target is None
    assert attempt.error_category == "operation_error"
    assert tool.target is None
    assert tool.error_category == "operation_error"
    assert secret not in str(batch.model_dump(mode="json"))
    assert secret not in repr(telemetry.attributes)


def test_legitimate_diagnostic_labels_remain_available() -> None:
    recorder = DiagnosticRecorder(_assignment(), registration_generation=2)
    recorder.add_attempt(success=False, duration_ms=1, error_category=None)
    recorder.record(
        "retrieval",
        "qdrant.search",
        success=False,
        duration_ms=1,
        error_category="citation-validation-failed",
    )

    batch = recorder.batch()
    assert batch is not None
    assert batch.spans[1].target == "qdrant.search"
    assert batch.spans[1].error_category == "citation_validation_failed"


class _CapturingTelemetry:
    def __init__(self) -> None:
        self.attributes: list[dict[str, object]] = []

    def start_attempt(self, *, trace_id: str, parent_span_id: str):
        del trace_id, parent_span_id
        return object(), "f" * 16

    def record(self, **attributes: object) -> str | None:
        self.attributes.append(attributes)
        return None

    def finish_attempt(self, *_args: object, **_kwargs: object) -> None:
        return None
