import { describe, expect, it } from "vitest";
import type { EvaluationComparison } from "@/lib/evaluation-lab-api";
import { summarizeComparisonJob } from "./evaluation-comparison-metrics";

describe("summarizeComparisonJob", () => {
  it("reports explicit failed, unknown, cancelled, and pending counts", () => {
    const job: EvaluationComparison["jobs"][number] = {
      job_id: "job-1", status: "OUTCOME_UNKNOWN", provider_id: "provider", model_id: "model",
      cases: [
        { case_id: "failed", status: "FAILED", error_code: "PROVIDER_ERROR", latency_ms: 100, usage: { total_tokens: 4 } },
        { case_id: "unknown", status: "OUTCOME_UNKNOWN" },
        { case_id: "cancelled", status: "CANCELLED" },
        { case_id: "queued", status: "QUEUED" },
      ],
    };
    expect(summarizeComparisonJob(job)).toEqual({
      total: 4, failed: 1, failedRate: 0.25, unknown: 1, cancelled: 1, pending: 1,
      meanLatency: 100, tokens: 4,
    });
  });

  it("keeps unmeasured latency and token usage unavailable", () => {
    const job: EvaluationComparison["jobs"][number] = {
      job_id: "job-2", status: "COMPLETED", provider_id: "provider", model_id: "model",
      cases: [{ case_id: "one", status: "COMPLETED" }],
    };
    expect(summarizeComparisonJob(job).meanLatency).toBeNull();
    expect(summarizeComparisonJob(job).tokens).toBeNull();
  });
});
