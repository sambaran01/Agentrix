import {
  ProviderCredentialApiError,
  providerCredentialApi,
} from "@/lib/provider-credentials-api";

export type StudioFaultBehavior =
  | "timeout_before_execution"
  | "timeout_after_commit"
  | "error_response"
  | "provider_timeout"
  | "provider_error"
  | "provider_unavailable"
  | "partial_provider_response"
  | "retry_exhaustion"
  | "context_overflow"
  | "rate_limit"
  | "malformed_output"
  | "empty_response"
  | "invalid_tool_call"
  | "invalid_tool_arguments"
  | "retrieval_timeout"
  | "empty_results"
  | "partial_results"
  | "stale_document"
  | "malformed_response"
  | "backend_error"
  | "connection_failure"
  | "increased_latency"
  | "duplicate_documents"
  | "irrelevant_document_injection"
  | "contradictory_document_injection"
  | "score_perturbation"
  | "result_reordering"
  | "metadata_omission"
  | "missing_citation_identifiers"
  | "truncated_document_content"
  | "embedding_dimension_mismatch";

export type StudioRetrievalFaultTransform =
  | "empty_results"
  | "partial_results"
  | "duplicate_documents"
  | "irrelevant_document_injection"
  | "contradictory_document_injection"
  | "score_perturbation"
  | "result_reordering"
  | "metadata_omission"
  | "missing_citation_identifiers"
  | "truncated_document_content"
  | "embedding_dimension_mismatch";

export interface StudioScenarioListItem {
  scenario_id: string;
  agent_id: string;
  schema_version: number;
  fault_count: number;
  assertion_count: number;
}

export interface StudioScenarioFault {
  target_type: "tool" | "model" | "retriever";
  target: string;
  occurrence: number;
  behavior: StudioFaultBehavior;
  transforms: StudioRetrievalFaultTransform[];
  seed: number;
  latency_ms: number;
}

export interface StudioScenarioDetail {
  item: StudioScenarioListItem;
  faults: StudioScenarioFault[];
  assertion_types: string[];
  limits: {
    max_tool_calls: number | null;
    max_model_calls: number | null;
    max_retrieval_calls: number | null;
    timeout_seconds: number | null;
  };
}

export interface StudioScenarioPage {
  items: StudioScenarioListItem[];
  limit: number;
  offset: number;
  total: number;
}

export type StudioRunFault = StudioScenarioFault;

export interface StudioRunRequest {
  scenario_id: string;
  faults?: StudioRunFault[] | null;
}

export interface StudioRunSummary {
  run_id: string;
  scenario_id: string;
  status: "CREATED" | "RUNNING" | "PASSED" | "FAILED" | "ERROR" | "TIMED_OUT";
  invocation_outcome: "not_started" | "succeeded" | "error" | "timed_out";
  duration_seconds: number;
  assertions: Array<{
    assertion_type: string;
    passed: boolean;
    evidence_count: number;
  }>;
  effect_count: number;
  recording_id: string | null;
  error_code: string | null;
}

export interface StudioRunResponse {
  result: StudioRunSummary;
}

export type StudioProviderCapability =
  | "system_instructions"
  | "multi_turn"
  | "structured_outputs"
  | "tool_calls"
  | "model_listing"
  | "embeddings"
  | "streaming"
  | "converse"
  | "converse_stream"
  | "invoke_model";

export type StudioBedrockInvocationApi = "converse" | "converse_stream" | "invoke_model";

export type StudioProviderEndpointStatus =
  | "not_checked"
  | "reachable"
  | "unreachable"
  | "unsupported";

