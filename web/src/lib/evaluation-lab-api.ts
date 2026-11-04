import {
  ProviderCredentialApiError,
  providerCredentialApi,
} from "@/lib/provider-credentials-api";

export type EvaluationStatus = "QUEUED" | "RUNNING" | "COMPLETED" | "FAILED" | "CANCELLED" | "OUTCOME_UNKNOWN";

export interface EvaluationCase {
  case_id: string;
  input: unknown;
  expected_output?: unknown;
  metadata?: Record<string, unknown>;
}

export interface EvaluationDataset {
  dataset_id: string;
  name: string;
  description: string;
  version: number;
  fingerprint: string;
  archived: boolean;
  case_count?: number;
  cases?: EvaluationCase[];
  created_at?: string;
  updated_at?: string;
}

export interface EvaluationJobCase {
  case_id: string;
  status: EvaluationStatus;
  output?: string;
  error_code?: string;
  latency_ms?: number;
  usage?: { input_tokens?: number; output_tokens?: number; total_tokens?: number } | null;
  started_at?: string | null;
  completed_at?: string | null;
}

export interface EvaluationJob {
  job_id: string;
  dataset_id: string;
  dataset_version: number;
  status: EvaluationStatus;
  config: {
    provider_id: string;
    model_id: string;
    prompt_template: string;
    parameters?: Record<string, unknown>;
  };
  summary?: Record<string, unknown> | null;
  cases: EvaluationJobCase[];
  created_at?: string;
  updated_at?: string;
}

export interface EvaluationCriterion {
  id: string;
  name: string;
  weight: number;
  min_score: number;
  max_score: number;
  instructions: string;
}

export interface EvaluationRubric {
  rubric_id: string;
  version: number;
  name: string;
  definition: {
    description?: string;
    criteria: EvaluationCriterion[];
    pass_threshold: number;
    judge_instructions: string;
    require_evidence: boolean;
    expected_json_schema?: Record<string, unknown> | null;
  };
  created_at: string;
}

export interface EvaluationJudge {
  judge_id: string;
  status: EvaluationStatus;
  job_id?: string;
  case_id?: string | null;
  run_id?: string;
  rubric_id: string;
  rubric_version: number;
  repetitions?: number;
  results?: Array<EvaluationJudgeCaseResult> | null;
  summary?: Record<string, unknown>;
}

export interface EvaluationJudgeCaseResult {
  case_id: string;
  status: EvaluationStatus;
  repetitions: Array<Record<string, unknown>>;
  requested_count: number;
  valid_count: number;
  invalid_count: number;
  valid_rate: number;
  mean: number | null;
  stddev: number | null;
  variance: number | null;
  agreement: number | null;
  agreement_definition: string;
  pass_stability: number | null;
  pass_stability_definition: string;
}

export interface EvaluationRagMetric {
  status: "AVAILABLE" | "UNAVAILABLE";
  value?: number;
  reason?: string;
}

export interface EvaluationRagJudge {
  judge_id: string;
  run_id: string;
  rubric_id: string;
  rubric_version: number;
  config: Record<string, unknown>;
  result: {
    retrieval_metrics?: { precision_at_k: EvaluationRagMetric; recall_at_k: EvaluationRagMetric; provenance: string };
    criterion_assessments?: Record<string, { status: "AVAILABLE" | "UNAVAILABLE"; score?: number; source?: string; reason?: string }>;
    [key: string]: unknown;
  } | null;
  rag_run?: Record<string, unknown>;
  status: EvaluationStatus;
  created_at: string;
}

export interface EvaluationPairwise {
  pairwise_id: string;
  status: EvaluationStatus;
  comparisons: Array<{
    case_id: string;
    status: string;
    position_bias_flag: boolean;
    valid_count: number;
    invalid_count: number;
    requested_count: number;
    repetitions: Array<{
      repetition: number;
      orders: Array<{
        order: "AB" | "BA";
        status: EvaluationStatus | "COMPLETED";
        preference?: "A" | "B" | "TIE";
        raw_preference?: string | null;
        reasoning?: string | null;
        evidence?: unknown;
        error_code?: string;
        raw_response?: string | null;
        raw_response_status?: string;
        raw_response_bytes?: number;
      }>;
    }>;
    position_bias_reversal_count?: number;
    error_code?: string;
  }> | null;
  summary?: Record<string, unknown>;
}

