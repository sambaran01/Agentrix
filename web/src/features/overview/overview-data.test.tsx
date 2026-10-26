import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import type { ConsoleHealthResponse, ConsoleMetricsResponse, MetricMetadata } from "@/lib/types";
import {
  bucketSecondsForWindow,
  failureCategoriesForSnapshot,
  metricsForSnapshot,
  useExecutionSeries,
  useNeedsAttention,
  useOverviewMetrics,
  useRecentExecutions,
  useRunGraph,
  useStepEvidence,
  useSystemHealth,
} from "@/features/overview/overview-data";

vi.mock("@/lib/api", () => ({
  api: {
    getConsoleMetrics: vi.fn(),
    getConsoleHealth: vi.fn(),
    getReadiness: vi.fn(),
    getVersion: vi.fn(),
    listConsoleWorkflows: vi.fn(),
    listConsoleAttention: vi.fn(),
    getWorkflowGraph: vi.fn(),
    listSteps: vi.fn(),
    listAttempts: vi.fn(),
    getTimeline: vi.fn(),
    getTrace: vi.fn(),
  },
}));

const metadata = Object.fromEntries([
  "total_runs",
  "terminal_completed",
  "terminal_failed",
  "terminal_cancelled",
  "success_rate",
  "p50_latency_ms",
  "p95_latency_ms",
  "p99_latency_ms",
  "retry_rate",
  "scheduled_retry_count",
  "registered_workers",
  "healthy_workers",
  "active_slots",
  "capacity_slots",
  "pending_approvals",
  "queue_depth",
  "activity",
  "latency_series",
  "run_creation_series",
  "retry_series",
  "pending_approval_series",
  "failure_categories",
  "worker_utilization_history",
  "queue_depth_history",
].map((key): [string, MetricMetadata] => [key, {
  data_state: "measured",
  availability: "available",
  source: "persisted test observation",
  unit: "count",
  sample_count: 40,
}])) as Record<string, MetricMetadata>;
metadata.worker_utilization_history = {
  ...metadata.worker_utilization_history!,
  data_state: "unavailable",
  availability: "unavailable",
  sample_count: 0,
  reason: "historical_samples_not_recorded",
};
metadata.queue_depth_history = {
  ...metadata.queue_depth_history!,
  data_state: "unavailable",
  availability: "unavailable",
  sample_count: 0,
  reason: "historical_samples_not_recorded",
};