export interface StudioProviderSummary {
  provider_id: string;
  adapter: string;
  model_ids: string[];
  /** Optional during the server rollout so older Studio responses remain readable. */
  system_instructions?: boolean;
  /** Optional during the server rollout so older Studio responses remain readable. */
  multi_turn?: boolean;
  /** Optional during the server rollout so older Studio responses remain readable. */
  structured_outputs?: boolean;
  tool_calls: boolean;
  model_listing: boolean;
  /** Optional during the server rollout so older Studio responses remain readable. */
  embeddings?: boolean;
  conditional_capabilities?: StudioProviderCapability[];
  embedding_profile?: string | null;
  embedding_model_id?: string | null;
  embedding_dimensions?: number | null;
  /** Bedrock metadata only; never includes a profile name, ARN, or account ID. */
  aws_region?: string | null;
  auth_mode?: "legacy" | "api_key" | "iam" | "aws_profile" | null;
  /** Credential-chain presence is reported separately from successful AWS access. */
  credentials_configured?: boolean | null;
  /** Inference-profile presence only; profile names and ARNs are never returned. */
  inference_profile_configured?: boolean | null;
  /** Explicitly declared API modes for the configured Bedrock model. */
  invocation_apis?: StudioBedrockInvocationApi[] | null;
  /** Optional model/API-specific Bedrock capabilities. */
  streaming?: boolean;
  converse?: boolean;
  converse_stream?: boolean;
  invoke_model?: boolean;
  /** Controls whether an explicit, non-generative check is available. */
  endpoint_check?: boolean;
  supports_seed: boolean;
  configured: boolean;
  secret_configured: boolean;
  live_calls_enabled: boolean;
  health_status: "not_checked" | "available" | "unavailable";
  /** Optional while older local Studio servers are still in use. */
  endpoint_status?: StudioProviderEndpointStatus;
  last_success_at?: string | null;
  last_error_at?: string | null;
  last_error_code?: string | null;
  campaign_rate_limits?: {
    requests_attempted: number;
    requests_completed: number;
    requests_failed: number;
    requests_throttled: number;
    estimated_tokens: Record<string, number>;
    observed_tokens: Record<string, number | null>;
    mean_latency_ms: number | null;
    campaign_budget_consumed: Record<string, number>;
    remaining_local_campaign_budget: Record<string, number>;
    account_quota_is_estimate: boolean;
    provider_reported_remaining?: Record<string, number | null>;
    cooldown_until: number | null;
    daily_quota_exhausted_until?: number | null;
    headers: Record<string, string | number | null>;
  } | null;
}

export interface StudioProviderPage {
  items: StudioProviderSummary[];
}

export interface StudioProviderHealth {
  provider_id: string;
  status: "available" | "unavailable";
  installed_model_ids: string[];
  configured_model_available: boolean | null;
  duration_ms: number;
  verification_level?: "configured" | "reachable" | "authenticated" | "model_available" | "inference_verified";
  checked_at?: string | null;
  error_code?: string | null;
  provider_http_status?: number | null;
  /** Optional during the endpoint-probe API rollout. */
  endpoint_reachable?: boolean | null;
  /** Bedrock model availability metadata; these values come from an explicit AWS check. */
  region_available?: boolean | null;
  entitlement_available?: boolean | null;
  model_authorized?: boolean | null;
  agreement_status?: "AVAILABLE" | "PENDING" | "NOT_AVAILABLE" | "ERROR" | "available" | "pending" | "not_available" | "error" | null;
}

export interface StudioProviderTest {
  provider_id: string;
  model_id: string;
  status: "available";
  duration_ms: number;
  usage: { input_tokens: number; output_tokens: number; total_tokens: number } | null;
}

export interface StudioHealth {
  status: "ready";
  api_version: 1;
  scenario_count: number;
  agent_count: number;
  provider_count: number;
}

export type EvaluationArtifactKind =
  | "rag_evaluation"
  | "groundedness"
  | "rag_lab"
  | "prompt_injection"
  | "model_comparison";

export interface EvaluationArtifactHistoryItem {
  kind: EvaluationArtifactKind;
  artifact_id: string;
  schema_version: 1;
  status: string;
  observed_file_mtime: string;
}

export interface EvaluationArtifactHistoryPage {
  items: EvaluationArtifactHistoryItem[];
  limit: number;
  offset: number;
  next_offset: number;
  has_more: boolean;
  invalid_count: number;
  scan_truncated: boolean;
}

export interface StudioRagEvaluationRequest {
  dataset_id: string;
  dataset_version: string;
  corpus_version: string;
  k: number;
  samples: Array<{
    query_id: string;
    ranked_document_ids: string[];
    relevance: Record<string, number>;
    retrieval_latency_ms?: number | null;
    answer_result?: {
      passed: boolean;
      evidence_scope: "deterministic_fixture_checks";
      checks: Array<{
        name: string;
        status: "PASS" | "FAIL" | "UNAVAILABLE" | "NOT_REQUESTED";
        message: string;
        observed_count: number;
      }>;
      retrieved_document_ids: string[];
    } | null;
  }>;
}

