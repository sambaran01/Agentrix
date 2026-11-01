use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sqlx::FromRow;
use std::{collections::HashMap, fmt};
use uuid::Uuid;

use crate::policy::WorkflowPolicy;
use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{AttemptOutcomeCategory, ExternalOperationStatus, RetryDecision, RetryPolicy},
    workflow::{AttemptStatus, StepStatus, WorkflowStatus},
    workflow_graph::{WorkflowGraphError, validate_dependency_graph},
};

#[derive(Clone, Debug, PartialEq)]
pub struct StepCreate {
    pub id: StepId,
    pub name: String,
    pub handler_id: Option<String>,
    pub input: Option<Value>,
    pub retry_policy: RetryPolicy,
}

#[derive(Clone, Debug, PartialEq)]
pub struct WorkflowCreate {
    pub id: RunId,
    pub name: String,
    pub input: Value,
    pub steps: Vec<StepCreate>,
}

/// A workflow with validated `(step_id, prerequisite_id)` dependency edges.
/// An empty edge list explicitly creates independent roots.
#[derive(Clone, Debug, PartialEq)]
pub struct WorkflowGraphCreate {
    pub(super) workflow: WorkflowCreate,
    pub(super) dependencies: Vec<(StepId, StepId)>,
    pub(super) policy: Option<WorkflowPolicy>,
    pub(super) dataflow_version: u8,
    pub(super) owner_credential_id: Option<Uuid>,
}

impl WorkflowGraphCreate {
    pub fn new(
        workflow: WorkflowCreate,
        dependencies: Vec<(StepId, StepId)>,
    ) -> Result<Self, WorkflowGraphError> {
        let mut nodes: Vec<_> = workflow
            .steps
            .iter()
            .map(|step| (step.id, vec![]))
            .collect();
        let positions: HashMap<_, _> = nodes
            .iter()
            .enumerate()
            .map(|(index, (id, _))| (*id, index))
            .collect();
        for (step_id, prerequisite_id) in &dependencies {
            let index = positions
                .get(step_id)
                .ok_or(WorkflowGraphError::MissingDependency)?;
            nodes[*index].1.push(*prerequisite_id);
        }
        validate_dependency_graph(&nodes)?;
        Ok(Self {
            workflow,
            dependencies,
            policy: None,
            dataflow_version: 0,
            owner_credential_id: None,
        })
    }

    /// Enables an explicit versioned data-reference contract for this run.
    pub fn with_dataflow_version(mut self, version: u8) -> Self {
        self.dataflow_version = version;
        self
    }

    /// Bind this newly-created immutable run to an authenticated operator.
    pub fn with_owner(mut self, owner_credential_id: Uuid) -> Self {
        self.owner_credential_id = Some(owner_credential_id);
        self
    }

    /// Attach an immutable validated policy snapshot to this workflow.
    pub fn with_policy(
        mut self,
        policy: WorkflowPolicy,
    ) -> Result<Self, crate::policy::PolicyError> {
        policy.validate()?;
        self.policy = Some(policy);
        Ok(self)
    }

