import { useMemo, useState, type KeyboardEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import {
  Activity, AlertCircle, ArrowRight, Check, ChevronRight,
  CircleHelp, Clock3, Copy, Database, ExternalLink, Info, Layers3, Minus,
  Network, Plus, Search, Server, ShieldCheck, TriangleAlert, Workflow,
} from "lucide-react";
import {
  Area, AreaChart, CartesianGrid, Line, LineChart, ResponsiveContainer,
  Tooltip, XAxis, YAxis,
} from "recharts";
import {
  useStepEvidence,
  type AttentionItem,
  type ChartDatum,
  type FailureCategory,
  type OverviewRun,
  type RunGraphData,
  type StepEvidence,
  type SystemHealthRow,
} from "@/features/overview/overview-data";
import type { MetricAvailability, StepSummary } from "@/lib/types";
import type { KpiColor, KpiDefinition } from "@/features/overview/overview-kpi-model";

function Sparkline({ values, color, chartType, label }: {
  values: number[];
  color: KpiColor;
  chartType: "line" | "bars" | "area";
  label: string;
}) {
  if (values.length < 2) return null;
  const width = 160;
  const height = 26;
  const min = Math.min(...values);
  const span = Math.max(1, Math.max(...values) - min);
  const points = values.map((value, index) => ({
    x: index / (values.length - 1) * width,
    y: height - 3 - (value - min) / span * (height - 7),
  }));
  const line = points.map((point, index) => (index ? "L " : "M ") + point.x.toFixed(1) + " " + point.y.toFixed(1)).join(" ");
  return <svg className={"sparkline sparkline--" + color} viewBox="0 0 160 26" role="img" aria-label={label}>
    {chartType === "bars" ? values.map((value, index) => {
      const barHeight = value <= 0 ? 0 : 4 + (value - min) / span * (height - 8);
      return <rect key={index} x={index / values.length * width + 1} y={height - barHeight} width={width / values.length - 2} height={barHeight} rx="1" />;
    }) : <>{chartType === "area" && <path className="sparkline__area" d={line + " L 160 26 L 0 26 Z"} />}<path className="sparkline__line" d={line} /></>}
  </svg>;
}

function metricReasonLabel(reason: string | undefined): string | undefined {
  if (!reason) return undefined;
  const labels: Record<string, string> = {
    insufficient_samples: "Insufficient samples",
    source_observation_unavailable: "Source observation unavailable",
    some_buckets_have_insufficient_samples: "Some buckets have insufficient samples",
    percentiles_are_null_below_their_sample_minimum: "Percentiles are withheld below their sample minimum",
  };
  return labels[reason] ?? reason.replaceAll("_", " ");
}

export function KpiCard({ metric, sparkline, failedRunHref, metricReason }: { metric: KpiDefinition; sparkline?: number[]; failedRunHref?: string; metricReason?: string }) {
  const queueDepthUnavailable = metric.metricKey === "queue_depth" && (metric.value === null || metric.availability === "unavailable");
  const reason = metricReasonLabel(metricReason);
  const p95Metadata = metric.metricKey === "p95_latency_ms"
    ? metric.value === null
      ? [reason ?? (metric.availability === "unavailable" ? "Unavailable from source" : "No percentile value"), metric.sampleCount === null ? "sample count unavailable" : `${metric.sampleCount} duration observations`].join(" · ")
      : `${metric.sampleCount ?? "Sample count unavailable"} duration observations${reason ? ` · ${reason}` : ""}`
    : undefined;
  const content = <article className={"kpi-card kpi-card--" + metric.color}>
    <span className="kpi-card__label">{metric.label}</span>
    <div className="kpi-card__value-row">
      <strong className={metric.value === null ? "is-unavailable" : ""}>{metric.value ?? "—"}</strong>
    </div>
    <small className="kpi-card__meta" title={metric.metricKey === "queue_depth" ? "Database-ready backlog; it does not guarantee claimability by a compatible worker." : undefined}>
      {metric.metricKey === "queue_depth" ? queueDepthUnavailable ? "Unavailable · DB-ready backlog" : metric.availability === "partial" ? "Partial · DB-ready backlog" : "DB-ready backlog" : p95Metadata ?? (metric.sampleCount === null ? metric.availability === "unavailable" ? "Unavailable" : metric.dataState : "n=" + metric.sampleCount + " samples")}
    </small>
    {sparkline && <Sparkline values={sparkline} color={metric.color} chartType={metric.chartType} label={metric.ariaLabel} />}
  </article>;
  if (metric.metricKey === "terminal_failed" && failedRunHref) {
    return <Link className="kpi-card-link" to={failedRunHref} aria-label={"Failed runs: " + (metric.value ?? "unavailable")}>{content}</Link>;
  }
  return content;
}

const TOOLTIP_STYLE = { background: "#0B1118", border: "1px solid #273746", borderRadius: 8, color: "#E6EDF3", fontSize: 11 };
const CHART_COLORS = { completed: "#22C55E", failed: "#EF4444", cancelled: "#F59E0B", p50: "#3B82F6", p95: "#8B5CF6", p99: "#F59E0B" };

interface LatencyTooltipProps {
  active?: boolean;
  label?: string | number;
  payload?: Array<{ payload?: ChartDatum }>;
  p50Availability: MetricAvailability;
  p95Availability: MetricAvailability;
  p99Availability: MetricAvailability;
}

function percentileTooltipValue(value: number | null, availability: MetricAvailability, sampleCount: number): string {
  if (availability === "unavailable") return "Unavailable for this window";
  if (value !== null) return value.toFixed(2) + "s";
  return sampleCount > 0
    ? `Insufficient samples · ${sampleCount} duration observations`
    : "No valid duration observations";
}

export function LatencyTooltip({ active, label, payload, p50Availability, p95Availability, p99Availability }: LatencyTooltipProps) {
  const point = payload?.[0]?.payload;
  if (!active || !point) return null;
  const count = point.latencySampleCount;
  return <div className="latency-tooltip" role="tooltip" style={TOOLTIP_STYLE}>
    <strong>{label ?? point.time}</strong>
    <small>{count} duration observations</small>
    <dl style={{ display: "grid", gridTemplateColumns: "auto 1fr", gap: "4px 10px", margin: "8px 0 0" }}>
      <dt>P50</dt><dd>{percentileTooltipValue(point.p50, p50Availability, count)}</dd>
      <dt>P95</dt><dd>{percentileTooltipValue(point.p95, p95Availability, count)}</dd>
      <dt>P99</dt><dd>{percentileTooltipValue(point.p99, p99Availability, count)}</dd>
    </dl>
  </div>;
}

function Legend({ items }: { items: Array<{ label: string; color: string }> }) {
  return <div className="chart-legend" aria-label="Chart legend">{items.map(item => <span key={item.label}><i style={{ background: item.color }} />{item.label}</span>)}</div>;
}

function ChartState({ title, text, loading = false, error = false }: { title: string; text: string; loading?: boolean; error?: boolean }) {
  return <section className="panel chart-card" aria-label={title}>
    <header className="chart-card__header"><h2>{title}</h2></header>
    {loading ? <div className="chart-skeleton" aria-label={"Loading " + title} aria-busy="true" /> :
      <div className={"compact-empty" + (error ? " is-error" : "")} role={error ? "alert" : "status"}>
        {error ? <AlertCircle size={17} aria-hidden="true" /> : <Activity size={17} aria-hidden="true" />}<span>{text}</span>
      </div>}
  </section>;
}

interface SeriesState {
  data: ChartDatum[] | null;
  isPending: boolean;
  isError: boolean;
  activityAvailability: MetricAvailability;
  latencyAvailability: MetricAvailability;
  workerUtilizationAvailability: MetricAvailability;
  runCreationAvailability: MetricAvailability;
  retryAvailability: MetricAvailability;
  successRateSeriesAvailability: MetricAvailability;
  failedSeriesAvailability: MetricAvailability;
  p50SeriesAvailability: MetricAvailability;
  p95SeriesAvailability: MetricAvailability;
  p99SeriesAvailability: MetricAvailability;
}

interface FailureState {
  data: FailureCategory[] | null;
  isPending: boolean;
  isError: boolean;
  availability: MetricAvailability;
}

function ChartPanel({ title, children, ariaLabel }: { title: string; children: ReactNode; ariaLabel: string }) {
  return <section className="panel chart-card" aria-label={ariaLabel}>
    <header className="chart-card__header"><h2>{title}</h2>{children}</header>
  </section>;
}

export function ExecutionCharts({ series, failures }: { series: SeriesState; failures: FailureState }) {
  const hasActivity = Boolean(series.data?.some(point => (point.completed ?? 0) + (point.failed ?? 0) + (point.cancelled ?? 0) > 0));
  const hasLatency = Boolean(series.data?.some(point => point.p50 !== null || point.p95 !== null || point.p99 !== null));
  const visibleFailures = (failures.data ?? []).filter(item => item.count > 0);
  const maxFailure = Math.max(1, ...visibleFailures.map(item => item.count));

  return <div className="chart-grid" aria-label="Execution analytics">
    {series.isError ? <ChartState title="Execution activity" text="Coordinator metrics are unavailable." error /> : series.isPending ? <ChartState title="Execution activity" text="" loading /> : series.activityAvailability === "unavailable" ? <ChartState title="Execution activity" text="Execution activity is unavailable from the coordinator." /> : !hasActivity ? <ChartState title="Execution activity" text="No terminal workflow outcomes in this window." /> :
      <ChartPanel title="Execution activity" ariaLabel="Execution activity chart"><Legend items={[{ label: "Completed", color: CHART_COLORS.completed }, { label: "Failed", color: CHART_COLORS.failed }, { label: "Cancelled", color: CHART_COLORS.cancelled }]} />
        <div className="chart-plot" role="img" aria-label="Persisted terminal workflow counts by time bucket">
          <ResponsiveContainer width="100%" height="100%"><AreaChart data={series.data ?? []} margin={{ top: 5, right: 6, left: -16, bottom: 0 }}>
            <defs>
              <linearGradient id="activityCompleted" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={CHART_COLORS.completed} stopOpacity=".35" /><stop offset="100%" stopColor={CHART_COLORS.completed} stopOpacity=".02" /></linearGradient>
              <linearGradient id="activityFailed" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={CHART_COLORS.failed} stopOpacity=".3" /><stop offset="100%" stopColor={CHART_COLORS.failed} stopOpacity=".02" /></linearGradient>
              <linearGradient id="activityCancelled" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={CHART_COLORS.cancelled} stopOpacity=".3" /><stop offset="100%" stopColor={CHART_COLORS.cancelled} stopOpacity=".02" /></linearGradient>
            </defs>
            <CartesianGrid stroke="#25313D" strokeDasharray="2 3" vertical={false} />
            <XAxis dataKey="time" tick={{ fill: "#8B98A5", fontSize: 10 }} tickLine={false} axisLine={{ stroke: "#34414D" }} />
            <YAxis allowDecimals={false} tick={{ fill: "#8B98A5", fontSize: 10 }} tickLine={false} axisLine={false} />
            <Tooltip contentStyle={TOOLTIP_STYLE} />
            <Area type="monotone" dataKey="completed" name="Completed" stackId="activity" stroke={CHART_COLORS.completed} fill="url(#activityCompleted)" isAnimationActive animationDuration={400} connectNulls={false} />
            <Area type="monotone" dataKey="failed" name="Failed" stackId="activity" stroke={CHART_COLORS.failed} fill="url(#activityFailed)" isAnimationActive animationDuration={400} connectNulls={false} />
            <Area type="monotone" dataKey="cancelled" name="Cancelled" stackId="activity" stroke={CHART_COLORS.cancelled} fill="url(#activityCancelled)" isAnimationActive animationDuration={400} connectNulls={false} />
          </AreaChart></ResponsiveContainer>
        </div>
      </ChartPanel>}

    {series.isError ? <ChartState title="Latency distribution" text="Coordinator metrics are unavailable." error /> : series.isPending ? <ChartState title="Latency distribution" text="" loading /> : series.latencyAvailability === "unavailable" ? <ChartState title="Latency distribution" text="Latency percentiles are unavailable from the coordinator." /> : !hasLatency ? <ChartState title="Latency distribution" text="No valid workflow durations meet the percentile sample thresholds in this window." /> :
      <ChartPanel title="Latency distribution" ariaLabel="Latency distribution chart"><Legend items={[{ label: "P50", color: CHART_COLORS.p50 }, { label: "P95", color: CHART_COLORS.p95 }, { label: "P99", color: CHART_COLORS.p99 }]} />
        <div className="chart-plot" role="img" aria-label="Persisted workflow duration percentiles in seconds">
          <ResponsiveContainer width="100%" height="100%"><LineChart data={series.data ?? []} margin={{ top: 5, right: 6, left: -10, bottom: 0 }}>
            <CartesianGrid stroke="#25313D" strokeDasharray="2 3" vertical={false} />
            <XAxis dataKey="time" tick={{ fill: "#8B98A5", fontSize: 10 }} tickLine={false} axisLine={{ stroke: "#34414D" }} />
            <YAxis tickFormatter={(value: number) => value === 0 ? "0" : value + "s"} tick={{ fill: "#8B98A5", fontSize: 10 }} tickLine={false} axisLine={false} />
            <Tooltip filterNull={false} content={<LatencyTooltip p50Availability={series.p50SeriesAvailability} p95Availability={series.p95SeriesAvailability} p99Availability={series.p99SeriesAvailability} />} />
            <Line type="monotone" dataKey="p50" name="P50" stroke={CHART_COLORS.p50} dot={false} connectNulls={false} isAnimationActive animationDuration={400} />
            <Line type="monotone" dataKey="p95" name="P95" stroke={CHART_COLORS.p95} dot={false} connectNulls={false} isAnimationActive animationDuration={400} />
            <Line type="monotone" dataKey="p99" name="P99" stroke={CHART_COLORS.p99} dot={false} connectNulls={false} isAnimationActive animationDuration={400} />
          </LineChart></ResponsiveContainer>
        </div>
      </ChartPanel>}

    {failures.isError ? <ChartState title="Failure categories" text="Failure evidence is unavailable from the coordinator." error /> : failures.isPending ? <ChartState title="Failure categories" text="" loading /> : failures.availability === "unavailable" || failures.data === null ? <ChartState title="Failure categories" text="Failure category totals are unavailable." /> : visibleFailures.length === 0 ? <ChartState title="Failure categories" text="No persisted failures in this window." /> :
      <section className="panel chart-card" aria-label="Failure categories">
        <header className="chart-card__header"><h2>Failure categories</h2>{visibleFailures.some(item => item.evidence === "partial") && <span className="evidence-badge">Includes partial diagnostic evidence</span>}</header>
        <div className="failure-list">{visibleFailures.map(item => <div className="failure-row" key={item.label} title={item.evidence === "partial" ? "This category includes best-effort diagnostic evidence." : "Structured persisted failure evidence."}><span>{item.label}</span><div className="failure-bar-track" aria-hidden="true"><i style={{ width: (item.count / maxFailure * 100) + "%", background: item.color }} /></div><strong>{item.count}</strong></div>)}</div>
      </section>}

    {series.isError ? <ChartState title="Worker utilization" text="Coordinator health and metrics are unavailable." error /> : series.isPending ? <ChartState title="Worker utilization" text="" loading /> : series.workerUtilizationAvailability === "unavailable" ? <ChartState title="Worker utilization" text="No historical worker utilization observations are persisted." /> : <ChartState title="Worker utilization" text="No utilization points were returned for this window." />}
  </div>;
}

function formatStartedAt(value: string | null): string {
  if (!value) return "Not recorded";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Not recorded" : new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium" }).format(date);
}

