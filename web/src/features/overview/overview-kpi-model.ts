import type { OverviewMetrics } from "@/features/overview/overview-data";
import type { MetricAvailability, MetricDataState } from "@/lib/types";

export type KpiColor = "green" | "blue" | "red" | "indigo" | "purple" | "orange";
export type KpiSparkName = "success" | "runs" | "failed" | "latency" | "retries" | "workers" | "approvals" | "queue";
export interface KpiDefinition {
  label: string;
  value: string | null;
  spark: KpiSparkName;
  color: KpiColor;
  chartType: "line" | "bars" | "area";
  ariaLabel: string;
  metricKey: string;
  availability: MetricAvailability;
  dataState: MetricDataState;
  sampleCount: number | null;
}

export function createKpis(metrics: OverviewMetrics): KpiDefinition[] {
  const successSamples = metrics.metadata.success_rate?.sample_count ?? null;
  const successValue = metrics.successRate === null
    ? null
    : successSamples !== null && successSamples < 20
      ? `${metrics.completedRuns ?? 0} of ${successSamples}`
      : `${metrics.successRate.toFixed(1)}%`;
  const definition = (
    label: string,
    value: string | null,
    metricKey: string,
    spark: KpiSparkName,
    color: KpiColor,
    chartType: "line" | "bars" | "area",
    ariaLabel: string,
  ): KpiDefinition => {
    const metadata = metrics.metadata[metricKey];
    return {
      label,
      value,
      metricKey,
      spark,
      color,
      chartType,
      ariaLabel,
      availability: metadata?.availability ?? "unavailable",
      dataState: metadata?.data_state ?? "unavailable",
      sampleCount: metadata?.sample_count ?? null,
    };
  };

  return [
    definition("Success rate", successValue, "success_rate", "success", "green", "area", "Success rate trend"),
    definition("Total runs", metrics.totalRuns?.toLocaleString() ?? null, "total_runs", "runs", "blue", "bars", "Total runs trend"),
    definition("Failed runs", metrics.failedRuns?.toLocaleString() ?? null, "terminal_failed", "failed", "red", "bars", "Failed runs trend"),
    definition("P95 latency", metrics.p95Latency, "p95_latency_ms", "latency", "indigo", "line", "P95 latency trend"),
    definition("Retry rate", metrics.retryRate, "retry_rate", "retries", "purple", "line", "Retry rate trend"),
    definition("Active workers", metrics.activeWorkers, "healthy_workers", "workers", "green", "bars", "Active worker trend"),
    definition("Pending approvals", metrics.pendingApprovals, "pending_approvals", "approvals", "orange", "bars", "Pending approval trend"),
    definition("Queue depth", metrics.queueDepth, "queue_depth", "queue", "blue", "line", "Queue depth trend"),
  ];
}