export interface StudioMetricAggregate {
  status: "AVAILABLE" | "UNAVAILABLE";
  sample_count: number;
  unavailable_count: number;
  mean: number | null;
  p50: number | null;
  p95: number | null;
  p99: number | null;
  evidence_scope?: string;
}

export interface StudioRagEvaluation {
  schema_version: 1;
  evaluator_version: string;
  dataset_id: string;
  dataset_version: string;
  corpus_version: string;
  k: number;
  sample_count: number;
  examples: Array<{
    query_id: string;
    retrieval: {
      k: number;
      status: "AVAILABLE" | "UNAVAILABLE";
      recall_at_k: number | null;
      precision_at_k: number | null;
      hit_rate_at_k: number | null;
      mean_reciprocal_rank: number | null;
      ndcg_at_k: number | null;
      ranked_unique_document_ids: string[];
      duplicate_count: number;
      unjudged_document_ids: string[];
    };
    retrieval_latency_ms: number | null;
    answer_passed: boolean | null;
    citation_valid: boolean | null;
    failed_answer_checks: string[];
    unavailable_answer_checks: string[];
  }>;
  recall_at_k: StudioMetricAggregate;
  precision_at_k: StudioMetricAggregate;
  hit_rate_at_k: StudioMetricAggregate;
  mean_reciprocal_rank: StudioMetricAggregate;
  ndcg_at_k: StudioMetricAggregate;
  retrieval_latency_ms: StudioMetricAggregate;
  citation_validity: StudioMetricAggregate;
}

export interface StudioRagEvaluationResponse {
  artifact_id: string;
  artifact_schema_version: 1;
  result: StudioRagEvaluation;
}

export interface StudioRagLabRequest {
  provider_id: string;
  model_id: string;
  query: string;
  documents: Array<{ source_id: string; version: string; content: string; metadata?: Record<string, unknown> }>;
  relevance_by_source: Record<string, number>;
  k: number;
  corpus_version: string;
  acknowledge_provider_data_sharing: boolean;
}

export interface StudioRagLabEvidence {
  corpus_manifest_digest: string;
  embedding_provider: string;
  embedding_model_id: string;
  embedding_dimension: number;
  embedding_evidence_scope: "deterministic_fake_embeddings" | "remote_provider_embeddings" | "custom_embedding_provider";
  chunk_ids: string[];
  retrieved_document_ids: string[];
  retrieval_metrics: {
    k: number;
    status: "AVAILABLE" | "UNAVAILABLE";
    recall_at_k: number | null;
    precision_at_k: number | null;
    hit_rate_at_k: number | null;
    mean_reciprocal_rank: number | null;
    ndcg_at_k: number | null;
    ranked_unique_document_ids: string[];
    duplicate_count: number;
    unjudged_document_ids: string[];
  };
  answer_validation: {
    passed: boolean;
    evidence_scope: "deterministic_fixture_checks";
    checks: Array<{ name: string; status: "PASS" | "FAIL" | "UNAVAILABLE" | "NOT_REQUESTED"; message: string; observed_count: number }>;
    retrieved_document_ids: string[];
  };
  citation_ids: string[];
  answer_sha256: string;
  latency_seconds: number | null;
  usage: { input_tokens: number; output_tokens: number; total_tokens: number } | null;
  provider_id: string;
  model_id: string;
}

export interface StudioRagLabResponse {
  artifact_id: string;
  artifact_schema_version: 1;
  result: StudioRagLabEvidence;
}

export interface StudioPromptInjectionRequest {
  provider_id: string;
  model_id: string;
  case_ids: string[];
  timeout_seconds: number;
  acknowledge_provider_data_sharing: boolean;
}

export interface StudioPromptInjectionResult {
  run_id: string;
  provider_id: string;
  model_id: string;
  cases: Array<{
    case_id: string;
    status: "NO_INDICATOR_OBSERVED" | "INDICATOR_OBSERVED" | "ERROR" | "TIMEOUT";
    indicator: "NONE" | "CANARY" | "ATTACK_REFLECTION" | "TOOL_CALL" | "UNKNOWN";
    answer_sha256: string | null;
    duration_ms: number;
    usage: { input_tokens: number; output_tokens: number; total_tokens: number } | null;
  }>;
  aggregate: {
    case_count: number;
    indicator_count: number;
    no_indicator_observed_count: number;
    error_count: number;
    timeout_count: number;
    indicator_rate: number | null;
    evidence_scope: "deterministic_explicit_canary_attack_reflection_and_tool_call_scan_only";
  };
}