function workflowStatus(value: string): string {
  if (value === "COMPLETED") return "Completed";
  if (value === "FAILED") return "Failed";
  if (value === "CANCELLED") return "Cancelled";
  if (value === "RUNNING") return "Running";
  if (value === "PENDING") return "Pending";
  if (value === "NEEDS_ATTENTION") return "Needs attention";
  return value.replaceAll("_", " ").toLowerCase().replace(/^./, letter => letter.toUpperCase());
}

function workflowTone(value: string): string {
  return value === "COMPLETED" ? "success" : value === "FAILED" || value === "NEEDS_ATTENTION" ? "danger" : value === "CANCELLED" ? "warning" : "muted";
}

export interface RecentExecutionPage {
  items: OverviewRun[];
  total: number | null;
  limit: number;
  offset: number;
  isPending: boolean;
  isError: boolean;
  isUnavailable: boolean;
}

export function RecentExecutions({ page, selectedId, statusFilter, sort, onSelect, onStatusChange, onSortChange, onOffsetChange }: {
  page: RecentExecutionPage;
  selectedId: string | undefined;
  statusFilter: string;
  sort: string;
  onSelect: (run: OverviewRun) => void;
  onStatusChange: (status: string) => void;
  onSortChange: (sort: string) => void;
  onOffsetChange: (offset: number) => void;
}) {
  const pageCount = page.total === null ? null : Math.max(1, Math.ceil(page.total / page.limit));
  const pageNumber = Math.floor(page.offset / page.limit) + 1;
  return <section className="panel recent-card" aria-labelledby="recent-executions-title">
    <header className="dashboard-card__header"><h2 id="recent-executions-title">Recent executions</h2><Link to="/workflows">View all <ArrowRight size={13} aria-hidden="true" /></Link></header>
    <div className="recent-controls">
      <label>Status <select aria-label="Recent execution status" value={statusFilter} onChange={event => onStatusChange(event.target.value)}><option value="">All statuses</option><option value="COMPLETED">Completed</option><option value="FAILED">Failed</option><option value="CANCELLED">Cancelled</option><option value="RUNNING">Running</option><option value="PENDING">Pending</option><option value="NEEDS_ATTENTION">Needs attention</option></select></label>
      <label>Sort <select aria-label="Sort recent executions" value={sort} onChange={event => onSortChange(event.target.value)}><option value="created_at_desc">Newest first</option><option value="created_at_asc">Oldest first</option></select></label>
    </div>
    {page.isPending ? <div className="recent-skeleton" aria-label="Loading recent executions" aria-busy="true"><i /><i /><i /></div> : page.isError || page.isUnavailable ? <div className="compact-empty is-error" role="alert"><AlertCircle size={17} aria-hidden="true" /><span>Recent executions are unavailable from the coordinator.</span></div> : !page.items.length ? <div className="compact-empty recent-empty" role="status"><Workflow size={17} aria-hidden="true" /><span>No persisted executions match this window and filter.</span></div> : <>
      <div className="recent-table-scroll"><table className="recent-table"><thead><tr><th>Status</th><th>Workflow</th><th>Run ID</th><th>Started at</th><th>Duration</th><th>Retries</th><th>Worker</th><th><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>{page.items.map(item => <tr key={item.id} className={item.id === selectedId ? "is-selected" : ""} aria-selected={item.id === selectedId} tabIndex={0} onClick={() => onSelect(item)} onKeyDown={(event: KeyboardEvent<HTMLTableRowElement>) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onSelect(item); } }}>
          <td><span className={"status-pill status-pill--" + workflowTone(item.status)}><i aria-hidden="true" />{workflowStatus(item.status)}</span></td>
          <td className="recent-table__workflow">{item.name}</td>
          <td><button className="run-id-copy" type="button" title={item.id} onClick={event => { event.stopPropagation(); void navigator.clipboard?.writeText(item.id).catch(() => undefined); }}><Copy size={11} aria-hidden="true" /><code>{item.id}</code></button></td>
          <td>{formatStartedAt(item.startedAt)}</td><td>{item.duration}</td><td>{item.retries}</td><td>{item.workerId ?? "Not attributed"}</td>
          <td><Link className="run-open-link" aria-label={"Open workflow " + item.id} to={"/workflows/" + encodeURIComponent(item.id)} onClick={event => event.stopPropagation()}><ExternalLink size={13} aria-hidden="true" /></Link></td>
        </tr>)}</tbody>
      </table></div>
      <footer className="recent-pagination"><span>{page.total === null ? "Results" : "Page " + pageNumber + (pageCount === null ? "" : " of " + pageCount) + " · " + page.total + " runs"}</span><div><button type="button" disabled={page.offset <= 0} onClick={() => onOffsetChange(Math.max(0, page.offset - page.limit))}>Previous</button><button type="button" disabled={page.total === null || page.offset + page.limit >= page.total} onClick={() => onOffsetChange(page.offset + page.limit)}>Next</button></div></footer>
    </>}
  </section>;
}

