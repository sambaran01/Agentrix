import type { EvaluationComparison } from "@/lib/evaluation-lab-api";

export function summarizeComparisonJob(job: EvaluationComparison["jobs"][number]) {
  const latencies = job.cases.flatMap((item) => typeof item.latency_ms === "number" ? [item.latency_ms] : []);
  const tokenCounts = job.cases.flatMap((item) => typeof item.usage?.total_tokens === "number" ? [item.usage.total_tokens] : []);
  const failed = job.cases.filter((item) => item.status === "FAILED").length;
  return {
    total: job.cases.length,
    failed,
    failedRate: job.cases.length ? failed / job.cases.length : null,
    unknown: job.cases.filter((item) => item.status === "OUTCOME_UNKNOWN").length,
    cancelled: job.cases.filter((item) => item.status === "CANCELLED").length,
    pending: job.cases.filter((item) => item.status === "QUEUED" || item.status === "RUNNING").length,
    meanLatency: latencies.length ? latencies.reduce((sum, value) => sum + value, 0) / latencies.length : null,
    tokens: tokenCounts.length ? tokenCounts.reduce((sum, value) => sum + value, 0) : null,
  };
}
