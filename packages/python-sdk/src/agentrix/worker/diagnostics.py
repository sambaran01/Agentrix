"""Bounded, payload-free diagnostic spans for one remote attempt."""

from __future__ import annotations

import re
from time import monotonic_ns
from typing import Any
from uuid import uuid4

from agentrix.worker.protocol import (
    DiagnosticOperation,
    DiagnosticSpan,
    DiagnosticSpanBatch,
    DiagnosticStatus,
    TaskAssignment,
)

_SAFE_IDENTIFIER = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_OPAQUE_TOKEN = re.compile(r"^[a-zA-Z0-9]{32,}$")
_KEY_SHAPED_SECRET_PREFIXES = (
    "sk_live_",
    "sk_test_",
    "rk_live_",
    "rk_test_",
    "sk-proj-",
    "sk-svcacct-",
    "ghp_",
    "gho_",
    "ghu_",
    "ghs_",
    "ghr_",
    "github_pat_",
    "xoxb-",
    "xoxp-",
    "xoxa-",
    "xoxr-",
    "xoxs-",
    "ya29.",
)
_MAX_SPANS = 128


class DiagnosticRecorder:
    """Collect summaries without arguments, prompts, outputs, or documents."""

    def __init__(
        self,
        assignment: TaskAssignment,
        *,
        registration_generation: int,
        telemetry: Any | None = None,
        enabled: bool = True,
    ) -> None:
        self._enabled = enabled
        self._assignment = assignment
        self._registration_generation = registration_generation
        self._attempt_span_id = assignment.effective_attempt_span_id
        self._sequence = 1
        self._spans: list[DiagnosticSpan] = []
        self._dropped = 0
        self._telemetry = telemetry
        self._span_ids: dict[str, str] = {}
        self._attempt_span = None
        if enabled and telemetry is not None:
            started = telemetry.start_attempt(
                trace_id=assignment.effective_trace_id,
                parent_span_id=self._attempt_span_id,
            )
            if started is not None:
                self._attempt_span, otel_attempt_id = started
                self._span_ids[self._attempt_span_id] = otel_attempt_id
            else:
                self._telemetry = None

    @property
    def dropped_count(self) -> int:
        return self._dropped

    def mark_incomplete(self) -> None:
        if not self._enabled:
            return
        self._dropped = min(self._dropped + 1, 10_000)

    def record(
        self,
        operation: DiagnosticOperation | str,
        target: str | None,
        *,
        success: bool,
        duration_ms: int | None = None,
        error_category: str | None = None,
        fault_injected: bool = False,
        result_count: int | None = None,
        top_k: int | None = None,
        span_id: str | None = None,
        parent_span_id: str | None = None,
        cancelled: bool = False,
    ) -> None:
        if not self._enabled:
            return
        if self._sequence >= _MAX_SPANS - 1:
            self._dropped += 1
            return
        try:
            operation_value = DiagnosticOperation(operation)
        except ValueError:
            self._dropped += 1
            return
        self._sequence += 1
        target_value = _safe_target(target)
        safe_error = _safe_error_category(error_category)
        requested_span_id = span_id or uuid4().hex[:16]
        resolved_parent = self._span_ids.get(
            parent_span_id or self._attempt_span_id,
            parent_span_id or self._attempt_span_id,
        )
        emitted_span_id = None
        if self._telemetry is not None:
            emitted_span_id = self._telemetry.record(
                trace_id=self._assignment.effective_trace_id,
                parent_span_id=resolved_parent,
                operation=operation_value.value,
                target=target_value,
                success=success,
                duration_ms=duration_ms,
                error_category=safe_error,
                fault_injected=fault_injected,
                result_count=result_count,
                top_k=top_k,
                cancelled=cancelled,
            )
        final_span_id = emitted_span_id or requested_span_id
        self._span_ids[requested_span_id] = final_span_id
        try:
            self._spans.append(
                DiagnosticSpan(
                    event_id=uuid4(),
                    workflow_id=self._assignment.workflow_id,
                    step_id=self._assignment.step_id,
                    attempt_id=self._assignment.attempt_id,
                    operation_id=self._assignment.operation_id,
                    registration_generation=self._registration_generation,
                    fencing_token=self._assignment.fencing_token,
                    trace_id=self._assignment.effective_trace_id,
                    span_id=final_span_id,
                    sequence=self._sequence,
                    parent_span_id=resolved_parent,
                    operation=operation_value,
                    target=target_value,
                    status=(
                        DiagnosticStatus.CANCELLED
                        if cancelled
                        else DiagnosticStatus.OK
                        if success
                        else DiagnosticStatus.ERROR
                    ),
                    duration_ms=duration_ms,
                    error_category=safe_error,
                    fault_injected=fault_injected,
                    result_count=result_count,
                    top_k=top_k,
                )
            )
        except ValueError:
            self._dropped += 1

    def add_attempt(
        self,
        *,
        success: bool,
        duration_ms: int,
        error_category: str | None,
        cancelled: bool = False,
    ) -> None:
        if not self._enabled:
            return
        attempt_span_id = self._span_ids.get(
            self._attempt_span_id, self._attempt_span_id
        )
        if self._telemetry is not None and self._attempt_span is not None:
            self._telemetry.finish_attempt(
                self._attempt_span,
                success=success,
                duration_ms=duration_ms,
                error_category=_safe_error_category(error_category),
                cancelled=cancelled,
            )
        try:
            self._spans.append(
                DiagnosticSpan(
                    event_id=uuid4(),
                    workflow_id=self._assignment.workflow_id,
                    step_id=self._assignment.step_id,
                    attempt_id=self._assignment.attempt_id,
                    operation_id=self._assignment.operation_id,
                    registration_generation=self._registration_generation,
                    fencing_token=self._assignment.fencing_token,
                    trace_id=self._assignment.effective_trace_id,
                    span_id=attempt_span_id,
                    sequence=1,
                    parent_span_id=(
                        self._attempt_span_id if self._telemetry is not None else None
                    ),
                    operation=DiagnosticOperation.ATTEMPT,
                    target=_safe_target(self._assignment.handler_id),
                    status=(
                        DiagnosticStatus.CANCELLED
                        if cancelled
                        else DiagnosticStatus.OK
                        if success
                        else DiagnosticStatus.ERROR
                    ),
                    duration_ms=duration_ms,
                    error_category=_safe_error_category(error_category),
                )
            )
        except ValueError:
            self._dropped += 1

    def batch(self) -> DiagnosticSpanBatch | None:
        if not self._enabled or not self._spans:
            return None
        spans = tuple(sorted(self._spans, key=lambda span: span.sequence))
        return DiagnosticSpanBatch(
            registration_generation=self._registration_generation,
            dropped_count=self._dropped,
            capture_complete=self._dropped == 0,
            spans=spans,
        )


def elapsed_milliseconds(started_ns: int) -> int:
    return max(0, (monotonic_ns() - started_ns) // 1_000_000)


def _safe_error_category(value: str | None) -> str | None:
    if value is None:
        return None
    safe_value = value.lower().replace("-", "_")
    if re.fullmatch(
        r"[a-z][a-z0-9_]{0,63}", safe_value
    ) and not _looks_like_sensitive_diagnostic_label(value):
        return safe_value
    return "operation_error"


def _safe_target(value: str | None) -> str | None:
    if value is None or (
        _SAFE_IDENTIFIER.fullmatch(value)
        and not _looks_like_sensitive_diagnostic_label(value)
    ):
        return value
    return None


def _looks_like_sensitive_diagnostic_label(value: str) -> bool:
    """Reject common key-shaped values and long opaque tokens in diagnostics."""
    return value.lower().startswith(_KEY_SHAPED_SECRET_PREFIXES) or (
        len(value) >= 32
        and _OPAQUE_TOKEN.fullmatch(value) is not None
        and any(character.isalpha() for character in value)
        and any(character.isdigit() for character in value)
    )