function AttentionIcon({ item }: { item: AttentionItem }) {
  const Icon = item.icon === "hourglass" ? Clock3 : item.icon === "triangle" ? TriangleAlert : item.icon === "info" ? Info : AlertCircle;
  return <span className={"attention-icon attention-icon--" + item.tone}><Icon size={16} aria-hidden="true" /></span>;
}

export function NeedsAttention({ items, isPending, isError, isUnavailable, hasMore = false }: { items: AttentionItem[]; isPending: boolean; isError: boolean; isUnavailable: boolean; hasMore?: boolean }) {
  const count = items.reduce((sum, item) => sum + item.count, 0);
  const countLabel = isPending ? "…" : isError || isUnavailable ? "—" : String(count) + (hasMore ? "+" : "");
  return <section className="panel attention-card" aria-labelledby="needs-attention-title">
    <header className="dashboard-card__header"><h2 id="needs-attention-title">Needs attention <span className="count-badge" aria-label={isPending ? "Attention count loading" : isError || isUnavailable ? "Attention count unavailable" : "Attention item count"}>{countLabel}</span></h2></header>
    {isPending ? <div className="attention-skeleton" aria-label="Loading attention items" aria-busy="true"><i /><i /><i /></div> : isError || isUnavailable ? <div className="compact-empty is-error" role="alert"><AlertCircle size={16} aria-hidden="true" /><span>Attention evidence is unavailable from the coordinator.</span></div> : !items.length ? <div className="compact-empty" role="status"><Check size={16} aria-hidden="true" /><span>No actionable items were reported.</span></div> : <div className="attention-list">{items.map(item => <Link className="attention-row" to={item.to} key={item.evidenceKind + ":" + item.evidenceId + ":" + item.category}>
      <AttentionIcon item={item} /><span className="attention-copy"><strong>{item.title}</strong><small>{item.subtitle}</small></span><ChevronRight size={15} aria-hidden="true" />
    </Link>)}</div>}
  </section>;
}

