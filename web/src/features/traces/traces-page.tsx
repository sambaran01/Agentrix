import { useQuery } from "@tanstack/react-query";
import { useMemo, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { StatusLabel } from "@/components/status-label";
import { api } from "@/lib/api";
import { formatDuration, formatTimestamp } from "@/lib/format";
import type { ConsoleWorkflowPage, WorkflowListItem, WorkflowStatus } from "@/lib/types";
import "./traces-page.css";

const PAGE_SIZE = 100;
const WINDOW_SECONDS = 2_592_000;
const WORKFLOW_STATUSES = [
  "PENDING",
  "RUNNING",
  "NEEDS_ATTENTION",
  "COMPLETED",
  "FAILED",
  "CANCELLED",
] as const;

function readOffset(value: string | null): number {
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed >= 0 && parsed <= 100_000
    ? parsed
    : 0;
}

function readStatus(value: string | null): WorkflowStatus | undefined {
  return WORKFLOW_STATUSES.includes(value as (typeof WORKFLOW_STATUSES)[number])
    ? (value as WorkflowStatus)
    : undefined;
}

function bySearch(item: WorkflowListItem, query: string): boolean {
  const needle = query.trim().toLocaleLowerCase();
  return !needle || item.id.toLocaleLowerCase().includes(needle) || item.name.toLocaleLowerCase().includes(needle);
}

function startedEvidence(item: WorkflowListItem): string {
  return item.started_at ? formatTimestamp(item.started_at) : "Unavailable · no workflow.started evidence";
}

function durationEvidence(item: WorkflowListItem): string {
  return item.duration_ms === null || item.duration_ms === undefined
    ? "Unavailable · no persisted end time"
    : formatDuration(item.duration_ms);
}

export function TracesPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const status = readStatus(searchParams.get("status"));
  const offset = readOffset(searchParams.get("offset"));
  const queryValue = searchParams.get("q") ?? "";

  const workflowsQuery = useQuery({
    queryKey: ["trace-index-workflows", status ?? "all", offset],
    queryFn: ({ signal }) => api.listConsoleWorkflows({
      windowSeconds: WINDOW_SECONDS,
      limit: PAGE_SIZE,
      offset,
      sort: "created_at_desc",
      timeBasis: "created_at",
      ...(status === undefined ? {} : { status }),
    }, signal),
    retry: false,
  });

  const filteredItems = useMemo(
    () => (workflowsQuery.data?.items ?? []).filter((item) => bySearch(item, queryValue)),
    [workflowsQuery.data?.items, queryValue],
  );

  function updateParams(values: { status?: string | null; q?: string; offset?: number }) {
    const next = new URLSearchParams(searchParams);
    if (values.status !== undefined) {
      if (values.status) next.set("status", values.status);
      else next.delete("status");
    }
    if (values.q !== undefined) {
      if (values.q.trim()) next.set("q", values.q.trim());
      else next.delete("q");
    }
    if (values.offset !== undefined) {
      if (values.offset > 0) next.set("offset", String(values.offset));
      else next.delete("offset");
    }
    setSearchParams(next, { replace: true });
  }

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const formData = new FormData(event.currentTarget);
    updateParams({ q: String(formData.get("q") ?? ""), offset: 0 });
  }

  const page: ConsoleWorkflowPage | undefined = workflowsQuery.data;

  return (
    <main className="traces-index" id="main-content">
      <PageHeader
        eyebrow="Execution evidence"
        title="Traces"
        description="Choose a persisted workflow run to open its DAG, attempt timeline, and selected-step evidence. The debugger keeps incomplete trace capture separate from authoritative workflow and attempt records."
      />

      <section className="traces-index__controls" aria-label="Trace index filters">
        <form className="traces-index__search" role="search" onSubmit={submitSearch} key={queryValue}>
          <label htmlFor="trace-search">Search workflows</label>
          <div>
            <input
              id="trace-search"
              name="q"
              type="search"
              defaultValue={queryValue}
              placeholder="Workflow name or ID"
              autoComplete="off"
            />
            <button type="submit">Search</button>
          </div>
        </form>
        <label className="traces-index__status-filter">
          <span>Workflow status</span>
          <select
            value={status ?? "all"}
            onChange={(event) => updateParams({ status: event.target.value === "all" ? null : event.target.value, offset: 0 })}
          >
            <option value="all">All statuses</option>
            {WORKFLOW_STATUSES.map((value) => <option key={value} value={value}>{value.replaceAll("_", " ")}</option>)}
          </select>
        </label>
        <p className="traces-index__window">Created in the last 30 days · captured as of {page ? formatTimestamp(page.as_of) : "not loaded"}</p>
      </section>

      {workflowsQuery.isPending ? <LoadingState title="Loading workflow traces">Reading a bounded page of persisted workflow runs.</LoadingState> : null}
      {workflowsQuery.isError ? (
        <ErrorState title="Workflow traces could not be loaded" onRetry={() => void workflowsQuery.refetch()}>
          The coordinator did not return the persisted workflow index. Try again when the local coordinator is available.
        </ErrorState>
      ) : null}
      {page && page.items.length === 0 ? (
        <EmptyState title="No workflow traces in this window">No persisted workflow runs were returned for the selected time window and status.</EmptyState>
      ) : null}
      {page && page.items.length > 0 && filteredItems.length === 0 ? (
        <EmptyState title="No workflow traces match this search">Change the workflow name or identifier search and try again.</EmptyState>
      ) : null}
      {page && filteredItems.length > 0 ? (
        <section className="traces-index__table-wrap" aria-label="Persisted workflow runs">
          <table className="traces-index__table">
            <thead>
              <tr>
                <th scope="col">Workflow run</th>
                <th scope="col">Status</th>
                <th scope="col">Started at</th>
                <th scope="col">Measured duration</th>
                <th scope="col">Attempts</th>
                <th scope="col">Debugger</th>
              </tr>
            </thead>
            <tbody>
              {filteredItems.map((item) => (
                <tr key={item.id}>
                  <th scope="row">
                    <strong>{item.name}</strong>
                    <code>{item.id}</code>
                  </th>
                  <td><StatusLabel status={item.status} /></td>
                  <td>{startedEvidence(item)}</td>
                  <td>{durationEvidence(item)}</td>
                  <td>{item.attempt_count}</td>
                  <td>
                    <Link
                      className="traces-index__open"
                      to={`/workflows/${encodeURIComponent(item.id)}?tab=trace`}
                      aria-label={`Open debugger for ${item.name}`}
                    >
                      Open debugger
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ) : null}
      {page && page.total > PAGE_SIZE ? (
        <nav className="traces-index__pagination" aria-label="Workflow trace pages">
          <button type="button" onClick={() => updateParams({ offset: Math.max(0, offset - PAGE_SIZE) })} disabled={offset === 0 || workflowsQuery.isFetching}>Previous</button>
          <span>{offset + 1}–{offset + page.items.length} of {page.total}</span>
          <button type="button" onClick={() => updateParams({ offset: offset + PAGE_SIZE })} disabled={offset + page.items.length >= page.total || workflowsQuery.isFetching}>Next</button>
        </nav>
      ) : null}

      <p className="traces-index__note">Trace spans are diagnostic evidence and may be partial or absent. Each debugger view reports persisted trace completeness and continues to show workflow events and attempts as separate evidence.</p>
    </main>
  );
}
