use std::{fmt, str::FromStr};

use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{ExecutionErrorCategory, RetryPolicy},
};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Deserializer, Serialize, de::Error as _};
use serde_json::Value;
use thiserror::Error;
use uuid::Uuid;

pub const WORKER_PROTOCOL_V1: &str = "worker-protocol/v1";
pub const MAX_CAPABILITIES: usize = 128;
pub const MAX_HANDLER_ID_BYTES: usize = 64;
pub const MAX_RUNTIME_VERSION_BYTES: usize = 64;
pub const MAX_REMOTE_TASKS_PER_CLAIM: u16 = 1;
pub const MAX_REMOTE_RESULT_BYTES: usize = 1_048_576;
pub const MAX_DIAGNOSTIC_SPANS_PER_BATCH: usize = 128;
const DEFAULT_STEP_HEARTBEAT_INTERVAL_MS: u64 = 1_000;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum WorkerProtocolVersion {
    V1,
}

impl WorkerProtocolVersion {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::V1 => WORKER_PROTOCOL_V1,
        }
    }
}

impl fmt::Display for WorkerProtocolVersion {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.as_str())
    }
}

impl FromStr for WorkerProtocolVersion {
    type Err = WorkerProtocolError;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value {
            WORKER_PROTOCOL_V1 => Ok(Self::V1),
            _ => Err(WorkerProtocolError::UnsupportedVersion),
        }
    }
}

impl Serialize for WorkerProtocolVersion {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: serde::Serializer,
    {
        serializer.serialize_str(self.as_str())
    }
}

impl<'de> Deserialize<'de> for WorkerProtocolVersion {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: Deserializer<'de>,
    {
        String::deserialize(deserializer)?
            .parse()
            .map_err(D::Error::custom)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
#[serde(transparent)]
pub struct WorkerInstanceId(Uuid);

impl WorkerInstanceId {
    pub fn new() -> Self {
        Self(Uuid::new_v4())
    }

    pub const fn from_uuid(value: Uuid) -> Self {
        Self(value)
    }

    pub const fn as_uuid(self) -> Uuid {
        self.0
    }
}

impl Default for WorkerInstanceId {
    fn default() -> Self {
        Self::new()
    }
}

impl fmt::Display for WorkerInstanceId {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(formatter, "{}", self.0.hyphenated())
    }
}

impl FromStr for WorkerInstanceId {
    type Err = WorkerProtocolError;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        let parsed = Uuid::parse_str(value).map_err(|_| WorkerProtocolError::InvalidIdentifier)?;
        if parsed.hyphenated().to_string() != value {
            return Err(WorkerProtocolError::InvalidIdentifier);
        }
        Ok(Self(parsed))
    }
}