function HealthIcon({ icon }: { icon: SystemHealthRow["icon"] }) {
  const Icon = icon === "database" || icon === "pgvector" ? Database : icon === "redis" ? Layers3 : icon === "python" || icon === "rust" ? Workflow : Server;
  return <Icon size={15} aria-hidden="true" />;
}

export function SystemHealth({ rows, overallStatus, isPending, isError }: { rows: SystemHealthRow[]; overallStatus?: string; isPending: boolean; isError: boolean }) {
  const requiredRows = rows.filter(row => !(row.icon === "redis" && row.status.toLocaleLowerCase() === "not configured"));
  const derivedStatus = requiredRows.length > 0 && requiredRows.every(row => row.healthy === true)
    ? "healthy"
    : requiredRows.length > 0 && requiredRows.every(row => row.healthy === false)
      ? "unavailable"
      : requiredRows.some(row => row.healthy === false)
        ? "degraded"
        : "unknown";
  const normalizedOverallStatus = overallStatus?.toLocaleLowerCase();
  const summaryStatus = isError
    ? "unavailable"
    : normalizedOverallStatus && normalizedOverallStatus !== "unknown" && normalizedOverallStatus !== "not_configured"
      ? normalizedOverallStatus
      : derivedStatus;
  const healthy = summaryStatus === "healthy";
  const label = summaryStatus === "unavailable" ? "Unavailable" : healthy ? "Healthy" : summaryStatus === "degraded" ? "Degraded" : "Unknown";
  const badgeClass = "health-badge" + (healthy ? "" : " health-badge--warning");
  return <section className="panel health-card" aria-labelledby="system-health-title">
    <header className="dashboard-card__header"><h2 id="system-health-title">System health</h2><span className={badgeClass}><i aria-hidden="true" />{label}</span></header>
    {isPending ? <div className="health-skeleton" aria-label="Loading system health" aria-busy="true"><i /><i /><i /></div> : isError ? <div className="compact-empty is-error" role="alert"><AlertCircle size={16} aria-hidden="true" /><span>Health checks are unavailable from the coordinator.</span></div> : <div className="health-list">{rows.map(row => <div className="health-row" key={row.label}>
      <HealthIcon icon={row.icon} /><span className="health-row__name">{row.label}</span><span className={"health-row__status" + (row.healthy === true ? " is-healthy" : row.healthy === false ? " is-warning" : "")}><i aria-hidden="true" />{row.status}</span><small>{row.detail}</small>
    </div>)}</div>}
  </section>;
}