    pub(super) fn legacy_chain(workflow: WorkflowCreate) -> Self {
        let dependencies = workflow
            .steps
            .windows(2)
            .map(|pair| (pair[1].id, pair[0].id))
            .collect();
        Self {
            workflow,
            dependencies,
            policy: None,
            dataflow_version: 0,
            owner_credential_id: None,
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ApprovalStatus {
    Pending,
    Approved,
    Rejected,
    Expired,
    Superseded,
}

impl ApprovalStatus {
    pub(crate) fn as_str(self) -> &'static str {
        match self {
            Self::Pending => "PENDING",
            Self::Approved => "APPROVED",
            Self::Rejected => "REJECTED",
            Self::Expired => "EXPIRED",
            Self::Superseded => "SUPERSEDED",
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ApprovalAction {
    Approve,
    Reject,
}

impl ApprovalAction {
    pub(crate) fn as_str(self) -> &'static str {
        match self {
            Self::Approve => "APPROVE",
            Self::Reject => "REJECT",
        }
    }

    pub(crate) fn status(self) -> ApprovalStatus {
        match self {
            Self::Approve => ApprovalStatus::Approved,
            Self::Reject => ApprovalStatus::Rejected,
        }
    }
}

/// Safe approval projection. Request inputs and opaque operation keys are
/// intentionally omitted from JSON serialization.
#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct ApprovalRecord {
    pub id: Uuid,
    pub workflow_run_id: Uuid,
    pub workflow_name: String,
    pub step_id: Uuid,
    pub step_name: String,
    pub handler_id: Option<String>,
    pub policy_id: String,
    pub policy_version: i32,
    pub status: String,
    pub version: i64,
    pub expires_at: DateTime<Utc>,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub decision_id: Option<Uuid>,
    pub decision_action: Option<String>,
    pub actor_credential_id: Option<Uuid>,
    pub decided_at: Option<DateTime<Utc>>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ApprovalDetail {
    pub approval: ApprovalRecord,
    pub policy: WorkflowPolicy,
    pub events: Vec<ApprovalEventRecord>,
    pub workflow_status: String,
    pub step_status: String,
    /// Whether the latest persisted attempt crossed the handler-start boundary.
    pub handler_dispatched: bool,
    /// Whether any persisted attempt for this step crossed the handler-start boundary.
    pub handler_ever_dispatched: bool,
    pub external_operation_status: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct ApprovalEventRecord {
    pub id: i64,
    pub approval_id: Uuid,
    pub event_type: String,
    pub from_status: Option<String>,
    pub to_status: String,
    pub actor_credential_id: Option<Uuid>,
    pub decision_id: Option<Uuid>,
    pub occurred_at: DateTime<Utc>,
    pub metadata: Value,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ApprovalDecisionReceipt {
    pub approval: ApprovalRecord,
    pub duplicate: bool,
}

/// A bounded graph node projection without execution payloads.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct WorkflowGraphRecord {
    pub id: StepId,
    pub name: String,
    pub ordinal: i32,
    pub depends_on: Vec<StepId>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct WorkflowRecord {
    pub id: RunId,
    pub name: String,
    pub status: WorkflowStatus,
    pub input: Value,
    pub output: Option<Value>,
    pub error_code: Option<String>,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub completed_at: Option<DateTime<Utc>>,
    pub version: i64,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct StrictReplayRecord {
    pub replay_workflow_id: RunId,
    pub original_workflow_id: RunId,
    pub recording_sha256: String,
    pub created_at: DateTime<Utc>,
}

#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct AmbiguousInferenceAttempt {
    pub id: Uuid,
    pub workflow_id: Uuid,
    pub workflow_name: String,
    pub step_id: Uuid,
    pub step_name: String,
    pub status: String,
    pub provider_id: String,
    pub model_id: String,
    pub request_id: Option<String>,
    pub dispatched_at: Option<DateTime<Utc>>,
    pub error_code: Option<String>,
    pub version: i64,
    pub recovery_decision: Option<Value>,
    pub dispatch_may_have_occurred: bool,
    pub replacement_attempt_id: Option<Uuid>,
    pub replacement_attempt_status: Option<String>,
    pub replacement_attempt_request_id: Option<String>,
    pub replacement_attempt_updated_at: Option<DateTime<Utc>>,
    pub replacement_attempt_error_code: Option<String>,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
}

#[derive(Clone, PartialEq, Serialize)]
pub struct StepRecord {
    pub id: StepId,
    pub workflow_run_id: RunId,
    pub ordinal: i32,
    pub name: String,
    pub handler_id: Option<String>,
    pub status: StepStatus,
    pub input: Option<Value>,
    pub output: Option<Value>,
    pub error_code: Option<String>,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub completed_at: Option<DateTime<Utc>>,
    pub version: i64,
    pub retry_policy: RetryPolicy,
    pub next_eligible_at: Option<DateTime<Utc>>,
    #[serde(skip_serializing)]
    pub operation_key: Uuid,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct WorkflowEvent {
    pub id: Uuid,
    pub workflow_run_id: RunId,
    pub step_id: Option<StepId>,
    pub sequence: i64,
    pub event_type: String,
    pub previous_status: Option<String>,
    pub new_status: Option<String>,
    pub occurred_at: DateTime<Utc>,
    pub metadata: Value,
}

#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct DiagnosticSpanRecord {
    pub event_id: Uuid,
    pub workflow_run_id: Uuid,
    pub step_id: Uuid,
    pub attempt_id: Uuid,
    pub operation_ref: String,
    pub worker_id: Uuid,
    pub registration_generation: i64,
    pub fencing_token: i64,
    pub trace_id: String,
    pub span_id: String,
    pub parent_span_id: Option<String>,
    pub span_sequence: i16,
    pub operation: String,
    pub target: Option<String>,
    pub status: String,
    pub duration_ms: Option<i64>,
    pub error_category: Option<String>,
    pub fault_injected: bool,
    pub result_count: Option<i32>,
    pub top_k: Option<i32>,
    pub dropped_count: i16,
    pub capture_complete: bool,
    pub recorded_at: DateTime<Utc>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct DiagnosticTraceCompleteness {
    pub status: &'static str,
    pub reason_codes: Vec<&'static str>,
    pub known_limitations: Vec<&'static str>,
}

#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct TimelineRecord {
    pub event_id: Option<Uuid>,
    pub sort_id: Uuid,
    pub occurred_at: Option<DateTime<Utc>>,
    pub recorded_at: DateTime<Utc>,
    pub event_type: String,
    pub step_id: Option<Uuid>,
    pub attempt_id: Option<Uuid>,
    pub operation_ref: Option<String>,
    pub worker_id: Option<Uuid>,
    pub sequence: Option<i64>,
    pub status: Option<String>,
    pub source: String,
    pub trace_id: String,
    pub span_id: Option<String>,
    pub parent_span_id: Option<String>,
    pub duration_ms: Option<i64>,
    pub error_category: Option<String>,
    pub fault_injected: Option<bool>,
    pub result_count: Option<i32>,
    pub top_k: Option<i32>,
    pub span_sequence: Option<i16>,
}

#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct WorkflowMetricsRecord {
    pub workflow_status: String,
    pub attempt_count: i64,
    pub scheduled_retry_count: i64,
    pub mean_attempt_duration_ms: Option<f64>,
    pub mean_claim_latency_ms: Option<f64>,
    pub mean_step_execution_duration_ms: Option<f64>,
    pub worker_lease_expiration_count: i64,
    pub mean_queue_wait_ms: Option<f64>,
    pub mean_result_submission_latency_ms: Option<f64>,
    pub tool_count: i64,
    pub model_count: i64,
    pub retrieval_count: i64,
    pub mean_tool_duration_ms: Option<f64>,
    pub mean_model_duration_ms: Option<f64>,
    pub mean_retrieval_duration_ms: Option<f64>,
    pub retrieval_failure_count: i64,
    pub evaluation_failure_count: i64,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct WorkflowListItem {
    pub id: RunId,
    pub name: String,
    pub status: WorkflowStatus,
    /// Earliest persisted workflow.started event, absent when execution never began.
    pub started_at: Option<DateTime<Utc>>,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub completed_at: Option<DateTime<Utc>>,
    pub duration_ms: Option<i64>,
    pub error_code: Option<String>,
    /// Worker from the latest persisted attempt, when an attempt exists.
    pub worker_id: Option<Uuid>,
    pub step_count: i64,
    pub attempt_count: i64,
    pub retry_count: i64,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum WorkflowListSort {
    CreatedAtDesc,
    CreatedAtAsc,
    CompletedAtDesc,
    CompletedAtAsc,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum WorkflowListTimeBasis {
    CreatedAt,
    CompletedAt,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct WorkflowListOptions {
    pub limit: i64,
    pub offset: i64,
    pub status: Option<WorkflowStatus>,
    pub window_start: Option<DateTime<Utc>>,
    pub window_end: Option<DateTime<Utc>>,
    pub time_basis: WorkflowListTimeBasis,
    pub sort: WorkflowListSort,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct WorkflowListPage {
    pub items: Vec<WorkflowListItem>,
    pub total: i64,
    pub limit: i64,
    pub offset: i64,
    pub sort: WorkflowListSort,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ConsoleFailureCategory {
    pub category: String,
    pub count: i64,
    /// `true` when category assignment used optional diagnostic spans.
    pub diagnostic_evidence_used: bool,
}

#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct ConsoleActivityBucket {
    pub bucket_start: DateTime<Utc>,
    pub sample_count: i64,
    pub completed: i64,
    pub failed: i64,
    pub cancelled: i64,
}

#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct ConsoleLatencyBucket {
    pub bucket_start: DateTime<Utc>,
    pub sample_count: i64,
    pub p50_latency_ms: Option<f64>,
    pub p95_latency_ms: Option<f64>,
    pub p99_latency_ms: Option<f64>,
}

#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct ConsoleCountBucket {
    pub bucket_start: DateTime<Utc>,
    pub count: i64,
    /// Number of persisted observations behind the point, or one observed gauge sample.
    pub sample_count: i64,
}

#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct ConsoleRetryBucket {
    pub bucket_start: DateTime<Utc>,
    pub retry_attempt_count: i64,
    pub started_attempt_count: i64,
    pub retry_rate: Option<f64>,
}

#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct ConsoleAttentionItem {
    pub category: String,
    pub title: String,
    pub subtitle: String,
    pub severity: String,
    pub evidence_kind: String,
    pub evidence_id: String,
    pub workflow_id: Option<Uuid>,
    pub step_id: Option<Uuid>,
    pub worker_id: Option<Uuid>,
    pub observed_at: DateTime<Utc>,
    pub count: i64,
    pub link_kind: String,
    pub state: String,
    pub resolved_at: Option<DateTime<Utc>>,
    pub resolution_reason: Option<String>,
    pub run_name: Option<String>,
    pub recovery_worker_id: Option<Uuid>,
}

/// Bounded data-only projection for operational dashboard metrics.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ConsoleMetricsSnapshot {
    pub as_of: DateTime<Utc>,
    pub window_start: DateTime<Utc>,
    pub window_seconds: i64,
    pub bucket_seconds: i64,
    pub total_runs: i64,
    pub terminal_completed: i64,
    pub terminal_failed: i64,
    pub terminal_cancelled: i64,
    pub terminal_sample_count: i64,
    pub success_rate: Option<f64>,
    pub p50_latency_ms: Option<f64>,
    pub p95_latency_ms: Option<f64>,
    pub p99_latency_ms: Option<f64>,
    pub latency_sample_count: i64,
    pub p95_latency_sample_count: i64,
    pub p99_latency_sample_count: i64,
    pub retry_attempt_count: i64,
    pub started_attempt_count: i64,
    pub scheduled_retry_count: i64,
    pub retry_rate: Option<f64>,
    pub registered_workers: i64,
    pub healthy_workers: i64,
    pub active_slots: i64,
    pub capacity_slots: Option<i64>,
    pub pending_approvals: i64,
    pub queue_depth: Option<i64>,
    pub queue_depth_availability: String,
    pub failure_categories: Vec<ConsoleFailureCategory>,
    pub activity: Vec<ConsoleActivityBucket>,
    pub latency_series: Vec<ConsoleLatencyBucket>,
    pub run_creation_series: Vec<ConsoleCountBucket>,
    pub retry_series: Vec<ConsoleRetryBucket>,
    pub pending_approval_series: Vec<ConsoleCountBucket>,
    /// Historical worker capacity is not persisted, so no historical series is inferred.
    pub worker_utilization_availability: String,
    /// Historical runnable eligibility is not persisted as a durable sample.
    pub queue_history_availability: String,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ConsoleAttentionSnapshot {
    pub as_of: DateTime<Utc>,
    pub window_start: DateTime<Utc>,
    pub window_seconds: i64,
    pub items: Vec<ConsoleAttentionItem>,
    pub has_more: bool,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct WorkflowStateCounts {
    pub pending: i64,
    pub running: i64,
    pub needs_attention: i64,
    pub completed: i64,
    pub failed: i64,
    pub cancelled: i64,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct DiagnosticActivitySummary {
    pub span_count: i64,
    pub latest_recorded_at: Option<DateTime<Utc>>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct WorkflowOverviewSummary {
    pub as_of: DateTime<Utc>,
    pub window_start: DateTime<Utc>,
    pub workflow_counts: WorkflowStateCounts,
    pub diagnostics: DiagnosticActivitySummary,
}

#[derive(Clone, Debug, PartialEq, Serialize, FromRow)]
pub struct ConsoleEvaluationActivity {
    pub event_id: Uuid,
    pub workflow_id: Uuid,
    pub step_id: Uuid,
    pub attempt_id: Uuid,
    pub worker_id: Uuid,
    pub registration_generation: i64,
    pub fencing_token: i64,
    pub trace_id: String,
    pub span_id: String,
    pub parent_span_id: Option<String>,
    pub recorded_at: DateTime<Utc>,
    pub operation: String,
    pub target: Option<String>,
    pub status: String,
    pub error_category: Option<String>,
    pub fault_injected: bool,
    pub result_count: Option<i32>,
    pub top_k: Option<i32>,
    pub dropped_count: i16,
    pub capture_complete: bool,
}

#[derive(Clone, PartialEq)]
pub struct ClaimedStep {
    pub workflow_run_id: RunId,
    pub step_id: StepId,
    pub ordinal: i32,
    pub name: String,
    pub handler_id: Option<String>,
    pub input: Option<Value>,
    pub attempt_id: Uuid,
    pub attempt_number: i64,
    pub worker_id: WorkerId,
    pub registration_generation: Option<i64>,
    pub fencing_token: i64,
    pub lease_expires_at: DateTime<Utc>,
    pub retry_policy: RetryPolicy,
    pub operation_key: Uuid,
    pub reclaimed: bool,
    pub reconciliation_required: bool,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct StepAttemptRecord {
    pub id: Uuid,
    pub workflow_run_id: RunId,
    pub step_id: StepId,
    pub attempt_number: i64,
    pub worker_id: WorkerId,
    pub fencing_token: i64,
    pub status: AttemptStatus,
    pub started_at: DateTime<Utc>,
    pub heartbeat_at: DateTime<Utc>,
    pub lease_expires_at: DateTime<Utc>,
    pub completed_at: Option<DateTime<Utc>>,
    pub error_code: Option<String>,
    pub outcome_category: Option<AttemptOutcomeCategory>,
    pub retry_decision: Option<RetryDecision>,
    pub next_eligible_at: Option<DateTime<Utc>>,
    pub lease_lost_at: Option<DateTime<Utc>>,
    pub handler_started_at: Option<DateTime<Utc>>,
}

#[derive(Clone, PartialEq, Serialize)]
pub struct ExternalOperationRecord {
    pub workflow_run_id: RunId,
    pub step_id: StepId,
    #[serde(skip_serializing)]
    pub operation_key: Uuid,
    pub status: ExternalOperationStatus,
    pub declared_attempt_id: Uuid,
    pub last_attempt_id: Uuid,
    pub result: Option<Value>,
    pub evidence: Value,
    pub version: i64,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub resolved_at: Option<DateTime<Utc>>,
}

impl fmt::Debug for StepRecord {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("StepRecord")
            .field("id", &self.id)
            .field("workflow_run_id", &self.workflow_run_id)
            .field("ordinal", &self.ordinal)
            .field("name", &self.name)
            .field("handler_id", &self.handler_id)
            .field("status", &self.status)
            .field("input", &self.input)
            .field("output", &self.output)
            .field("error_code", &self.error_code)
            .field("version", &self.version)
            .field("retry_policy", &self.retry_policy)
            .field("next_eligible_at", &self.next_eligible_at)
            .field("operation_key", &"[REDACTED]")
            .finish()
    }
}

impl fmt::Debug for ClaimedStep {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("ClaimedStep")
            .field("workflow_run_id", &self.workflow_run_id)
            .field("step_id", &self.step_id)
            .field("ordinal", &self.ordinal)
            .field("name", &self.name)
            .field("handler_id", &self.handler_id)
            .field("attempt_id", &self.attempt_id)
            .field("attempt_number", &self.attempt_number)
            .field("worker_id", &self.worker_id)
            .field("fencing_token", &self.fencing_token)
            .field("operation_key", &"[REDACTED]")
            .field("reclaimed", &self.reclaimed)
            .field("reconciliation_required", &self.reconciliation_required)
            .finish()
    }
}

impl fmt::Debug for ExternalOperationRecord {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("ExternalOperationRecord")
            .field("workflow_run_id", &self.workflow_run_id)
            .field("step_id", &self.step_id)
            .field("operation_key", &"[REDACTED]")
            .field("status", &self.status)
            .field("declared_attempt_id", &self.declared_attempt_id)
            .field("last_attempt_id", &self.last_attempt_id)
            .field("result", &self.result)
            .field("evidence", &self.evidence)
            .field("version", &self.version)
            .finish()
    }
}

#[derive(FromRow)]
pub(super) struct WorkflowRow {
    pub id: Uuid,
    pub name: String,
    pub status: String,
    pub input: Value,
    pub output: Option<Value>,
    pub error_code: Option<String>,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub completed_at: Option<DateTime<Utc>>,
    pub version: i64,
}

#[derive(FromRow)]
pub(super) struct WorkflowListRow {
    pub id: Uuid,
    pub name: String,
    pub status: String,
    pub started_at: Option<DateTime<Utc>>,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub completed_at: Option<DateTime<Utc>>,
    pub duration_ms: Option<i64>,
    pub error_code: Option<String>,
    pub worker_id: Option<Uuid>,
    pub step_count: i64,
    pub attempt_count: i64,
    pub retry_count: i64,
}

#[derive(FromRow)]
pub(super) struct WorkflowOverviewRow {
    pub as_of: DateTime<Utc>,
    pub window_start: DateTime<Utc>,
    pub pending: i64,
    pub running: i64,
    pub needs_attention: i64,
    pub completed: i64,
    pub failed: i64,
    pub cancelled: i64,
    pub span_count: i64,
    pub latest_recorded_at: Option<DateTime<Utc>>,
}

#[derive(FromRow)]
pub(super) struct ConsoleMetricsCoreRow {
    pub as_of: DateTime<Utc>,
    pub window_start: DateTime<Utc>,
    pub total_runs: i64,
    pub terminal_completed: i64,
    pub terminal_failed: i64,
    pub terminal_cancelled: i64,
    pub terminal_sample_count: i64,
    pub success_rate: Option<f64>,
    pub p50_latency_ms: Option<f64>,
    pub p95_latency_ms: Option<f64>,
    pub p99_latency_ms: Option<f64>,
    pub latency_sample_count: i64,
    pub retry_attempt_count: i64,
    pub started_attempt_count: i64,
    pub scheduled_retry_count: i64,
    pub retry_rate: Option<f64>,
    pub registered_workers: i64,
    pub healthy_workers: i64,
    pub active_slots: i64,
    pub capacity_slots: Option<i64>,
    pub pending_approvals: i64,
    pub queue_depth: Option<i64>,
    pub queue_depth_availability: String,
}

#[derive(FromRow)]
pub(super) struct ConsoleFailureCategoryRow {
    pub category: String,
    pub count: i64,
    pub diagnostic_evidence_used: bool,
}

#[derive(FromRow)]
pub(super) struct StepRow {
    pub id: Uuid,
    pub workflow_run_id: Uuid,
    pub ordinal: i32,
    pub name: String,
    pub handler_id: Option<String>,
    pub status: String,
    pub input: Option<Value>,
    pub output: Option<Value>,
    pub error_code: Option<String>,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub completed_at: Option<DateTime<Utc>>,
    pub version: i64,
    pub retry_policy: Value,
    pub next_eligible_at: Option<DateTime<Utc>>,
    pub operation_key: Uuid,
}

#[derive(FromRow)]
pub(super) struct EventRow {
    pub id: Uuid,
    pub workflow_run_id: Uuid,
    pub workflow_step_id: Option<Uuid>,
    pub sequence: i64,
    pub event_type: String,
    pub previous_status: Option<String>,
    pub new_status: Option<String>,
    pub occurred_at: DateTime<Utc>,
    pub metadata: Value,
}

#[derive(FromRow)]
pub(super) struct AttemptRow {
    pub id: Uuid,
    pub workflow_run_id: Uuid,
    pub step_id: Uuid,
    pub attempt_number: i64,
    pub worker_id: Uuid,
    pub fencing_token: i64,
    pub status: String,
    pub started_at: DateTime<Utc>,
    pub heartbeat_at: DateTime<Utc>,
    pub lease_expires_at: DateTime<Utc>,
    pub completed_at: Option<DateTime<Utc>>,
    pub error_code: Option<String>,
    pub outcome_category: Option<String>,
    pub retry_decision: Option<String>,
    pub next_eligible_at: Option<DateTime<Utc>>,
    pub lease_lost_at: Option<DateTime<Utc>>,
    pub handler_started_at: Option<DateTime<Utc>>,
}

#[derive(FromRow)]
pub(super) struct ExternalOperationRow {
    pub workflow_run_id: Uuid,
    pub step_id: Uuid,
    pub operation_key: Uuid,
    pub status: String,
    pub declared_attempt_id: Uuid,
    pub last_attempt_id: Uuid,
    pub result: Option<Value>,
    pub evidence: Value,
    pub version: i64,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub resolved_at: Option<DateTime<Utc>>,
}

#[derive(FromRow)]
pub(super) struct ClaimCandidateRow {
    pub id: Uuid,
    pub ordinal: i32,
    pub name: String,
    pub handler_id: Option<String>,
    pub status: String,
    pub input: Option<Value>,
    pub fencing_token: i64,
    pub current_attempt_id: Option<Uuid>,
    pub retry_policy: Value,
    pub operation_key: Uuid,
}

#[derive(FromRow)]
pub(super) struct LeaseCheckRow {
    pub status: String,
    pub lease_owner: Option<Uuid>,
    pub current_attempt_id: Option<Uuid>,
    pub fencing_token: i64,
    pub worker_registration_generation: Option<i64>,
    pub lease_valid: bool,
}

impl TryFrom<WorkflowRow> for WorkflowRecord {
    type Error = crate::persistence::PersistenceError;

    fn try_from(row: WorkflowRow) -> Result<Self, Self::Error> {
        Ok(Self {
            id: RunId::from_uuid(row.id),
            name: row.name,
            status: row.status.parse().map_err(|_| Self::Error::CorruptState)?,
            input: row.input,
            output: row.output,
            error_code: row.error_code,
            created_at: row.created_at,
            updated_at: row.updated_at,
            completed_at: row.completed_at,
            version: row.version,
        })
    }
}

impl TryFrom<WorkflowListRow> for WorkflowListItem {
    type Error = crate::persistence::PersistenceError;

    fn try_from(row: WorkflowListRow) -> Result<Self, Self::Error> {
        Ok(Self {
            id: RunId::from_uuid(row.id),
            name: row.name,
            status: row.status.parse().map_err(|_| Self::Error::CorruptState)?,
            started_at: row.started_at,
            created_at: row.created_at,
            updated_at: row.updated_at,
            completed_at: row.completed_at,
            duration_ms: row.duration_ms,
            error_code: row.error_code,
            worker_id: row.worker_id,
            step_count: row.step_count,
            attempt_count: row.attempt_count,
            retry_count: row.retry_count,
        })
    }
}

impl From<WorkflowOverviewRow> for WorkflowOverviewSummary {
    fn from(row: WorkflowOverviewRow) -> Self {
        Self {
            as_of: row.as_of,
            window_start: row.window_start,
            workflow_counts: WorkflowStateCounts {
                pending: row.pending,
                running: row.running,
                needs_attention: row.needs_attention,
                completed: row.completed,
                failed: row.failed,
                cancelled: row.cancelled,
            },
            diagnostics: DiagnosticActivitySummary {
                span_count: row.span_count,
                latest_recorded_at: row.latest_recorded_at,
            },
        }
    }
}

impl TryFrom<StepRow> for StepRecord {
    type Error = crate::persistence::PersistenceError;

    fn try_from(row: StepRow) -> Result<Self, Self::Error> {
        let retry_policy =
            serde_json::from_value(row.retry_policy).map_err(|_| Self::Error::CorruptState)?;
        Ok(Self {
            id: StepId::from_uuid(row.id),
            workflow_run_id: RunId::from_uuid(row.workflow_run_id),
            ordinal: row.ordinal,
            name: row.name,
            handler_id: row.handler_id,
            status: row.status.parse().map_err(|_| Self::Error::CorruptState)?,
            input: row.input,
            output: row.output,
            error_code: row.error_code,
            created_at: row.created_at,
            updated_at: row.updated_at,
            completed_at: row.completed_at,
            version: row.version,
            retry_policy,
            next_eligible_at: row.next_eligible_at,
            operation_key: row.operation_key,
        })
    }
}

impl From<EventRow> for WorkflowEvent {
    fn from(row: EventRow) -> Self {
        Self {
            id: row.id,
            workflow_run_id: RunId::from_uuid(row.workflow_run_id),
            step_id: row.workflow_step_id.map(StepId::from_uuid),
            sequence: row.sequence,
            event_type: row.event_type,
            previous_status: row.previous_status,
            new_status: row.new_status,
            occurred_at: row.occurred_at,
            metadata: row.metadata,
        }
    }
}

impl TryFrom<AttemptRow> for StepAttemptRecord {
    type Error = crate::persistence::PersistenceError;

    fn try_from(row: AttemptRow) -> Result<Self, Self::Error> {
        Ok(Self {
            id: row.id,
            workflow_run_id: RunId::from_uuid(row.workflow_run_id),
            step_id: StepId::from_uuid(row.step_id),
            attempt_number: row.attempt_number,
            worker_id: WorkerId::from_uuid(row.worker_id),
            fencing_token: row.fencing_token,
            status: row.status.parse().map_err(|_| Self::Error::CorruptState)?,
            started_at: row.started_at,
            heartbeat_at: row.heartbeat_at,
            lease_expires_at: row.lease_expires_at,
            completed_at: row.completed_at,
            error_code: row.error_code,
            outcome_category: row
                .outcome_category
                .as_deref()
                .map(str::parse)
                .transpose()
                .map_err(|_| Self::Error::CorruptState)?,
            retry_decision: row
                .retry_decision
                .as_deref()
                .map(str::parse)
                .transpose()
                .map_err(|_| Self::Error::CorruptState)?,
            next_eligible_at: row.next_eligible_at,
            lease_lost_at: row.lease_lost_at,
            handler_started_at: row.handler_started_at,
        })
    }
}

impl TryFrom<ExternalOperationRow> for ExternalOperationRecord {
    type Error = crate::persistence::PersistenceError;

    fn try_from(row: ExternalOperationRow) -> Result<Self, Self::Error> {
        let status = row
            .status
            .parse::<ExternalOperationStatus>()
            .map_err(|_| Self::Error::CorruptState)?;
        Ok(Self {
            workflow_run_id: RunId::from_uuid(row.workflow_run_id),
            step_id: StepId::from_uuid(row.step_id),
            operation_key: row.operation_key,
            status,
            declared_attempt_id: row.declared_attempt_id,
            last_attempt_id: row.last_attempt_id,
            result: row.result,
            evidence: row.evidence,
            version: row.version,
            created_at: row.created_at,
            updated_at: row.updated_at,
            resolved_at: row.resolved_at,
        })
    }
}
