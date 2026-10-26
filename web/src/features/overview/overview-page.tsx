import { useMemo, useState } from "react";
import { AlertCircle, CalendarDays, ChevronDown, RotateCw } from "lucide-react";
import {
  RANGE_LABELS,
  type OverviewRange,
  useExecutionSeries,
  useFailureCategories,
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
import type { ChartDatum } from "@/features/overview/overview-data";
import type { ConsoleWorkflowSort, WorkflowStatus } from "@/lib/types";
import type { KpiDefinition } from "@/features/overview/overview-kpi-model";
import "@/features/overview/overview-page.css";

const RECENT_PAGE_SIZE = 5;

function valuesForMetric(metric: KpiDefinition, series: ReturnType<typeof useExecutionSeries>): number[] | undefined {
  if (!series.data || series.data.length < 2) return undefined;
  let field: keyof ChartDatum;
  let availability: string;
  switch (metric.metricKey) {
    case "success_rate": field = "successRate"; availability = series.successRateSeriesAvailability; break;
    case "total_runs": field = "totalRuns"; availability = series.runCreationAvailability; break;
    case "terminal_failed": field = "failed"; availability = series.failedSeriesAvailability; break;
    case "p95_latency_ms": field = "p95"; availability = series.p95SeriesAvailability; break;
    case "retry_rate": field = "retryRate"; availability = series.retryAvailability; break;
    default: return undefined;
  }
  if (availability === "unavailable") return undefined;
  const values = series.data.map(item => item[field]).filter((value): value is number => typeof value === "number" && Number.isFinite(value));
  if (metric.chartType === "bars" && values.every(value => value === 0)) return undefined;
  return values.length > 1 ? values : undefined;
}

export function OverviewPage() {
  const [range, setRange] = useState<OverviewRange>("24h");
  const [selectedRunId, setSelectedRunId] = useState<string>();
  const [statusFilter, setStatusFilter] = useState<WorkflowStatus>();
  const [sort, setSort] = useState<ConsoleWorkflowSort>("created_at_desc");
  const [offset, setOffset] = useState(0);

  const metrics = useOverviewMetrics(range);
  const series = useExecutionSeries(range);
  const failures = useFailureCategories(range);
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

  return <main className="overview-page">
    <header className="overview-header">
      <div><h1>Overview</h1><p>Reliability, performance and health of your agent workflows.</p></div>
      <label className="range-select"><CalendarDays size={16} aria-hidden="true" /><span className="sr-only">Date range</span>
        <select value={range} onChange={event => changeRange(event.target.value as OverviewRange)} aria-label="Date range">
          {options.map(([value, label]) => <option value={value} key={value}>{label}</option>)}
        </select><ChevronDown size={14} aria-hidden="true" />
      </label>
    </header>

    {metrics.isPending
      ? <section className="kpi-grid" aria-label="Loading overview metrics" aria-busy="true">{Array.from({ length: 8 }, (_, index) => <div className="kpi-skeleton" key={index} />)}</section>
      : <section className="kpi-grid" aria-label="Overview key performance indicators">{kpis.map(metric => <KpiCard metric={metric} metricReason={metrics.metrics.metadata[metric.metricKey]?.reason} failedRunHref={failedRunHref} sparkline={valuesForMetric(metric, series)} key={metric.label} />)}</section>}
    {metrics.isError && <div className="overview-inline-error" role="alert"><AlertCircle size={15} aria-hidden="true" /><span>Coordinator metrics are unavailable. No dashboard values are being substituted.</span><button type="button" onClick={() => void metrics.refetch()} aria-label="Retry overview metrics"><RotateCw size={14} aria-hidden="true" /> Retry</button></div>}

    <ExecutionCharts series={series} failures={failures} />
    <div className="overview-middle-grid">
      <RecentExecutions page={recentRuns} selectedId={run?.id} statusFilter={statusFilter ?? ""} sort={sort} onSelect={item => setSelectedRunId(item.id)} onStatusChange={changeStatus} onSortChange={changeSort} onOffsetChange={setOffset} />
      <NeedsAttention items={attention.items} isPending={attention.isPending} isError={attention.isError} isUnavailable={attention.isUnavailable} hasMore={attention.hasMore} />
      <SystemHealth rows={health.rows} overallStatus={health.health.isError ? undefined : health.health.data?.status} isPending={health.health.isPending} isError={health.health.isError} />
    </div>
    <div className="overview-bottom-grid">
      <RunInspector run={run} runs={recentRuns.items} graphQuery={{ data: graph.data, isPending: graph.isPending, isError: graph.isError }} onSelectRun={setSelectedRunId} />
    </div>
  </main>;
}