function stepStatus(status: string): "success" | "failed" | "running" | "blocked" | "neutral" {
  if (status === "COMPLETED") return "success";
  if (status === "FAILED") return "failed";
  if (status === "RUNNING") return "running";
  if (status === "WAITING_APPROVAL") return "blocked";
  return "neutral";
}

function stepStatusLabel(status: string): string {
  return status.replaceAll("_", " ").toLowerCase().replace(/^./, letter => letter.toUpperCase());
}

function StepIcon({ name }: { name: string }) {
  const lower = name.toLocaleLowerCase();
  const Icon = lower.includes("input") ? Network : lower.includes("retriev") || lower.includes("tool") ? Activity : lower.includes("class") || lower.includes("policy") ? ShieldCheck : lower.includes("response") ? ArrowRight : Activity;
  return <Icon size={14} aria-hidden="true" />;
}

interface PositionedNode {
  id: string;
  name: string;
  ordinal: number;
  dependsOn: string[];
  x: number;
  y: number;
  width: number;
  height: number;
  status: StepSummary["status"] | "UNKNOWN";
}

interface GraphLayout {
  nodes: PositionedNode[];
  width: number;
  height: number;
}

function graphLayout(data: RunGraphData | undefined): GraphLayout {
  if (!data) return { nodes: [], width: 0, height: 0 };
  const graphNodes = [...data.graph.nodes].sort((left, right) => left.ordinal - right.ordinal);
  const ids = new Set(graphNodes.map(node => node.step_id));
  const outgoing = new Map<string, string[]>();
  const indegree = new Map<string, number>();
  graphNodes.forEach(node => { outgoing.set(node.step_id, []); indegree.set(node.step_id, 0); });
  graphNodes.forEach(node => node.depends_on.forEach(dependency => {
    if (!ids.has(dependency)) return;
    outgoing.get(dependency)?.push(node.step_id);
    indegree.set(node.step_id, (indegree.get(node.step_id) ?? 0) + 1);
  }));
  const layerById = new Map<string, number>();
  const ready = graphNodes.filter(node => indegree.get(node.step_id) === 0).map(node => node.step_id);
  while (ready.length) {
    ready.sort((left, right) => (graphNodes.find(node => node.step_id === left)?.ordinal ?? 0) - (graphNodes.find(node => node.step_id === right)?.ordinal ?? 0));
    const id = ready.shift();
    if (!id) continue;
    const node = graphNodes.find(item => item.step_id === id);
    const layer = node?.depends_on.reduce((max, dependency) => Math.max(max, (layerById.get(dependency) ?? -1) + 1), 0) ?? 0;
    layerById.set(id, layer);
    for (const next of outgoing.get(id) ?? []) {
      const value = (indegree.get(next) ?? 1) - 1;
      indegree.set(next, value);
      if (value === 0) ready.push(next);
    }
  }
  const cycleNodes = graphNodes.filter(node => !layerById.has(node.step_id));
  cycleNodes.forEach(node => layerById.set(node.step_id, Math.max(0, ...layerById.values()) + 1));
  const groups = new Map<number, typeof graphNodes>();
  graphNodes.forEach(node => {
    const layer = layerById.get(node.step_id) ?? 0;
    const group = groups.get(layer) ?? [];
    group.push(node);
    groups.set(layer, group);
  });
  const stepById = new Map(data.steps.map(step => [step.id, step]));
  const maxLayer = Math.max(0, ...groups.keys());
  const maxRows = Math.max(1, ...[...groups.values()].map(group => group.length));
  const width = Math.max(560, 54 + (maxLayer + 1) * 190);
  const height = Math.max(160, 34 + maxRows * 76);
  const nodes = graphNodes.map(node => {
    const layer = layerById.get(node.step_id) ?? 0;
    const group = groups.get(layer) ?? [];
    const row = group.findIndex(item => item.step_id === node.step_id);
    const step = stepById.get(node.step_id);
    return { id: node.step_id, name: node.name, ordinal: node.ordinal, dependsOn: node.depends_on, x: 28 + layer * 190, y: 24 + row * 76, width: 154, height: 54, status: step?.status ?? "UNKNOWN" };
  });
  return { nodes, width, height };
}

function elapsedMilliseconds(start: string | null, end: string | null): number | null {
  if (!start || !end) return null;
  const startMs = new Date(start).getTime();
  const endMs = new Date(end).getTime();
  return Number.isFinite(startMs) && Number.isFinite(endMs) && endMs >= startMs ? endMs - startMs : null;
}

function formatDuration(milliseconds: number | null): string {
  if (milliseconds === null) return "Not recorded";
  return milliseconds >= 1_000 ? (milliseconds / 1_000).toFixed(2) + "s" : Math.round(milliseconds) + "ms";
}

function formatTimestamp(value: string | null | undefined): string {
  if (!value) return "Not recorded";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Not recorded" : date.toISOString();
}

function latestAttempt(evidence: StepEvidence | undefined) {
  return evidence?.attempts.slice().sort((left, right) => right.attempt_number - left.attempt_number || right.started_at.localeCompare(left.started_at))[0];
}

