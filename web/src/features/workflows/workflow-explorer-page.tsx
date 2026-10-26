import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { api } from "@/lib/api";
import { formatTimestamp } from "@/lib/format";
import type { ConsoleWorkflowTimeBasis } from "@/lib/types";
import "./workflows.css";

const PAGE_SIZE = 50;
const ACTIVE_STATES = new Set(["PENDING", "RUNNING", "NEEDS_ATTENTION"]);
const FILTER_STATES = [
  "PENDING",
  "RUNNING",
  "NEEDS_ATTENTION",
  "COMPLETED",
  "FAILED",
  "CANCELLED",
] as const;
const TIME_WINDOWS = [
  { value: "all", label: "Any time", durationMs: null },
  { value: "1h", label: "Last 1 hour", durationMs: 60 * 60 * 1000 },
  { value: "6h", label: "Last 6 hours", durationMs: 6 * 60 * 60 * 1000 },
  { value: "24h", label: "Last 24 hours", durationMs: 24 * 60 * 60 * 1000 },
  { value: "7d", label: "Last 7 days", durationMs: 7 * 24 * 60 * 60 * 1000 },
  { value: "30d", label: "Last 30 days", durationMs: 30 * 24 * 60 * 60 * 1000 },
] as const;

function stateClass(status: string): string {
  return `wf-status wf-status--${status.toLowerCase().replaceAll("_", "-")}`;
}

function formatCount(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : value.toLocaleString();
}

