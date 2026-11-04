import { describe, expect, it } from "vitest";
import type { EvaluationComparison } from "@/lib/evaluation-lab-api";
import { deriveComparisonScores } from "./evaluation-comparison-scores";

function comparison(judges: NonNullable<EvaluationComparison["judges"]>): EvaluationComparison {
  return {
    comparison_id: "comparison-1",
    schema_version: 1,
    dataset_id: "dataset-1",
    dataset_version: 1,
    jobs: [
      { job_id: "job-a", status: "COMPLETED", provider_id: "provider-a", model_id: "model-a", cases: [
        { case_id: "case-1", status: "COMPLETED", output: "A" },
        { case_id: "case-2", status: "COMPLETED", output: "B" },
      ] },
      { job_id: "job-b", status: "COMPLETED", provider_id: "provider-b", model_id: "model-b", cases: [
        { case_id: "case-1", status: "COMPLETED", output: "C" },
        { case_id: "case-2", status: "COMPLETED", output: "D" },
      ] },
    ],
    judges,
  };
}

function judge(jobId: string, rubricId: string, mean: number, createdAt: string, providerId = "judge-provider", modelId = "judge-model") {
  return {
    judge_id: `${jobId}-${createdAt}`,
    job_id: jobId,
    rubric_id: rubricId,
    rubric_version: 1,
    config: { provider_id: providerId, model_id: modelId },
    status: "COMPLETED" as const,
    created_at: createdAt,
    results: [{
      case_id: "case-1", status: "COMPLETED" as const, repetitions: [],
      requested_count: 2, valid_count: 2, invalid_count: 0, valid_rate: 1,
      mean, stddev: 0, variance: 0, agreement: 1, agreement_definition: "test",
      pass_stability: 1, pass_stability_definition: "test",
    }],
  };
}

describe("deriveComparisonScores", () => {
  it("aggregates case means and sample counts for a shared pinned rubric", () => {
    const scores = deriveComparisonScores(comparison([
      judge("job-a", "rubric-1", 90, "2026-01-01"),
      judge("job-b", "rubric-1", 70, "2026-01-02"),
    ]));
    expect(scores).toHaveLength(1);
    expect(scores[0]?.scores).toEqual([
      { job_id: "job-a", provider_id: "provider-a", model_id: "model-a", mean: 90, valid_observations: 2, observed_cases: 1 },
      { job_id: "job-b", provider_id: "provider-b", model_id: "model-b", mean: 70, valid_observations: 2, observed_cases: 1 },
    ]);
    expect(scores[0]?.cases.find((item) => item.case_id === "case-2")?.scores.every((item) => item.mean === null)).toBe(true);
  });

  it("shows missing judgments as unavailable instead of inventing a score", () => {
    const scores = deriveComparisonScores(comparison([judge("job-a", "rubric-1", 90, "2026-01-01")]));
    expect(scores[0]?.scores[0]?.mean).toBe(90);
    expect(scores[0]?.scores[1]?.mean).toBeNull();
    expect(scores[0]?.scores[1]?.valid_observations).toBe(0);
  });

  it("keeps rubric versions and judge models in separate groups", () => {
    const scores = deriveComparisonScores(comparison([
      judge("job-a", "rubric-1", 90, "2026-01-01"),
      judge("job-b", "rubric-2", 70, "2026-01-02"),
      judge("job-a", "rubric-1", 50, "2026-01-03", "other-provider", "other-model"),
    ]));
    expect(scores).toHaveLength(3);
    expect(scores.every((group) => group.scores.filter((item) => item.mean !== null).length === 1)).toBe(true);
  });
});