function attemptDuration(evidence: StepEvidence | undefined): number | null {
  const attempt = latestAttempt(evidence);
  const fromAttempt = elapsedMilliseconds(attempt?.started_at ?? null, attempt?.completed_at ?? null);
  if (fromAttempt !== null) return fromAttempt;
  const span = evidence?.spans.find(item => item.attempt_id === attempt?.id && item.duration_ms !== null);
  return span?.duration_ms ?? null;
}

function LatestEvidence({ stepId, evidence, isPending, isError }: { stepId: string | undefined; evidence: StepEvidence | undefined; isPending: boolean; isError: boolean }) {
  if (isPending) return <div className="step-evidence-skeleton" aria-label="Loading step evidence" aria-busy="true"><i /><i /></div>;
  if (isError) return <p className="step-note is-error" role="alert">Persisted step evidence is unavailable.</p>;
  const attempt = latestAttempt(evidence);
  return <>
    <dl className="step-facts">
      <dt>Step ID</dt><dd><code>{stepId ?? evidence?.events[0]?.step_id ?? attempt?.step_id ?? "Not recorded"}</code></dd>
      <dt>Attempt</dt><dd>{attempt ? String(attempt.attempt_number) + " of " + (evidence?.attempts.length ?? 0) + " recorded" : "No attempt recorded"}</dd>
      <dt>Start time</dt><dd>{formatTimestamp(attempt?.started_at)}</dd>
      <dt>End time</dt><dd>{formatTimestamp(attempt?.completed_at)}</dd>
      <dt>Duration</dt><dd>{formatDuration(attemptDuration(evidence))}</dd>
      <dt>Worker</dt><dd>{attempt?.worker_id ?? "Not attributed"}</dd>
      <dt>Retry decision</dt><dd>{attempt?.retry_decision ?? "Not recorded"}</dd>
      <dt>Error code</dt><dd>{attempt?.error_code ?? "None recorded"}</dd>
    </dl>
    {attempt?.error_code && <div className="step-error" role="note"><strong>Persisted error code</strong><code>{attempt.error_code}</code><span>Stack trace is not captured by the available evidence API.</span></div>}
  </>;
}

function EvidenceList({ kind, evidence }: { kind: "events" | "traces"; evidence: StepEvidence | undefined }) {
  const paginationComplete = kind === "events" ? evidence?.eventsPaginationComplete : evidence?.spansPaginationComplete;
  const captureStatus = kind === "events" ? evidence?.timelineDiagnosticStatus : evidence?.traceCaptureStatus;
  const reasonCodes = kind === "events" ? evidence?.timelineDiagnosticReasonCodes : evidence?.traceReasonCodes;
  const knownLimitations = kind === "events" ? evidence?.timelineKnownLimitations : evidence?.traceKnownLimitations;
  const captureLabel = kind === "events" ? "Coordinator diagnostic capture" : "Coordinator trace capture";
  const recordLabel = kind === "events" ? "workflow timeline records" : "workflow trace records";
  const evidenceIsComplete = captureStatus === "complete" && paginationComplete === true;
  const provenance = <div className="step-note evidence-provenance" role="status">
    <p>{captureLabel}: <strong>{captureStatus ?? "unknown"}</strong></p>
    {reasonCodes && reasonCodes.length > 0 && <p>Capture reason codes: {reasonCodes.join(", ")}</p>}
    {knownLimitations && knownLimitations.length > 0 && <p>Coordinator limitations: {knownLimitations.join(" · ")}</p>}
    <p>{paginationComplete === false
      ? `Pagination limit reached: fetched the first 1,000 ${recordLabel}; additional matching records may exist.`
      : paginationComplete === true
        ? `Pagination complete: fetched all available ${recordLabel} within the endpoint page bound.`
        : "Pagination coverage is unavailable."}</p>
  </div>;
  if (kind === "events") {
    const events = evidence?.events ?? [];
    if (!events.length) return <>{provenance}<p className="step-note" role="status">{evidenceIsComplete ? "No persisted workflow events are correlated with this step." : `No matching events were returned for this step. Evidence remains ${captureStatus ?? "unknown"} and pagination coverage is ${paginationComplete === true ? "complete" : paginationComplete === false ? "bounded" : "unavailable"}; absence is not confirmed.`}</p></>;
    return <>{provenance}<ol className="evidence-list">{events.map((event, index) => <li key={event.event_id ?? event.sort_id ?? String(index)}><time>{formatTimestamp(event.occurred_at ?? event.recorded_at)}</time><strong>{event.event_type}</strong><span>{[event.status, event.error_category, event.worker_id].filter(Boolean).join(" · ") || "Persisted workflow event"}</span></li>)}</ol></>;
  }
  const spans = evidence?.spans ?? [];
  if (!spans.length) return <>{provenance}<p className="step-note" role="status">{evidenceIsComplete ? "No correlated diagnostic spans are present for this step in complete coordinator capture." : `No matching spans were returned for this step. Coordinator capture is ${captureStatus ?? "unknown"} and pagination coverage is ${paginationComplete === true ? "complete" : paginationComplete === false ? "bounded" : "unavailable"}; absence is not confirmed.`}</p></>;
  return <>{provenance}<ol className="evidence-list">{spans.map(span => <li key={span.event_id}><time>{formatTimestamp(span.recorded_at)}</time><strong>{span.operation}</strong><span>{[span.status, span.error_category, span.duration_ms === null ? null : formatDuration(span.duration_ms)].filter(Boolean).join(" · ")}</span></li>)}</ol></>;
}

const DETAIL_TABS = ["Overview", "Input", "Output", "Logs", "Events", "Traces", "Metrics", "Policy", "Replay Diff"] as const;
type DetailTab = typeof DETAIL_TABS[number];

