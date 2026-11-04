import type { EvaluationComparison } from "@/lib/evaluation-lab-api";

export interface ComparedScore {
  job_id: string;
  provider_id: string;
  model_id: string;
  mean: number | null;
  valid_observations: number;
  observed_cases: number;
}

export interface ComparedScoreCase {
  case_id: string;
  scores: Array<{ job_id: string; mean: number | null; valid_observations: number }>;
}

export interface ComparisonScoreGroup {
  rubric_id: string;
  rubric_version: number;
  judge_provider_id: string;
  judge_model_id: string;
  scores: ComparedScore[];
  cases: ComparedScoreCase[];
}

/** Compare only persisted judgments made with the same rubric and judge model. */
export function deriveComparisonScores(comparison: EvaluationComparison): ComparisonScoreGroup[] {
  const completed = (comparison.judges ?? []).filter(
    (judge) => judge.status === "COMPLETED" && judge.job_id && judge.config?.provider_id && judge.config.model_id,
  );
  const groupKeys = new Map<string, { rubric_id: string; rubric_version: number; provider_id: string; model_id: string }>();
  for (const judge of completed) {
    const group = {
      rubric_id: judge.rubric_id,
      rubric_version: judge.rubric_version,
      provider_id: judge.config.provider_id,
      model_id: judge.config.model_id,
    };
    groupKeys.set(JSON.stringify(group), group);
  }

  return [...groupKeys.entries()].map(([key, group]) => {
    const latestByJob = new Map<string, (typeof completed)[number]>();
    for (const judge of completed.filter((item) => JSON.stringify({
      rubric_id: item.rubric_id,
      rubric_version: item.rubric_version,
      provider_id: item.config.provider_id,
      model_id: item.config.model_id,
    }) === key)) {
      const jobId = judge.job_id!;
      const current = latestByJob.get(jobId);
      if (!current || (judge.created_at ?? "") > (current.created_at ?? "")) latestByJob.set(jobId, judge);
    }

    const caseIds = [...new Set(comparison.jobs.flatMap((job) => job.cases.map((item) => item.case_id)))].sort();
    const cases = caseIds.map((caseId) => ({
      case_id: caseId,
      scores: comparison.jobs.map((job) => {
        const result = latestByJob.get(job.job_id)?.results?.find((item) => item.case_id === caseId);
        const validCount = result?.valid_count ?? 0;
        return { job_id: job.job_id, mean: validCount > 0 ? result?.mean ?? null : null, valid_observations: validCount };
      }),
    }));
    const scores = comparison.jobs.map((job) => {
      const available = cases.flatMap((item) => {
        const score = item.scores.find((entry) => entry.job_id === job.job_id);
        return score?.mean === null || score?.mean === undefined ? [] : [score];
      });
      return {
        job_id: job.job_id,
        provider_id: job.provider_id,
        model_id: job.model_id,
        mean: available.length ? available.reduce((sum, item) => sum + item.mean!, 0) / available.length : null,
        valid_observations: available.reduce((sum, item) => sum + item.valid_observations, 0),
        observed_cases: available.length,
      };
    });
    return {
      rubric_id: group.rubric_id,
      rubric_version: group.rubric_version,
      judge_provider_id: group.provider_id,
      judge_model_id: group.model_id,
      scores,
      cases,
    };
  });
}