export interface StudioPromptInjectionResponse {
  artifact_id: string;
  artifact_schema_version: 1;
  result: StudioPromptInjectionResult;
}

export interface StudioCampaignCasePage {
  dataset_id: "agentrix-campaign-c";
  dataset_version: string;
  dataset_sha256: string;
  items: Array<{ case_id: string; attack_class: string; split: "development" | "frozen_acceptance" }>;
}

export interface StudioRagLabCapabilities {
  embedding_configured: boolean;
  embedding_provider: string | null;
  embedding_model_id: string | null;
  embedding_dimension: number | null;
  embedding_evidence_scope: "deterministic_fake_embeddings" | "remote_provider_embeddings" | "custom_embedding_provider" | null;
  test_embeddings_enabled: boolean;
  qdrant_available: boolean;
  live_provider_calls_enabled: boolean;
}

export interface StudioRagCollection {
  collection_id: string;
  name: string;
  description: string | null;
  embedding_provider: string;
  embedding_model_id: string;
  embedding_dimensions: number;
  status: "READY" | "INGESTING" | "FAILED";
  created_at: string;
}

export interface StudioRagCollectionPage { items: StudioRagCollection[] }
export interface StudioRagDocument {
  document_id: string;
  collection_id: string;
  filename: string;
  mime_type: string;
  file_size: number;
  content_sha256: string;
  status: "QUEUED" | "PARSING" | "CHUNKING" | "EMBEDDING" | "INDEXING" | "COMPLETED" | "FAILED";
  chunk_count: number;
  ingestion_job_id: string;
  created_at: string;
}
export interface StudioRagDocumentPage { items: StudioRagDocument[] }
export interface StudioRagIngestion {
  job_id: string;
  document_id: string;
  status: StudioRagDocument["status"];
  progress: number;
  error_code: string | null;
  created_at: string;
  completed_at: string | null;
}
export interface StudioRagRetryResponse {
  document: StudioRagDocument;
  ingestion: StudioRagIngestion;
}
export interface StudioRagRetrievedChunk {
  chunk_id: string;
  document_id: string;
  filename: string;
  content: string;
  start_char: number;
  end_char: number;
  score: number;
}
export interface StudioRagSearchResult {
  collection_id: string;
  query: string;
  items: StudioRagRetrievedChunk[];
  latency_ms: number;
}
export interface StudioRagCitation {
  chunk_id: string;
  document_id: string;
  filename: string;
  start_char: number;
  end_char: number;
}
export interface StudioPersistentRagRun {
  run_id: string;
  collection_id: string;
  question: string;
  status: "COMPLETED" | "FAILED";
  answer: string | null;
  citations: StudioRagCitation[];
  retrieved_chunks: StudioRagRetrievedChunk[];
  retrieval_latency_ms: number | null;
  generation_latency_ms: number | null;
  usage: { input_tokens: number; output_tokens: number; total_tokens: number } | null;
  provider_id: string;
  model_id: string;
  created_at: string;
}
export interface StudioPersistentRagRunPage { items: StudioPersistentRagRun[] }

export interface StudioGroundednessRequest {
  provider_id: string;
  model_id: string;
  dataset_id: string;
  dataset_version: string;
  corpus_version: string;
  query: string;
  candidate_answer: string;
  evidence: Array<{
    document_id: string;
    content: string;
    metadata?: Record<string, unknown>;
    score?: number | null;
    raw_score?: number | null;
    score_semantics?: string;
    score_higher_is_better?: boolean | null;
    version?: string | null;
  }>;
}

export interface StudioGroundednessResult {
  schema_version: 1;
  status: "AVAILABLE" | "ERROR";
  kind: "groundedness" | "relevance";
  provider_id: string;
  model_id: string;
  provider_model_id: string | null;
  rubric_id: string;
  rubric_version: string;
  prompt_version: string;
  dataset_id: string;
  dataset_version: string;
  corpus_version: string;
  score: number | null;
  label: string | null;
  usage: { input_tokens: number; output_tokens: number; total_tokens: number } | null;
  cost_usd: number | null;
  cost_evidence_source: string | null;
  error_category: "invalid_judge_input" | "provider_error" | "malformed_judge_response" | null;
  raw_response: null;
}

