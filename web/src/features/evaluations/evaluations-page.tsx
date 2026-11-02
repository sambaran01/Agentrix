import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";

import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { StatusLabel } from "@/components/status-label";
import { api } from "@/lib/api";
import type { EvaluationEvent } from "@/lib/types";
import { formatTimestamp } from "@/lib/format";
import { EvaluationWorkbench } from "@/features/evaluations/evaluation-workbench";
import "@/features/evaluations/evaluations.css";

const PAGE_SIZE = 50;

type OperationFilter = "" | "retrieval" | "evaluation";
type StatusFilter = "" | "ok" | "error" | "cancelled";
type FaultFilter = "" | "true" | "false";

function QualityMetricsUnavailable() {
  return (
    <section className="panel rag-scores" aria-labelledby="rag-score-heading">
      <header className="panel-header">
        <h2 className="panel-title" id="rag-score-heading">RAG quality metrics</h2>
        <span className="rag-score-note">Not persisted by this diagnostics API</span>
      </header>
      <div className="panel-body">
        <dl className="rag-score-grid">
          {[["Recall@k", "retrieval coverage"], ["Precision@k", "result relevance"], ["Hit Rate@k", "query hit ratio"], ["MRR", "first relevant result rank"], ["nDCG", "ranked relevance"]].map(([label, description]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>Not recorded</dd>
              <small>{description}</small>
            </div>
          ))}
        </dl>
        <p className="rag-score-explanation">
          Distributed diagnostic spans do not persist numeric RAG quality metrics. This view reports operation evidence and failures; it does not estimate scores.
        </p>
      </div>
    </section>
  );
}

function EvidenceDetails({ evidence }: { evidence: EvaluationEvent }) {
  return (
    <details className="evaluation-details">
      <summary>Inspect persisted evidence</summary>
      <dl>
        <div><dt>Step</dt><dd><code>{evidence.step_id}</code></dd></div>
        <div><dt>Attempt</dt><dd><code>{evidence.attempt_id}</code></dd></div>
        <div><dt>Worker generation</dt><dd>{evidence.registration_generation}</dd></div>
        <div><dt>Fencing token</dt><dd>{evidence.fencing_token}</dd></div>
        <div><dt>Trace</dt><dd><code>{evidence.trace_id}</code></dd></div>
        <div><dt>Span</dt><dd><code>{evidence.span_id}</code></dd></div>
        <div><dt>Parent span</dt><dd><code>{evidence.parent_span_id ?? "Unavailable"}</code></dd></div>
        <div><dt>Result count</dt><dd>{evidence.result_count ?? "Unavailable"}</dd></div>
        <div><dt>Top k</dt><dd>{evidence.top_k ?? "Unavailable"}</dd></div>
        <div><dt>Dropped count</dt><dd>{evidence.dropped_count}</dd></div>
        <div><dt>Capture</dt><dd>{evidence.capture_complete ? "Complete" : "Partial capture"}</dd></div>
      </dl>
    </details>
  );
}

