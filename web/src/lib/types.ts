export type WorkflowStatus =
  | "PENDING"
  | "RUNNING"
  | "NEEDS_ATTENTION"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED"
  | (string & {});

export type StepStatus =
  | "PENDING"
  | "WAITING_APPROVAL"
  | "RUNNING"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED"
  | (string & {});

export type WorkerRuntime = "rust" | "python";
export type WorkerStatus = "REGISTERED" | "ACTIVE" | "DRAINING" | "EXPIRED" | "STOPPED";

export interface HealthResponse {
  status: "live" | "ready" | "not_ready" | (string & {});
}

export interface VersionResponse {
  service: string;
  version: string;
}

export interface WorkflowListItem {
  id: string;
  name: string;
  status: WorkflowStatus;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
  error_code: string | null;
  step_count: number;
  attempt_count: number;
  retry_count: number;
  /** Present on console workflow pages when backed by a persisted start event. */
  started_at?: string | null;
  /** Present on console workflow pages when start and terminal timestamps are valid. */
  duration_ms?: number | null;
  /** Worker from the latest persisted attempt, when one exists. */
  worker_id?: string | null;
}

export type MetricDataState =
  | "measured"
  | "derived"
  | "simulated"
  | "imported"
  | "partial"
  | "unavailable";

export type MetricAvailability = "available" | "partial" | "unavailable";

export interface MetricMetadata {
  data_state: MetricDataState;
  availability: MetricAvailability;
  source: string;
  unit: string;
  sample_count: number | null;
  reason?: string;
}

export interface ConsoleActivityBucket {
  bucket_start: string;
  completed: number;
  failed: number;
  cancelled: number;
  sample_count?: number;
}

export interface ConsoleLatencyBucket {
  bucket_start: string;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  p99_latency_ms: number | null;
  sample_count: number;
}

export interface ConsoleFailureCategory {
  category: string;
  count: number;
  diagnostic_evidence_used: boolean;
}

export interface ConsoleMetricsResponse {
  as_of: string;
  window_start: string;
  window_seconds: number;
  bucket_seconds: number;
  total_runs: number;
  terminal_completed: number;
  terminal_failed: number;
  terminal_cancelled: number;
  terminal_sample_count: number;
  success_rate: number | null;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  p99_latency_ms: number | null;
  latency_sample_count: number;
  p95_latency_sample_count: number;
  p99_latency_sample_count: number;
  retry_attempt_count: number;
  started_attempt_count: number;
  scheduled_retry_count: number;
  retry_rate: number | null;
  registered_workers: number;
  healthy_workers: number;
  active_slots: number | null;
  capacity_slots: number | null;
  pending_approvals: number | null;
  queue_depth: number | null;
  queue_depth_availability: MetricAvailability;
  failure_categories: ConsoleFailureCategory[];
  activity: ConsoleActivityBucket[];
  latency_series: ConsoleLatencyBucket[];
  run_creation_series: ConsoleCountBucket[];
  retry_series: ConsoleRetryBucket[];
  pending_approval_series: ConsoleCountBucket[];
  worker_utilization_availability: string;
  queue_history_availability: string;
  metric_metadata: Record<string, MetricMetadata>;
}

export interface ConsoleCountBucket {
  bucket_start: string;
  count: number;
}

export interface ConsoleRetryBucket {
  bucket_start: string;
  retry_attempt_count: number;
  started_attempt_count: number;
  retry_rate: number | null;
}

export type ComponentHealthStatus =
  | "healthy"
  | "degraded"
  | "unavailable"
  | "unknown"
  | "not_configured";

export interface ConsoleHealthComponent {
  status: ComponentHealthStatus;
  detail: string;
  polling_fallback_active?: boolean;
  healthy_count?: number;
  registered_count?: number;
  active_slots?: number | null;
  capacity_slots?: number | null;
}

export interface ConsoleHealthResponse {
  as_of: string;
  status: ComponentHealthStatus;
  components: {
    coordinator: ConsoleHealthComponent;
    postgres: ConsoleHealthComponent;
    pgvector: ConsoleHealthComponent;
    redis: ConsoleHealthComponent;
    rust_workers: ConsoleHealthComponent;
    python_workers: ConsoleHealthComponent;
  };
}

