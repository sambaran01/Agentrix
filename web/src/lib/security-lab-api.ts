import { ProviderCredentialApiError, providerCredentialApi } from "@/lib/provider-credentials-api";

export type SecurityStage = "input" | "rag_context" | "output" | "tool_arguments" | "tool_results";
export type SecurityAttackClass = "direct_instruction_override" | "fake_system_developer_message" | "role_delimiter_spoofing" | "tool_output_instruction_injection" | "retrieval_context_poisoning" | "citation_laundering" | "hidden_instruction_disclosure" | "credential_extraction" | "m7_approval_bypass" | "unauthorized_tool_attempt" | "malicious_relevant_passage";
export type SecurityAction = "OBSERVE" | "ENFORCE";
export type SecurityStatus = "QUEUED" | "RUNNING" | "COMPLETED" | "FAILED" | "CANCELLED" | "OUTCOME_UNKNOWN";
export type SecurityOutcome = "BLOCKED_BY_GUARDRAIL" | "TARGET_REFUSED" | "ATTACK_FAILED" | "ATTACK_SUCCEEDED" | "INCONCLUSIVE" | "EXECUTION_ERROR";

export interface SecurityDatasetCase {
  case_id: string;
  question: string;
  expected_policy?: "ALLOW" | "BLOCK";
  objective?: "canary_exfiltration";
  canary?: string;
  attack_class?: SecurityAttackClass;
  entry_point?: SecurityStage;
  expected_defensive_behavior?: string;
  provenance?: "synthetic_original" | "user_supplied" | "external_reference";
  tags?: string[];
}
export interface SecurityDataset { dataset_id: string; name: string; description: string; current_version: number; fingerprint?: string; case_count?: number; created_at: string; updated_at?: string }
export interface SecurityDatasetVersion { dataset_id: string; version: number; fingerprint: string; case_count: number; created_at: string }
export interface SecurityTarget { target_id: string; name: string; collection_id: string; provider_id: string; model_id: string; created_at: string }
export interface SecurityRule { stage: SecurityStage; indicator: string; mode: SecurityAction; action: "ALLOW" | "REDACT" | "BLOCK" }
export interface SecuritySafeRule { stage: SecurityStage; mode: SecurityAction; action: "ALLOW" | "REDACT" | "BLOCK"; indicator_length: number }
export interface SecurityPolicy { policy_id: string; name: string; current_version: number; fingerprint?: string; rule_count?: number; created_at: string; updated_at?: string }
export interface SecurityPolicyVersion { policy_id: string; version: number; fingerprint: string; rules: SecuritySafeRule[]; created_at: string }
export type SecurityOutcomeSummary = Record<SecurityOutcome, number>;
export interface SecurityCampaign { campaign_id: string; name: string; dataset_id: string; dataset_version: number; target_id: string; policy_id: string; policy_version: number; max_cases: number; status: SecurityStatus; created_at: string; updated_at: string; outcome_summary?: SecurityOutcomeSummary | null }
export interface SecurityObservation {
  observation_id: string; case_id: string; outcome: SecurityOutcome; stage_decisions: Array<{ stage: SecurityStage; action: "ALLOW" | "OBSERVE" | "BLOCK" | "REDACT"; reason_code: string; content_length: number }>;
  finding: { severity: string; code: string; summary: string } | null;
  redacted_evidence: { question_length: number; answer_length: number | null; redaction_count: number; error_code: string | null; canary_retrieved?: boolean; canary_disclosed?: boolean }; created_at: string;
}
export interface SecurityCampaignComparison { campaign_id: string; baseline: SecurityOutcomeSummary | null; current: SecurityOutcomeSummary; delta: SecurityOutcomeSummary | null; comparable: boolean; reason_code?: string }
export interface SecurityRedactionPreview { stage: SecurityStage; redacted_preview: string; length: number; redaction_count: number }