const snapshot: ConsoleMetricsResponse = {
  as_of: "2026-10-26T12:00:00Z",
  window_start: "2026-10-26T11:00:00Z",
  window_seconds: 3_600,
  bucket_seconds: 60,
  total_runs: 11,
  terminal_completed: 7,
  terminal_failed: 1,
  terminal_cancelled: 0,
  terminal_sample_count: 8,
  success_rate: 87.5,
  p50_latency_ms: 920,
  p95_latency_ms: 1_420,
  p99_latency_ms: 1_910,
  latency_sample_count: 40,
  p95_latency_sample_count: 30,
  p99_latency_sample_count: 40,
  retry_attempt_count: 2,
  started_attempt_count: 12,
  scheduled_retry_count: 3,
  retry_rate: 16.7,
  registered_workers: 4,
  healthy_workers: 3,
  active_slots: 2,
  capacity_slots: 8,
  pending_approvals: 1,
  queue_depth: 2,
  queue_depth_availability: "available",
  failure_categories: [{ category: "timeout", count: 1, diagnostic_evidence_used: true }],
  activity: [{ bucket_start: "2026-10-26T11:00:00Z", completed: 7, failed: 1, cancelled: 0 }],
  latency_series: [{ bucket_start: "2026-10-26T11:00:00Z", sample_count: 30, p50_latency_ms: 920, p95_latency_ms: 1_420, p99_latency_ms: 1_910 }],
  run_creation_series: [{ bucket_start: "2026-10-26T11:00:00Z", count: 11 }],
  retry_series: [{ bucket_start: "2026-10-26T11:00:00Z", retry_attempt_count: 2, started_attempt_count: 12, retry_rate: 16.7 }],
  pending_approval_series: [{ bucket_start: "2026-10-26T11:00:00Z", count: 1 }],
  worker_utilization_availability: "unavailable",
  queue_history_availability: "unavailable",
  metric_metadata: metadata,
};

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe("real overview data adapters", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.history.replaceState(null, "", "/");
  });

  it("bounds chart buckets to the coordinator maximum", () => {
    expect(bucketSecondsForWindow(3_600)).toBe(60);
    expect(Math.ceil(2_592_000 / bucketSecondsForWindow(2_592_000))).toBeLessThanOrEqual(256);
  });

  it("uses real persisted metrics on / and ignores the old demo query parameter", async () => {
    vi.mocked(api.getConsoleMetrics).mockResolvedValue(snapshot);
    const observed: Array<OverviewMetricsResult> = [];

    for (const path of ["/", "/?demo=true"]) {
      window.history.replaceState(null, "", path);
      const { result, unmount } = renderHook(() => useOverviewMetrics("1h"), { wrapper });
      await waitFor(() => expect(result.current.data?.as_of).toBe(snapshot.as_of));
      observed.push({
        totalRuns: result.current.metrics.totalRuns,
        successRate: result.current.metrics.successRate,
        failedRuns: result.current.metrics.failedRuns,
      });
      unmount();
    }

    expect(api.getConsoleMetrics).toHaveBeenNthCalledWith(1, 3_600, 60, expect.any(AbortSignal));
    expect(api.getConsoleMetrics).toHaveBeenNthCalledWith(2, 3_600, 60, expect.any(AbortSignal));
    expect(observed).toEqual([
      { totalRuns: 11, successRate: 87.5, failedRuns: 1 },
      { totalRuns: 11, successRate: 87.5, failedRuns: 1 },
    ]);
  });

  it("suppresses cached KPI values after a metrics refresh fails", async () => {
    vi.mocked(api.getConsoleMetrics)
      .mockResolvedValueOnce(snapshot)
      .mockRejectedValueOnce(new Error("coordinator unavailable"));
    const { result } = renderHook(() => useOverviewMetrics("1h"), { wrapper });
    await waitFor(() => expect(result.current.metrics.totalRuns).toBe(11));

    await result.current.refetch();

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.data).toBeUndefined();
    expect(result.current.metrics).toMatchObject({
      totalRuns: null,
      successRate: null,
      failedRuns: null,
    });
  });

  it("clears stale health after a refresh failure and preserves not-configured Redis semantics", async () => {
    const health: ConsoleHealthResponse = {
      as_of: snapshot.as_of,
      status: "healthy",
      components: {
        coordinator: { status: "healthy", detail: "Coordinator available" },
        postgres: { status: "healthy", detail: "PostgreSQL available" },
        pgvector: { status: "healthy", detail: "pgvector available" },
        redis: { status: "not_configured", detail: "Redis is not configured; PostgreSQL polling remains active.", polling_fallback_active: true },
        rust_workers: { status: "healthy", detail: "Workers available", healthy_count: 1, registered_count: 1 },
        python_workers: { status: "healthy", detail: "Workers available", healthy_count: 1, registered_count: 1 },
      },
    };
    vi.mocked(api.getReadiness).mockResolvedValue({ status: "ready" });
    vi.mocked(api.getVersion).mockResolvedValue({ service: "coordinator", version: "0.6.0" });
    vi.mocked(api.getConsoleHealth)
      .mockResolvedValueOnce(health)
      .mockRejectedValueOnce(new Error("coordinator unavailable"));
    const { result } = renderHook(() => useSystemHealth(), { wrapper });
    await waitFor(() => expect(result.current.rows[0]?.status).toBe("Healthy"));
    expect(result.current.rows.find((row) => row.label === "Redis")?.detail).toBe(
      "Redis is not configured; PostgreSQL polling remains active.",
    );

    await result.current.health.refetch();

    await waitFor(() => expect(result.current.health.isError).toBe(true));
    expect(result.current.rows.every((row) => row.status === "Unavailable")).toBe(true);
  });

  it("keeps successful empty observations at zero and unavailable rates null", () => {
    const empty: ConsoleMetricsResponse = {
      ...snapshot,
      total_runs: 0,
      terminal_completed: 0,
      terminal_failed: 0,
      terminal_cancelled: 0,
      terminal_sample_count: 0,
      success_rate: null,
      p50_latency_ms: null,
      p95_latency_ms: null,
      p99_latency_ms: null,
      latency_sample_count: 0,
      p95_latency_sample_count: 0,
      p99_latency_sample_count: 0,
      retry_attempt_count: 0,
      started_attempt_count: 0,
      retry_rate: null,
      registered_workers: 0,
      healthy_workers: 0,
      active_slots: 0,
      capacity_slots: 0,
      pending_approvals: 0,
      queue_depth: 0,
      failure_categories: [],
      activity: [],
      latency_series: [],
      run_creation_series: [],
      retry_series: [],
      pending_approval_series: [],
      metric_metadata: {
        ...metadata,
        success_rate: { ...metadata.success_rate!, availability: "unavailable", data_state: "unavailable", sample_count: 0, reason: "no_terminal_observations" },
        p95_latency_ms: { ...metadata.p95_latency_ms!, availability: "unavailable", data_state: "unavailable", sample_count: 0, reason: "insufficient_samples" },
        retry_rate: { ...metadata.retry_rate!, availability: "unavailable", data_state: "unavailable", sample_count: 0, reason: "no_started_attempts" },
      },
    };
    const metrics = metricsForSnapshot(empty);
    expect(metrics.totalRuns).toBe(0);
    expect(metrics.failedRuns).toBe(0);
    expect(metrics.successRate).toBeNull();
    expect(metrics.p95Latency).toBeNull();
    expect(metrics.retryRate).toBeNull();
    expect(metrics.pendingApprovals).toBe("0");
    expect(metrics.queueDepth).toBe("0");
  });

  it("does not convert coordinator errors into empty metrics", async () => {
    vi.mocked(api.getConsoleMetrics).mockRejectedValue(new Error("coordinator unavailable"));
    const { result } = renderHook(() => useOverviewMetrics("1h"), { wrapper });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.data).toBeUndefined();
    expect(result.current.metrics.totalRuns).toBeNull();
    expect(result.current.metrics.failedRuns).toBeNull();
  });

  it("joins only real persisted time buckets and leaves historical worker utilization unavailable", async () => {
    vi.mocked(api.getConsoleMetrics).mockResolvedValue(snapshot);
    const { result } = renderHook(() => useExecutionSeries("1h"), { wrapper });

    await waitFor(() => expect(result.current.data).toHaveLength(1));
    expect(result.current.data?.[0]).toMatchObject({
      bucketStart: "2026-10-26T11:00:00Z",
      completed: 7,
      failed: 1,
      totalRuns: 11,
      p95: 1.42,
      retryRate: 16.7,
      pendingApprovals: 1,
      active: null,
      available: null,
    });
    expect(result.current.workerUtilizationAvailability).toBe("unavailable");
  });

  it("binds recent runs to the exact metrics window and exposes actual start/duration/worker evidence", async () => {
    vi.mocked(api.listConsoleWorkflows).mockResolvedValue({
      as_of: snapshot.as_of,
      window_start: snapshot.window_start,
      window_seconds: snapshot.window_seconds,
      items: [{
        id: "run-1",
        name: "persisted-workflow",
        status: "FAILED",
        created_at: "2026-10-26T11:00:00Z",
        updated_at: "2026-10-26T11:00:05Z",
        completed_at: "2026-10-26T11:00:05Z",
        started_at: "2026-10-26T11:00:01Z",
        duration_ms: 4_000,
        worker_id: "worker-1",
        error_code: "timeout",
        step_count: 1,
        attempt_count: 2,
        retry_count: 1,
      }],
      limit: 5,
      offset: 0,
      total: 1,
      sort: "created_at_desc",
      time_basis: "created_at",
    });
    const { result } = renderHook(() => useRecentExecutions(snapshot, "FAILED", 0, 5), { wrapper });

    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(result.current.items[0]).toMatchObject({
      id: "run-1",
      startedAt: "2026-10-26T11:00:01Z",
      duration: "4.00s",
      retries: 1,
      workerId: "worker-1",
    });
    expect(api.listConsoleWorkflows).toHaveBeenCalledWith({
      windowSeconds: 3_600,
      asOf: snapshot.as_of,
      status: "FAILED",
      sort: "created_at_desc",
      timeBasis: "created_at",
      limit: 5,
      offset: 0,
    }, expect.any(AbortSignal));
  });

  it("maps failure categories only from the server's structured evidence", () => {
    expect(failureCategoriesForSnapshot(snapshot)).toEqual([
      { label: "Timeout", count: 1, color: "var(--danger)", evidence: "partial" },
    ]);
    expect(failureCategoriesForSnapshot({
      ...snapshot,
      metric_metadata: {
        ...metadata,
        failure_categories: { ...metadata.failure_categories!, availability: "unavailable", data_state: "unavailable", reason: "source_unavailable" },
      },
    })).toBeNull();
  });

  it("does not render empty failure categories as activity", () => {
    expect(failureCategoriesForSnapshot({
      ...snapshot,
      terminal_failed: 0,
      failure_categories: snapshot.failure_categories.map((item) => ({
        ...item,
        count: 0,
      })),
    })).toEqual([]);
  });

  it("loads every persisted step within the workflow's supported 256-step bound", async () => {
    const graph = {
      workflow_id: "run-1",
      nodes: [],
    };
    const makePage = (offset: number, count: number) => Array.from({ length: count }, (_, index) => ({
      id: `step-${offset + index}`,
      workflow_run_id: "run-1",
      ordinal: offset + index,
      name: `Step ${offset + index}`,
      handler_id: "test.handler",
      status: "COMPLETED" as const,
      retry_policy: {},
      next_eligible_at: null,
      created_at: snapshot.as_of,
      updated_at: snapshot.as_of,
      completed_at: snapshot.as_of,
      version: 1,
    }));
    vi.mocked(api.getWorkflowGraph).mockResolvedValue(graph);
    vi.mocked(api.listSteps)
      .mockResolvedValueOnce(makePage(0, 100))
      .mockResolvedValueOnce(makePage(100, 100))
      .mockResolvedValueOnce(makePage(200, 56));
    const { result } = renderHook(() => useRunGraph("run-1"), { wrapper });

    await waitFor(() => expect(result.current.data?.steps).toHaveLength(256));
    expect(api.listSteps).toHaveBeenNthCalledWith(1, "run-1", { limit: 100, offset: 0 }, expect.any(AbortSignal));
    expect(api.listSteps).toHaveBeenNthCalledWith(2, "run-1", { limit: 100, offset: 100 }, expect.any(AbortSignal));
    expect(api.listSteps).toHaveBeenNthCalledWith(3, "run-1", { limit: 100, offset: 200 }, expect.any(AbortSignal));
  });

  it("loads needs-attention evidence from the bounded coordinator API", async () => {
    vi.mocked(api.listConsoleAttention).mockResolvedValue({
      as_of: snapshot.as_of,
      window_start: snapshot.window_start,
      window_seconds: snapshot.window_seconds,
      items: [{
        category: "pending_approvals",
        title: "Approval required",
        subtitle: "Awaiting operator decision",
        severity: "warning",
        evidence_kind: "approvals",
        evidence_id: "pending-approvals",
        workflow_id: "run-1",
        step_id: "step-1",
        worker_id: null,
        observed_at: "2026-10-26T11:00:00Z",
        count: 1,
        link_kind: "approvals",
      }],
      limit: 20,
      has_more: false,
    });
    const { result } = renderHook(() => useNeedsAttention("1h"), { wrapper });

    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(result.current.items[0]).toMatchObject({
      title: "Approval required",
      icon: "hourglass",
      tone: "warning",
      to: "/approvals",
      evidenceId: "pending-approvals",
    });
    expect(api.listConsoleAttention).toHaveBeenCalledWith(20, 3_600, expect.any(AbortSignal));
  });

  it("queries bounded persisted evidence for a specific run and step", async () => {
    vi.mocked(api.listAttempts).mockResolvedValue([{
      id: "attempt-1", workflow_run_id: "run-1", step_id: "step-1", attempt_number: 1,
      worker_id: "worker-1", fencing_token: 1, status: "FAILED",
      started_at: "2026-10-26T11:00:01Z", heartbeat_at: "2026-10-26T11:00:02Z",
      lease_expires_at: "2026-10-26T11:00:30Z", completed_at: "2026-10-26T11:00:05Z",
      error_code: "timeout", outcome_category: "TIMEOUT", retry_decision: "SCHEDULED",
      next_eligible_at: null, lease_lost_at: null, handler_started_at: "2026-10-26T11:00:01Z",
    }]);
    vi.mocked(api.getTimeline).mockResolvedValue({
      workflow_id: "run-1", trace_id: "trace-1", limit: 100, offset: 0,
      diagnostic_status: "partial", diagnostic_reason_codes: ["diagnostic_attempt_count_mismatch"], diagnostic_known_limitations: ["Diagnostic spans can be dropped by bounded capture."],
      entries: [{
        event_id: "event-1", sort_id: "event-1", occurred_at: "2026-10-26T11:00:05Z",
        recorded_at: "2026-10-26T11:00:05Z", event_type: "step.failed", step_id: "step-1",
        attempt_id: "attempt-1", operation_ref: null, worker_id: "worker-1", sequence: 2,
        status: "FAILED", source: "workflow_event", trace_id: "trace-1", span_id: null,
        parent_span_id: null, duration_ms: null, error_category: "timeout", fault_injected: null,
        result_count: null, top_k: null, span_sequence: null,
      }],
    });
    vi.mocked(api.getTrace).mockResolvedValue({
      workflow_id: "run-1", trace_id: "trace-1", limit: 100, offset: 0,
      status: "partial", reason_codes: ["worker_reported_incomplete_capture"], known_limitations: ["Span payloads are redacted."],
      spans: [{
        event_id: "span-1", workflow_run_id: "run-1", step_id: "step-1", attempt_id: "attempt-1",
        operation_ref: "fingerprint", worker_id: "worker-1", registration_generation: 1,
        fencing_token: 1, trace_id: "trace-1", span_id: "span-1", parent_span_id: null,
        span_sequence: 1, operation: "attempt", target: null, status: "error", duration_ms: 4_000,
        error_category: "timeout", fault_injected: false, result_count: null, top_k: null,
        dropped_count: 0, capture_complete: true, recorded_at: "2026-10-26T11:00:05Z",
      }],
    });

    const { result } = renderHook(() => useStepEvidence("run-1", "step-1"), { wrapper });
    await waitFor(() => {
      expect(result.current.data?.attempts).toHaveLength(1);
      expect(result.current.data?.timelineStatus).toBe("available");
      expect(result.current.data?.traceStatus).toBe("available");
    });
    expect(result.current.data?.events).toHaveLength(1);
    expect(result.current.data?.spans).toHaveLength(1);
    expect(result.current.data?.attemptsStatus).toBe("available");
    expect(result.current.data?.inputAvailability).toBe("unavailable");
    expect(result.current.data?.logsAvailability).toBe("unavailable");
    expect(api.listAttempts).toHaveBeenCalledWith("run-1", "step-1", { limit: 100 }, expect.any(AbortSignal));
    expect(result.current.data?.eventsPaginationComplete).toBe(true);
    expect(result.current.data?.spansPaginationComplete).toBe(true);
    expect(result.current.data?.traceCaptureStatus).toBe("partial");
    expect(result.current.data?.traceReasonCodes).toEqual(["worker_reported_incomplete_capture"]);
    expect(result.current.data?.traceKnownLimitations).toEqual(["Span payloads are redacted."]);
    expect(result.current.data?.timelineDiagnosticStatus).toBe("partial");
    expect(result.current.data?.timelineDiagnosticReasonCodes).toEqual(["diagnostic_attempt_count_mismatch"]);
    expect(result.current.data?.timelineKnownLimitations).toEqual(["Diagnostic spans can be dropped by bounded capture."]);
    expect(api.getTimeline).toHaveBeenCalledWith("run-1", { limit: 100, offset: 0 }, expect.any(AbortSignal));
    expect(api.getTrace).toHaveBeenCalledWith("run-1", { limit: 100, offset: 0 }, expect.any(AbortSignal));
  });

  it("keeps persisted events and attempts available when trace capture cannot be fetched", async () => {
    vi.mocked(api.listAttempts).mockResolvedValue([]);
    vi.mocked(api.getTimeline).mockResolvedValue({
      workflow_id: "run-1", trace_id: "trace-1", limit: 100, offset: 0,
      diagnostic_status: "complete", diagnostic_reason_codes: [], diagnostic_known_limitations: [],
      entries: [{
        event_id: "event-1", sort_id: "event-1", occurred_at: snapshot.as_of, recorded_at: snapshot.as_of,
        event_type: "step.completed", step_id: "step-1", attempt_id: null, operation_ref: null,
        worker_id: "worker-1", sequence: 1, status: "COMPLETED", source: "workflow_event",
        trace_id: "trace-1", span_id: null, parent_span_id: null, duration_ms: null,
        error_category: null, fault_injected: null, result_count: null, top_k: null, span_sequence: null,
      }],
    });
    vi.mocked(api.getTrace).mockRejectedValue(new Error("Trace service unavailable"));

    const { result } = renderHook(() => useStepEvidence("run-1", "step-1"), { wrapper });
    await waitFor(() => {
      expect(result.current.data?.timelineStatus).toBe("available");
      expect(result.current.data?.traceStatus).toBe("unavailable");
      expect(result.current.data?.attemptsStatus).toBe("available");
    });

    expect(result.current.data?.events.map((event) => event.event_id)).toEqual(["event-1"]);
    expect(result.current.data?.spans).toEqual([]);
    expect(result.current.data?.traceError).toBe(true);
    expect(result.current.data?.eventsPaginationComplete).toBe(true);
    expect(result.current.data?.spansPaginationComplete).toBeUndefined();
    expect(result.current.isError).toBe(false);
  });

  it("keeps trace spans and attempts available when workflow timeline cannot be fetched", async () => {
    vi.mocked(api.listAttempts).mockResolvedValue([]);
    vi.mocked(api.getTimeline).mockRejectedValue(new Error("Timeline service unavailable"));
    vi.mocked(api.getTrace).mockResolvedValue({
      workflow_id: "run-1", trace_id: "trace-1", limit: 100, offset: 0,
      status: "complete", reason_codes: [], known_limitations: [],
      spans: [{
        event_id: "span-1", workflow_run_id: "run-1", step_id: "step-1", attempt_id: "attempt-1",
        operation_ref: "fingerprint", worker_id: "worker-1", registration_generation: 1,
        fencing_token: 1, trace_id: "trace-1", span_id: "span-1", parent_span_id: null,
        span_sequence: 1, operation: "attempt", target: null, status: "ok", duration_ms: 5,
        error_category: null, fault_injected: false, result_count: null, top_k: null,
        dropped_count: 0, capture_complete: true, recorded_at: snapshot.as_of,
      }],
    });

    const { result } = renderHook(() => useStepEvidence("run-1", "step-1"), { wrapper });
    await waitFor(() => {
      expect(result.current.data?.timelineStatus).toBe("unavailable");
      expect(result.current.data?.traceStatus).toBe("available");
      expect(result.current.data?.attemptsStatus).toBe("available");
    });

    expect(result.current.data?.events).toEqual([]);
    expect(result.current.data?.spans.map((span) => span.event_id)).toEqual(["span-1"]);
    expect(result.current.data?.timelineError).toBe(true);
    expect(result.current.data?.eventsPaginationComplete).toBeUndefined();
    expect(result.current.data?.spansPaginationComplete).toBe(true);
    expect(result.current.isError).toBe(false);
  });

  it("paginates persisted timeline and trace evidence to find the selected step", async () => {
    vi.mocked(api.listAttempts).mockResolvedValue([]);
    const eventFor = (eventId: string, stepId: string) => ({
      event_id: eventId, sort_id: eventId, occurred_at: snapshot.as_of,
      recorded_at: snapshot.as_of, event_type: "step.completed", step_id: stepId,
      attempt_id: null, operation_ref: null, worker_id: null, sequence: 1,
      status: "COMPLETED", source: "workflow_event", trace_id: "trace-1", span_id: null,
      parent_span_id: null, duration_ms: null, error_category: null, fault_injected: null,
      result_count: null, top_k: null, span_sequence: null,
    });
    const spanFor = (eventId: string, stepId: string) => ({
      event_id: eventId, workflow_run_id: "run-1", step_id: stepId, attempt_id: "attempt-1",
      operation_ref: "fingerprint", worker_id: "worker-1", registration_generation: 1,
      fencing_token: 1, trace_id: "trace-1", span_id: eventId, parent_span_id: null,
      span_sequence: 1, operation: "attempt", target: null, status: "ok", duration_ms: 5,
      error_category: null, fault_injected: false, result_count: null, top_k: null,
      dropped_count: 0, capture_complete: true, recorded_at: snapshot.as_of,
    });
    vi.mocked(api.getTimeline).mockImplementation((_workflowId, query) => Promise.resolve({
      workflow_id: "run-1", trace_id: "trace-1", limit: 100, offset: query?.offset ?? 0,
      diagnostic_status: "complete", diagnostic_reason_codes: [], diagnostic_known_limitations: [],
      entries: query?.offset === 0
        ? Array.from({ length: 100 }, (_, index) => eventFor(`other-${index}`, "step-other"))
        : [eventFor("target-event", "step-1")],
    }));
    vi.mocked(api.getTrace).mockImplementation((_workflowId, query) => Promise.resolve({
      workflow_id: "run-1", trace_id: "trace-1", limit: 100, offset: query?.offset ?? 0,
      status: "complete", reason_codes: [], known_limitations: [],
      spans: query?.offset === 0
        ? Array.from({ length: 100 }, (_, index) => spanFor(`other-${index}`, "step-other"))
        : [spanFor("target-span", "step-1")],
    }));

    const { result } = renderHook(() => useStepEvidence("run-1", "step-1"), { wrapper });
    await waitFor(() => {
      expect(result.current.data?.events).toHaveLength(1);
      expect(result.current.data?.timelineStatus).toBe("available");
      expect(result.current.data?.traceStatus).toBe("available");
    });

    expect(result.current.data?.events[0]?.event_id).toBe("target-event");
    expect(result.current.data?.spans[0]?.event_id).toBe("target-span");
    expect(result.current.data?.eventsPaginationComplete).toBe(true);
    expect(result.current.data?.spansPaginationComplete).toBe(true);
    expect(api.getTimeline).toHaveBeenCalledTimes(2);
    expect(api.getTrace).toHaveBeenCalledTimes(2);
    expect(api.getTimeline).toHaveBeenNthCalledWith(2, "run-1", { limit: 100, offset: 100 }, expect.any(AbortSignal));
    expect(api.getTrace).toHaveBeenNthCalledWith(2, "run-1", { limit: 100, offset: 100 }, expect.any(AbortSignal));
  });

  it("reuses workflow-scoped timeline and trace pages when the selected step changes", async () => {
    vi.mocked(api.listAttempts).mockResolvedValue([]);
    const eventFor = (stepId: string) => ({
      event_id: `event-${stepId}`, sort_id: `event-${stepId}`, occurred_at: snapshot.as_of,
      recorded_at: snapshot.as_of, event_type: "step.completed", step_id: stepId,
      attempt_id: null, operation_ref: null, worker_id: null, sequence: 1,
      status: "COMPLETED", source: "workflow_event", trace_id: "trace-1", span_id: null,
      parent_span_id: null, duration_ms: null, error_category: null, fault_injected: null,
      result_count: null, top_k: null, span_sequence: null,
    });
    const spanFor = (stepId: string) => ({
      event_id: `span-${stepId}`, workflow_run_id: "run-1", step_id: stepId, attempt_id: "attempt-1",
      operation_ref: "fingerprint", worker_id: "worker-1", registration_generation: 1,
      fencing_token: 1, trace_id: "trace-1", span_id: `span-${stepId}`, parent_span_id: null,
      span_sequence: 1, operation: "attempt", target: null, status: "ok", duration_ms: 5,
      error_category: null, fault_injected: false, result_count: null, top_k: null,
      dropped_count: 0, capture_complete: true, recorded_at: snapshot.as_of,
    });
    vi.mocked(api.getTimeline).mockResolvedValue({
      workflow_id: "run-1", trace_id: "trace-1", limit: 100, offset: 0,
      diagnostic_status: "complete", diagnostic_reason_codes: [], diagnostic_known_limitations: [],
      entries: [eventFor("step-1"), eventFor("step-2")],
    });
    vi.mocked(api.getTrace).mockResolvedValue({
      workflow_id: "run-1", trace_id: "trace-1", limit: 100, offset: 0,
      status: "complete", reason_codes: [], known_limitations: [],
      spans: [spanFor("step-1"), spanFor("step-2")],
    });

    const { result, rerender } = renderHook(({ stepId }) => useStepEvidence("run-1", stepId), {
      initialProps: { stepId: "step-1" },
      wrapper,
    });
    await waitFor(() => expect(result.current.data?.events[0]?.step_id).toBe("step-1"));
    rerender({ stepId: "step-2" });
    await waitFor(() => expect(result.current.data?.events[0]?.step_id).toBe("step-2"));

    expect(result.current.data?.spans[0]?.step_id).toBe("step-2");
    expect(api.listAttempts).toHaveBeenCalledTimes(2);
    expect(api.getTimeline).toHaveBeenCalledTimes(1);
    expect(api.getTrace).toHaveBeenCalledTimes(1);
  });

  it("keeps coordinator trace capture status separate from the 1,000-row pagination cap", async () => {
    vi.mocked(api.listAttempts).mockResolvedValue([]);
    vi.mocked(api.getTimeline).mockImplementation((_workflowId, query) => Promise.resolve({
      workflow_id: "run-1", trace_id: "trace-1", limit: 100, offset: query?.offset ?? 0,
      diagnostic_status: "partial", diagnostic_reason_codes: ["diagnostic_attempt_count_mismatch"],
      diagnostic_known_limitations: ["Diagnostic records may be dropped."],
      entries: Array.from({ length: 100 }, (_, index) => ({
        event_id: `event-${query?.offset ?? 0}-${index}`, sort_id: `event-${query?.offset ?? 0}-${index}`,
        occurred_at: snapshot.as_of, recorded_at: snapshot.as_of, event_type: "step.completed",
        step_id: "other-step", attempt_id: null, operation_ref: null, worker_id: null, sequence: index,
        status: "COMPLETED", source: "workflow_event", trace_id: "trace-1", span_id: null,
        parent_span_id: null, duration_ms: null, error_category: null, fault_injected: null,
        result_count: null, top_k: null, span_sequence: null,
      })),
    }));
    vi.mocked(api.getTrace).mockImplementation((_workflowId, query) => Promise.resolve({
      workflow_id: "run-1", trace_id: "trace-1", limit: 100, offset: query?.offset ?? 0,
      status: "partial", reason_codes: ["worker_reported_incomplete_capture"],
      known_limitations: ["Span payloads are redacted."],
      spans: Array.from({ length: 100 }, (_, index) => ({
        event_id: `span-${query?.offset ?? 0}-${index}`, workflow_run_id: "run-1", step_id: "other-step",
        attempt_id: "attempt-1", operation_ref: "fingerprint", worker_id: "worker-1",
        registration_generation: 1, fencing_token: 1, trace_id: "trace-1", span_id: `span-${index}`,
        parent_span_id: null, span_sequence: index, operation: "attempt", target: null, status: "ok",
        duration_ms: 5, error_category: null, fault_injected: false, result_count: null, top_k: null,
        dropped_count: 0, capture_complete: true, recorded_at: snapshot.as_of,
      })),
    }));

    const { result } = renderHook(() => useStepEvidence("run-1", "step-1"), { wrapper });
    await waitFor(() => {
      expect(result.current.data?.timelineStatus).toBe("available");
      expect(result.current.data?.traceStatus).toBe("available");
    });

    expect(result.current.data?.spans).toHaveLength(0);
    expect(result.current.data?.traceCaptureStatus).toBe("partial");
    expect(result.current.data?.traceReasonCodes).toEqual(["worker_reported_incomplete_capture"]);
    expect(result.current.data?.spansPaginationComplete).toBe(false);
    expect(result.current.data?.eventsPaginationComplete).toBe(false);
    expect(api.getTimeline).toHaveBeenCalledTimes(10);
    expect(api.getTrace).toHaveBeenCalledTimes(10);
  });
});

type OverviewMetricsResult = {
  totalRuns: number | null;
  successRate: number | null;
  failedRuns: number | null;
};
