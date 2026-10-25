import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { EmptyState, ErrorState, LoadingState, UnavailableState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { StatusLabel } from "@/components/status-label";
import { api } from "@/lib/api";
import type { WorkflowListItem } from "@/lib/types";
import { formatCount, formatTimestamp } from "@/lib/format";
import "@/features/overview/overview-page.css";

const STATE_ROWS = [
  { key: "running", label: "Running", state: "RUNNING" },
  { key: "needs_attention", label: "Needs attention", state: "NEEDS_ATTENTION" },
  { key: "failed", label: "Failed", state: "FAILED" },
  { key: "completed", label: "Completed", state: "COMPLETED" },
  { key: "pending", label: "Pending", state: "PENDING" },
  { key: "cancelled", label: "Cancelled", state: "CANCELLED" },
] as const;

function windowLabel(seconds: number): string {
  if (seconds === 86_400) return "24-hour";
  if (seconds % 86_400 === 0) return `${seconds / 86_400}-day`;
  if (seconds % 3_600 === 0) return `${seconds / 3_600}-hour`;
  return `${formatCount(seconds)}-second`;
}

function quantity(value: number, singular: string, plural: string): string {
  return `${formatCount(value)} ${value === 1 ? singular : plural}`;
}

function WorkflowRows({ items }: { items: WorkflowListItem[] }) {
  return (
    <ul className="overview-workflow-list">
      {items.map((workflow) => (
        <li className="overview-workflow-row" key={workflow.id}>
          <div className="overview-workflow-row__main">
            <Link to={`/workflows/${encodeURIComponent(workflow.id)}`}>
              {workflow.name}
            </Link>
            <code>{workflow.id}</code>
          </div>
          <div className="overview-workflow-row__meta">
            <StatusLabel status={workflow.status} />
            <span>{formatTimestamp(workflow.updated_at)}</span>
            <span>
              {quantity(workflow.attempt_count, "attempt", "attempts")} · {quantity(workflow.retry_count, "retry", "retries")}
            </span>
            {workflow.error_code ? (
              <code className="overview-error-code">{workflow.error_code}</code>
            ) : null}
          </div>
        </li>
      ))}
    </ul>
  );
}

export function OverviewPage() {
  const query = useQuery({
    queryKey: ["overview", 86_400],
    queryFn: ({ signal }) => api.getOverview(86_400, signal),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });

  return (
    <main className="overview-page">
      <PageHeader
        eyebrow="Operations"
        title="Operational overview"
        description="A bounded view of durable workflow state, worker registration, and recorded diagnostic activity."
        actions={
          <button
            className="button button--quiet"
            type="button"
            onClick={() => void query.refetch()}
            disabled={query.isFetching}
          >
            {query.isFetching ? "Refreshing…" : "Refresh"}
          </button>
        }
      />

      {query.isPending ? (
        <LoadingState title="Loading operational overview">
          Reading one bounded window from the coordinator.
        </LoadingState>
      ) : query.isError ? (
        <ErrorState
          title="Overview data is unavailable"
          onRetry={() => void query.refetch()}
        />
      ) : (
        <>
          <div className="overview-window" role="status">
            <span>Window: {windowLabel(query.data.window_seconds)} window ending</span>
            <time dateTime={query.data.as_of}>{formatTimestamp(query.data.as_of)}</time>
            <span>Starts {formatTimestamp(query.data.window_start)}</span>
          </div>

          <section className="overview-state-strip" aria-label="Workflow counts in the selected window">
            {STATE_ROWS.map(({ key, label, state }) => (
              <div className="overview-state" key={key}>
                <span className="overview-state__label">{label}</span>
                <strong>{formatCount(query.data.workflow_counts[key])}</strong>
                <StatusLabel status={state} />
              </div>
            ))}
          </section>

          <div className="overview-columns">
            <section className="panel" aria-labelledby="recent-failures-title">
              <header className="panel-header">
                <div>
                  <h2 className="panel-title" id="recent-failures-title">Recent failures</h2>
                  <p className="overview-panel-note">Updated inside the selected time window</p>
                </div>
                <Link className="text-link" to="/workflows?status=FAILED">Browse failures</Link>
              </header>
              <div className="panel-body">
                {query.data.recent_failures.length === 0 ? (
                  <EmptyState title="No recent failures" />
                ) : (
                  <WorkflowRows items={query.data.recent_failures} />
                )}
              </div>
            </section>

            <section className="panel" aria-labelledby="recent-workflows-title">
              <header className="panel-header">
                <div>
                  <h2 className="panel-title" id="recent-workflows-title">Recent workflows</h2>
                  <p className="overview-panel-note">Created inside the selected time window</p>
                </div>
                <Link className="text-link" to="/workflows">All workflows</Link>
              </header>
              <div className="panel-body">
                {query.data.recent_workflows.length === 0 ? (
                  <EmptyState title="No workflows in this window" />
                ) : (
                  <WorkflowRows items={query.data.recent_workflows} />
                )}
              </div>
            </section>
          </div>

          <section className="overview-evidence-strip" aria-label="Worker and diagnostic availability">
            {query.data.worker_counts ? (
              <div className="panel panel-body overview-evidence">
                <div>
                  <p className="overview-evidence__label">Worker registrations</p>
                  <strong>{formatCount(query.data.worker_counts.total)} total</strong>
                </div>
                <div className="overview-evidence__detail">
                  <span>{formatCount(query.data.worker_counts.active)} active leases</span>
                  <span>{formatCount(query.data.worker_counts.expired)} expired leases</span>
                </div>
                <Link className="text-link" to="/workers">Inspect workers</Link>
                <p className="overview-disclaimer">
                  An active lease is registration evidence; it does not prove process liveness.
                </p>
              </div>
            ) : (
              <UnavailableState
                title="Worker registry unavailable"
                reason="The coordinator did not return worker aggregates for this window."
              />
            )}

            {query.data.diagnostics ? (
              <div className="panel panel-body overview-evidence">
                <div>
                  <p className="overview-evidence__label">Persisted diagnostic spans</p>
                  <strong>{formatCount(query.data.diagnostics.span_count)}</strong>
                </div>
                <div className="overview-evidence__detail">
                  <span>Latest recorded {formatTimestamp(query.data.diagnostics.latest_recorded_at)}</span>
                </div>
                <Link className="text-link" to="/evaluations">Inspect retrieval and evaluation evidence</Link>
              </div>
            ) : (
              <UnavailableState
                title="Diagnostic activity unavailable"
                reason="No diagnostic aggregate was returned; this is not a zero-span measurement."
              />
            )}
          </section>
        </>
      )}
    </main>
  );
}
