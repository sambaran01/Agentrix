import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState, LoadingState, UnavailableState } from "@/components/shared-states";
import { api } from "@/lib/api";
import { formatTimestamp } from "@/lib/format";
import type {
  DiagnosticSpan,
  FailureExplanation,
  TimelinePage,
  TracePage,
} from "@/lib/types";
import { describeEvidenceId, findRelatedAttemptReference } from "./failure-evidence";

type FailureExplanationPanelProps = {
  workflowId: string;
  explanation?: FailureExplanation;
  timeline?: TimelinePage;
  trace?: TracePage;
  loading?: boolean;
  error?: boolean;
  onRetry?: () => void;
};

const FAILURE_CLASSIFICATIONS: Record<string, string> = {
  handler_exception: "Handler exception",
  handler_failed: "Handler failed",
  handler_timeout: "Handler timeout",
  retry_exhausted: "Retry budget exhausted",
  step_lease_expired: "Step lease expired",
  stale_fencing_rejected: "Stale fencing rejected",
  workflow_cancelled: "Workflow cancelled",
  retrieval_timeout: "Retrieval timeout",
  citation_validation_failed: "Citation validation failed",
  external_effect_ambiguous: "External effect outcome is ambiguous",
  insufficient_evidence: "Insufficient evidence",
  workflow_in_progress: "Execution in progress",
  workflow_completed: "Workflow completed",
};

function failureTone(reasonCode: string): string {
  if (reasonCode === "external_effect_ambiguous") return "wf-explanation__summary--warning";
  if (reasonCode === "insufficient_evidence") return "wf-explanation__summary--muted";
  return "";
}

export function FailureExplanationPanel({
  workflowId,
  explanation,
  timeline,
  trace,
  loading = false,
  error = false,
  onRetry,
}: FailureExplanationPanelProps) {
  const timelineEntries = timeline?.entries ?? [];
  const spans: DiagnosticSpan[] = trace?.spans ?? [];
  const relatedAttempt = findRelatedAttemptReference(
    explanation?.evidence_ids ?? [],
    timelineEntries,
    spans,
  );
  const stepId = relatedAttempt?.stepId;
  const attemptsQuery = useQuery({
    queryKey: ["workflow-attempts", workflowId, stepId],
    queryFn: ({ signal }) =>
      api.listAttempts(workflowId, stepId ?? "", { limit: 50 }, signal),
    enabled: Boolean(stepId && relatedAttempt),
    retry: false,
  });
  const retryHistory = attemptsQuery.data ?? [];
  const explanationEvidence = (explanation?.evidence_ids ?? []).map((id) =>
    describeEvidenceId(id, timelineEntries, spans),
  );

  if (loading) {
    return <LoadingState title="Loading failure explanation">Reading persisted evidence only.</LoadingState>;
  }
  if (error) {
    return (
      <ErrorState title="Failure explanation unavailable" onRetry={onRetry}>
        The coordinator could not return the persisted explanation.
      </ErrorState>
    );
  }
  if (!explanation) {
    return <EmptyState title="No explanation response">No persisted explanation is available for this workflow.</EmptyState>;
  }

  return (
    <section className="wf-explanation" aria-label="Evidence-based workflow explanation">
      {explanation.evidence_status === "insufficient" && (
        <UnavailableState title="Evidence is insufficient">
          The coordinator did not identify a specific supported cause. This view will not infer one.
        </UnavailableState>
      )}
      <div className={`wf-explanation__summary ${failureTone(explanation.reason_code)}`}>
        <div className="wf-explanation__reason">
          <strong>{FAILURE_CLASSIFICATIONS[explanation.reason_code] ?? explanation.reason_code.replaceAll("_", " ")}</strong>
          <span>{explanation.status.replaceAll("_", " ")} · evidence {explanation.evidence_status}</span>
        </div>
        <p className="wf-explanation__message">{explanation.message}</p>
      </div>

      {explanation.reason_code === "external_effect_ambiguous" && (
        <UnavailableState title="External outcome requires reconciliation">
          Workflow state indicates an ambiguous effect. Effect result and operator evidence are omitted from this console view.
        </UnavailableState>
      )}

      {relatedAttempt && (
        <section className="wf-panel" aria-label="Related attempt and retry history">
          <header className="wf-panel__heading">
            <h3>Related attempt and retry history</h3>
            <span>{retryHistory.length} persisted attempts</span>
          </header>
          <div className="wf-panel__body">
            {attemptsQuery.isPending ? (
              <div role="status">Loading attempts for the referenced step…</div>
            ) : attemptsQuery.isError ? (
              <p className="wf-muted">Attempt details are unavailable; the explanation evidence reference remains persisted.</p>
            ) : retryHistory.length === 0 ? (
              <p className="wf-muted">No attempt rows were returned for the referenced step.</p>
            ) : (
              <ol className="wf-retry-history">
                {retryHistory.map((attempt) => (
                  <li key={attempt.id}>
                    <code>#{attempt.attempt_number}</code>
                    <strong>{attempt.status.replaceAll("_", " ")}</strong>
                    {attempt.outcome_category && <span> · {attempt.outcome_category}</span>}
                    {attempt.error_code && <span> · {attempt.error_code}</span>}
                    <span> · {formatTimestamp(attempt.started_at)}</span>
                    {attempt.worker_id && (
                      <span>
                        {" · "}
                        <Link to={`/workers/${encodeURIComponent(attempt.worker_id)}`}>worker {attempt.worker_id}</Link>
                      </span>
                    )}
                  </li>
                ))}
              </ol>
            )}
          </div>
        </section>
      )}

      <section className="wf-explanation__evidence" aria-label="Supporting evidence references">
        <h3>Supporting persisted evidence</h3>
        {explanationEvidence.length === 0 ? (
          <p className="wf-muted">No evidence IDs were returned by the explanation API.</p>
        ) : (
          explanationEvidence.map((item) => (
            <div className="wf-evidence-id" key={item.id}>
              <span>{item.kind}{item.time ? ` · ${formatTimestamp(item.time)}` : ""}</span>
              <div>
                <strong>{item.description}</strong>
                <code>{item.id}</code>
              </div>
            </div>
          ))
        )}
      </section>

      <p className="wf-muted">Raw workflow inputs, outputs, prompt bodies, documents, and tool arguments are not loaded here.</p>
    </section>
  );
}