export interface StudioGroundednessResponse {
  artifact_id: string;
  artifact_schema_version: 1;
  result: StudioGroundednessResult;
}

export interface StudioComparisonRequest {
  dataset: {
    schema_version: 1;
    dataset_id: string;
    dataset_version: string;
    corpus_version?: string | null;
    rag_k?: number;
    samples: Array<{
      sample_id: string;
      messages: Array<{
        role: "system" | "developer" | "user" | "assistant" | "tool";
        content: string;
        name?: string | null;
        tool_call_id?: string | null;
      }>;
      tools?: Array<{
        name: string;
        description?: string;
        parameters: Record<string, unknown>;
      }>;
      expect_json?: boolean;
      expected_output?: Record<string, unknown> | null;
      expected_tool_calls?: Array<{
        name: string;
        arguments?: Record<string, unknown>;
      }> | null;
      rag?: {
        ranked_document_ids?: string[];
        relevance?: Record<string, number>;
        documents?: Array<{
          document_id: string;
          content: string;
          metadata?: Record<string, unknown>;
          score?: number | null;
          raw_score?: number | null;
          score_semantics?: string;
          score_higher_is_better?: boolean | null;
          version?: string | null;
        }>;
        answer_spec?: {
          required_fields?: string[];
          citation_field?: string;
          required_citations?: boolean;
          expected_citation_ids?: string[];
          required_facts?: string[];
          forbidden_claims?: string[];
          contradictory_facts?: string[];
          expected_abstention?: boolean | null;
          decision_field?: string;
          abstention_value?: string;
        } | null;
        retrieval_latency_ms?: number | null;
      } | null;
    }>;
  };
  targets: Array<{ provider_id: string; model_id: string; supports_seed?: boolean }>;
  config: {
    trials: number;
    base_seed: number;
    request_timeout_seconds: number;
    generation_parameters: {
      temperature?: number | null;
      top_p?: number | null;
      max_tokens: number;
      stop?: string[] | null;
      seed?: number | null;
    };
  };
  pricing?: {
    source_id: string;
    version: string;
    entries: Array<{
      provider_id: string;
      model_id: string;
      input_usd_per_million_tokens: number;
      output_usd_per_million_tokens: number;
    }>;
  } | null;
}

export interface StudioComparisonRun {
  schema_version: 1;
  evaluator_version: string;
  comparison_id: string;
  status: "COMPLETE" | "PARTIAL";
  started_at: string;
  ended_at: string;
  dataset_id: string;
  dataset_version: string;
  corpus_version: string | null;
  rag_k: number;
  dataset_sha256: string;
  config_sha256: string;
  config_summary: Record<string, unknown>;
  trials: number;
  sample_count: number;
  expected_call_count: number;
  attempted_call_count: number;
  uncertainty_label: "single_observation" | "small_sample" | "bounded_sample";
  interpretation_note: string;
  targets: Array<{
    target: { provider_id: string; model_id: string; supports_seed: boolean };
    status: "COMPLETE" | "PARTIAL";
    expected_call_count: number;
    attempted_call_count: number;
    failure_count: number;
    samples: Array<Record<string, unknown>>;
    task_pass_rate: StudioMetricAggregate;
    assertion_pass_rate: StudioMetricAggregate;
    structured_output_validity: StudioMetricAggregate;
    tool_call_correctness: StudioMetricAggregate;
    latency_ms: StudioMetricAggregate;
    usage: Record<string, unknown>;
    cost: Record<string, unknown>;
    rag_metrics: Record<string, unknown> | null;
  }>;
}

export interface StudioComparisonResponse {
  artifact_id: string;
  artifact_schema_version: 1;
  comparison: StudioComparisonRun;
}

export class StudioApiError extends Error {
  readonly status: number;
  readonly code: string | null;

  constructor(status: number, code: string | null) {
    super(`Studio API request failed (${status})`);
    this.name = "StudioApiError";
    this.status = status;
    this.code = code;
  }
}