function EvidenceRows({ items }: { items: EvaluationEvent[] }) {
  return (
    <div className="evaluation-table-scroll">
      <table className="evaluation-table">
        <caption className="visually-hidden">Persisted retrieval and evaluation diagnostic evidence</caption>
        <thead>
          <tr>
            <th scope="col">Recorded</th>
            <th scope="col">Operation</th>
            <th scope="col">Status</th>
            <th scope="col">Worker / attempt</th>
            <th scope="col">Evidence</th>
          </tr>
        </thead>
        <tbody>
          {items.map((evidence) => (
            <tr key={evidence.event_id}>
              <td><time dateTime={evidence.recorded_at}>{formatTimestamp(evidence.recorded_at)}</time></td>
              <td>
                <strong>{evidence.operation}</strong>
                {evidence.target ? <small>{evidence.target}</small> : null}
                {evidence.fault_injected ? <small className="evaluation-fault">Injected fault</small> : null}
              </td>
              <td>
                <StatusLabel status={evidence.status} />
                {evidence.error_category ? <small className="evaluation-error">{evidence.error_category}</small> : null}
              </td>
              <td>
                <span>{evidence.worker_id}</span>
                <small><code>{evidence.attempt_id}</code></small>
                <small>Generation {evidence.registration_generation}</small>
              </td>
              <td>
                <Link className="evaluation-workflow-link" to={`/workflows/${encodeURIComponent(evidence.workflow_id)}?tab=trace`}>
                  Open workflow trace
                </Link>
                {!evidence.capture_complete ? <small className="evaluation-partial">Partial capture</small> : null}
                {evidence.dropped_count > 0 ? <small>{evidence.dropped_count} spans dropped</small> : null}
                <EvidenceDetails evidence={evidence} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function EvaluationsPage() {
  const [searchParams] = useSearchParams();
  const requestedMode = searchParams.get("mode");
  const initialMode = requestedMode === "groundedness" || requestedMode === "comparison" || requestedMode === "campaign-c"
    ? requestedMode
    : "rag";
  const [view, setView] = useState<"evidence" | "workbench">(requestedMode ? "workbench" : "evidence");
  const [operation, setOperation] = useState<OperationFilter>("");
  const [status, setStatus] = useState<StatusFilter>("");
  const [faultInjected, setFaultInjected] = useState<FaultFilter>("");
  const [cursors, setCursors] = useState<Array<string | undefined>>([undefined]);
  const cursor = cursors[cursors.length - 1];
  const queryArgs = {
    limit: PAGE_SIZE,
    cursor,
    operation: operation || undefined,
    status: status || undefined,
    faultInjected: faultInjected === "" ? undefined : faultInjected === "true",
  } as const;
  const query = useQuery({
    queryKey: ["evaluation-evidence", queryArgs],
    queryFn: ({ signal }) => api.listEvaluations(queryArgs, signal),
    enabled: view === "evidence",
    refetchInterval: view === "evidence" ? 15_000 : false,
    refetchIntervalInBackground: false,
  });

  function updateFilter<T extends string>(setter: (value: T) => void, value: T) {
    setter(value);
    setCursors([undefined]);
  }

  return (
    <main className="evaluations-page">
      <PageHeader
        eyebrow="Retrieval quality evidence"
        title="RAG evaluations"
        description={view === "evidence"
          ? "Inspect persisted retrieval and evaluation spans, including fault injection and attempt correlation. Document and prompt bodies are not shown."
          : "Run deterministic RAG evidence checks or bounded comparisons using the local Studio API."}
        actions={view === "evidence" ? (
          <button className="button button--quiet" type="button" onClick={() => void query.refetch()} disabled={query.isFetching}>
            {query.isFetching ? "Refreshing…" : "Refresh"}
          </button>
        ) : undefined}
      />

      <nav className="evaluation-page-tabs" aria-label="Evaluation views">
        <button className="button button--quiet" type="button" aria-pressed={view === "evidence"} onClick={() => setView("evidence")}>Persisted evidence</button>
        <button className="button button--quiet" type="button" aria-pressed={view === "workbench"} onClick={() => setView("workbench")}>Evaluation workbench</button>
      </nav>

      {view === "workbench" ? <EvaluationWorkbench initialMode={initialMode} initialArtifactId={searchParams.get("artifact_id") ?? ""} /> : <>
      <QualityMetricsUnavailable />

      <section className="panel evaluation-feed" aria-labelledby="evaluation-feed-heading">
        <header className="panel-header evaluation-feed__header">
          <div>
            <h2 className="panel-title" id="evaluation-feed-heading">Persisted operation evidence</h2>
            <p className="evaluation-feed__note">A bounded cursor page of recorded spans; scores are not inferred.</p>
          </div>
          <div className="evaluation-filters" aria-label="Evidence filters">
            <label>Operation
              <select value={operation} onChange={(event) => updateFilter(setOperation, event.target.value as OperationFilter)}>
                <option value="">All operations</option>
                <option value="retrieval">Retrieval</option>
                <option value="evaluation">Evaluation</option>
              </select>
            </label>
            <label>Status
              <select value={status} onChange={(event) => updateFilter(setStatus, event.target.value as StatusFilter)}>
                <option value="">All statuses</option>
                <option value="ok">OK</option>
                <option value="error">Error</option>
                <option value="cancelled">Cancelled</option>
              </select>
            </label>
            <label>Fault injection
              <select value={faultInjected} onChange={(event) => updateFilter(setFaultInjected, event.target.value as FaultFilter)}>
                <option value="">All</option>
                <option value="true">Injected</option>
                <option value="false">Not injected</option>
              </select>
            </label>
          </div>
        </header>
        <div className="panel-body">
          {query.isPending ? (
            <LoadingState title="Loading RAG evidence">Reading a bounded page of diagnostic spans.</LoadingState>
          ) : query.isError ? (
            <ErrorState title="RAG evidence is unavailable" onRetry={() => void query.refetch()} />
          ) : (
            <>
              {query.data.items.length === 0 ? (
                <EmptyState title="No retrieval or evaluation evidence on this page">
                  No matching persisted spans were returned by the coordinator.
                </EmptyState>
              ) : <EvidenceRows items={query.data.items} />}
              <nav className="evaluation-pagination" aria-label="Evidence pages">
                <span>Page {cursors.length} · {query.data.items.length} records</span>
                <div>
                  <button className="button button--quiet" type="button" disabled={cursors.length <= 1} onClick={() => setCursors((pages) => pages.slice(0, -1))}>
                    Previous evidence
                  </button>
                  <button className="button button--quiet" type="button" disabled={!query.data.next_cursor} onClick={() => {
                    if (query.data.next_cursor) setCursors((pages) => [...pages, query.data.next_cursor ?? undefined]);
                  }}>
                    Next evidence
                  </button>
                </div>
              </nav>
            </>
          )}
        </div>
      </section>
      </>}
    </main>
  );
}