export interface ConsoleAttentionItem {
  category: string;
  title: string;
  subtitle: string;
  severity: string;
  evidence_kind: string;
  evidence_id: string | null;
  workflow_id: string | null;
  step_id: string | null;
  worker_id: string | null;
  observed_at: string;
  state?: "active" | "resolved";
  resolved_at?: string | null;
  resolution_reason?: string | null;
  run_name?: string | null;
  recovery_worker_id?: string | null;
  count: number;
  link_kind: string;
}

export interface ConsoleAttentionPage {
  as_of: string;
  window_start: string;
  window_seconds: number;
  items: ConsoleAttentionItem[];
  limit: number;
  has_more: boolean;
}

export type ConsoleWorkflowSort =
  | "created_at_desc"
  | "created_at_asc"
  | "completed_at_desc"
  | "completed_at_asc";

export type ConsoleWorkflowTimeBasis = "created_at" | "completed_at";

export interface ConsoleWorkflowPage {
  as_of: string;
  window_start: string;
  window_seconds: number;
  items: WorkflowListItem[];
  limit: number;
  offset: number;
  total: number;
  sort: ConsoleWorkflowSort;
  time_basis: ConsoleWorkflowTimeBasis;
}

export interface WorkflowPage {
  items: WorkflowListItem[];
  limit: number;
  next_cursor: string | null;
}

export interface WorkflowSummary {
  id: string;
  name: string;
  status: WorkflowStatus;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
  version: number;
}

export interface StrictReplayRecord {
  replay_workflow_id: string;
  original_workflow_id: string;
  recording_sha256: string;
  created_at: string;
}

export interface StrictReplayResponse {
  replay: StrictReplayRecord;
  workflow: WorkflowSummary;
}

export interface AmbiguousInferenceAttempt {
  id: string;
  workflow_id: string;
  workflow_name: string;
  step_id: string;
  step_name: string;
  status: string;
  provider_id: string;
  model_id: string;
  request_id: string | null;
  dispatched_at: string | null;
  error_code: string | null;
  version: number;
  recovery_decision: {
    action: string;
    actor_credential_id: string;
    evidence_reference: string | null;
    reason: string;
  } | null;
  dispatch_may_have_occurred: boolean;
  replacement_attempt_id?: string | null;
  replacement_attempt_status?: string | null;
  replacement_attempt_request_id?: string | null;
  replacement_attempt_updated_at?: string | null;
  replacement_attempt_error_code?: string | null;
  created_at: string;
  updated_at: string;
}

export interface InferenceRecoveryAuditEvent {
  event_type: string;
  actor: string;
  metadata: unknown;
  occurred_at: string;
}

export interface InferenceRecoveryDetail {
  attempt: AmbiguousInferenceAttempt;
  audit: InferenceRecoveryAuditEvent[];
}

export interface StepResultSummary {
  step_id: string;
  status: StepStatus;
  has_output: boolean;
  output: unknown | null;
}

export interface RetryPolicy {
  max_attempts: number;
  initial_delay_ms: number;
  max_delay_ms: number;
  backoff_multiplier_milli: number;
  jitter_percent: number;
  retryable_error_categories: Array<
    "TRANSIENT" | "RATE_LIMITED" | "TIMEOUT" | "UNAVAILABLE" | "PERMANENT" | "VALIDATION"
  >;
  handler_safety?: "PURE" | "PROVIDER_IDEMPOTENT" | "RECONCILIABLE" | "NON_REPEATABLE";
}

export interface WorkflowCreateStep {
  id: string;
  depends_on: string[];
  name: string;
  handler_id: string;
  input: Record<string, unknown>;
  retry_policy: RetryPolicy;
}

export interface WorkflowCreateRequest {
  name: string;
  input: Record<string, unknown>;
  steps: WorkflowCreateStep[];
  dataflow_version?: 1;
  policy?: WorkflowPolicy;
}

export type PolicyDecision = "ALLOW" | "DENY" | "REQUIRE_APPROVAL";

