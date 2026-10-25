import type { DiagnosticSpan, WorkflowTimelineEntry } from "@/lib/types";

export type EvidenceDescription = {
  id: string;
  kind: string;
  description: string;
  time: string | null;
};

export type RelatedAttemptReference = {
  attemptId: string;
  stepId: string;
};

/** Resolve only direct, persisted event/span correlation; never infer from text or timing. */
export function findRelatedAttemptReference(
  evidenceIds: readonly string[],
  timeline: readonly WorkflowTimelineEntry[],
  spans: readonly DiagnosticSpan[],
): RelatedAttemptReference | null {
  for (const id of evidenceIds) {
    const event = timeline.find((entry) => entry.event_id === id || entry.attempt_id === id);
    if (event?.attempt_id && event.step_id) {
      return { attemptId: event.attempt_id, stepId: event.step_id };
    }

    const span = spans.find((candidate) => candidate.event_id === id);
    if (span) return { attemptId: span.attempt_id, stepId: span.step_id };
  }

  return null;
}

export function describeEvidenceId(
  id: string,
  timeline: readonly WorkflowTimelineEntry[],
  spans: readonly DiagnosticSpan[],
): EvidenceDescription {
  const event = timeline.find((entry) => entry.event_id === id);
  if (event) {
    return {
      id,
      kind: event.source.replaceAll("_", " "),
      description: event.event_type,
      time: event.occurred_at ?? event.recorded_at,
    };
  }

  const attempt = timeline.find((entry) => entry.attempt_id === id);
  if (attempt) {
    return {
      id,
      kind: "attempt record",
      description: `${attempt.event_type}${attempt.status ? ` · ${attempt.status}` : ""}`,
      time: attempt.occurred_at ?? attempt.recorded_at,
    };
  }

  const span = spans.find((candidate) => candidate.event_id === id);
  if (span) {
    return {
      id,
      kind: "diagnostic span",
      description: `${span.operation}${span.status ? ` · ${span.status}` : ""}`,
      time: span.recorded_at,
    };
  }

  return {
    id,
    kind: "persisted evidence reference",
    description: "Details are not present in the fetched evidence page.",
    time: null,
  };
}

export function formatPersistedMetric(value: number | null, suffix = ""): string {
  return value === null || !Number.isFinite(value)
    ? "Unavailable"
    : `${value.toLocaleString()}${suffix}`;
}
