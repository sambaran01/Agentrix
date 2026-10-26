import { useEffect, useMemo, useState } from "react";
import { AlertCircle, CalendarDays, RotateCw } from "lucide-react";
import {
  RANGE_LABELS,
  type OverviewRange,
  useExecutionSeries,
  useNeedsAttention,
  useOverviewMetrics,
  useRecentExecutions,
  useRunGraph,
  useSystemHealth,
} from "@/features/overview/overview-data";
import {
  ExecutionCharts, KpiCard, NeedsAttention, RecentExecutions, RunInspector,
  SystemHealth,
} from "@/features/overview/overview-widgets";
import { createKpis } from "@/features/overview/overview-kpi-model";
import type { ConsoleWorkflowSort, WorkflowStatus } from "@/lib/types";
import "@/features/overview/overview-page.css";

const RECENT_PAGE_SIZE = 5;

function refreshedLabel(updatedAt: number, now: number): string {
  if (!updatedAt) return "Waiting for first refresh";
  const seconds = Math.max(0, Math.floor((now - updatedAt) / 1_000));
  return seconds < 5 ? "Updated just now" : `Updated ${seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m`} ago`;
}

export function OverviewPage() {
  const [range, setRange] = useState<OverviewRange>("24h");
  const [selectedRunId, setSelectedRunId] = useState<string>();
  const [statusFilter, setStatusFilter] = useState<WorkflowStatus>();
  const [sort, setSort] = useState<ConsoleWorkflowSort>("created_at_desc");
  const [offset, setOffset] = useState(0);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const interval = window.setInterval(() => setNow(Date.now()), 15_000);
    return () => window.clearInterval(interval);
  }, []);

  const metrics = useOverviewMetrics(range);
  const series = useExecutionSeries(range);
  const recentRuns = useRecentExecutions(metrics.data, statusFilter, offset, RECENT_PAGE_SIZE, sort);
  const attention = useNeedsAttention(range);
  const health = useSystemHealth();
  const run = recentRuns.items.find(item => item.id === selectedRunId) ?? recentRuns.items[0];
  const graph = useRunGraph(run?.id);
  const kpis = createKpis(metrics.metrics);
  const options = useMemo(() => Object.entries(RANGE_LABELS) as Array<[OverviewRange, string]>, []);
  const failedRunHref = metrics.data
    ? "/workflows?" + new URLSearchParams({
        status: "FAILED",
        window_seconds: String(metrics.data.window_seconds),
        as_of: metrics.data.as_of,
        time_basis: "completed_at",
      }).toString()
    : undefined;

  function changeRange(next: OverviewRange) {
    setRange(next);
    setOffset(0);
    setSelectedRunId(undefined);
  }

  function changeStatus(next: string) {
    setStatusFilter(next ? next as WorkflowStatus : undefined);
    setOffset(0);
    setSelectedRunId(undefined);
  }

  function changeSort(next: string) {
    setSort(next as ConsoleWorkflowSort);
    setOffset(0);
    setSelectedRunId(undefined);
  }

  async function refreshOverview() {
    await Promise.all([metrics.refetch(), attention.refetch(), health.health.refetch()]);
  }

  const updatedAt = metrics.dataUpdatedAt;
  const windowTitle = metrics.data
    ? `${new Date(metrics.data.window_start).toLocaleString()} – ${new Date(metrics.data.as_of).toLocaleString()}`
    : RANGE_LABELS[range];

  return <main className="overview-page">
    <header className="overview-header">
      <div><h1>Overview</h1><p>Reliability, performance and health of your agent workflows.</p></div>
      <div className="overview-header__controls">
        <div className="overview-freshness" title={windowTitle}><span>{RANGE_LABELS[range]}</span><span aria-hidden="true">·</span><time>{refreshedLabel(updatedAt, now)}</time></div>
        <label className="range-select"><CalendarDays size={16} aria-hidden="true" /><span className="sr-only">Date range</span>
          <select value={range} onChange={event => changeRange(event.target.value as OverviewRange)} aria-label="Date range">
            {options.map(([value, label]) => <option value={value} key={value}>{label}</option>)}
          </select>
        </label>
        <button className="overview-refresh" type="button" onClick={() => void refreshOverview()} disabled={metrics.isFetching || attention.isFetching || health.health.isFetching} aria-label="Refresh overview data">
          <RotateCw size={14} aria-hidden="true" /> Refresh
        </button>
      </div>
    </header>

    <SystemHealth rows={health.rows} overallStatus={health.health.isError ? undefined : health.health.data?.status} isPending={health.health.isPending} isError={health.health.isError} />
    {metrics.isError && <div className="overview-inline-error" role="alert"><AlertCircle size={15} aria-hidden="true" /><span>Coordinator metrics are unavailable. No dashboard values are being substituted.</span><button type="button" onClick={() => void refreshOverview()} aria-label="Retry overview metrics"><RotateCw size={14} aria-hidden="true" /> Retry</button></div>}

    <NeedsAttention items={attention.items} isPending={attention.isPending} isError={attention.isError} isUnavailable={attention.isUnavailable} hasMore={attention.hasMore} />

    {metrics.isPending
      ? <section className="kpi-grid" aria-label="Loading overview metrics" aria-busy="true">{Array.from({ length: 4 }, (_, index) => <div className="kpi-skeleton" key={index} />)}</section>
      : <section className="kpi-grid" aria-label="Overview key performance indicators">{kpis.slice(0, 4).map(metric => <KpiCard metric={metric} metricReason={metrics.metrics.metadata[metric.metricKey]?.reason} failedRunHref={failedRunHref} key={metric.label} />)}</section>}

    <ExecutionCharts series={series} totalRuns={metrics.metrics.totalRuns} />

    <details className="overview-more">
      <summary>More <span>Recent runs, worker and queue metrics, and workflow evidence</span></summary>
      <section className="kpi-grid kpi-grid--secondary" aria-label="Additional operational metrics">{kpis.slice(4).map(metric => <KpiCard metric={metric} metricReason={metrics.metrics.metadata[metric.metricKey]?.reason} key={metric.label} />)}</section>
      <RecentExecutions page={recentRuns} selectedId={run?.id} statusFilter={statusFilter ?? ""} sort={sort} onSelect={item => setSelectedRunId(item.id)} onStatusChange={changeStatus} onSortChange={changeSort} onOffsetChange={setOffset} />
      <div className="overview-bottom-grid">
        <RunInspector run={run} runs={recentRuns.items} graphQuery={{ data: graph.data, isPending: graph.isPending, isError: graph.isError }} onSelectRun={setSelectedRunId} />
      </div>
    </details>
  </main>;
}