export interface EvaluationComparison {
  comparison_id: string;
  schema_version: 1;
  dataset_id: string;
  dataset_version: number;
  jobs: Array<Pick<EvaluationJob, "job_id" | "status"> & {
    provider_id: string; model_id: string;
    cases: Array<Pick<EvaluationJobCase, "case_id" | "status" | "latency_ms" | "usage" | "error_code"> & {
      output?: string; cost?: { status: "UNAVAILABLE"; reason: string } | null;
    }>;
  }>;
  judges?: Array<Pick<EvaluationJudge, "judge_id" | "job_id" | "rubric_id" | "rubric_version" | "results" | "status"> & {
    config: { provider_id: string; model_id: string };
    created_at?: string;
  }>;
}

export class EvaluationLabApiError extends Error {
  constructor(readonly status: number, readonly code: string | null) {
    super(`Evaluation Lab request failed (${status || "network"})`);
    this.name = "EvaluationLabApiError";
  }
}

interface ErrorEnvelope { error?: { code?: unknown } }
const PREFIX = "/api/v1/evaluation-lab";

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  if (init.body !== undefined && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
    try {
      headers.set("X-Agentrix-CSRF", (await providerCredentialApi.currentSession()).csrf_token);
    } catch (error) {
      if (error instanceof ProviderCredentialApiError) throw new EvaluationLabApiError(error.status, error.code);
      throw new EvaluationLabApiError(0, "operator_session_unavailable");
    }
  }
  let response: Response;
  try {
    response = await fetch(`${PREFIX}${path}`, { ...init, method, headers, credentials: "include", cache: "no-store" });
  } catch {
    throw new EvaluationLabApiError(0, "evaluation_lab_unavailable");
  }
  if (!response.ok) {
    let code: string | null = null;
    try {
      const body = await response.json() as ErrorEnvelope;
      if (typeof body.error?.code === "string") code = body.error.code;
    } catch { /* retain the status without exposing response text */ }
    throw new EvaluationLabApiError(response.status, code);
  }
  if (response.status === 204) return undefined as T;
  try { return await response.json() as T; }
  catch { throw new EvaluationLabApiError(response.status, "invalid_response"); }
}

function id(value: string): string { return encodeURIComponent(value); }