export function WorkflowExplorerPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedStatus = searchParams.get("status") ?? "ALL";
  const status = FILTER_STATES.includes(requestedStatus as (typeof FILTER_STATES)[number])
    ? requestedStatus
    : "ALL";
  const rawWindowSeconds = Number(searchParams.get("window_seconds"));
  const requestedAsOf = searchParams.get("as_of") ?? undefined;
  const requestedTimeBasis = searchParams.get("time_basis");
  const timeBasis: ConsoleWorkflowTimeBasis = requestedTimeBasis === "completed_at"
    ? "completed_at"
    : "created_at";
  const exactWindow = Number.isInteger(rawWindowSeconds)
    && rawWindowSeconds >= 1
    && rawWindowSeconds <= 2_592_000
    && Boolean(requestedAsOf && Number.isFinite(Date.parse(requestedAsOf)))
    && (requestedTimeBasis === "created_at" || requestedTimeBasis === "completed_at");
  const requestedRange = searchParams.get("range")
    ?? TIME_WINDOWS.find((window) => window.durationMs === rawWindowSeconds * 1000)?.value
    ?? "all";
  const range = TIME_WINDOWS.some((window) => window.value === requestedRange) ? requestedRange : "all";
  const rawCreatedAfter = searchParams.get("created_after");
  const createdAfter = rawCreatedAfter && Number.isFinite(Date.parse(rawCreatedAfter))
    ? rawCreatedAfter
    : undefined;
  const [lookupId, setLookupId] = useState("");
  const [cursorHistory, setCursorHistory] = useState<Array<string | undefined>>([
    undefined,
  ]);
  const [pageIndex, setPageIndex] = useState(0);
  const cursor = cursorHistory[pageIndex];
  const query = useQuery({
    queryKey: ["workflow-list", status, range, createdAfter, cursor, exactWindow, rawWindowSeconds, requestedAsOf, timeBasis, pageIndex],
    queryFn: async ({ signal }) => {
      if (exactWindow) {
        const page = await api.listConsoleWorkflows({
          windowSeconds: rawWindowSeconds,
          asOf: requestedAsOf,
          ...(status !== "ALL" ? { status } : {}),
          sort: timeBasis === "completed_at" ? "completed_at_desc" : "created_at_desc",
          timeBasis,
          limit: PAGE_SIZE,
          offset: pageIndex * PAGE_SIZE,
        }, signal);
        return {
          items: page.items,
          nextCursor: null,
          total: page.total,
          mode: "console-window" as const,
        };
      }
      const page = await api.listWorkflows({
        limit: PAGE_SIZE,
        ...(cursor ? { cursor } : {}),
        ...(status !== "ALL" ? { status } : {}),
        ...(createdAfter ? { createdAfter } : {}),
      }, signal);
      return {
        items: page.items,
        nextCursor: page.next_cursor,
        total: null,
        mode: "cursor" as const,
      };
    },
    refetchInterval: (current) =>
      current.state.data?.items.some((item) => ACTIVE_STATES.has(item.status))
        ? 5_000
        : false,
  });

  function updateFilter(name: "status" | "range", value: string) {
    const next = new URLSearchParams(searchParams);
    if (name === "status") {
      if (value === "ALL") next.delete(name);
      else next.set(name, value);
    } else {
      next.delete("window_seconds");
      next.delete("as_of");
      next.delete("time_basis");
      if (value === "all") {
        next.delete("range");
        next.delete("created_after");
      } else {
        const duration = TIME_WINDOWS.find((window) => window.value === value)?.durationMs;
        next.set("range", value);
        if (duration !== null && duration !== undefined) {
          next.set("created_after", new Date(Date.now() - duration).toISOString());
        } else {
          next.delete("created_after");
        }
      }
    }
    setSearchParams(next, { replace: true });
    setCursorHistory([undefined]);
    setPageIndex(0);
  }

  function openWorkflow(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const id = lookupId.trim();
    if (id.length === 0) return;
    navigate(`/workflows/${encodeURIComponent(id)}`);
  }

  function goToNextPage() {
    if (query.data?.mode === "console-window") {
      if ((pageIndex + 1) * PAGE_SIZE >= query.data.total) return;
      setPageIndex((current) => current + 1);
      return;
    }
    const nextCursor = query.data?.nextCursor;
    if (!nextCursor) return;
    setCursorHistory((history) => [
      ...history.slice(0, pageIndex + 1),
      nextCursor,
    ]);
    setPageIndex((current) => current + 1);
  }

  const firstItem = pageIndex * PAGE_SIZE + 1;
  const lastItem = firstItem + Math.max(0, (query.data?.items.length ?? 0) - 1);

  return (
    <main className="wf-page">
      <header className="wf-page__header">
        <div>
          <p className="wf-eyebrow">Execution control plane</p>
          <h1>Workflows</h1>
          <p className="wf-subtitle">
            Inspect durable runs, retries, and the evidence recorded for each
            execution.
          </p>
        </div>
        <Link className="wf-button wf-button--primary wf-create-workflow" to="/workflows/new">
          Create workflow
        </Link>
        <form className="wf-lookup" onSubmit={openWorkflow}>
          <label htmlFor="workflow-id-lookup">Open workflow ID</label>
          <div className="wf-lookup__controls">
            <input
              id="workflow-id-lookup"
              type="search"
              value={lookupId}
              onChange={(event) => setLookupId(event.target.value)}
              placeholder="UUID"
              autoComplete="off"
            />
            <button className="wf-button wf-button--quiet" type="submit">
              Open
            </button>
          </div>
        </form>
      </header>

      <section className="wf-toolbar" aria-label="Workflow filters">
        <label className="wf-filter">
          <span>Status</span>
          <select
            value={status}
            onChange={(event) => updateFilter("status", event.target.value)}
          >
            <option value="ALL">All states</option>
            {FILTER_STATES.map((value) => (
              <option key={value} value={value}>
                {value.replaceAll("_", " ")}
              </option>
            ))}
          </select>
        </label>
        <label className="wf-filter">
          <span>{exactWindow && timeBasis === "completed_at" ? "Completed" : "Created"}</span>
          <select
            value={range}
            onChange={(event) => updateFilter("range", event.target.value)}
          >
            {TIME_WINDOWS.map((window) => (
              <option key={window.value} value={window.value}>
                {window.label}
              </option>
            ))}
          </select>
        </label>
        <button
          className="wf-button wf-button--quiet wf-refresh"
          type="button"
          onClick={() => void query.refetch()}
          disabled={query.isFetching}
          aria-label="Refresh workflows"
        >
          {query.isFetching ? "Refreshing…" : "Refresh"}
        </button>
        <span className="wf-toolbar__meta">
          {query.data && query.data.items.length > 0
            ? query.data.total === null
              ? `${firstItem}–${lastItem} shown`
              : `${firstItem}–${lastItem} of ${query.data.total}`
            : "Bounded page · 50 max"}
          {query.dataUpdatedAt > 0 && (
            <> · Updated {formatTimestamp(new Date(query.dataUpdatedAt).toISOString())}</>
          )}
        </span>
      </section>

      {query.isPending ? (
        <LoadingState title="Loading workflows">Reading a bounded page from the coordinator.</LoadingState>
      ) : query.isError ? (
        <ErrorState title="Coordinator data is unavailable" onRetry={() => void query.refetch()}>
          The workflow page could not be loaded. Confirm the local coordinator is reachable.
        </ErrorState>
      ) : query.data.items.length === 0 ? (
        <EmptyState title="No workflows in this window">
          Try another status or time range, or open a workflow by ID.
        </EmptyState>
      ) : (
        <section className="wf-table-wrap" aria-label="Workflow results">
          <table className="wf-table">
            <thead>
              <tr>
                <th scope="col">Workflow</th>
                <th scope="col">State</th>
                <th scope="col">Created</th>
                <th scope="col">Last updated</th>
                <th scope="col" className="wf-table__number">Steps</th>
                <th scope="col" className="wf-table__number">Attempts</th>
                <th scope="col" className="wf-table__number">Retries</th>
                <th scope="col">Failure</th>
              </tr>
            </thead>
            <tbody>
              {query.data.items.map((workflow) => (
                <tr key={workflow.id}>
                  <td>
                    <Link className="wf-id-link" to={`/workflows/${encodeURIComponent(workflow.id)}`}>
                      <span>{workflow.name}</span>
                      <code>{workflow.id}</code>
                    </Link>
                  </td>
                  <td>
                    <span className={stateClass(workflow.status)}>
                      <span className="wf-status__marker" aria-hidden="true" />
                      {workflow.status.replaceAll("_", " ")}
                    </span>
                  </td>
                  <td>{formatTimestamp(workflow.created_at)}</td>
                  <td>{formatTimestamp(workflow.updated_at)}</td>
                  <td className="wf-table__number">{formatCount(workflow.step_count)}</td>
                  <td className="wf-table__number">{formatCount(workflow.attempt_count)}</td>
                  <td className="wf-table__number">{formatCount(workflow.retry_count)}</td>
                  <td>
                    {workflow.error_code ? (
                      <span className="wf-failure-code">{workflow.error_code}</span>
                    ) : (
                      <span className="wf-muted">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      <nav className="wf-pagination" aria-label="Workflow pages">
        <button
          className="wf-button wf-button--quiet"
          type="button"
          onClick={() => setPageIndex((current) => Math.max(0, current - 1))}
          disabled={pageIndex === 0 || query.isFetching}
        >
          Previous page
        </button>
        <span>Page {pageIndex + 1}</span>
        <button
          className="wf-button wf-button--quiet"
          type="button"
          onClick={goToNextPage}
          disabled={query.isFetching || (query.data?.mode === "console-window"
            ? (pageIndex + 1) * PAGE_SIZE >= query.data.total
            : !query.data?.nextCursor)}
        >
          Next page
        </button>
      </nav>
    </main>
  );
}
