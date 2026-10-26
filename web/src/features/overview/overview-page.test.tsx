import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LatencyTooltip } from "@/features/overview/overview-widgets";
import type { ChartDatum } from "@/features/overview/overview-data";

const hooks = vi.hoisted(() => ({
  metrics: vi.fn(),
  series: vi.fn(),
  failures: vi.fn(),
  recent: vi.fn(),
  attention: vi.fn(),
  health: vi.fn(),
  graph: vi.fn(),
  evidence: vi.fn(),
}));

vi.mock("@/features/overview/overview-data", () => ({
  RANGE_LABELS: { "1h": "Last 1 hour", "6h": "Last 6 hours", "24h": "Last 24 hours", "7d": "Last 7 days", "30d": "Last 30 days" },
  useOverviewMetrics: hooks.metrics,
  useExecutionSeries: hooks.series,
  useFailureCategories: hooks.failures,
  useRecentExecutions: hooks.recent,
  useNeedsAttention: hooks.attention,
  useSystemHealth: hooks.health,
  useRunGraph: hooks.graph,
  useStepEvidence: hooks.evidence,
}));

import { OverviewPage } from "@/features/overview/overview-page";

const firstRun = { id: "run-1", name: "customer_support", status: "COMPLETED", startedAt: "2026-10-26T10:14:23Z", duration: "1.32s", retries: 0, errorCode: null, workerId: "python-1" };
const failedRun = { id: "run-2", name: "research_agent", status: "FAILED", startedAt: "2026-10-26T10:12:11Z", duration: "4.21s", retries: 2, errorCode: "HTTP_TIMEOUT", workerId: "rust-1" };
const metricSnapshot = { as_of: "2026-10-26T11:00:00Z", window_seconds: 3600 };
const seriesData = [
  { time: "10:00", bucketStart: "2026-10-26T10:00:00Z", completed: 2, success: 2, failed: 0, cancelled: 0, totalRuns: 2, p50: 0.2, p95: 0.5, p99: 0.7, latencySampleCount: 20, retryRate: 0.05, successRate: 100, retryAttemptCount: 1, startedAttemptCount: 20, pendingApprovals: null, active: null, available: null, utilizationPercent: null },
  { time: "10:30", bucketStart: "2026-10-26T10:30:00Z", completed: 1, success: 1, failed: 1, cancelled: 0, totalRuns: 2, p50: 0.3, p95: 0.9, p99: 1.1, latencySampleCount: 21, retryRate: 0.1, successRate: 50, retryAttemptCount: 2, startedAttemptCount: 20, pendingApprovals: null, active: null, available: null, utilizationPercent: null },
];
const steps = [
  { id: "step-input", workflow_run_id: "run-1", ordinal: 0, name: "User input", handler_id: null, status: "COMPLETED", retry_policy: {}, next_eligible_at: null, created_at: "2026-10-26T10:00:00Z", updated_at: "2026-10-26T10:00:01Z", completed_at: "2026-10-26T10:00:01Z", version: 1 },
  { id: "step-model", workflow_run_id: "run-1", ordinal: 1, name: "LLM Generate", handler_id: null, status: "FAILED", retry_policy: {}, next_eligible_at: null, created_at: "2026-10-26T10:00:01Z", updated_at: "2026-10-26T10:00:02Z", completed_at: "2026-10-26T10:00:02Z", version: 2 },
];
const graphData = {
  graph: { workflow_id: "run-1", nodes: [
    { step_id: "step-input", name: "User input", ordinal: 0, depends_on: [] },
    { step_id: "step-model", name: "LLM Generate", ordinal: 1, depends_on: ["step-input"] },
  ] },
  steps,
};
const attempt = { id: "attempt-2", workflow_run_id: "run-1", step_id: "step-model", attempt_number: 2, worker_id: "python-1", fencing_token: 3, status: "FAILED", started_at: "2026-10-26T10:00:01.100Z", heartbeat_at: "2026-10-26T10:00:01.900Z", lease_expires_at: "2026-10-26T10:00:03Z", completed_at: "2026-10-26T10:00:02.000Z", error_code: "HTTP_TIMEOUT", outcome_category: "timeout", retry_decision: "exhausted", next_eligible_at: null, lease_lost_at: null, handler_started_at: "2026-10-26T10:00:01.120Z" };

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(<QueryClientProvider client={client}><MemoryRouter><OverviewPage /></MemoryRouter></QueryClientProvider>);
}

function openMore() {
  const details = document.querySelector<HTMLDetailsElement>(".overview-more");
  if (!details?.open) fireEvent.click(screen.getByText("More"));
}