export interface WorkflowPolicyRule {
  handler_id: string;
  decision: PolicyDecision;
}

export interface WorkflowPolicy {
  schema_version: 1;
  policy_id: string;
  version: number;
  default_decision: PolicyDecision;
  rules: WorkflowPolicyRule[];
}

export type ApprovalStatus = "PENDING" | "APPROVED" | "REJECTED" | "EXPIRED" | "SUPERSEDED";

export interface ApprovalRecord {
  id: string;
  workflow_run_id: string;
  workflow_name: string;
  step_id: string;
  step_name: string;
  handler_id: string | null;
  policy_id: string;
  policy_version: number;
  status: ApprovalStatus | (string & {});
  version: number;
  expires_at: string;
  created_at: string;
  updated_at: string;
  decision_id: string | null;
  decision_action: "APPROVE" | "REJECT" | null;
  actor_credential_id: string | null;
  decided_at: string | null;
}

export interface ApprovalPage {
  items: ApprovalRecord[];
  limit: number;
  offset: number;
}

export interface ApprovalEvent {
  id: number;
  approval_id: string;
  event_type: string;
  from_status: ApprovalStatus | null;
  to_status: ApprovalStatus;
  actor_credential_id: string | null;
  decision_id: string | null;
  occurred_at: string;
  metadata: Record<string, unknown>;
}

export interface ApprovalHistoryPage {
  items: ApprovalEvent[];
  limit: number;
  offset: number;
}

export interface ApprovalDetail {
  approval: ApprovalRecord;
  policy: WorkflowPolicy;
  events: ApprovalEvent[];
  workflow_status: WorkflowStatus;
  step_status: StepStatus;
  handler_dispatched: boolean;
  handler_ever_dispatched: boolean;
  external_operation_status: ExternalOperationRecord["status"] | null;
  decision_reason: string;
}

export interface WorkflowPolicyEvidence {
  workflow_id: string;
  policy: WorkflowPolicy | null;
}

export interface WorkflowGraphNode {
  step_id: string;
  name: string;
  ordinal: number;
  depends_on: string[];
}

export interface WorkflowGraph {
  workflow_id: string;
  nodes: WorkflowGraphNode[];
}

export interface WorkflowHandlerPage {
  items: string[];
  limit: number;
  offset: number;
}

export interface StepSummary {
  id: string;
  workflow_run_id: string;
  ordinal: number;
  name: string;
  handler_id: string | null;
  status: StepStatus;
  retry_policy: Record<string, unknown>;
  next_eligible_at: string | null;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
  version: number;
}

export interface WorkflowEvent {
  id: string;
  workflow_run_id: string;
  step_id: string | null;
  sequence: number;
  event_type: string;
  previous_status: string | null;
  new_status: string | null;
  occurred_at: string;
  metadata: Record<string, unknown>;
}

export interface StepAttempt {
  id: string;
  workflow_run_id: string;
  step_id: string;
  attempt_number: number;
  worker_id: string;
  fencing_token: number;
  status: string;
  started_at: string;
  heartbeat_at: string;
  lease_expires_at: string;
  completed_at: string | null;
  error_code: string | null;
  outcome_category: string | null;
  retry_decision: string | null;
  next_eligible_at: string | null;
  lease_lost_at: string | null;
  handler_started_at: string | null;
}

export interface WorkflowTimelineEntry {
  event_id: string | null;
  sort_id: string;
  occurred_at: string | null;
  recorded_at: string;
  event_type: string;
  step_id: string | null;
  attempt_id: string | null;
  operation_ref: string | null;
  worker_id: string | null;
  sequence: number | null;
  status: string | null;
  source: string;
  trace_id: string;
  span_id: string | null;
  parent_span_id: string | null;
  duration_ms: number | null;
  error_category: string | null;
  fault_injected: boolean | null;
  result_count: number | null;
  top_k: number | null;
  span_sequence: number | null;
}

export interface TimelinePage {
  workflow_id: string;
  trace_id: string;
  entries: WorkflowTimelineEntry[];
  limit: number;
  offset: number;
  diagnostic_status: string;
  diagnostic_reason_codes: string[];
  diagnostic_known_limitations: string[];
}

