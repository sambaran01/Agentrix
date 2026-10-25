import { describe, expect, it } from "vitest";
import { buildTraceForest, flattenTrace, type TraceEvidence } from "./trace-model";

function span(overrides: Partial<TraceEvidence> = {}): TraceEvidence {
  return {
    event_id: "event-root",
    workflow_run_id: "workflow-1",
    step_id: "step-1",
    span_id: "root",
    parent_span_id: null,
    span_sequence: 0,
    recorded_at: "2026-10-25T10:00:00.000Z",
    trace_id: "trace-1",
    operation_ref: "f00d",
    status: "ok",
    duration_ms: 4,
    operation: "attempt",
    target: null,
    worker_id: "worker-1",
    registration_generation: 1,
    fencing_token: 1,
    attempt_id: "attempt-1",
    error_category: null,
    fault_injected: false,
    result_count: null,
    top_k: null,
    capture_complete: true,
    dropped_count: 0,
    ...overrides,
  };
}

describe("trace evidence hierarchy", () => {
  it("uses persisted parent IDs and stable sequence ordering", () => {
    const root = span();
    const child = span({
      event_id: "event-child",
      span_id: "child",
      parent_span_id: "root",
      span_sequence: 1,
    });
    const sibling = span({
      event_id: "event-sibling",
      span_id: "sibling",
      parent_span_id: "root",
      span_sequence: 2,
    });

    const forest = buildTraceForest([sibling, child, root]);
    expect(forest).toHaveLength(1);
    expect(forest.at(0)?.span.span_id).toBe("root");
    expect(forest.at(0)?.children.map((node) => node.span.span_id)).toEqual([
      "child",
      "sibling",
    ]);
    expect(flattenTrace(forest).map((node) => node.span.span_id)).toEqual([
      "root",
      "child",
      "sibling",
    ]);
  });

  it("keeps spans with unavailable parents visible as roots", () => {
    const forest = buildTraceForest([
      span({ parent_span_id: "expired-parent" }),
    ]);
    expect(forest).toHaveLength(1);
    expect(forest.at(0)?.parentMissing).toBe(true);
  });

  it("breaks parent cycles without dropping trace evidence", () => {
    const a = span({ span_id: "a", parent_span_id: "b", span_sequence: 1 });
    const b = span({
      event_id: "event-b",
      span_id: "b",
      parent_span_id: "a",
      span_sequence: 2,
    });
    const forest = buildTraceForest([a, b]);
    expect(flattenTrace(forest)).toHaveLength(2);
    expect(flattenTrace(forest).some((node) => node.cycleBroken)).toBe(true);
  });
});
