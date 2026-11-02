import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { ApiRequestError, api } from "@/lib/api";
import { formatTimestamp } from "@/lib/format";
import "./failure-recovery-page.css";

const EVIDENCE_INDEX = [
  {
    dimension: "Step attempts and retries",
    availability: "Available per workflow",
    detail: "The coordinator exposes persisted attempts for a selected workflow step.",
    to: "/workflows",
    link: "Browse workflows",
  },
  {
    dimension: "Failure explanations",
    availability: "Available per workflow",
    detail: "Failure explanations are attached to an individual workflow run.",
    to: "/workflows",
    link: "Browse workflows",
  },
  {
    dimension: "Ambiguous provider outcomes",
    availability: "Live coordinator records below",
    detail: "The coordinator returns recent OUTCOME_UNKNOWN and FAILED_CONFIRMED inference attempts.",
    to: null,
    link: null,
  },
  {
    dimension: "Operator recovery audit",
    availability: "Available per ambiguous attempt",
    detail: "Recovery audit history is loaded for a selected persisted attempt.",
    to: null,
    link: null,
  },
  {
    dimension: "Cross-scenario fault outcome matrix",
    availability: "Unavailable from current APIs",
    detail: "No endpoint returns scenario-by-scenario execution outcomes or aggregate recovery coverage.",
    to: "/simulation",
    link: "Open simulation",
  },
] as const;

function RecoveryAudit({ attemptId }: { attemptId: string }) {
  const recovery = useQuery({
    queryKey: ["inference-recovery", attemptId],
    queryFn: ({ signal }) => api.getInferenceRecovery(attemptId, signal),
    retry: false,
  });

  if (recovery.isPending) return <p className="failure-matrix-inline" role="status">Loading persisted recovery audit…</p>;
  if (recovery.isError) return <ErrorState title="Recovery audit is unavailable" onRetry={() => void recovery.refetch()} />;
  if (recovery.data.audit.length === 0) return <p className="failure-matrix-inline">No recovery audit events were returned.</p>;

  return (
    <ol className="failure-matrix-audit" aria-label="Recovery audit events">
      {recovery.data.audit.map((event, index) => (
        <li key={`${event.event_type}:${event.occurred_at}:${index}`}>
          <strong>{event.event_type}</strong>
          <span>{event.actor}</span>
          <time dateTime={event.occurred_at}>{formatTimestamp(event.occurred_at)}</time>
        </li>
      ))}
    </ol>
  );
}

export function FailureRecoveryPage() {
  const [selectedAttemptId, setSelectedAttemptId] = useState<string | null>(null);
  const attempts = useQuery({
    queryKey: ["ambiguous-inference-attempts"],
    queryFn: ({ signal }) => api.listAmbiguousInferenceAttempts(signal),
    retry: false,
  });

  return (
    <main className="failure-matrix-page">
      <PageHeader
        eyebrow="Persisted reliability evidence"
        title="Failure & Recovery Testing Matrix"
        description="Inspect real coordinator attempt and recovery records. This page does not run scenarios or infer outcomes."
        actions={<button className="button button--quiet" type="button" onClick={() => void attempts.refetch()} disabled={attempts.isFetching}>{attempts.isFetching ? "Refreshing…" : "Refresh evidence"}</button>}
      />

      <section className="panel failure-matrix-scope" aria-label="Matrix evidence limits">
        <p><strong>Evidence boundary</strong> The coordinator exposes per-workflow attempt details and recent ambiguous inference attempts. It does not expose an aggregate scenario-by-scenario failure matrix; that coverage is marked unavailable below.</p>
      </section>

      <section className="panel failure-matrix-index" aria-labelledby="failure-matrix-index-heading">
        <header className="panel-header"><h2 className="panel-title" id="failure-matrix-index-heading">Evidence matrix</h2></header>
        <div className="failure-matrix-table-wrap">
          <table className="failure-matrix-table">
            <caption className="sr-only">Available failure and recovery evidence surfaces</caption>
            <thead><tr><th scope="col">Dimension</th><th scope="col">Evidence availability</th><th scope="col">Source</th></tr></thead>
            <tbody>
              {EVIDENCE_INDEX.map((item) => (
                <tr key={item.dimension}>
                  <th scope="row">{item.dimension}</th>
                  <td>{item.availability}</td>
                  <td>
                    <span>{item.detail}</span>
                    {item.to ? <Link to={item.to}>{item.link}</Link> : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="panel failure-matrix-attempts" aria-labelledby="failure-matrix-attempts-heading">
        <header className="panel-header"><div><h2 className="panel-title" id="failure-matrix-attempts-heading">Ambiguous inference attempts</h2><p className="failure-matrix-note">Persisted coordinator records; the endpoint returns at most the latest 100 matching records.</p></div></header>
        <div className="failure-matrix-attempts__body">
          {attempts.isPending ? (
            <LoadingState title="Loading inference recovery evidence">Reading persisted records from the coordinator.</LoadingState>
          ) : attempts.isError ? (
            <ErrorState
              title={attempts.error instanceof ApiRequestError && attempts.error.status === 401
                ? "Operator session required"
                : "Inference recovery evidence is unavailable"}
              onRetry={() => void attempts.refetch()}
            >
              {attempts.error instanceof ApiRequestError && attempts.error.status === 401 ? (
                <>The local operator session has expired or is locked. <Link to="/providers">Unlock operator session</Link> to inspect protected recovery records.</>
              ) : (
                "The coordinator did not return ambiguous inference attempt records."
              )}
            </ErrorState>
          ) : attempts.data.items.length === 0 ? (
            <EmptyState title="No ambiguous inference attempts were returned.">
              The current coordinator response contains no matching OUTCOME_UNKNOWN or FAILED_CONFIRMED records.
            </EmptyState>
          ) : (
            <div className="failure-matrix-table-wrap">
              <table className="failure-matrix-table failure-matrix-table--attempts">
                <caption className="sr-only">Ambiguous provider inference attempts returned by the coordinator</caption>
                <thead><tr><th scope="col">Workflow / step</th><th scope="col">Status</th><th scope="col">Provider</th><th scope="col">Dispatch may have occurred</th><th scope="col">Recovery decision</th><th scope="col">Evidence</th></tr></thead>
                <tbody>
                  {attempts.data.items.map((attempt) => (
                    <tr key={attempt.id}>
                      <td><strong>{attempt.workflow_name}</strong><small>{attempt.step_name}</small><code>{attempt.id}</code></td>
                      <td><code>{attempt.status}</code></td>
                      <td>{attempt.provider_id}</td>
                      <td>{attempt.dispatch_may_have_occurred ? "Yes" : "No"}</td>
                      <td>{attempt.recovery_decision?.action ?? "No decision recorded"}</td>
                      <td className="failure-matrix-attempt-links">
                        <Link to={`/workflows/${encodeURIComponent(attempt.workflow_id)}?tab=steps`}>Open workflow evidence</Link>
                        <button className="button button--quiet" type="button" aria-expanded={selectedAttemptId === attempt.id} onClick={() => setSelectedAttemptId((current) => current === attempt.id ? null : attempt.id)}>
                          {selectedAttemptId === attempt.id ? "Hide recovery audit" : "View recovery audit"}
                        </button>
                        {selectedAttemptId === attempt.id ? <RecoveryAudit attemptId={attempt.id} /> : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>
    </main>
  );
}
