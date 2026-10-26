import { useQuery } from "@tanstack/react-query";

import { api } from "@/lib/api";
import type {
  ComponentHealthStatus,
  ConsoleActivityBucket,
  ConsoleAttentionItem,
  ConsoleHealthResponse,
  ConsoleLatencyBucket,
  ConsoleMetricsResponse,
  ConsoleWorkflowSort,
  DiagnosticSpan,
  MetricMetadata,
  StepAttempt,
  TimelinePage,
  TracePage,
  WorkflowGraph,
  WorkflowListItem,
  WorkflowStatus,
  StepSummary,
} from "@/lib/types";

export type OverviewRange = "1h" | "6h" | "24h" | "7d" | "30d";
export const RANGE_SECONDS: Record<OverviewRange, number> = {
  "1h": 3_600,
  "6h": 21_600,
  "24h": 86_400,
  "7d": 604_800,
  "30d": 2_592_000,
};
export const RANGE_LABELS: Record<OverviewRange, string> = {
  "1h": "Last 1 hour",
  "6h": "Last 6 hours",
  "24h": "Last 24 hours",
  "7d": "Last 7 days",
  "30d": "Last 30 days",
};

const MAX_BUCKETS = 256;

export function bucketSecondsForWindow(windowSeconds: number): number {
  return Math.max(60, Math.ceil(windowSeconds / (MAX_BUCKETS * 60)) * 60);
}