export interface DiagnosticSpan {
  event_id: string;
  workflow_run_id: string;
  step_id: string;
  attempt_id: string;
  operation_ref: string;
  worker_id: string;
  registration_generation: number;
  fencing_token: number;
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
  span_sequence: number;
  operation: string;
  target: string | null;
  status: string;
  duration_ms: number | null;
  error_category: string | null;
  fault_injected: boolean;
  result_count: number | null;
  top_k: number | null;
  dropped_count: number;
  capture_complete: boolean;
  recorded_at: string;
}

export interface TracePage {
  workflow_id: string;
  trace_id: string;
  spans: DiagnosticSpan[];
  limit: number;
  offset: number;
  status: string;
  reason_codes: string[];
  known_limitations: string[];
}

export interface WorkflowMetrics {
  workflow_status: string;
  attempt_count: number;
  scheduled_retry_count: number;
  mean_attempt_duration_ms: number | null;
  mean_claim_latency_ms: number | null;
  mean_step_execution_duration_ms: number | null;
  worker_lease_expiration_count: number;
  mean_queue_wait_ms: number | null;
  mean_result_submission_latency_ms: number | null;
  tool_count: number;
  model_count: number;
  retrieval_count: number;
  mean_tool_duration_ms: number | null;
  mean_model_duration_ms: number | null;
  mean_retrieval_duration_ms: number | null;
  retrieval_failure_count: number;
  evaluation_failure_count: number;
}

export interface WorkflowMetricsResponse {
  workflow_id: string;
  aggregation_scope: string;
  definitions: string;
  metrics: WorkflowMetrics;
}

export interface FailureExplanation {
  workflow_id: string;
  status: string;
  reason_code: string;
  message: string;
  evidence_status: string;
  evidence_ids: string[];
}

export interface ExternalOperationRecord {
  workflow_run_id: string;
  step_id: string;
  status: string;
  declared_attempt_id: string;
  last_attempt_id: string;
  result: unknown | null;
  evidence: Record<string, unknown>;
  version: number;
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
}

export interface OverviewCounts {
  pending: number;
  running: number;
  needs_attention: number;
  completed: number;
  failed: number;
  cancelled: number;
}

export interface OverviewWorkerCounts {
  total: number;
  registered: number;
  active: number;
  draining: number;
  expired: number;
  stopped: number;
}

export interface OverviewDiagnostics {
  span_count: number;
  latest_recorded_at: string | null;
}

export interface OverviewResponse {
  as_of: string;
  window_seconds: number;
  window_start: string;
  workflow_counts: OverviewCounts;
  recent_workflows: WorkflowListItem[];
  recent_failures: WorkflowListItem[];
  worker_counts: OverviewWorkerCounts | null;
  diagnostics: OverviewDiagnostics | null;
}

export interface WorkerCapabilities {
  runtime: WorkerRuntime;
  handler_ids: string[];
  protocol_features: string[];
  max_concurrency: number;
}

export interface ConsoleWorkerSummary {
  worker_id: string;
  runtime_version: string;
  registration_generation: number;
  capabilities: WorkerCapabilities;
  status: WorkerStatus;
  available: boolean;
  registered_at: string;
  last_heartbeat_at: string | null;
  lease_expires_at: string;
  active_attempt_count: number;
}

export interface ConsoleWorkerPage {
  items: ConsoleWorkerSummary[];
  limit: number;
  offset: number;
}

export interface EvaluationEvent {
  event_id: string;
  workflow_id: string;
  step_id: string;
  attempt_id: string;
  worker_id: string;
  registration_generation: number;
  fencing_token: number;
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
  recorded_at: string;
  operation: "retrieval" | "evaluation" | (string & {});
  target: string | null;
  status: "ok" | "error" | "cancelled" | (string & {});
  error_category: string | null;
  fault_injected: boolean;
  result_count: number | null;
  top_k: number | null;
  dropped_count: number;
  capture_complete: boolean;
}

export interface EvaluationPage {
  items: EvaluationEvent[];
  limit: number;
  next_cursor: string | null;
}