function configureHooks() {
  hooks.metrics.mockReturnValue({
    data: metricSnapshot,
    isPending: false,
    isError: false,
    refetch: vi.fn(),
    metrics: {
      totalRuns: 4,
      completedRuns: 3,
      successRate: 75,
      failedRuns: 1,
      p95Latency: "900ms",
      retryRate: "7.5%",
      activeWorkers: "1 / 2",
      pendingApprovals: "0",
      queueDepth: "0",
      metadata: {
        success_rate: { availability: "available", data_state: "measured", sample_count: 4 },
        total_runs: { availability: "available", data_state: "measured", sample_count: 4 },
        terminal_failed: { availability: "available", data_state: "measured", sample_count: 1 },
        p95_latency_ms: { availability: "available", data_state: "measured", sample_count: 21 },
        retry_rate: { availability: "available", data_state: "measured", sample_count: 20 },
        healthy_workers: { availability: "available", data_state: "measured", sample_count: 1 },
        pending_approvals: { availability: "available", data_state: "measured", sample_count: 0 },
        queue_depth: { availability: "available", data_state: "measured", sample_count: 0 },
      },
    },
  });
  hooks.series.mockReturnValue({ data: seriesData, isPending: false, isError: false, activityAvailability: "available", latencyAvailability: "available", workerUtilizationAvailability: "unavailable", runCreationAvailability: "available", retryAvailability: "available", successRateSeriesAvailability: "available", failedSeriesAvailability: "available", p50SeriesAvailability: "available", p95SeriesAvailability: "available", p99SeriesAvailability: "available" });
  hooks.failures.mockReturnValue({ data: [{ label: "Timeout", count: 1, color: "var(--danger)", evidence: "structured" }], isPending: false, isError: false, availability: "available" });
  hooks.recent.mockReturnValue({ items: [firstRun, failedRun], total: 2, limit: 5, offset: 0, isPending: false, isError: false, isUnavailable: false });
  hooks.attention.mockReturnValue({ items: [{ title: "A failed workflow", subtitle: "HTTP_TIMEOUT · run-2", tone: "danger", icon: "alert", to: "/workflows/run-2", category: "failed_workflow", evidenceKind: "workflow", evidenceId: "run-2", workflowId: "run-2", stepId: null, workerId: null, observedAt: "2026-10-26T10:12:11Z", state: "active", resolvedAt: null, resolutionReason: null, runName: null, recoveryWorkerId: null, count: 1 }], hasMore: false, isPending: false, isError: false, isUnavailable: false });
  hooks.health.mockReturnValue({ rows: [{ label: "Coordinator", status: "Healthy", detail: "Ready", healthy: true, icon: "coordinator" }, { label: "Redis", status: "Degraded", detail: "Redis unavailable — polling fallback active", healthy: false, icon: "redis" }], health: { data: { status: "degraded" }, isPending: false, isError: false }, isPending: false, isError: false });
  hooks.graph.mockReturnValue({ data: graphData, isPending: false, isError: false });
  hooks.evidence.mockReturnValue({ data: { attempts: [attempt], attemptsStatus: "available", events: [], timelineStatus: "available", timelineError: false, spans: [], traceStatus: "available", traceError: false, eventsPaginationComplete: false, spansPaginationComplete: false, timelineDiagnosticStatus: "partial", timelineDiagnosticReasonCodes: [], timelineKnownLimitations: [], traceCaptureStatus: "partial", traceReasonCodes: [], traceKnownLimitations: [], inputAvailability: "unavailable", outputAvailability: "unavailable", logsAvailability: "unavailable", unavailableReason: "No raw payloads are exposed." }, isPending: false, isError: false });
}