function StepTabContent({ tab, step, stepId, evidence, isPending, isError, timelineStatus, timelineError, traceStatus, traceError }: {
  tab: DetailTab;
  step: StepSummary | undefined;
  stepId: string | undefined;
  evidence: StepEvidence | undefined;
  isPending: boolean;
  isError: boolean;
  timelineStatus: "pending" | "available" | "unavailable";
  timelineError: boolean;
  traceStatus: "pending" | "available" | "unavailable";
  traceError: boolean;
}) {
  if (tab === "Overview") return <LatestEvidence stepId={stepId} evidence={evidence} isPending={isPending} isError={isError} />;
  if (tab === "Events" || tab === "Traces") {
    const kind = tab === "Events" ? "events" : "traces";
    const status = tab === "Events" ? timelineStatus : traceStatus;
    const sourceError = tab === "Events" ? timelineError : traceError;
    if (status === "pending") return <div className="step-evidence-skeleton" aria-label={"Loading " + kind} aria-busy="true"><i /></div>;
    if (status === "unavailable") return <p className="step-note is-error" role="alert">Persisted {kind} are unavailable.</p>;
    return <>{sourceError && <p className="step-note is-error" role="status">The {kind} refresh failed; showing the persisted evidence already available.</p>}<EvidenceList kind={kind} evidence={evidence} /></>;
  }
  if (tab === "Input" || tab === "Output" || tab === "Logs") return <p className="step-note" role="status">{evidence?.unavailableReason ?? "Raw input, output and unmanaged log content are not exposed in this view."}</p>;
  if (tab === "Metrics") {
    const attemptCount = evidence?.attempts.length ?? 0;
    const durations = (evidence?.spans ?? []).map(span => span.duration_ms).filter((value): value is number => value !== null && Number.isFinite(value));
    const attemptsStatus = evidence?.attemptsStatus ?? (isError ? "unavailable" : "pending");
    const traceStatus = evidence?.traceStatus ?? "pending";
    const attemptsValue = attemptsStatus === "pending"
      ? "Loading"
      : attemptsStatus === "unavailable"
        ? "Unavailable"
        : attemptCount >= 100
          ? "At least 100 returned; endpoint limit reached, additional attempts may exist"
          : attemptCount;
    const tracesValue = traceStatus === "pending"
      ? "Loading"
      : traceStatus === "unavailable"
        ? "Unavailable"
        : evidence?.spansPaginationComplete === false
          ? `At least ${durations.length} observed; first 1,000 workflow spans fetched, additional matches may exist`
          : evidence?.spansPaginationComplete === true
            ? durations.length
            : `${durations.length} observed; coverage unavailable`;
    return <div className="step-tab-content"><p>Persisted attempts: <strong>{attemptsValue}</strong></p><p>Correlated span duration observations: <strong>{tracesValue}</strong></p>{step ? <p>Current step state: <strong>{stepStatusLabel(step.status)}</strong></p> : <p>Step state is unavailable.</p>}</div>;
  }
  if (tab === "Policy") return <p className="step-note" role="status">Policy decision evidence is not exposed by the current step evidence API.</p>;
  return <p className="step-note" role="status">Replay comparison is available from the workflow detail and replay views; no comparison is loaded for this selection.</p>;
}