export const evaluationLabApi = {
  listDatasets(): Promise<{ items: EvaluationDataset[] }> { return request("/datasets"); },
  getDataset(datasetId: string): Promise<EvaluationDataset> { return request(`/datasets/${id(datasetId)}`); },
  listDatasetVersions(datasetId: string): Promise<{ items: Array<{ version: number; fingerprint: string; created_at: string }> }> {
    return request(`/datasets/${id(datasetId)}/versions`);
  },
  getDatasetVersion(datasetId: string, version: number): Promise<{ dataset_id: string; version: number; fingerprint: string; cases: EvaluationCase[] }> {
    return request(`/datasets/${id(datasetId)}/versions/${version}`);
  },
  createDataset(body: { name: string; description?: string; cases: EvaluationCase[] }): Promise<EvaluationDataset> {
    return request("/datasets", { method: "POST", body: JSON.stringify(body) });
  },
  importDataset(body: { name: string; description?: string; format: "csv" | "jsonl"; content: string }): Promise<EvaluationDataset> {
    return request("/datasets/import", { method: "POST", body: JSON.stringify(body) });
  },
  createDatasetVersion(datasetId: string, cases: EvaluationCase[]): Promise<EvaluationDataset> {
    return request(`/datasets/${id(datasetId)}/versions`, { method: "POST", body: JSON.stringify({ cases }) });
  },
  archiveDataset(datasetId: string): Promise<void> {
    return request(`/datasets/${id(datasetId)}/archive`, { method: "POST" });
  },
  deleteDataset(datasetId: string): Promise<void> {
    return request(`/datasets/${id(datasetId)}`, { method: "DELETE" });
  },
  listRubrics(): Promise<{ items: EvaluationRubric[] }> { return request("/rubrics"); },
  createRubric(body: { name: string; description?: string; criteria: EvaluationCriterion[]; pass_threshold: number; judge_instructions: string; require_evidence?: boolean; expected_json_schema?: Record<string, unknown> }): Promise<EvaluationRubric> {
    return request("/rubrics", { method: "POST", body: JSON.stringify(body) });
  },
  createRubricVersion(rubricId: string, body: { name: string; description?: string; criteria: EvaluationCriterion[]; pass_threshold: number; judge_instructions: string; require_evidence?: boolean; expected_json_schema?: Record<string, unknown> }): Promise<EvaluationRubric> {
    return request(`/rubrics/${id(rubricId)}/versions`, { method: "POST", body: JSON.stringify(body) });
  },
  listRubricVersions(rubricId: string): Promise<{ items: Array<{ version: number; name: string; definition: EvaluationRubric["definition"]; created_at: string }> }> {
    return request(`/rubrics/${id(rubricId)}/versions`);
  },
  listJobs(): Promise<{ items: EvaluationJob[] }> { return request("/jobs"); },
  createJob(body: {
    dataset_id: string; dataset_version: number; provider_id: string; model_id: string;
    prompt_template: string; parameters?: Record<string, unknown>; concurrency?: number;
    timeout_seconds?: number; acknowledge_provider_data_sharing: boolean;
  }): Promise<EvaluationJob> { return request("/jobs", { method: "POST", body: JSON.stringify(body) }); },
  getJob(jobId: string): Promise<EvaluationJob> { return request(`/jobs/${id(jobId)}`); },
  cancelJob(jobId: string): Promise<EvaluationJob> { return request(`/jobs/${id(jobId)}/cancel`, { method: "POST" }); },
  resumeJob(jobId: string): Promise<EvaluationJob> { return request(`/jobs/${id(jobId)}/resume`, { method: "POST" }); },
  replaceUnknownCase(jobId: string, caseId: string): Promise<EvaluationJob> {
    return request(`/jobs/${id(jobId)}/replace`, { method: "POST", body: JSON.stringify({ case_id: caseId }) });
  },
  exportJob(jobId: string): Promise<unknown> { return request(`/jobs/${id(jobId)}/export`); },
  createJudge(body: { job_id: string; case_id?: string; rubric_id: string; rubric_version: number; provider_id: string; model_id: string; repetitions: number; acknowledge_provider_data_sharing: boolean }): Promise<EvaluationJudge> {
    return request("/judges", { method: "POST", body: JSON.stringify(body) });
  },
  getJudge(judgeId: string): Promise<EvaluationJudge> { return request(`/judges/${id(judgeId)}`); },
  listJudges(): Promise<{ items: EvaluationJudge[] }> { return request("/judges"); },
  createRagJudge(body: { run_id: string; rubric_id: string; rubric_version: number; provider_id: string; model_id: string; relevant_chunk_ids?: string[]; acknowledge_provider_data_sharing: boolean }): Promise<EvaluationRagJudge> {
    return request("/judges/rag", { method: "POST", body: JSON.stringify(body) });
  },
  getRagJudge(judgeId: string): Promise<EvaluationRagJudge> { return request(`/judges/rag/${id(judgeId)}`); },
  listRagJudges(): Promise<{ items: EvaluationRagJudge[] }> { return request("/judges/rag"); },
  createPairwise(body: { job_a_id: string; job_b_id: string; rubric_id: string; rubric_version: number; provider_id: string; model_id: string; repetitions: number; acknowledge_provider_data_sharing: boolean }): Promise<EvaluationPairwise> {
    return request("/pairwise", { method: "POST", body: JSON.stringify(body) });
  },
  getPairwise(pairwiseId: string): Promise<EvaluationPairwise> { return request(`/pairwise/${id(pairwiseId)}`); },
  listPairwise(): Promise<{ items: EvaluationPairwise[] }> { return request("/pairwise"); },
  compareJobs(jobIds: string[]): Promise<EvaluationComparison> {
    return request("/compare", { method: "POST", body: JSON.stringify({ job_ids: jobIds }) });
  },
  listComparisons(): Promise<{ items: EvaluationComparison[] }> { return request("/compare"); },
  getComparison(comparisonId: string): Promise<EvaluationComparison> { return request(`/compare/${id(comparisonId)}`); },
};