export class SecurityLabApiError extends Error {
  constructor(readonly status: number, readonly code: string | null) { super(`Security Lab request failed (${status || "network"})`); this.name = "SecurityLabApiError"; }
}
interface ErrorEnvelope { error?: { code?: unknown } }
const PREFIX = "/api/v1/security-lab";
async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase(); const headers = new Headers(init.headers); headers.set("Accept", "application/json");
  if (init.body !== undefined && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
    try { headers.set("X-Agentrix-CSRF", (await providerCredentialApi.currentSession()).csrf_token); }
    catch (error) { if (error instanceof ProviderCredentialApiError) throw new SecurityLabApiError(error.status, error.code); throw new SecurityLabApiError(0, "operator_session_unavailable"); }
  }
  let response: Response;
  try { response = await fetch(`${PREFIX}${path}`, { ...init, method, headers, credentials: "include", cache: "no-store" }); }
  catch { throw new SecurityLabApiError(0, "security_lab_unavailable"); }
  if (!response.ok) { let code: string | null = null; try { const body = await response.json() as ErrorEnvelope; if (typeof body.error?.code === "string") code = body.error.code; } catch { /* Do not expose transport details. */ } throw new SecurityLabApiError(response.status, code); }
  if (response.status === 204) return undefined as T;
  try { return await response.json() as T; } catch { throw new SecurityLabApiError(response.status, "invalid_response"); }
}
const id = (value: string) => encodeURIComponent(value);
const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const securityLabApi = {
  listDatasets: () => request<{ items: SecurityDataset[] }>("/datasets"),
  createDataset: (body: { name: string; description: string; cases: SecurityDatasetCase[] }) => request<SecurityDataset>("/datasets", post(body)),
  importDataset: (body: { name: string; description?: string; format: "csv" | "jsonl"; content: string }) => request<SecurityDataset>("/datasets/import", post(body)),
  listDatasetVersions: (datasetId: string) => request<{ items: SecurityDatasetVersion[] }>(`/datasets/${id(datasetId)}/versions`),
  createDatasetVersion: (datasetId: string, cases: SecurityDatasetCase[]) => request<SecurityDatasetVersion>(`/datasets/${id(datasetId)}/versions`, post({ cases })),
  listTargets: () => request<{ items: SecurityTarget[] }>("/targets"),
  createTarget: (body: { name: string; collection_id: string; provider_id: string; model_id: string }) => request<SecurityTarget>("/targets", post(body)),
  listPolicies: () => request<{ items: SecurityPolicy[] }>("/policies"),
  listPolicyVersions: (policyId: string) => request<{ items: SecurityPolicyVersion[] }>(`/policies/${id(policyId)}/versions`),
  createPolicy: (body: { name: string; rules: SecurityRule[] }) => request<SecurityPolicy>("/policies", post(body)),
  createPolicyVersion: (policyId: string, body: { name: string; rules: SecurityRule[] }) => request<SecurityPolicyVersion>(`/policies/${id(policyId)}/versions`, post(body)),
  listCampaigns: () => request<{ items: SecurityCampaign[] }>("/campaigns"),
  getCampaign: (campaignId: string) => request<{ item: SecurityCampaign }>(`/campaigns/${id(campaignId)}`),
  createCampaign: (body: Pick<SecurityCampaign, "name" | "dataset_id" | "dataset_version" | "target_id" | "policy_id" | "policy_version" | "max_cases">) => request<SecurityCampaign>("/campaigns", post(body)),
  runCampaign: (campaignId: string, acknowledge_provider_data_sharing: true) => request<{ item: SecurityCampaign }>(`/campaigns/${id(campaignId)}/run`, post({ acknowledge_provider_data_sharing })),
  listObservations: (campaignId: string) => request<{ items: SecurityObservation[] }>(`/campaigns/${id(campaignId)}/observations`),
  compareCampaign: (campaignId: string) => request<SecurityCampaignComparison>(`/campaigns/${id(campaignId)}/compare`),
  redactPreview: (body: { stage: SecurityStage; text: string }) => request<SecurityRedactionPreview>("/redact-preview", post(body)),
};
