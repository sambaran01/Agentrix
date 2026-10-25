export type TimelineEvidence = {
  event_id: string | null;
  sort_id: string;
  occurred_at: string | null;
  recorded_at: string;
  event_type: string;
  step_id: string | null;
  attempt_id: string | null;
  worker_id: string | null;
  status: string | null;
  source: string;
  duration_ms: number | null;
};

export type TimestampEvidence = {
  value: number;
  kind: "occurred" | "recorded";
};

export type AttemptInterval = {
  attemptId: string;
  startedAt: number;
  endedAt: number | null;
  terminalEvent: string | null;
};

/**
 * Workflow and attempt rows carry actual event time. Diagnostic rows do not:
 * their recorded_at value is only the database receipt time. Keep that
 * distinction visible instead of presenting receipt time as execution time.
 */
export function timestampEvidence(entry: TimelineEvidence): TimestampEvidence | null {
  const occurredAt = parseTimestamp(entry.occurred_at);
  if (occurredAt !== null) return { value: occurredAt, kind: "occurred" };

  const recordedAt = parseTimestamp(entry.recorded_at);
  return recordedAt === null ? null : { value: recordedAt, kind: "recorded" };
}

/** Keep the coordinator's stable persisted order; do not infer a new order. */
export function preserveTimelineOrder<T>(entries: readonly T[]): T[] {
  return [...entries];
}

/** Build intervals only from persisted attempt start and terminal timestamps. */
export function attemptIntervals(
  entries: readonly TimelineEvidence[],
): AttemptInterval[] {
  const byAttempt = new Map<string, AttemptInterval>();

  for (const entry of entries) {
    if (entry.source !== "attempt_record" || !entry.attempt_id) continue;
    const timestamp = parseTimestamp(entry.occurred_at);
    if (timestamp === null) continue;

    const interval = byAttempt.get(entry.attempt_id) ?? {
      attemptId: entry.attempt_id,
      startedAt: Number.NaN,
      endedAt: null,
      terminalEvent: null,
    };

    if (entry.event_type === "attempt.started") {
      interval.startedAt = timestamp;
    } else if (
      entry.event_type === "attempt.completed" ||
      entry.event_type === "attempt.lease_lost"
    ) {
      interval.endedAt = timestamp;
      interval.terminalEvent = entry.event_type;
    }
    byAttempt.set(entry.attempt_id, interval);
  }

  return [...byAttempt.values()].filter(
    (interval) =>
      Number.isFinite(interval.startedAt) &&
      (interval.endedAt === null || interval.endedAt >= interval.startedAt),
  );
}

export function timelinePosition(
  timestamp: number,
  range: { start: number; end: number },
): number | null {
  if (!Number.isFinite(timestamp) || !Number.isFinite(range.start) || !Number.isFinite(range.end)) {
    return null;
  }
  if (range.end < range.start || timestamp < range.start || timestamp > range.end) {
    return null;
  }
  if (range.end === range.start) return 50;
  return ((timestamp - range.start) / (range.end - range.start)) * 100;
}

export function parseTimestamp(value: string | null): number | null {
  if (value === null) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}
