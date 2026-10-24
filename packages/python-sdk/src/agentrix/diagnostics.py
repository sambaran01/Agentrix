"""Internal interface for optional, payload-free execution diagnostics."""

from __future__ import annotations

from typing import Protocol


class DiagnosticSink(Protocol):
    def record(
        self,
        operation: str,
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
    ) -> None: ...
