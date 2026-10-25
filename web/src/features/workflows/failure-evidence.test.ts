import { describe, expect, it } from "vitest";
import type { DiagnosticSpan, WorkflowTimelineEntry } from "@/lib/types";
import {
  describeEvidenceId,
  findRelatedAttemptReference,
  formatPersistedMetric,
} from "./failure-evidence";

function event(overrides: Partial<WorkflowTimelineEntry> = {}): WorkflowTimelineEntry {
  return {
    event_id: "event-1",
    sort_id: "event-1",
    occurred_at: "2026-10-25T10:00:00.000Z",
    recorded_at: "2026-10-25T10:00:00.000Z",
    event_type: "workflow.failed",
    step_id: null,
    attempt_id: null,
    operation_ref: null,
    worker_id: null,
    sequence: 3,
    status: "FAILED",
    source: "workflow_event",
    trace_id: "trace-1",
    span_id: null,
    parent_span_id: null,
    duration_ms: null,
    error_category: null,
    fault_injected: null,
    result_count: null,
    top_k: null,
    span_sequence: null,
    ...overrides,
  };
}

function span(overrides: Partial<DiagnosticSpan> = {}): DiagnosticSpan {
  return {
    event_id: "span-event-1",
    workflow_run_id: "workflow-1",
    step_id: "step-1",
    attempt_id: "attempt-1",
    operation_ref: "fingerprint",
    worker_id: "worker-1",
    registration_generation: 1,
    fencing_token: 4,
    trace_id: "trace-1",
    span_id: "span-1",
    parent_span_id: null,
    span_sequence: 2,
    operation: "retrieval",
    target: null,
    status: "error",
    duration_ms: 21,
    error_category: "retrieval_timeout",
    fault_injected: true,
    result_count: null,
    top_k: 3,
    dropped_count: 0,
    capture_complete: true,
    recorded_at: "2026-10-25T10:00:01.000Z",
    ...overrides,
  };
}

describe("failure evidence projection", () => {
  it("labels only persisted event and span evidence", () => {
    expect(describeEvidenceId("event-1", [event()], [])).toMatchObject({
      kind: "workflow event",
      description: "workflow.failed",
    });
    expect(describeEvidenceId("span-event-1", [], [span()])).toMatchObject({
      kind: "diagnostic span",
      description: "retrieval · error",
    });
  });

  it("does not guess when an evidence reference is outside fetched pages", () => {
    expect(describeEvidenceId("other-id", [], [])).toMatchObject({
      kind: "persisted evidence reference",
      description: "Details are not present in the fetched evidence page.",
      time: null,
    });
  });

  it("correlates explanation event and span references to their persisted attempt", () => {
    const timeline = [event({
      event_id: "failed-event",
      step_id: "step-event",
      attempt_id: "attempt-event",
    })];
    const spans = [span({
      event_id: "failed-span",
      step_id: "step-span",
      attempt_id: "attempt-span",
    })];

    expect(findRelatedAttemptReference(["failed-event"], timeline, spans)).toEqual({
      attemptId: "attempt-event",
      stepId: "step-event",
    });
    expect(findRelatedAttemptReference(["failed-span"], [], spans)).toEqual({
      attemptId: "attempt-span",
      stepId: "step-span",
    });
    expect(findRelatedAttemptReference(["missing"], timeline, spans)).toBeNull();
  });

  it("keeps missing metrics distinct from measured zero", () => {
    expect(formatPersistedMetric(null)).toBe("Unavailable");
    expect(formatPersistedMetric(0)).toBe("0");
  });
});