describe("real-data Overview", () => {
  beforeEach(() => { vi.clearAllMocks(); configureHooks(); });

  it("renders a single visible dropdown indicator in the date-range control", () => {
    renderPage();
    const range = screen.getByRole("combobox", { name: "Date range" });

    expect(range.closest("label")?.querySelectorAll("svg")).toHaveLength(1);
  });

  it("keeps the primary Overview concise and avoids percentage claims at low sample counts", () => {
    renderPage();
    const metrics = screen.getByRole("region", { name: "Overview key performance indicators" });
    expect(metrics.querySelectorAll(".kpi-card")).toHaveLength(4);
    expect(within(metrics).getByText("3 of 4")).toBeInTheDocument();
    expect(within(metrics).getByText("Low confidence · 3 of 4 succeeded")).toBeInTheDocument();
    expect(within(metrics).queryByText("75.0%")).not.toBeInTheDocument();
    expect(screen.getByText("Not enough runs in this window to chart (4 runs)")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Latency distribution" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Failure categories" })).not.toBeInTheDocument();
    expect(document.querySelector<HTMLDetailsElement>(".overview-more")?.open).toBe(false);
    fireEvent.click(screen.getByText("More"));
    expect(screen.getByRole("heading", { name: "Recent executions" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Step details" })).toBeInTheDocument();
  });

  it("shows recovery state and copyable typed identifiers without counting resolved alerts", () => {
    hooks.attention.mockReturnValue({
      items: [
        {
          title: "Worker lease expired",
          subtitle: "customer_support · Search",
          tone: "warning",
          icon: "info",
          to: "/workflows/run-2",
          category: "worker_recovery",
          evidenceKind: "workflow_event",
          evidenceId: "event-1",
          workflowId: "12345678-1234-1234-1234-123456789abc",
          runName: "customer_support",
          stepId: "step-1",
          workerId: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
          recoveryWorkerId: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
          observedAt: "2026-10-26T10:12:11Z",
          resolvedAt: "2026-10-26T10:14:00Z",
          resolutionReason: "A retry was recorded on another worker.",
          state: "resolved",
          count: 1,
        },
        {
          title: "Worker lease expired",
          subtitle: "research_agent · Generate",
          tone: "danger",
          icon: "info",
          to: "/workflows/run-3",
          category: "worker_recovery",
          evidenceKind: "workflow_event",
          evidenceId: "event-2",
          workflowId: "87654321-1234-1234-1234-123456789abc",
          runName: "research_agent",
          stepId: "step-2",
          workerId: "cccccccc-cccc-cccc-cccc-cccccccccccc",
          recoveryWorkerId: null,
          observedAt: "2026-10-26T10:15:00Z",
          resolvedAt: null,
          resolutionReason: null,
          state: "active",
          count: 1,
        },
      ],
      hasMore: false,
      isPending: false,
      isError: false,
      isUnavailable: false,
    });
    renderPage();
    const section = screen.getByRole("region", { name: /Needs attention/ });
    expect(within(section).getByLabelText("1 active attention item")).toHaveTextContent("1");
    expect(within(section).getByText(/Lease expired during customer_support/)).toBeInTheDocument();
    expect(within(section).getByText(/Recovered on worker bbbbbbbb at/)).toBeInTheDocument();
    expect(within(section).getByRole("button", { name: "Copy run ID 12345678-1234-1234-1234-123456789abc" })).toBeInTheDocument();
    expect(within(section).getByRole("button", { name: "Copy worker ID aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa" })).toBeInTheDocument();
    expect(within(section).getAllByRole("link", { name: "Investigate" }).at(-1)).toHaveAttribute("href", "/workflows/run-3");
  });

  it("does not call a legacy worker lease alert active when the coordinator omitted its recovery state", () => {
    hooks.attention.mockReturnValue({
      items: [{ title: "Worker lease expired", subtitle: "worker-1", tone: "warning", icon: "info", to: "/workers/worker-1", category: "worker_disconnected", evidenceKind: "worker_registration", evidenceId: "worker-1", workflowId: null, stepId: null, workerId: "worker-1", observedAt: "2026-10-26T10:12:11Z", count: 1 }],
      hasMore: false,
      isPending: false,
      isError: false,
      isUnavailable: false,
    });
    renderPage();
    const section = screen.getByRole("region", { name: /Needs attention/ });
    expect(within(section).getByLabelText("0 active attention items")).toHaveTextContent("0");
    expect(within(section).getByText("Status unknown")).toBeInTheDocument();
    expect(within(section).getByText(/Coordinator did not provide lease recovery status/)).toBeInTheDocument();
  });

  it("explains when an expired worker still owns a running step", () => {
    hooks.attention.mockReturnValue({
      items: [{ title: "Worker lease expired", subtitle: "research_agent · Generate", tone: "warning", icon: "info", to: "/workflows/run-4", category: "worker_disconnected", evidenceKind: "worker_registration", evidenceId: "worker-4", workflowId: "run-4", stepId: "step-4", workerId: "worker-4", observedAt: "2026-10-26T10:12:11Z", state: "active", resolvedAt: null, resolutionReason: "An active workflow step remains assigned to this worker.", runName: "research_agent", recoveryWorkerId: null, count: 1 }],
      hasMore: false,
      isPending: false,
      isError: false,
      isUnavailable: false,
    });
    renderPage();

    const section = screen.getByRole("region", { name: /Needs attention/ });
    expect(within(section).getByLabelText("1 active attention item")).toHaveTextContent("1");
    expect(within(section).getByText("An active workflow step remains assigned to this worker.")).toBeInTheDocument();
  });

  it("hides single-page controls and shortens run IDs while preserving full timestamps on hover", () => {
    renderPage();
    openMore();
    expect(screen.queryByText(/Page 1 of 1/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy run ID run-1" })).toBeInTheDocument();
    const started = screen.getByText("customer_support").closest("tr")?.querySelector("time");
    expect(started).toHaveAttribute("title", expect.any(String));
  });

  it("shows measured KPIs and only charts backed by persisted time-series", () => {
    renderPage();
    expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument();
    expect(screen.getByText("3 of 4")).toBeInTheDocument();
    expect(screen.getByText("4")).toBeInTheDocument();
    expect(screen.getByText("Not enough runs in this window to chart (4 runs)")).toBeInTheDocument();
    openMore();
    expect(screen.getByRole("heading", { name: "Recent executions" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Failed runs/ })).toHaveAttribute("href", expect.stringContaining("status=FAILED"));
    expect(screen.getByRole("link", { name: /Failed runs/ })).toHaveAttribute("href", expect.stringContaining("window_seconds=3600"));
    expect(screen.getByRole("link", { name: /Failed runs/ })).toHaveAttribute("href", expect.stringContaining("as_of=2026-10-26T11%3A00%3A00Z"));
    expect(screen.getByRole("link", { name: /Failed runs/ })).toHaveAttribute("href", expect.stringContaining("time_basis=completed_at"));
    expect(screen.getAllByText(/research_agent/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/httpx.ReadError: timed out/)).not.toBeInTheDocument();
    expect(screen.queryByText(/2026-10-26 10:12:11.342/)).not.toBeInTheDocument();
  });

  it("shows sample count and a series-specific insufficient-sample reason in latency tooltips", () => {
    const bucket = { ...seriesData[1], p95: null, p99: null, latencySampleCount: 7 } as ChartDatum;
    render(<LatencyTooltip active label="10:30" payload={[{ payload: bucket }]} p50Availability="available" p95Availability="available" p99Availability="unavailable" />);
    const tooltip = screen.getByRole("tooltip");
    expect(within(tooltip).getByText("7 duration observations")).toBeInTheDocument();
    expect(within(tooltip).getByText("0.30s")).toBeInTheDocument();
    expect(within(tooltip).getByText("Needs ≥20 runs (have 7)")).toBeInTheDocument();
    expect(within(tooltip).getByText("Unavailable for this window")).toBeInTheDocument();
  });

  it("shows the P95 KPI unavailable reason and duration sample count", () => {
    const current = hooks.metrics.getMockImplementation()?.();
    hooks.metrics.mockReturnValue({
      ...current,
      metrics: {
        ...current.metrics,
        p95Latency: null,
        metadata: {
          ...current.metrics.metadata,
          p95_latency_ms: { availability: "unavailable", data_state: "unavailable", sample_count: 7, reason: "insufficient_samples" },
        },
      },
    });
    renderPage();
    const card = screen.getByText("P95 latency").closest("article");
    expect(card).not.toBeNull();
    expect(within(card as HTMLElement).getByText("Needs ≥20 runs (have 7)")).toBeInTheDocument();
  });

  it("shows the coordinator's overall health while preserving optional Redis status", () => {
    hooks.health.mockReturnValue({
      rows: [
        { label: "Coordinator", status: "Healthy", detail: "Ready", healthy: true, icon: "coordinator" },
        { label: "PostgreSQL", status: "Healthy", detail: "Connected", healthy: true, icon: "database" },
        { label: "Redis", status: "Not configured", detail: "Polling fallback active", healthy: null, icon: "redis" },
      ],
      health: { data: { status: "healthy" }, isPending: false, isError: false },
      isPending: false,
      isError: false,
    });
    renderPage();
    const section = screen.getByRole("region", { name: /System health/ });
    expect(section.querySelector(".health-badge")).toHaveTextContent("Healthy");
    expect(within(section).getByText(/polling fallback active/i)).toBeInTheDocument();
  });

  it("does not show cached healthy status after the health query fails", () => {
    const healthyRows = [
      { label: "Coordinator", status: "Healthy", detail: "Ready", healthy: true, icon: "coordinator" },
      { label: "PostgreSQL", status: "Healthy", detail: "Connected", healthy: true, icon: "database" },
    ];
    hooks.health.mockReturnValue({ rows: healthyRows, health: { data: { status: "healthy" }, isPending: false, isError: false }, isPending: false, isError: false });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    const tree = () => <QueryClientProvider client={client}><MemoryRouter><OverviewPage /></MemoryRouter></QueryClientProvider>;
    const view = render(tree());
    const section = screen.getByRole("region", { name: /System health/ });
    expect(section.querySelector(".health-badge")).toHaveTextContent("Healthy");

    hooks.health.mockReturnValue({ rows: healthyRows, health: { data: { status: "healthy" }, isPending: false, isError: true }, isPending: false, isError: true });
    view.rerender(tree());
    expect(section.querySelector(".health-badge")).toHaveTextContent("Unavailable");
    expect(within(section).getByRole("alert")).toHaveTextContent("Health checks are unavailable from the coordinator.");
    expect(section.querySelector(".health-badge")).not.toHaveTextContent("Healthy");
  });

  it("keeps event and trace availability independent", () => {
    hooks.evidence.mockReturnValue({ data: {
      attempts: [attempt],
      attemptsStatus: "available",
      events: [],
      timelineStatus: "unavailable",
      timelineError: true,
      spans: [],
      traceStatus: "available",
      traceError: false,
      eventsPaginationComplete: undefined,
      spansPaginationComplete: true,
      timelineDiagnosticStatus: undefined,
      timelineDiagnosticReasonCodes: undefined,
      timelineKnownLimitations: undefined,
      traceCaptureStatus: "complete",
      traceReasonCodes: [],
      traceKnownLimitations: [],
      inputAvailability: "unavailable",
      outputAvailability: "unavailable",
      logsAvailability: "unavailable",
      unavailableReason: "Raw payloads are not exposed.",
    }, isPending: false, isError: false });
    renderPage();
    fireEvent.click(screen.getByRole("tab", { name: "Events" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Persisted events are unavailable.");
    fireEvent.click(screen.getByRole("tab", { name: "Traces" }));
    expect(screen.getByText("No correlated diagnostic spans are present for this step in complete coordinator capture.")).toBeInTheDocument();
    expect(screen.queryByText("Persisted traces are unavailable.")).not.toBeInTheDocument();
  });

  it("filters recent runs by status and resets pagination when the window changes", () => {
    renderPage();
    openMore();
    fireEvent.change(screen.getByRole("combobox", { name: "Recent execution status" }), { target: { value: "FAILED" } });
    expect(hooks.recent).toHaveBeenLastCalledWith(metricSnapshot, "FAILED", 0, 5, "created_at_desc");
    fireEvent.change(screen.getByRole("combobox", { name: "Date range" }), { target: { value: "1h" } });
    expect(hooks.metrics).toHaveBeenLastCalledWith("1h");
    expect(hooks.series).toHaveBeenLastCalledWith("1h");
    expect(hooks.attention).toHaveBeenLastCalledWith("1h");
  });

  it("selects a real run and renders selected step attempt and persisted graph edges", () => {
    renderPage();
    openMore();
    fireEvent.click(screen.getByRole("button", { name: /Select step LLM Generate/ }));
    expect(hooks.evidence).toHaveBeenLastCalledWith("run-1", "step-model");
    expect(screen.getByText("Attempt 2")).toBeInTheDocument();
    expect(screen.getAllByText("python-1").length).toBeGreaterThan(0);
    expect(screen.getAllByText("HTTP_TIMEOUT").length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link", { name: /Open workflow run-1/ })[0]).toHaveAttribute("href", "/workflows/run-1");
    expect(document.querySelectorAll(".graph-edges > path")).toHaveLength(1);
  });

  it("shows loading attempts and traces instead of zero while evidence queries are pending", () => {
    hooks.evidence.mockReturnValue({ data: {
      attempts: [], attemptsStatus: "pending", events: [], timelineStatus: "pending", timelineError: false,
      spans: [], traceStatus: "pending", traceError: false, eventsPaginationComplete: undefined,
      spansPaginationComplete: undefined, timelineDiagnosticStatus: undefined, timelineDiagnosticReasonCodes: undefined,
      timelineKnownLimitations: undefined, traceCaptureStatus: undefined, traceReasonCodes: undefined,
      traceKnownLimitations: undefined, inputAvailability: "unavailable", outputAvailability: "unavailable",
      logsAvailability: "unavailable", unavailableReason: "Raw payloads are not exposed.",
    }, isPending: true, isError: false });
    renderPage();
    openMore();
    const stepSection = screen.getByRole("region", { name: /Step details/ });
    expect(stepSection.querySelector(".attempt-chip")).toHaveTextContent("Loading attempts");
    fireEvent.click(within(stepSection).getByRole("tab", { name: "Metrics" }));
    const metrics = within(stepSection).getByRole("tabpanel");
    expect(within(metrics).getAllByText("Loading")).toHaveLength(2);
    expect(within(metrics).queryByText("0")).not.toBeInTheDocument();
  });

  it("shows attempt and trace evidence as unavailable on query failures", () => {
    hooks.evidence.mockReturnValue({ data: {
      attempts: [], attemptsStatus: "unavailable", events: [], timelineStatus: "available", timelineError: false,
      spans: [], traceStatus: "unavailable", traceError: true, eventsPaginationComplete: true,
      spansPaginationComplete: undefined, timelineDiagnosticStatus: "complete", timelineDiagnosticReasonCodes: [],
      timelineKnownLimitations: [], traceCaptureStatus: undefined, traceReasonCodes: undefined,
      traceKnownLimitations: undefined, inputAvailability: "unavailable", outputAvailability: "unavailable",
      logsAvailability: "unavailable", unavailableReason: "Raw payloads are not exposed.",
    }, isPending: false, isError: true });
    renderPage();
    openMore();
    const stepSection = screen.getByRole("region", { name: /Step details/ });
    expect(stepSection.querySelector(".attempt-chip")).toHaveTextContent("Attempts unavailable");
    fireEvent.click(within(stepSection).getByRole("tab", { name: "Metrics" }));
    const metrics = within(stepSection).getByRole("tabpanel");
    expect(within(metrics).getAllByText("Unavailable")).toHaveLength(2);
    expect(within(metrics).queryByText("0")).not.toBeInTheDocument();
  });

  it("shows zero attempts and spans only after successful empty responses", () => {
    hooks.evidence.mockReturnValue({ data: {
      attempts: [], attemptsStatus: "available", events: [], timelineStatus: "available", timelineError: false,
      spans: [], traceStatus: "available", traceError: false, eventsPaginationComplete: true,
      spansPaginationComplete: true, timelineDiagnosticStatus: "complete", timelineDiagnosticReasonCodes: [],
      timelineKnownLimitations: [], traceCaptureStatus: "complete", traceReasonCodes: [],
      traceKnownLimitations: [], inputAvailability: "unavailable", outputAvailability: "unavailable",
      logsAvailability: "unavailable", unavailableReason: "Raw payloads are not exposed.",
    }, isPending: false, isError: false });
    renderPage();
    openMore();
    const stepSection = screen.getByRole("region", { name: /Step details/ });
    expect(stepSection.querySelector(".attempt-chip")).toHaveTextContent("No attempt recorded");
    fireEvent.click(within(stepSection).getByRole("tab", { name: "Metrics" }));
    const metrics = within(stepSection).getByRole("tabpanel");
    expect(within(metrics).getAllByText("0")).toHaveLength(2);
  });

  it("labels span duration totals as partial when pagination reaches the 1,000-span cap", () => {
    hooks.evidence.mockReturnValue({ data: {
      attempts: [attempt], attemptsStatus: "available", events: [], timelineStatus: "available", timelineError: false,
      spans: [{ event_id: "span-1", workflow_run_id: "run-1", step_id: "step-model", attempt_id: "attempt-2", operation_ref: "op-1", worker_id: "python-1", registration_generation: 1, fencing_token: 3, trace_id: "trace-1", span_id: "span-1", parent_span_id: null, span_sequence: 1, operation: "llm.generate", target: null, status: "completed", duration_ms: 900, error_category: null, fault_injected: false, result_count: null, top_k: null, dropped_count: 0, capture_complete: true, recorded_at: "2026-10-26T10:00:02Z" }],
      traceStatus: "available", traceError: false, eventsPaginationComplete: true, spansPaginationComplete: false,
      timelineDiagnosticStatus: "complete", timelineDiagnosticReasonCodes: [], timelineKnownLimitations: [],
      traceCaptureStatus: "complete", traceReasonCodes: [], traceKnownLimitations: [],
      inputAvailability: "unavailable", outputAvailability: "unavailable", logsAvailability: "unavailable",
      unavailableReason: "Raw payloads are not exposed.",
    }, isPending: false, isError: false });
    renderPage();
    openMore();
    const stepSection = screen.getByRole("region", { name: /Step details/ });
    fireEvent.click(within(stepSection).getByRole("tab", { name: "Metrics" }));
    const metrics = within(stepSection).getByRole("tabpanel");
    expect(within(metrics).getByText("At least 1 observed; first 1,000 workflow spans fetched, additional matches may exist")).toBeInTheDocument();
  });

  it("marks attempt counts as capped at the endpoint's 100-record limit", () => {
    const attempts = Array.from({ length: 100 }, (_, index) => ({ ...attempt, id: "attempt-" + index, attempt_number: index + 1 }));
    hooks.evidence.mockReturnValue({ data: {
      attempts, attemptsStatus: "available", events: [], timelineStatus: "available", timelineError: false,
      spans: [], traceStatus: "available", traceError: false, eventsPaginationComplete: true,
      spansPaginationComplete: true, timelineDiagnosticStatus: "complete", timelineDiagnosticReasonCodes: [],
      timelineKnownLimitations: [], traceCaptureStatus: "complete", traceReasonCodes: [],
      traceKnownLimitations: [], inputAvailability: "unavailable", outputAvailability: "unavailable",
      logsAvailability: "unavailable", unavailableReason: "Raw payloads are not exposed.",
    }, isPending: false, isError: false });
    renderPage();
    openMore();
    const stepSection = screen.getByRole("region", { name: /Step details/ });
    fireEvent.click(within(stepSection).getByRole("tab", { name: "Metrics" }));
    const metrics = within(stepSection).getByRole("tabpanel");
    expect(within(metrics).getByText("At least 100 returned; endpoint limit reached, additional attempts may exist")).toBeInTheDocument();
  });

  it("distinguishes coordinator failure and true empty results from zero-filled fake data", () => {
    hooks.metrics.mockReturnValue({ data: undefined, isPending: false, isError: true, refetch: vi.fn(), metrics: { totalRuns: null, successRate: null, failedRuns: null, p95Latency: null, retryRate: null, activeWorkers: null, pendingApprovals: null, queueDepth: null, metadata: {} } });
    hooks.series.mockReturnValue({ data: null, isPending: false, isError: true, activityAvailability: "unavailable", latencyAvailability: "unavailable", workerUtilizationAvailability: "unavailable" });
    hooks.failures.mockReturnValue({ data: null, isPending: false, isError: true, availability: "unavailable" });
    hooks.recent.mockReturnValue({ items: [], total: null, limit: 5, offset: 0, isPending: false, isError: true, isUnavailable: true });
    hooks.attention.mockReturnValue({ items: [], isPending: false, isError: true, isUnavailable: true });
    hooks.health.mockReturnValue({ rows: [{ label: "Coordinator", status: "Unavailable", detail: "Health endpoint unavailable", healthy: false, icon: "coordinator" }], health: { data: undefined, isPending: false, isError: true }, isPending: false, isError: true });
    hooks.graph.mockReturnValue({ data: undefined, isPending: false, isError: false });
    hooks.evidence.mockReturnValue({ data: undefined, isPending: false, isError: false });

    renderPage();
    expect(screen.getAllByText(/Coordinator metrics are unavailable/).length).toBeGreaterThan(0);
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    expect(screen.getByText(/Recent executions are unavailable from the coordinator/)).toBeInTheDocument();
    expect(screen.getByText(/Health checks are unavailable/)).toBeInTheDocument();
    expect(screen.queryByText("12,480")).not.toBeInTheDocument();
  });

  it("provides truthful empty charts when the database contains no observations", () => {
    hooks.series.mockReturnValue({ data: [], isPending: false, isError: false, activityAvailability: "available", latencyAvailability: "available", workerUtilizationAvailability: "unavailable" });
    hooks.failures.mockReturnValue({ data: [
      { label: "Timeout", count: 0, color: "var(--danger)", evidence: "structured" },
      { label: "Tool failure", count: 0, color: "var(--warning)", evidence: "structured" },
      { label: "Model failure", count: 0, color: "var(--info)", evidence: "structured" },
      { label: "Retrieval failure", count: 0, color: "var(--purple)", evidence: "structured" },
      { label: "Worker failure", count: 0, color: "var(--slate)", evidence: "structured" },
      { label: "Retry exhaustion", count: 0, color: "var(--warning)", evidence: "structured" },
      { label: "Unknown / unclassified", count: 0, color: "var(--muted)", evidence: "structured" },
    ], isPending: false, isError: false, availability: "available" });
    hooks.recent.mockReturnValue({ items: [], total: 0, limit: 5, offset: 0, isPending: false, isError: false, isUnavailable: false });
    hooks.attention.mockReturnValue({ items: [], isPending: false, isError: false, isUnavailable: false });
    renderPage();
    expect(screen.getByText(/No terminal workflow outcomes in this window/)).toBeInTheDocument();
    expect(screen.queryByText(/No persisted failures in this window/)).not.toBeInTheDocument();
    openMore();
    expect(screen.getByText(/No persisted executions match this window and filter/)).toBeInTheDocument();
    expect(screen.getByText(/No actionable items were reported/)).toBeInTheDocument();
  });

  it("does not turn all-zero persisted count buckets into visible sparkline bars", () => {
    hooks.metrics.mockReturnValue({
      data: metricSnapshot,
      isPending: false,
      isError: false,
      refetch: vi.fn(),
      metrics: {
        totalRuns: 0, successRate: 0, failedRuns: 0, p95Latency: null, retryRate: "0.0%",
        activeWorkers: "0 / 0", pendingApprovals: "0", queueDepth: "0",
        metadata: {
          total_runs: { availability: "available", data_state: "measured", sample_count: 0 },
          terminal_failed: { availability: "available", data_state: "measured", sample_count: 0 },
          success_rate: { availability: "available", data_state: "measured", sample_count: 0 },
        },
      },
    });
    hooks.series.mockReturnValue({
      ...hooks.series(),
      data: seriesData.map(point => ({ ...point, completed: 0, success: 0, failed: 0, cancelled: 0, totalRuns: 0 })),
      isPending: false,
      isError: false,
      runCreationAvailability: "available",
      failedSeriesAvailability: "available",
    });
    renderPage();
    expect(screen.getAllByText("0").length).toBeGreaterThan(0);
    expect(screen.queryByRole("img", { name: "Total runs trend" })).not.toBeInTheDocument();
    expect(screen.queryByRole("img", { name: "Failed runs trend" })).not.toBeInTheDocument();
  });

  it("shows a bounded attention count and keeps only evidence-linked attention rows", () => {
    const base = { title: "Persisted failure", subtitle: "run-2", tone: "danger", icon: "alert", to: "/workflows/run-2", category: "failed_workflow", evidenceKind: "workflow", workflowId: "run-2", stepId: null, workerId: null, observedAt: "2026-10-26T10:12:11Z", state: "active", count: 1 };
    hooks.attention.mockReturnValue({ items: Array.from({ length: 20 }, (_, index) => ({ ...base, evidenceId: "run-" + index })), hasMore: true, isPending: false, isError: false, isUnavailable: false });
    renderPage();
    const section = screen.getByRole("region", { name: /Needs attention/ });
    expect(within(section).getByText("20+")).toBeInTheDocument();
    expect(within(section).getAllByRole("link", { name: "Investigate" })[0]).toHaveAttribute("href", "/workflows/run-2");
    expect(within(section).queryByRole("link", { name: /View all/ })).not.toBeInTheDocument();
  });

  it("sums records represented by aggregated attention rows", () => {
    hooks.attention.mockReturnValue({
      items: [
        { title: "4 pending approvals", subtitle: "Awaiting operator decision", tone: "warning", icon: "hourglass", to: "/approvals", category: "pending_approvals", evidenceKind: "approvals", evidenceId: "pending", workflowId: null, stepId: null, workerId: null, observedAt: "2026-10-26T10:12:11Z", state: "active", count: 4 },
        { title: "2 failed workflows", subtitle: "Last hour", tone: "danger", icon: "alert", to: "/workflows?status=FAILED", category: "failed_workflow", evidenceKind: "workflow", evidenceId: "failures", workflowId: null, stepId: null, workerId: null, observedAt: "2026-10-26T10:12:11Z", state: "active", count: 2 },
      ],
      hasMore: false,
      isPending: false,
      isError: false,
      isUnavailable: false,
    });
    renderPage();
    const section = screen.getByRole("region", { name: /Needs attention/ });
    expect(within(section).getByText("6")).toBeInTheDocument();
  });

  it("keeps the attention badge unknown while loading, then shows the persisted count", () => {
    hooks.attention.mockReturnValue({ items: [], hasMore: false, isPending: true, isError: false, isUnavailable: false });
    renderPage();
    const section = screen.getByRole("region", { name: /Needs attention/ });
    expect(within(section).getByLabelText("Attention count loading")).toHaveTextContent("…");
    expect(within(section).queryByText("0")).not.toBeInTheDocument();

    hooks.attention.mockReturnValue({
      items: [{ title: "Persisted failed workflow", subtitle: "run-2", tone: "danger", icon: "alert", to: "/workflows/run-2", category: "failed_workflow", evidenceKind: "workflow", evidenceId: "run-2", workflowId: "run-2", stepId: null, workerId: null, observedAt: "2026-10-26T10:12:11Z", state: "active", count: 2 }],
      hasMore: false,
      isPending: false,
      isError: false,
      isUnavailable: false,
    });
    fireEvent.change(screen.getByRole("combobox", { name: "Date range" }), { target: { value: "6h" } });
    expect(within(section).getByLabelText("2 active attention items")).toHaveTextContent("2");
  });

  it("labels unavailable queue depth without replacing its database-ready definition", () => {
    const current = hooks.metrics.getMockImplementation()?.();
    hooks.metrics.mockReturnValue({
      ...current,
      metrics: {
        ...current.metrics,
        queueDepth: null,
        metadata: {
          ...current.metrics.metadata,
          queue_depth: { availability: "unavailable", data_state: "unavailable", sample_count: null },
        },
      },
    });
    renderPage();
    openMore();
    const card = screen.getByText("Queue depth").closest("article");
    expect(card).not.toBeNull();
    expect(within(card as HTMLElement).getByText("—")).toBeInTheDocument();
    expect(within(card as HTMLElement).getByText("Unavailable · runnable steps")).toBeInTheDocument();
  });

  it("shows coordinator capture metadata separately from capped pagination for empty events and nonempty traces", () => {
    hooks.evidence.mockReturnValue({ data: {
      attempts: [attempt],
      events: [],
      spans: [{ event_id: "span-1", workflow_run_id: "run-1", step_id: "step-model", attempt_id: "attempt-2", operation_ref: "op-1", worker_id: "python-1", registration_generation: 1, fencing_token: 3, trace_id: "trace-1", span_id: "span-1", parent_span_id: null, span_sequence: 1, operation: "llm.generate", target: null, status: "failed", duration_ms: 900, error_category: "timeout", fault_injected: false, result_count: null, top_k: null, dropped_count: 0, capture_complete: true, recorded_at: "2026-10-26T10:00:02Z" }],
      attemptsStatus: "available",
      timelineStatus: "available",
      timelineError: false,
      traceStatus: "available",
      traceError: false,
      eventsPaginationComplete: false,
      spansPaginationComplete: false,
      timelineDiagnosticStatus: "partial",
      timelineDiagnosticReasonCodes: ["diagnostic_attempt_count_mismatch"],
      timelineKnownLimitations: ["Timeline can omit diagnostic-only evidence."],
      traceCaptureStatus: "partial",
      traceReasonCodes: ["worker_reported_incomplete_capture"],
      traceKnownLimitations: ["Worker-reported dropped events are possible."],
      inputAvailability: "unavailable",
      outputAvailability: "unavailable",
      logsAvailability: "unavailable",
      unavailableReason: "No raw payloads are exposed.",
    }, isPending: false, isError: false });
    renderPage();
    openMore();
    fireEvent.click(screen.getByRole("tab", { name: "Events" }));
    expect(screen.getByText("Coordinator diagnostic capture:").parentElement).toHaveTextContent("partial");
    expect(screen.getByText("Capture reason codes: diagnostic_attempt_count_mismatch")).toBeInTheDocument();
    expect(screen.getByText(/Pagination limit reached: fetched the first 1,000 workflow timeline records/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Traces" }));
    expect(screen.getByText("llm.generate")).toBeInTheDocument();
    expect(screen.getByText("Coordinator trace capture:").parentElement).toHaveTextContent("partial");
    expect(screen.getByText("Capture reason codes: worker_reported_incomplete_capture")).toBeInTheDocument();
    expect(screen.getByText(/Pagination limit reached: fetched the first 1,000 workflow trace records/)).toBeInTheDocument();
  });

  it("reports no event or trace matches only when capture and pagination both completed", () => {
    hooks.evidence.mockReturnValue({ data: { attempts: [attempt], attemptsStatus: "available", events: [], timelineStatus: "available", timelineError: false, spans: [], traceStatus: "available", traceError: false, eventsPaginationComplete: true, spansPaginationComplete: true, timelineDiagnosticStatus: "complete", timelineDiagnosticReasonCodes: [], timelineKnownLimitations: [], traceCaptureStatus: "complete", traceReasonCodes: [], traceKnownLimitations: [], inputAvailability: "unavailable", outputAvailability: "unavailable", logsAvailability: "unavailable", unavailableReason: "No raw payloads are exposed." }, isPending: false, isError: false });
    renderPage();
    openMore();
    fireEvent.click(screen.getByRole("tab", { name: "Events" }));
    expect(screen.getByText("No persisted workflow events are correlated with this step.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Traces" }));
    expect(screen.getByText("No correlated diagnostic spans are present for this step in complete coordinator capture.")).toBeInTheDocument();
  });

  it("does not claim empty traces when coordinator capture is partial even if pagination ended", () => {
    hooks.evidence.mockReturnValue({ data: { attempts: [attempt], attemptsStatus: "available", events: [], timelineStatus: "available", timelineError: false, spans: [], traceStatus: "available", traceError: false, eventsPaginationComplete: true, spansPaginationComplete: true, timelineDiagnosticStatus: "complete", timelineDiagnosticReasonCodes: [], timelineKnownLimitations: [], traceCaptureStatus: "partial", traceReasonCodes: ["worker_reported_incomplete_capture"], traceKnownLimitations: ["Some span records may be missing."], inputAvailability: "unavailable", outputAvailability: "unavailable", logsAvailability: "unavailable", unavailableReason: "No raw payloads are exposed." }, isPending: false, isError: false });
    renderPage();
    openMore();
    fireEvent.click(screen.getByRole("tab", { name: "Traces" }));
    expect(screen.getByText(/No matching spans were returned for this step/)).toBeInTheDocument();
    expect(screen.getByText(/Coordinator capture is partial and pagination coverage is complete; absence is not confirmed/)).toBeInTheDocument();
    expect(screen.queryByText("No correlated diagnostic spans are present for this step in complete coordinator capture.")).not.toBeInTheDocument();
  });
});