function useConsoleMetrics(range: OverviewRange) {
  const windowSeconds = RANGE_SECONDS[range];
  const bucketSeconds = bucketSecondsForWindow(windowSeconds);
  return useQuery({
    queryKey: ["console-metrics", windowSeconds, bucketSeconds],
    queryFn: ({ signal }) => api.getConsoleMetrics(windowSeconds, bucketSeconds, signal),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
}

export interface OverviewMetrics {
  totalRuns: number | null;
  completedRuns: number | null;
  successRate: number | null;
  failedRuns: number | null;
  p95Latency: string | null;
  retryRate: string | null;
  activeWorkers: string | null;
  pendingApprovals: string | null;
  queueDepth: string | null;
  metadata: Record<string, MetricMetadata>;
}

function formatPercent(value: number | null): string | null {
  return value === null ? null : `${value.toFixed(1)}%`;
}

function formatLatency(milliseconds: number | null): string | null {
  if (milliseconds === null || !Number.isFinite(milliseconds) || milliseconds < 0) return null;
  return milliseconds >= 1_000
    ? `${(milliseconds / 1_000).toFixed(2)}s`
    : `${Math.round(milliseconds)}ms`;
}

function measuredValue<T>(
  snapshot: ConsoleMetricsResponse,
  key: string,
  value: T | null,
): T | null {
  const metadata = snapshot.metric_metadata[key];
  return metadata?.availability === "available" || metadata?.availability === "partial" ? value : null;
}

export function metricsForSnapshot(snapshot: ConsoleMetricsResponse | undefined): OverviewMetrics {
  if (!snapshot) {
    return {
      totalRuns: null,
      completedRuns: null,
      successRate: null,
      failedRuns: null,
      p95Latency: null,
      retryRate: null,
      activeWorkers: null,
      pendingApprovals: null,
      queueDepth: null,
      metadata: {},
    };
  }
  const workerCountsAvailable = ["available", "partial"].includes(
    snapshot.metric_metadata.healthy_workers?.availability ?? "unavailable",
  ) && ["available", "partial"].includes(
    snapshot.metric_metadata.registered_workers?.availability ?? "unavailable",
  );
  const activeWorkers = workerCountsAvailable
    ? `${snapshot.healthy_workers} / ${snapshot.registered_workers}`
    : null;
  return {
    totalRuns: measuredValue(snapshot, "total_runs", snapshot.total_runs),
    completedRuns: measuredValue(snapshot, "terminal_completed", snapshot.terminal_completed),
    successRate: measuredValue(snapshot, "success_rate", snapshot.success_rate),
    failedRuns: measuredValue(snapshot, "terminal_failed", snapshot.terminal_failed),
    p95Latency: formatLatency(measuredValue(snapshot, "p95_latency_ms", snapshot.p95_latency_ms)),
    retryRate: formatPercent(measuredValue(snapshot, "retry_rate", snapshot.retry_rate)),
    activeWorkers,
    pendingApprovals: measuredValue(snapshot, "pending_approvals", snapshot.pending_approvals)?.toLocaleString() ?? null,
    queueDepth: measuredValue(snapshot, "queue_depth", snapshot.queue_depth)?.toLocaleString() ?? null,
    metadata: snapshot.metric_metadata,
  };
}

export function useOverviewMetrics(range: OverviewRange) {
  const query = useConsoleMetrics(range);
  return {
    ...query,
    data: query.isError ? undefined : query.data,
    metrics: metricsForSnapshot(query.isError ? undefined : query.data),
  };
}

export interface ChartDatum {
  time: string;
  bucketStart: string;
  completed: number | null;
  success: number | null;
  failed: number | null;
  cancelled: number | null;
  totalRuns: number | null;
  p50: number | null;
  p95: number | null;
  p99: number | null;
  latencySampleCount: number;
  retryRate: number | null;
  successRate: number | null;
  retryAttemptCount: number | null;
  startedAttemptCount: number | null;
  pendingApprovals: number | null;
  active: number | null;
  available: number | null;
  utilizationPercent: number | null;
}

function timeLabel(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : new Intl.DateTimeFormat("en", {
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
        timeZone: "UTC",
      }).format(date);
}

function seriesForSnapshot(snapshot: ConsoleMetricsResponse | undefined): ChartDatum[] | null {
  if (!snapshot) return null;
  const activity = new Map<string, ConsoleActivityBucket>(snapshot.activity.map((point) => [point.bucket_start, point]));
  const latency = new Map<string, ConsoleLatencyBucket>(snapshot.latency_series.map((point) => [point.bucket_start, point]));
  const created = new Map(snapshot.run_creation_series.map((point) => [point.bucket_start, point.count]));
  const retries = new Map(snapshot.retry_series.map((point) => [point.bucket_start, point]));
  const approvals = new Map(snapshot.pending_approval_series.map((point) => [point.bucket_start, point.count]));
  const keys = new Set([
    ...snapshot.activity.map((point) => point.bucket_start),
    ...snapshot.latency_series.map((point) => point.bucket_start),
    ...snapshot.run_creation_series.map((point) => point.bucket_start),
    ...snapshot.retry_series.map((point) => point.bucket_start),
    ...snapshot.pending_approval_series.map((point) => point.bucket_start),
  ]);

  return [...keys].sort().map((bucketStart) => {
    const terminal = activity.get(bucketStart);
    const duration = latency.get(bucketStart);
    const retry = retries.get(bucketStart);
    const terminalCount = terminal ? terminal.completed + terminal.failed + terminal.cancelled : null;
    return {
      time: timeLabel(bucketStart),
      bucketStart,
      completed: terminal?.completed ?? null,
      success: terminal?.completed ?? null,
      successRate: terminalCount && terminal ? (terminal.completed / terminalCount) * 100 : null,
      failed: terminal?.failed ?? null,
      cancelled: terminal?.cancelled ?? null,
      totalRuns: created.get(bucketStart) ?? null,
      p50: duration?.p50_latency_ms === null || duration?.p50_latency_ms === undefined ? null : duration.p50_latency_ms / 1_000,
      p95: duration?.p95_latency_ms === null || duration?.p95_latency_ms === undefined ? null : duration.p95_latency_ms / 1_000,
      p99: duration?.p99_latency_ms === null || duration?.p99_latency_ms === undefined ? null : duration.p99_latency_ms / 1_000,
      latencySampleCount: duration?.sample_count ?? 0,
      retryRate: retry?.retry_rate ?? null,
      retryAttemptCount: retry?.retry_attempt_count ?? null,
      startedAttemptCount: retry?.started_attempt_count ?? null,
      pendingApprovals: approvals.get(bucketStart) ?? null,
      active: null,
      available: null,
      utilizationPercent: null,
    };
  });
}

export function useExecutionSeries(range: OverviewRange) {
  const query = useConsoleMetrics(range);
  const snapshot = query.isError ? undefined : query.data;
  const data = seriesForSnapshot(snapshot);
  return {
    data,
    isPending: query.isPending,
    isError: query.isError,
    activityAvailability: snapshot?.metric_metadata.activity?.availability ?? "unavailable",
    latencyAvailability: snapshot?.metric_metadata.latency_series?.availability ?? "unavailable",
    workerUtilizationAvailability: snapshot?.metric_metadata.worker_utilization_history?.availability ?? "unavailable",
    runCreationAvailability: snapshot?.metric_metadata.run_creation_series?.availability ?? "unavailable",
    retryAvailability: snapshot?.metric_metadata.retry_series?.availability ?? "unavailable",
    approvalHistoryAvailability: snapshot?.metric_metadata.pending_approval_series?.availability ?? "unavailable",
    successRateSeriesAvailability: snapshot?.metric_metadata.success_rate_series?.availability ?? "unavailable",
    failedSeriesAvailability: snapshot?.metric_metadata.failed_series?.availability ?? "unavailable",
    p50SeriesAvailability: snapshot?.metric_metadata.latency_p50_series?.availability ?? "unavailable",
    p95SeriesAvailability: snapshot?.metric_metadata.latency_p95_series?.availability ?? "unavailable",
    p99SeriesAvailability: snapshot?.metric_metadata.latency_p99_series?.availability ?? "unavailable",
    queueHistoryAvailability: snapshot?.metric_metadata.queue_depth_history?.availability ?? "unavailable",
  };
}

export interface FailureCategory {
  label: string;
  count: number;
  color: string;
  evidence: "structured" | "partial";
}

const FAILURE_PRESENTATION: Record<string, { label: string; color: string }> = {
  timeout: { label: "Timeout", color: "var(--danger)" },
  tool_failure: { label: "Tool failure", color: "var(--warning)" },
  model_failure: { label: "Model failure", color: "var(--info)" },
  retrieval_failure: { label: "Retrieval failure", color: "var(--purple)" },
  worker_failure: { label: "Worker failure", color: "var(--slate)" },
  retry_exhaustion: { label: "Retry exhaustion", color: "var(--warning)" },
  unknown_unclassified: { label: "Unknown / unclassified", color: "var(--muted)" },
};

export function failureCategoriesForSnapshot(snapshot: ConsoleMetricsResponse | undefined): FailureCategory[] | null {
  if (!snapshot || !["available", "partial"].includes(snapshot.metric_metadata.failure_categories?.availability ?? "unavailable")) return null;
  return snapshot.failure_categories.filter((item) => item.count > 0).map((item) => {
    const presentation = FAILURE_PRESENTATION[item.category] ?? FAILURE_PRESENTATION.unknown_unclassified!;
    return {
      label: presentation.label,
      count: item.count,
      color: presentation.color,
      evidence: item.diagnostic_evidence_used ? "partial" : "structured",
    };
  });
}

export function useFailureCategories(range: OverviewRange) {
  const query = useConsoleMetrics(range);
  return {
    data: failureCategoriesForSnapshot(query.isError ? undefined : query.data),
    isPending: query.isPending,
    isError: query.isError,
    availability: query.data?.metric_metadata.failure_categories?.availability ?? "unavailable",
  };
}

export interface OverviewRun {
  id: string;
  name: string;
  status: WorkflowStatus;
  startedAt: string | null;
  duration: string;
  retries: number;
  errorCode: string | null;
  workerId: string | null;
}

function formatDuration(milliseconds: number | null | undefined): string {
  if (milliseconds === null || milliseconds === undefined || !Number.isFinite(milliseconds) || milliseconds < 0) return "—";
  return milliseconds >= 1_000 ? `${(milliseconds / 1_000).toFixed(2)}s` : `${Math.round(milliseconds)}ms`;
}

function toOverviewRun(item: WorkflowListItem): OverviewRun {
  return {
    id: item.id,
    name: item.name,
    status: item.status,
    startedAt: item.started_at ?? null,
    duration: formatDuration(item.duration_ms),
    retries: item.retry_count,
    errorCode: item.error_code,
    workerId: item.worker_id ?? null,
  };
}

export interface RecentExecutionsResult {
  items: OverviewRun[];
  total: number | null;
  limit: number;
  offset: number;
  isPending: boolean;
  isError: boolean;
  isUnavailable: boolean;
}

export function useRecentExecutions(
  snapshot: ConsoleMetricsResponse | undefined,
  status: WorkflowStatus | undefined = undefined,
  offset = 0,
  limit = 5,
  sort: ConsoleWorkflowSort = "created_at_desc",
): RecentExecutionsResult {
  const query = useQuery({
    queryKey: ["console-workflows", snapshot?.window_seconds, snapshot?.as_of, status, sort, limit, offset],
    queryFn: ({ signal }) => api.listConsoleWorkflows({
      windowSeconds: snapshot!.window_seconds,
      asOf: snapshot!.as_of,
      status,
      sort,
      timeBasis: "created_at",
      limit,
      offset,
    }, signal),
    enabled: Boolean(snapshot),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
  return {
    items: query.data?.items.map(toOverviewRun) ?? [],
    total: query.data?.total ?? null,
    limit,
    offset,
    isPending: Boolean(snapshot) && query.isPending,
    isError: query.isError,
    isUnavailable: !snapshot,
  };
}

export interface AttentionItem {
  title: string;
  subtitle: string;
  tone: "danger" | "warning" | "info";
  icon: "alert" | "hourglass" | "triangle" | "info";
  to: string;
  category: string;
  evidenceKind: string;
  evidenceId: string;
  workflowId: string | null;
  stepId: string | null;
  workerId: string | null;
  observedAt: string;
  state: "active" | "resolved" | "unknown";
  resolvedAt: string | null;
  resolutionReason: string | null;
  runName: string | null;
  recoveryWorkerId: string | null;
  count: number;
}

export interface AttentionPage {
  items: AttentionItem[];
  hasMore: boolean;
  isPending: boolean;
  isError: boolean;
  isUnavailable: boolean;
  isFetching: boolean;
  refetch: () => Promise<unknown>;
}

function attentionDestination(item: ConsoleAttentionItem): string {
  if (item.link_kind === "approvals") {
    return "/approvals";
  }
  if (item.link_kind === "worker" && item.worker_id) {
    return `/workers/${encodeURIComponent(item.worker_id)}`;
  }
  if (item.workflow_id) return `/workflows/${encodeURIComponent(item.workflow_id)}`;
  if (item.worker_id) return `/workers/${encodeURIComponent(item.worker_id)}`;
  return "/workflows";
}

function attentionTone(severity: string): AttentionItem["tone"] {
  const value = severity.toLocaleLowerCase();
  if (["critical", "error", "danger", "high"].includes(value)) return "danger";
  if (["warning", "medium"].includes(value)) return "warning";
  return "info";
}

function attentionIcon(category: string): AttentionItem["icon"] {
  switch (category) {
    case "pending_approvals": return "hourglass";
    case "ambiguous_external_effect": return "triangle";
    case "worker_disconnected": return "info";
    case "worker_recovery": return "info";
    case "retry_exhausted": return "triangle";
    default: return "alert";
  }
}

function mapAttentionItem(item: ConsoleAttentionItem): AttentionItem {
  return {
    title: item.title,
    subtitle: item.subtitle,
    tone: attentionTone(item.severity),
    icon: attentionIcon(item.category),
    to: attentionDestination(item),
    category: item.category,
    evidenceKind: item.evidence_kind,
    evidenceId: item.evidence_id ?? "",
    workflowId: item.workflow_id,
    stepId: item.step_id,
    workerId: item.worker_id,
    observedAt: item.observed_at,
    state: item.state === "active" || item.state === "resolved" ? item.state : "unknown",
    resolvedAt: item.resolved_at ?? null,
    resolutionReason: item.resolution_reason ?? null,
    runName: item.run_name ?? null,
    recoveryWorkerId: item.recovery_worker_id ?? null,
    count: item.count,
  };
}

export function useNeedsAttention(range: OverviewRange) {
  const windowSeconds = RANGE_SECONDS[range];
  const query = useQuery({
    queryKey: ["console-attention", windowSeconds],
    queryFn: ({ signal }) => api.listConsoleAttention(20, windowSeconds, signal),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
  return {
    items: query.isError ? [] : query.data?.items.map(mapAttentionItem) ?? [],
    hasMore: !query.isError && (query.data?.has_more ?? false),
    isPending: query.isPending,
    isError: query.isError,
    isUnavailable: query.isError,
    isFetching: query.isFetching,
    refetch: query.refetch,
  } satisfies AttentionPage;
}

export interface SystemHealthRow {
  label: string;
  status: string;
  detail: string;
  healthy: boolean | null;
  icon: "coordinator" | "database" | "pgvector" | "redis" | "python" | "rust";
}

function statusLabel(status: ComponentHealthStatus): string {
  return status.replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase());
}

function workerDetail(health: ConsoleHealthResponse["components"]["rust_workers"]): string {
  if (health.healthy_count === undefined || health.registered_count === undefined) return health.detail;
  return `${health.healthy_count} healthy / ${health.registered_count} registered`;
}

function healthRows(health: ConsoleHealthResponse | undefined, unavailable: boolean): SystemHealthRow[] {
  const entries: Array<[keyof ConsoleHealthResponse["components"], SystemHealthRow["label"], SystemHealthRow["icon"]]> = [
    ["coordinator", "Coordinator", "coordinator"],
    ["postgres", "PostgreSQL", "database"],
    ["pgvector", "pgvector", "pgvector"],
    ["redis", "Redis", "redis"],
    ["python_workers", "Python workers", "python"],
    ["rust_workers", "Rust workers", "rust"],
  ];
  return entries.map(([key, label, icon]) => {
    const component = health?.components[key];
    const status = component?.status ?? (unavailable ? "unavailable" : "unknown");
    const detail = key === "redis" && status === "degraded" && component?.polling_fallback_active
      ? "Redis unavailable — polling fallback active"
      : key === "python_workers" || key === "rust_workers"
        ? workerDetail(component ?? { status: "unknown", detail: "Health unavailable" })
        : component?.detail ?? (unavailable ? "Health endpoint unavailable" : "Checking coordinator health");
    return {
      label,
      status: statusLabel(status as ComponentHealthStatus),
      detail,
      healthy: status === "healthy" ? true : status === "unknown" || status === "not_configured" ? null : false,
      icon,
    };
  });
}

export function useSystemHealth() {
  const readiness = useQuery({
    queryKey: ["coordinator", "readiness"],
    queryFn: ({ signal }) => api.getReadiness(signal),
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
  const health = useQuery({
    queryKey: ["console-health"],
    queryFn: ({ signal }) => api.getConsoleHealth(signal),
    staleTime: 15_000,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
  const version = useQuery({
    queryKey: ["coordinator", "version"],
    queryFn: ({ signal }) => api.getVersion(signal),
    enabled: readiness.data?.status === "ready",
    staleTime: 60_000,
    retry: false,
  });
  return {
    readiness,
    health,
    version,
    rows: healthRows(health.isError ? undefined : health.data, health.isError),
  };
}

export interface OverviewGraphNode {
  id: string;
  name: string;
  duration: string;
  status: "success" | "failed" | "neutral";
  x: number;
  y: number;
}

export interface RunGraphData {
  graph: WorkflowGraph;
  steps: StepSummary[];
}

const WORKFLOW_STEP_PAGE_SIZE = 100;
const MAX_WORKFLOW_STEPS = 256;

async function listAllWorkflowSteps(workflowId: string, signal?: AbortSignal): Promise<StepSummary[]> {
  const steps: StepSummary[] = [];
  for (let offset = 0; offset < MAX_WORKFLOW_STEPS; offset += WORKFLOW_STEP_PAGE_SIZE) {
    const page = await api.listSteps(workflowId, {
      limit: WORKFLOW_STEP_PAGE_SIZE,
      offset,
    }, signal);
    steps.push(...page);
    if (page.length < WORKFLOW_STEP_PAGE_SIZE) break;
  }
  return steps;
}

export function useRunGraph(workflowId: string | undefined) {
  return useQuery({
    queryKey: ["overview-run-graph", workflowId],
    queryFn: async ({ signal }) => {
      if (!workflowId) throw new Error("A workflow is required to load its graph.");
      const [graph, steps] = await Promise.all([
        api.getWorkflowGraph(workflowId, signal),
        listAllWorkflowSteps(workflowId, signal),
      ]);
      return { graph, steps };
    },
    enabled: Boolean(workflowId),
    retry: false,
  });
}

export interface StepEvidence {
  attempts: StepAttempt[];
  attemptsStatus: EvidenceSourceStatus;
  events: TimelinePage["entries"];
  timelineStatus: EvidenceSourceStatus;
  timelineError: boolean;
  spans: DiagnosticSpan[];
  traceStatus: EvidenceSourceStatus;
  traceError: boolean;
  eventsPaginationComplete: boolean | undefined;
  spansPaginationComplete: boolean | undefined;
  timelineDiagnosticStatus: string | undefined;
  timelineDiagnosticReasonCodes: string[] | undefined;
  timelineKnownLimitations: string[] | undefined;
  traceCaptureStatus: string | undefined;
  traceReasonCodes: string[] | undefined;
  traceKnownLimitations: string[] | undefined;
  inputAvailability: "unavailable";
  outputAvailability: "unavailable";
  logsAvailability: "unavailable";
  unavailableReason: string;
}

export type EvidenceSourceStatus = "pending" | "available" | "unavailable";

const STEP_EVIDENCE_PAGE_SIZE = 100;
const MAX_STEP_EVIDENCE_PAGES = 10;

function aggregateCaptureStatus(statuses: string[]): string {
  const normalized = statuses.map((status) => status.toLocaleLowerCase());
  if (normalized.includes("unavailable")) return "unavailable";
  if (normalized.includes("partial")) return "partial";
  if (normalized.length > 0 && normalized.every((status) => status === "complete")) return "complete";
  return normalized.at(-1) ?? "unknown";
}

function aggregateCodes(values: string[][]): string[] {
  return [...new Set(values.flat())].sort();
}

async function loadTimelineEvidence(workflowId: string, signal?: AbortSignal) {
  const entries: TimelinePage["entries"] = [];
  const pages: TimelinePage[] = [];
  for (let pageIndex = 0; pageIndex < MAX_STEP_EVIDENCE_PAGES; pageIndex += 1) {
    const offset = pageIndex * STEP_EVIDENCE_PAGE_SIZE;
    const page = await api.getTimeline(workflowId, { limit: STEP_EVIDENCE_PAGE_SIZE, offset }, signal);
    pages.push(page);
    entries.push(...page.entries);
    if (page.entries.length < STEP_EVIDENCE_PAGE_SIZE) {
      return {
        entries,
        paginationComplete: true,
        diagnosticStatus: aggregateCaptureStatus(pages.map((item) => item.diagnostic_status)),
        diagnosticReasonCodes: aggregateCodes(pages.map((item) => item.diagnostic_reason_codes)),
        knownLimitations: aggregateCodes(pages.map((item) => item.diagnostic_known_limitations)),
      };
    }
  }
  if (pages.length === 0) throw new Error("Workflow timeline evidence was not returned.");
  return {
    entries,
    paginationComplete: false,
    diagnosticStatus: aggregateCaptureStatus(pages.map((item) => item.diagnostic_status)),
    diagnosticReasonCodes: aggregateCodes(pages.map((item) => item.diagnostic_reason_codes)),
    knownLimitations: aggregateCodes(pages.map((item) => item.diagnostic_known_limitations)),
  };
}

async function loadTraceEvidence(workflowId: string, signal?: AbortSignal) {
  const spans: DiagnosticSpan[] = [];
  const pages: TracePage[] = [];
  for (let pageIndex = 0; pageIndex < MAX_STEP_EVIDENCE_PAGES; pageIndex += 1) {
    const offset = pageIndex * STEP_EVIDENCE_PAGE_SIZE;
    const page = await api.getTrace(workflowId, { limit: STEP_EVIDENCE_PAGE_SIZE, offset }, signal);
    pages.push(page);
    spans.push(...page.spans);
    if (page.spans.length < STEP_EVIDENCE_PAGE_SIZE) {
      return {
        spans,
        paginationComplete: true,
        captureStatus: aggregateCaptureStatus(pages.map((item) => item.status)),
        reasonCodes: aggregateCodes(pages.map((item) => item.reason_codes)),
        knownLimitations: aggregateCodes(pages.map((item) => item.known_limitations)),
      };
    }
  }
  if (pages.length === 0) throw new Error("Workflow trace evidence was not returned.");
  return {
    spans,
    paginationComplete: false,
    captureStatus: aggregateCaptureStatus(pages.map((item) => item.status)),
    reasonCodes: aggregateCodes(pages.map((item) => item.reason_codes)),
    knownLimitations: aggregateCodes(pages.map((item) => item.known_limitations)),
  };
}

function useWorkflowTimelineEvidence(workflowId: string | undefined) {
  return useQuery<Awaited<ReturnType<typeof loadTimelineEvidence>>>({
    queryKey: ["overview-workflow-timeline-evidence", workflowId],
    queryFn: async ({ signal }) => {
      if (!workflowId) throw new Error("A workflow is required to load persisted timeline evidence.");
      return loadTimelineEvidence(workflowId, signal);
    },
    enabled: Boolean(workflowId),
    staleTime: 30_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
}

function useWorkflowTraceEvidence(workflowId: string | undefined) {
  return useQuery<Awaited<ReturnType<typeof loadTraceEvidence>>>({
    queryKey: ["overview-workflow-trace-evidence", workflowId],
    queryFn: async ({ signal }) => {
      if (!workflowId) throw new Error("A workflow is required to load persisted trace evidence.");
      return loadTraceEvidence(workflowId, signal);
    },
    enabled: Boolean(workflowId),
    staleTime: 30_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
}

function evidenceSourceStatus<T>(
  query: { data: T | undefined; isError: boolean },
  enabled: boolean,
): EvidenceSourceStatus {
  if (!enabled) return "unavailable";
  if (query.data !== undefined) return "available";
  return query.isError ? "unavailable" : "pending";
}

export function useStepEvidence(workflowId: string | undefined, stepId: string | undefined) {
  const timelineQuery = useWorkflowTimelineEvidence(workflowId);
  const traceQuery = useWorkflowTraceEvidence(workflowId);
  const attemptsQuery = useQuery({
    queryKey: ["overview-step-attempts", workflowId, stepId],
    queryFn: ({ signal }) => {
      if (!workflowId || !stepId) throw new Error("A workflow and step are required to load attempt evidence.");
      return api.listAttempts(workflowId, stepId, { limit: 100 }, signal);
    },
    enabled: Boolean(workflowId && stepId),
    staleTime: 30_000,
    refetchIntervalInBackground: false,
    retry: false,
  });

  const timeline = timelineQuery.data;
  const trace = traceQuery.data;
  const enabled = Boolean(workflowId && stepId);
  const data: StepEvidence | undefined = enabled
    ? {
        attempts: attemptsQuery.data ?? [],
        attemptsStatus: evidenceSourceStatus(attemptsQuery, enabled),
        events: timeline?.entries.filter((event) => event.step_id === stepId) ?? [],
        timelineStatus: evidenceSourceStatus(timelineQuery, enabled),
        timelineError: timelineQuery.isError,
        spans: trace?.spans.filter((span) => span.step_id === stepId) ?? [],
        traceStatus: evidenceSourceStatus(traceQuery, enabled),
        traceError: traceQuery.isError,
        eventsPaginationComplete: timeline?.paginationComplete,
        spansPaginationComplete: trace?.paginationComplete,
        timelineDiagnosticStatus: timeline?.diagnosticStatus,
        timelineDiagnosticReasonCodes: timeline?.diagnosticReasonCodes,
        timelineKnownLimitations: timeline?.knownLimitations,
        traceCaptureStatus: trace?.captureStatus,
        traceReasonCodes: trace?.reasonCodes,
        traceKnownLimitations: trace?.knownLimitations,
        inputAvailability: "unavailable",
        outputAvailability: "unavailable",
        logsAvailability: "unavailable",
        unavailableReason: "This view only displays persisted execution evidence; raw payload and unmanaged log streams are not exposed.",
      }
    : undefined;

  return {
    data,
    isPending: attemptsQuery.isPending,
    isError: attemptsQuery.isError,
  };
}