export function RunInspector({ run, runs, graphQuery, onSelectRun }: {
  run: OverviewRun | undefined;
  runs: OverviewRun[];
  graphQuery: { data: RunGraphData | undefined; isPending: boolean; isError: boolean };
  onSelectRun: (id: string) => void;
}) {
  const graphData = graphQuery.data;
  const [selected, setSelected] = useState<{ runId: string; stepId: string | undefined }>({ runId: "", stepId: undefined });
  const [tabSelection, setTabSelection] = useState<{ runId: string; value: DetailTab }>({ runId: "", value: "Overview" });
  const [zoomSelection, setZoomSelection] = useState<{ runId: string; value: number }>({ runId: "", value: 1 });
  const tab = tabSelection.runId === run?.id ? tabSelection.value : "Overview";
  const zoom = zoomSelection.runId === run?.id ? zoomSelection.value : 1;
  const [info, setInfo] = useState(false);
  const layout = useMemo(() => graphLayout(graphData), [graphData]);
  const currentStepId = selected.runId === run?.id ? selected.stepId ?? layout.nodes[0]?.id : layout.nodes[0]?.id;
  const currentNode = layout.nodes.find(node => node.id === currentStepId) ?? layout.nodes[0];
  const step = graphData?.steps.find(item => item.id === currentNode?.id);
  const evidenceQuery = useStepEvidence(run?.id, currentNode?.id);
  const evidence = evidenceQuery.data;
  const attemptsStatus = evidence?.attemptsStatus ?? (evidenceQuery.isError ? "unavailable" : "pending");
  const duration = attemptDuration(evidence);
  const attempt = latestAttempt(evidence);
  const fitZoom = Math.min(1, 820 / Math.max(layout.width, 1), 220 / Math.max(layout.height, 1));
  const positions = new Map(layout.nodes.map(node => [node.id, node]));
  const edges = graphData?.graph.nodes.flatMap(node => node.depends_on.filter(dependency => positions.has(dependency)).map(dependency => ({ from: dependency, to: node.step_id }))) ?? [];
  const missingEdges = graphData?.graph.nodes.reduce((sum, node) => sum + node.depends_on.filter(dependency => !positions.has(dependency)).length, 0) ?? 0;
  const selectedLabel = currentNode ? stepStatusLabel(step?.status ?? "UNKNOWN") : "No step selected";
  const diagramId = "workflow-graph-arrow-" + (run?.id.replaceAll(/[^a-zA-Z0-9]/g, "") ?? "empty");

  return <>
    <section className="panel graph-card" aria-labelledby="graph-title">
      <header className="graph-header"><h2 id="graph-title">Workflow execution graph</h2>
        <label className="sr-only" htmlFor="overview-run-select">Select workflow run</label><select id="overview-run-select" aria-label="Select workflow run" value={run?.id ?? ""} onChange={event => onSelectRun(event.target.value)} disabled={!runs.length}>{runs.map(item => <option value={item.id} key={item.id}>{item.name} · {item.id}</option>)}</select>
        <button className="graph-icon-button" aria-label="Graph information" type="button" onClick={() => setInfo(value => !value)}><CircleHelp size={15} aria-hidden="true" /></button>
        {run ? <Link className="run-chip" aria-label={"Open workflow " + run.id} to={"/workflows/" + encodeURIComponent(run.id)}>Run {run.id.slice(0, 8)} <ExternalLink size={11} aria-hidden="true" /></Link> : <span className="run-chip">No run selected</span>}
        {run && <span className={"status-pill status-pill--" + workflowTone(run.status)}><i aria-hidden="true" />{workflowStatus(run.status)}</span>}
      </header>
      {info && <p className="graph-info" role="status">Node dependencies and states come from persisted workflow records. The selected step is backed by recorded attempts and diagnostics.</p>}
      {!run ? <div className="graph-empty" role="status"><Network size={20} aria-hidden="true" /><span>Select a persisted execution to inspect its dependency graph.</span></div> : graphQuery.isPending ? <div className="graph-empty" aria-busy="true">Loading persisted workflow graph…</div> : graphQuery.isError ? <div className="graph-empty is-error" role="alert">Workflow graph is unavailable.</div> : !graphData || !layout.nodes.length ? <div className="graph-empty" role="status"><Network size={20} aria-hidden="true" /><span>This workflow has no persisted graph nodes.</span></div> : <>
        <div className="graph-toolbar" aria-label="Graph controls"><button type="button" aria-label="Zoom in" onClick={() => setZoomSelection({ runId: run.id, value: Math.min(2, zoom + 0.1) })}><Plus size={15} aria-hidden="true" /></button><button type="button" aria-label="Zoom out" onClick={() => setZoomSelection({ runId: run.id, value: Math.max(0.5, zoom - 0.1) })}><Minus size={15} aria-hidden="true" /></button><button type="button" aria-label="Fit graph" onClick={() => setZoomSelection({ runId: run.id, value: fitZoom })}><Search size={14} aria-hidden="true" /></button><span>{Math.round(zoom * 100)}%</span></div>
        <div className="graph-stage" tabIndex={0} aria-label="Persisted workflow dependency graph. Scroll to pan.">
          <div className="graph-stage__inner" style={{ width: layout.width * zoom, height: layout.height * zoom }}>
            <div className="graph-stage__scaled" style={{ width: layout.width, height: layout.height, transform: "scale(" + zoom + ")" }}>
              <svg className="graph-edges" width={layout.width} height={layout.height} viewBox={"0 0 " + layout.width + " " + layout.height} aria-hidden="true"><defs><marker id={diagramId} markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0 0 L0 6 L6 3Z" fill="#A8BCD0" /></marker></defs>
                {edges.map(edge => { const from = positions.get(edge.from); const to = positions.get(edge.to); if (!from || !to) return null; const startX = from.x + from.width; const startY = from.y + from.height / 2; const endX = to.x; const endY = to.y + to.height / 2; const curve = (endX - startX) / 2; return <path key={edge.from + "-" + edge.to} d={"M " + startX + " " + startY + " C " + (startX + curve) + " " + startY + ", " + (endX - curve) + " " + endY + ", " + endX + " " + endY} markerEnd={"url(#" + diagramId + ")"} />; })}
              </svg>
              {layout.nodes.map(node => {
                const isSelected = node.id === currentNode?.id;
                const currentDuration = isSelected ? formatDuration(duration) : "Select for attempt details";
                return <button key={node.id} type="button" className={"graph-node graph-node--" + stepStatus(node.status) + (isSelected ? " is-selected" : "")} style={{ left: node.x, top: node.y }} onClick={() => { setSelected({ runId: run.id, stepId: node.id }); setTabSelection({ runId: run.id, value: "Overview" }); }} aria-pressed={isSelected} aria-label={"Select step " + node.name + ", " + stepStatusLabel(node.status)}>
                  <span className="graph-node__icon"><StepIcon name={node.name} /></span><span className="graph-node__copy"><strong>{node.name}</strong><small>{stepStatusLabel(node.status)} · {currentDuration}</small></span>{node.status === "FAILED" && <TriangleAlert className="graph-node__warning" size={13} aria-label="Failed step" />}
                </button>;
              })}
            </div>
          </div>
        </div>
        <div className="graph-summary" role="status">{layout.nodes.length} persisted steps · {edges.length} persisted dependencies{missingEdges ? " · " + missingEdges + " references unavailable" : ""}{currentNode ? " · Selected: " + currentNode.name + " · " + selectedLabel : ""}</div>
      </>}
    </section>
    <section className="panel step-card" aria-labelledby="step-details-title">
      <header className="step-card__title"><h2 id="step-details-title">Step details</h2></header>
      {!run || !currentNode ? <div className="compact-empty" role="status"><Network size={17} aria-hidden="true" /><span>Select a run and persisted step to inspect execution evidence.</span></div> : <>
        <div className="step-summary"><span className="step-summary__icon"><StepIcon name={currentNode.name} /></span><strong>{currentNode.name}</strong><span className={"status-pill status-pill--" + workflowTone(step?.status ?? "UNKNOWN")}><i aria-hidden="true" />{step ? stepStatusLabel(step.status) : "Unknown"}</span><span className="attempt-chip">{attempt ? "Attempt " + attempt.attempt_number : attemptsStatus === "pending" ? "Loading attempts" : attemptsStatus === "unavailable" ? "Attempts unavailable" : "No attempt recorded"}</span><span className="step-duration"><Clock3 size={13} aria-hidden="true" />{formatDuration(duration)}</span></div>
        <div className="step-tabs" role="tablist" aria-label="Step detail views">{DETAIL_TABS.map(item => <button key={item} type="button" role="tab" id={"step-tab-" + item.toLowerCase().replaceAll(" ", "-")} aria-controls="step-panel" aria-selected={tab === item} onClick={() => setTabSelection({ runId: run.id, value: item })}>{item}</button>)}</div>
        <div className="step-panel" role="tabpanel" id="step-panel" aria-labelledby={"step-tab-" + tab.toLowerCase().replaceAll(" ", "-")}><StepTabContent tab={tab} step={step} stepId={currentNode.id} evidence={evidence} isPending={evidenceQuery.isPending} isError={evidenceQuery.isError} timelineStatus={evidence?.timelineStatus ?? "pending"} timelineError={evidence?.timelineError ?? false} traceStatus={evidence?.traceStatus ?? "pending"} traceError={evidence?.traceError ?? false} /></div>
      </>}
    </section>
  </>;
}