impl<'de> Deserialize<'de> for WorkerInstanceId {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: Deserializer<'de>,
    {
        String::deserialize(deserializer)?
            .parse()
            .map_err(D::Error::custom)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WorkerRuntime {
    Rust,
    Python,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WorkerFeature {
    RegistrationV1,
    HeartbeatsV1,
    GracefulStopV1,
    TaskExecutionV1,
    PythonExecutionV1,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct WorkerCapabilities {
    pub runtime: WorkerRuntime,
    #[serde(default)]
    pub handler_ids: Vec<String>,
    #[serde(default)]
    pub protocol_features: Vec<WorkerFeature>,
    pub max_concurrency: u16,
}

impl WorkerCapabilities {
    pub fn canonicalize(&mut self) {
        self.handler_ids.sort_unstable();
        self.protocol_features
            .sort_unstable_by_key(|feature| *feature as u8);
    }

    pub fn validate(&self) -> Result<(), WorkerProtocolError> {
        if self.handler_ids.len() > MAX_CAPABILITIES
            || self.protocol_features.len() > MAX_CAPABILITIES
            || !(1..=1024).contains(&self.max_concurrency)
        {
            return Err(WorkerProtocolError::InvalidCapabilities);
        }

        let mut handler_ids = self.handler_ids.clone();
        handler_ids.sort_unstable();
        handler_ids.dedup();
        if handler_ids.len() != self.handler_ids.len()
            || self
                .handler_ids
                .iter()
                .any(|identifier| !valid_identifier(identifier, MAX_HANDLER_ID_BYTES))
        {
            return Err(WorkerProtocolError::InvalidCapabilities);
        }

        let mut features = self.protocol_features.clone();
        features.sort_unstable_by_key(|feature| *feature as u8);
        features.dedup();
        if features.len() != self.protocol_features.len() {
            return Err(WorkerProtocolError::InvalidCapabilities);
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum WorkerLifecycleStatus {
    Registered,
    Active,
    Draining,
    Expired,
    Stopped,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum WorkerHeartbeatStatus {
    Active,
    Draining,
    Stopped,
}

impl From<WorkerHeartbeatStatus> for WorkerLifecycleStatus {
    fn from(value: WorkerHeartbeatStatus) -> Self {
        match value {
            WorkerHeartbeatStatus::Active => Self::Active,
            WorkerHeartbeatStatus::Draining => Self::Draining,
            WorkerHeartbeatStatus::Stopped => Self::Stopped,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct WorkerRegisterRequest {
    pub protocol_version: WorkerProtocolVersion,
    pub worker_id: WorkerId,
    pub instance_id: WorkerInstanceId,
    pub runtime_version: String,
    pub capabilities: WorkerCapabilities,
    #[serde(default)]
    pub metadata: Option<Value>,
}

impl WorkerRegisterRequest {
    pub fn validate(&self) -> Result<(), WorkerProtocolError> {
        if self.runtime_version.trim().is_empty()
            || self.runtime_version.len() > MAX_RUNTIME_VERSION_BYTES
            || self.runtime_version.chars().any(char::is_control)
        {
            return Err(WorkerProtocolError::InvalidRuntimeVersion);
        }
        self.capabilities.validate()
    }

    pub fn canonicalize(&mut self) {
        self.capabilities.canonicalize();
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct WorkerRegistrationResponse {
    pub protocol_version: WorkerProtocolVersion,
    pub worker_id: WorkerId,
    pub instance_id: WorkerInstanceId,
    pub registration_generation: u64,
    pub heartbeat_interval_ms: u64,
    pub lease_duration_ms: u64,
    pub server_time: DateTime<Utc>,
    pub lease_expires_at: DateTime<Utc>,
    pub status: WorkerLifecycleStatus,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct WorkerHeartbeatRequest {
    pub protocol_version: WorkerProtocolVersion,
    pub instance_id: WorkerInstanceId,
    pub registration_generation: u64,
    pub sequence: u64,
    pub status: WorkerHeartbeatStatus,
    #[serde(default)]
    pub health: Option<Value>,
}

impl WorkerHeartbeatRequest {
    pub fn validate(&self) -> Result<(), WorkerProtocolError> {
        if self.registration_generation == 0
            || self.sequence == 0
            || self.registration_generation > i64::MAX as u64
            || self.sequence > i64::MAX as u64
        {
            return Err(WorkerProtocolError::InvalidSequence);
        }
        Ok(())
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct WorkerHeartbeatResponse {
    pub protocol_version: WorkerProtocolVersion,
    pub worker_id: WorkerId,
    pub instance_id: WorkerInstanceId,
    pub registration_generation: u64,
    pub sequence: u64,
    pub duplicate: bool,
    pub status: WorkerLifecycleStatus,
    pub last_heartbeat_at: DateTime<Utc>,
    pub lease_expires_at: DateTime<Utc>,
    pub server_time: DateTime<Utc>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct WorkerRecord {
    pub worker_id: WorkerId,
    pub instance_id: WorkerInstanceId,
    pub protocol_version: WorkerProtocolVersion,
    pub runtime_version: String,
    pub capabilities: WorkerCapabilities,
    pub registration_generation: u64,
    pub heartbeat_sequence: u64,
    #[serde(default)]
    pub active_attempt_count: u64,
    pub status: WorkerLifecycleStatus,
    pub available: bool,
    pub registered_at: DateTime<Utc>,
    pub last_heartbeat_at: Option<DateTime<Utc>>,
    pub lease_expires_at: DateTime<Utc>,
    pub metadata: Option<Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct WorkerLifecycleEvent {
    pub worker_id: WorkerId,
    pub event_sequence: u64,
    pub registration_generation: u64,
    pub event_type: String,
    pub previous_status: Option<WorkerLifecycleStatus>,
    pub new_status: WorkerLifecycleStatus,
    pub occurred_at: DateTime<Utc>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TaskClaimRequest {
    pub protocol_version: WorkerProtocolVersion,
    pub registration_generation: u64,
    pub max_tasks: u16,
}

impl TaskClaimRequest {
    pub fn validate(&self) -> Result<(), WorkerProtocolError> {
        if self.registration_generation == 0
            || self.registration_generation > i64::MAX as u64
            || self.max_tasks == 0
            || self.max_tasks > MAX_REMOTE_TASKS_PER_CLAIM
        {
            return Err(WorkerProtocolError::InvalidTaskRequest);
        }
        Ok(())
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum TaskClaimResponse {
    Assigned { task: Box<TaskAssignment> },
    NoWorkAvailable { retry_after_ms: u64 },
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TaskAssignment {
    pub protocol_version: WorkerProtocolVersion,
    pub worker_id: WorkerId,
    pub registration_generation: u64,
    pub workflow_id: RunId,
    pub step_id: StepId,
    pub attempt_id: Uuid,
    pub attempt_number: u64,
    pub handler_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub input: Option<Value>,
    pub operation_id: Uuid,
    pub fencing_token: i64,
    pub lease_expires_at: DateTime<Utc>,
    #[serde(default = "default_step_heartbeat_interval_ms")]
    pub lease_heartbeat_interval_ms: u64,
    pub execution_deadline_at: DateTime<Utc>,
    pub execution_timeout_ms: u64,
    pub retry_policy: RetryPolicy,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub trace_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub traceparent: Option<String>,
}

impl TaskAssignment {
    pub fn effective_trace_id(&self) -> String {
        if self.trace_id.is_empty() {
            self.workflow_id.as_uuid().simple().to_string()
        } else {
            self.trace_id.clone()
        }
    }

    pub fn effective_attempt_span_id(&self) -> String {
        self.traceparent
            .as_deref()
            .and_then(|value| value.split('-').nth(2))
            .map(str::to_owned)
            .unwrap_or_else(|| self.attempt_id.simple().to_string()[..16].to_owned())
    }

    pub fn validate_trace_context(&self) -> Result<(), WorkerProtocolError> {
        let trace_id = self.effective_trace_id();
        if trace_id != self.workflow_id.as_uuid().simple().to_string()
            || !valid_hex_id(&trace_id, 32)
        {
            return Err(WorkerProtocolError::InvalidTaskRequest);
        }
        if let Some(traceparent) = &self.traceparent {
            let parts = traceparent.split('-').collect::<Vec<_>>();
            if parts.len() != 4
                || parts[0] != "00"
                || parts[1] != trace_id
                || parts[2] != self.effective_attempt_span_id()
                || parts[3] != "01"
                || !valid_hex_id(parts[2], 16)
            {
                return Err(WorkerProtocolError::InvalidTaskRequest);
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DiagnosticOperation {
    Attempt,
    Tool,
    Model,
    Retrieval,
    Graph,
    GraphNode,
    Chain,
    Evaluation,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DiagnosticStatus {
    Ok,
    Error,
    Cancelled,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct DiagnosticSpan {
    pub event_id: Uuid,
    pub workflow_id: RunId,
    pub step_id: StepId,
    pub attempt_id: Uuid,
    pub operation_id: Uuid,
    pub registration_generation: u64,
    pub fencing_token: i64,
    pub trace_id: String,
    pub span_id: String,
    pub sequence: u16,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parent_span_id: Option<String>,
    pub operation: DiagnosticOperation,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target: Option<String>,
    pub status: DiagnosticStatus,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub duration_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error_category: Option<String>,
    #[serde(default)]
    pub fault_injected: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub result_count: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub top_k: Option<u32>,
}

impl DiagnosticSpan {
    pub fn validate(&self) -> Result<(), WorkerProtocolError> {
        if self.registration_generation == 0
            || self.registration_generation > i64::MAX as u64
            || self.fencing_token <= 0
            || self.trace_id != self.workflow_id.as_uuid().simple().to_string()
            || self.sequence == 0
            || usize::from(self.sequence) > MAX_DIAGNOSTIC_SPANS_PER_BATCH
            || !valid_hex_id(&self.span_id, 16)
            || self
                .parent_span_id
                .as_deref()
                .is_some_and(|value| !valid_hex_id(value, 16))
            || self.duration_ms.is_some_and(|value| value > 3_600_000)
            || self.result_count.is_some_and(|value| value > 100_000)
            || self.top_k.is_some_and(|value| value > 100_000)
            || self.target.as_deref().is_some_and(|value| {
                value.len() > MAX_HANDLER_ID_BYTES || !valid_identifier(value, MAX_HANDLER_ID_BYTES)
            })
            || self.error_category.as_deref().is_some_and(|value| {
                value.is_empty()
                    || value.len() > 64
                    || !value.bytes().all(|byte| {
                        byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'_'
                    })
            })
        {
            return Err(WorkerProtocolError::InvalidTaskRequest);
        }
        Ok(())
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct DiagnosticSpanBatch {
    pub protocol_version: WorkerProtocolVersion,
    pub registration_generation: u64,
    #[serde(default)]
    pub dropped_count: u32,
    #[serde(default)]
    pub capture_complete: bool,
    pub spans: Vec<DiagnosticSpan>,
}

impl DiagnosticSpanBatch {
    pub fn validate(&self) -> Result<(), WorkerProtocolError> {
        if self.registration_generation == 0
            || self.registration_generation > i64::MAX as u64
            || self.dropped_count > 10_000
            || (self.capture_complete && self.dropped_count > 0)
            || self.spans.is_empty()
            || self.spans.len() > MAX_DIAGNOSTIC_SPANS_PER_BATCH
        {
            return Err(WorkerProtocolError::InvalidTaskRequest);
        }
        let mut event_ids = std::collections::HashSet::with_capacity(self.spans.len());
        for span in &self.spans {
            span.validate()?;
            if span.registration_generation != self.registration_generation
                || !event_ids.insert(span.event_id)
            {
                return Err(WorkerProtocolError::InvalidTaskRequest);
            }
        }
        Ok(())
    }
}

fn valid_hex_id(value: &str, length: usize) -> bool {
    value.len() == length
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        && value.bytes().any(|byte| byte != b'0')
}

fn default_step_heartbeat_interval_ms() -> u64 {
    DEFAULT_STEP_HEARTBEAT_INTERVAL_MS
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StepLeaseHeartbeatRequest {
    pub protocol_version: WorkerProtocolVersion,
    pub registration_generation: u64,
    pub attempt_id: Uuid,
    pub fencing_token: i64,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum StepLeaseHeartbeatResponse {
    Renewed { lease_expires_at: DateTime<Utc> },
    LeaseLost,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TaskResultSubmission {
    pub protocol_version: WorkerProtocolVersion,
    pub registration_generation: u64,
    pub attempt_id: Uuid,
    pub fencing_token: i64,
    pub outcome: TaskResultOutcome,
}

impl TaskResultSubmission {
    pub fn validate(&self) -> Result<(), WorkerProtocolError> {
        if self.registration_generation == 0
            || self.registration_generation > i64::MAX as u64
            || self.fencing_token <= 0
        {
            return Err(WorkerProtocolError::InvalidTaskRequest);
        }
        match &self.outcome {
            TaskResultOutcome::Succeeded { output } => {
                validate_json_payload(output)?;
            }
            TaskResultOutcome::Failed {
                error_code,
                category: _,
            } => {
                if !valid_error_code(error_code) {
                    return Err(WorkerProtocolError::InvalidTaskRequest);
                }
            }
        }
        Ok(())
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "outcome", rename_all = "snake_case")]
pub enum TaskResultOutcome {
    Succeeded {
        output: Value,
    },
    Failed {
        error_code: String,
        category: ExecutionErrorCategory,
    },
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TaskResultAcknowledgement {
    pub protocol_version: WorkerProtocolVersion,
    pub attempt_id: Uuid,
    pub accepted: bool,
    pub duplicate: bool,
    pub retry_decision: Option<String>,
}

fn validate_json_payload(value: &Value) -> Result<(), WorkerProtocolError> {
    let size = serde_json::to_vec(value)
        .map_err(|_| WorkerProtocolError::InvalidTaskRequest)?
        .len();
    if size > MAX_REMOTE_RESULT_BYTES {
        return Err(WorkerProtocolError::InvalidTaskRequest);
    }
    Ok(())
}

fn valid_error_code(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'_')
}

fn valid_identifier(identifier: &str, max_bytes: usize) -> bool {
    let bytes = identifier.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= max_bytes
        && (bytes[0].is_ascii_lowercase() || bytes[0].is_ascii_digit())
        && bytes
            .iter()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || b"._-".contains(byte))
}

#[derive(Debug, Error, PartialEq, Eq)]
pub enum WorkerProtocolError {
    #[error("worker protocol version is not supported")]
    UnsupportedVersion,
    #[error("worker identifier is invalid")]
    InvalidIdentifier,
    #[error("worker capabilities are invalid")]
    InvalidCapabilities,
    #[error("worker runtime version is invalid")]
    InvalidRuntimeVersion,
    #[error("heartbeat generation or sequence is invalid")]
    InvalidSequence,
    #[error("worker task request is invalid")]
    InvalidTaskRequest,
}