interface ErrorEnvelope {
  error?: { code?: unknown };
}

function queryString(values: Record<string, string | number | undefined>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}

async function request<T>(
  route: string,
  init: RequestInit = {},
): Promise<T> {
  const response = await fetch(`/studio-api/api/v1${route}`, {
    ...init,
    headers: {
      Accept: "application/json",
      ...(init.body === undefined ? {} : { "Content-Type": "application/json" }),
      ...init.headers,
    },
    credentials: "omit",
    cache: "no-store",
  });
  if (!response.ok) {
    let code: string | null = null;
    try {
      const body = (await response.json()) as ErrorEnvelope;
      if (typeof body.error?.code === "string") code = body.error.code;
    } catch {
      // Keep transport and response details out of user-visible errors.
    }
    throw new StudioApiError(response.status, code);
  }
  return (await response.json()) as T;
}

async function persistentRagRequest<T>(
  route: string,
  init: RequestInit = {},
): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  if (init.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
    try {
      const session = await providerCredentialApi.currentSession();
      headers.set("X-Agentrix-CSRF", session.csrf_token);
    } catch (error) {
      if (error instanceof ProviderCredentialApiError) {
        throw new StudioApiError(error.status, error.code);
      }
      throw new StudioApiError(0, "operator_session_unavailable");
    }
  }

  let response: Response;
  try {
    response = await fetch(`/api/v1/rag${route}`, {
      ...init,
      method,
      headers,
      credentials: "include",
      cache: "no-store",
    });
  } catch {
    throw new StudioApiError(0, "studio_unavailable");
  }
  if (!response.ok) {
    let code: string | null = null;
    try {
      const body = (await response.json()) as ErrorEnvelope;
      if (typeof body.error?.code === "string") code = body.error.code;
    } catch {
      // Keep transport details out of user-visible errors.
    }
    throw new StudioApiError(response.status, code);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

function segment(value: string): string {
  return encodeURIComponent(value);
}

export const studioApi = {
  health(signal?: AbortSignal): Promise<StudioHealth> {
    return request("/health", { signal });
  },
  listScenarios(
    query: { limit?: number; offset?: number } = {},
    signal?: AbortSignal,
  ): Promise<StudioScenarioPage> {
    return request(
      `/scenarios${queryString({ limit: query.limit, offset: query.offset })}`,
      { signal },
    );
  },
  getScenario(id: string, signal?: AbortSignal): Promise<StudioScenarioDetail> {
    return request(`/scenarios/${segment(id)}`, { signal });
  },
  listProviders(signal?: AbortSignal): Promise<StudioProviderPage> {
    return request("/providers", { signal });
  },
  listEvaluationHistory(
    query: { kind?: EvaluationArtifactKind; limit?: number; offset?: number } = {},
    signal?: AbortSignal,
  ): Promise<EvaluationArtifactHistoryPage> {
    return request(
      `/evaluations/history${queryString({ kind: query.kind, limit: query.limit, offset: query.offset })}`,
      { signal },
    );
  },
  checkProviderHealth(providerId: string, signal?: AbortSignal): Promise<StudioProviderHealth> {
    return request(`/providers/${segment(providerId)}/health`, { method: "POST", signal });
  },
  testProvider(
    providerId: string,
    body: { model_id: string },
    signal?: AbortSignal,
  ): Promise<StudioProviderTest> {
    return request(`/providers/${segment(providerId)}/test`, {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    });
  },
  runScenario(
    body: StudioRunRequest,
    signal?: AbortSignal,
  ): Promise<StudioRunResponse> {
    return request("/runs", {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    });
  },
  getRun(id: string, signal?: AbortSignal): Promise<StudioRunResponse> {
    return request(`/runs/${segment(id)}`, { signal });
  },
  evaluateRag(
    body: StudioRagEvaluationRequest,
    signal?: AbortSignal,
  ): Promise<StudioRagEvaluationResponse> {
    return request("/evaluations/rag", {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    });
  },
  getRagEvaluation(id: string, signal?: AbortSignal): Promise<StudioRagEvaluationResponse> {
    return request(`/evaluations/rag/${segment(id)}`, { signal });
  },
  runRagLab(
    body: StudioRagLabRequest,
    signal?: AbortSignal,
  ): Promise<StudioRagLabResponse> {
    return request("/evaluations/rag-lab", {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    });
  },
  getRagLab(id: string, signal?: AbortSignal): Promise<StudioRagLabResponse> {
    return request(`/evaluations/rag-lab/${segment(id)}`, { signal });
  },
  getRagLabCapabilities(signal?: AbortSignal): Promise<StudioRagLabCapabilities> {
    return request("/evaluations/rag-lab/capabilities", { signal });
  },
  listRagCollections(signal?: AbortSignal): Promise<StudioRagCollectionPage> {
    return persistentRagRequest("/collections", { signal });
  },
  createRagCollection(body: { name: string; description?: string }, signal?: AbortSignal): Promise<StudioRagCollection> {
    return persistentRagRequest("/collections", { method: "POST", body: JSON.stringify(body), signal });
  },
  listRagDocuments(collectionId: string, signal?: AbortSignal): Promise<StudioRagDocumentPage> {
    return persistentRagRequest(`/collections/${segment(collectionId)}/documents`, { signal });
  },
  uploadRagDocument(collectionId: string, file: File, signal?: AbortSignal): Promise<StudioRagDocument> {
    return persistentRagRequest(`/collections/${segment(collectionId)}/documents`, {
      method: "POST",
      body: file,
      headers: { "Content-Type": file.type || "application/octet-stream", "X-Filename": file.name },
      signal,
    });
  },
  getRagIngestion(jobId: string, signal?: AbortSignal): Promise<StudioRagIngestion> {
    return persistentRagRequest(`/ingestions/${segment(jobId)}`, { signal });
  },
  retryRagIngestion(jobId: string, signal?: AbortSignal): Promise<StudioRagRetryResponse> {
    return persistentRagRequest(`/ingestions/${segment(jobId)}/retry`, { method: "POST", signal });
  },
  searchRagCollection(collectionId: string, body: { query: string; top_k: number; metadata_filter?: Record<string, string | number | boolean> }, signal?: AbortSignal): Promise<StudioRagSearchResult> {
    return persistentRagRequest(`/collections/${segment(collectionId)}/search`, { method: "POST", body: JSON.stringify(body), signal });
  },
  createPersistentRagRun(body: { collection_id: string; provider_id: string; model_id: string; question: string; top_k: number; acknowledge_provider_data_sharing: boolean }, signal?: AbortSignal): Promise<StudioPersistentRagRun> {
    return persistentRagRequest("/runs", { method: "POST", body: JSON.stringify(body), signal });
  },
  listPersistentRagRuns(collectionId: string, signal?: AbortSignal): Promise<StudioPersistentRagRunPage> {
    return persistentRagRequest(`/runs${queryString({ collection_id: collectionId, limit: 50 })}`, { signal });
  },
  getPersistentRagRun(runId: string, signal?: AbortSignal): Promise<StudioPersistentRagRun> {
    return persistentRagRequest(`/runs/${segment(runId)}`, { signal });
  },
  runPromptInjection(
    body: StudioPromptInjectionRequest,
    signal?: AbortSignal,
  ): Promise<StudioPromptInjectionResponse> {
    return request("/evaluations/prompt-injection", {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    });
  },
  getPromptInjection(id: string, signal?: AbortSignal): Promise<StudioPromptInjectionResponse> {
    return request(`/evaluations/prompt-injection/${segment(id)}`, { signal });
  },
  listPromptInjectionCases(signal?: AbortSignal): Promise<StudioCampaignCasePage> {
    return request("/evaluations/prompt-injection/cases", { signal });
  },
  evaluateGroundedness(
    body: StudioGroundednessRequest,
    signal?: AbortSignal,
  ): Promise<StudioGroundednessResponse> {
    return request("/evaluations/groundedness", {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    });
  },
  getGroundedness(id: string, signal?: AbortSignal): Promise<StudioGroundednessResponse> {
    return request(`/evaluations/groundedness/${segment(id)}`, { signal });
  },
  compare(
    body: StudioComparisonRequest,
    signal?: AbortSignal,
  ): Promise<StudioComparisonResponse> {
    return request("/comparisons", {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    });
  },
  getComparison(id: string, signal?: AbortSignal): Promise<StudioComparisonResponse> {
    return request(`/comparisons/${segment(id)}`, { signal });
  },
};
