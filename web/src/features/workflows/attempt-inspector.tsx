import { Link } from "react-router-dom";
import type { ReactNode } from "react";
import { UnavailableState } from "@/components/shared-states";
import { formatDuration, formatTimestamp, durationBetween } from "@/lib/format";
import type { DiagnosticSpan, StepAttempt } from "@/lib/types";

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="wf-detail-list__row">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

type AttemptInspectorProps = {
  attempt?: StepAttempt;
  spans: readonly DiagnosticSpan[];
  loading?: boolean;
  error?: boolean;
  spansLoading?: boolean;
  spansUnavailable?: boolean;
  spansMayBeIncomplete?: boolean;
  onRetry?: () => void;
  onOpenTrace?: () => void;
};

export function AttemptInspector({
  attempt,
  spans,
  loading = false,
  error = false,
  spansLoading = false,
  spansUnavailable = false,
  spansMayBeIncomplete = false,
  onRetry,
  onOpenTrace,
}: AttemptInspectorProps) {
  if (loading) {
    return <div className="wf-inline-state" role="status">Loading attempt history…</div>;
  }
  if (error) {
    return (
      <div className="wf-inline-state wf-inline-state--error" role="alert">
        <span>Attempt history could not be loaded.</span>
        {onRetry && <button className="wf-button wf-button--quiet" type="button" onClick={onRetry}>Retry</button>}
      </div>
    );
  }
  if (!attempt) {
    return (
      <UnavailableState title="Attempt details unavailable">
        Select an attempt with persisted history to inspect its worker and fencing evidence.
      </UnavailableState>
    );
  }

  const correlatedSpans = spans.filter((span) => span.attempt_id === attempt.id);
  const generations = [...new Set(correlatedSpans.map((span) => span.registration_generation))];
  const durationMs = durationBetween(attempt.started_at, attempt.completed_at);
  const hasIncompleteCapture = correlatedSpans.some(
    (span) => !span.capture_complete || span.dropped_count > 0,
  );
  const diagnosticStatus = spansLoading
    ? "Loading diagnostic spans"
    : spansUnavailable
      ? "Unavailable · diagnostic span query failed"
      : correlatedSpans.length === 0
        ? spansMayBeIncomplete
          ? "No correlated spans on the first fetched page; additional pages may contain them"
          : "No correlated spans persisted"
        : hasIncompleteCapture
          ? "Partial diagnostic capture"
          : spansMayBeIncomplete
            ? "Spans found on the first fetched page; additional pages may contain more"
            : "Spans persisted; workflow trace completeness is shown separately";
  const generationEvidence = spansLoading
    ? "Loading diagnostic spans"
    : spansUnavailable
      ? "Unavailable · diagnostic span query failed"
      : generations.length === 1
        ? spansMayBeIncomplete
          ? `${generations[0]} observed on the first fetched page; additional pages may contain more`
          : generations[0]
        : generations.length > 1
          ? "Conflicting correlated evidence"
          : spansMayBeIncomplete
            ? "Unavailable · no correlated spans on the first fetched page; additional pages may contain them"
            : "Unavailable · no correlated span records";

  return (
    <section className="wf-panel" aria-label={`Attempt ${attempt.attempt_number} details`}>
      <header className="wf-panel__heading">
        <h3>Attempt {attempt.attempt_number}</h3>
        <span>{attempt.status.replaceAll("_", " ")}</span>
      </header>
      <div className="wf-panel__body">
        <dl className="wf-detail-list">
          <Field label="Step"><code>{attempt.step_id}</code></Field>
          <Field label="Attempt ID"><code>{attempt.id}</code></Field>
          <Field label="Worker">
            <Link to={`/workers/${encodeURIComponent(attempt.worker_id)}`}>
              {attempt.worker_id}
            </Link>
          </Field>
          <Field label="Worker generation">{generationEvidence}</Field>
          <Field label="Fencing token">{attempt.fencing_token}</Field>
          <Field label="Attempt started">{formatTimestamp(attempt.started_at)}</Field>
          <Field label="Handler started">{formatTimestamp(attempt.handler_started_at)}</Field>
          <Field label="Attempt ended">{formatTimestamp(attempt.completed_at)}</Field>
          <Field label="Observed attempt duration">
            {durationMs === null ? "Unavailable · no persisted end time" : formatDuration(durationMs)}
          </Field>
          <Field label="Heartbeat">{formatTimestamp(attempt.heartbeat_at)}</Field>
          <Field label="Lease expiry">{formatTimestamp(attempt.lease_expires_at)}</Field>
          <Field label="Lease lost">{formatTimestamp(attempt.lease_lost_at)}</Field>
          <Field label="Failure code">{attempt.error_code ?? "None recorded"}</Field>
          <Field label="Outcome category">{attempt.outcome_category ?? "Not recorded"}</Field>
          <Field label="Retry decision">
            {attempt.retry_decision ?? "Not recorded"}
            {attempt.next_eligible_at && ` · eligible ${formatTimestamp(attempt.next_eligible_at)}`}
          </Field>
          <Field label="Diagnostic evidence">
            {diagnosticStatus}
            {!spansLoading && !spansUnavailable &&
              ` · ${correlatedSpans.length} span${correlatedSpans.length === 1 ? "" : "s"}`}
            {correlatedSpans.length > 0 && onOpenTrace && (
              <>
                {" "}
                <button className="wf-link-button" type="button" onClick={onOpenTrace}>
                  Inspect trace
                </button>
              </>
            )}
          </Field>
        </dl>
      </div>
    </section>
  );
}
