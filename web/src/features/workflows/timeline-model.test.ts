import { describe, expect, it } from "vitest";
import {
  attemptIntervals,
  preserveTimelineOrder,
  timelinePosition,
  timestampEvidence,
  type TimelineEvidence,
} from "./timeline-model";

function entry(overrides: Partial<TimelineEvidence> = {}): TimelineEvidence {
  return {
    event_id: "event-1",
    sort_id: "sort-1",
    occurred_at: "2026-10-25T10:00:00.000Z",
    recorded_at: "2026-10-25T10:00:00.000Z",
    event_type: "workflow.started",
    step_id: null,
    attempt_id: null,
    worker_id: null,
    status: "RUNNING",
    source: "workflow_event",
    duration_ms: null,
    ...overrides,
  };
}

describe("timeline evidence model", () => {
  it("preserves coordinator ordering for tied persisted events", () => {
    const rows = [entry({ sort_id: "first" }), entry({ sort_id: "second" })];
    expect(preserveTimelineOrder(rows).map((row) => row.sort_id)).toEqual([
      "first",
      "second",
    ]);
  });

  it("distinguishes execution time from diagnostic receipt time", () => {
    expect(
      timestampEvidence(entry({ occurred_at: null, source: "diagnostic_span" })),
    ).toEqual({ value: Date.parse("2026-10-25T10:00:00.000Z"), kind: "recorded" });
    expect(timestampEvidence(entry())).toEqual({
      value: Date.parse("2026-10-25T10:00:00.000Z"),
      kind: "occurred",
    });
  });

  it("creates attempt bars only from persisted start and end events", () => {
    const attemptId = "attempt-1";
    const rows = [
      entry({
        source: "attempt_record",
        event_type: "attempt.started",
        attempt_id: attemptId,
        occurred_at: "2026-10-25T10:00:00.000Z",
      }),
      entry({
        source: "attempt_record",
        event_type: "attempt.completed",
        attempt_id: attemptId,
        occurred_at: "2026-10-25T10:00:03.000Z",
      }),
      entry({
        source: "attempt_record",
        event_type: "attempt.started",
        attempt_id: "open-attempt",
        occurred_at: "2026-10-25T10:01:00.000Z",
      }),
    ];

    expect(attemptIntervals(rows)).toEqual([
      {
        attemptId,
        startedAt: Date.parse("2026-10-25T10:00:00.000Z"),
        endedAt: Date.parse("2026-10-25T10:00:03.000Z"),
        terminalEvent: "attempt.completed",
      },
      {
        attemptId: "open-attempt",
        startedAt: Date.parse("2026-10-25T10:01:00.000Z"),
        endedAt: null,
        terminalEvent: null,
      },
    ]);
  });

  it("does not invent an attempt end or accept malformed timestamps", () => {
    expect(
      attemptIntervals([
        entry({
          source: "attempt_record",
          event_type: "attempt.started",
          attempt_id: "attempt-1",
          occurred_at: "not-a-timestamp",
        }),
      ]),
    ).toEqual([]);
    expect(timelinePosition(0, { start: 0, end: 0 })).toBe(50);
    expect(timelinePosition(11, { start: 0, end: 10 })).toBeNull();
  });
});
