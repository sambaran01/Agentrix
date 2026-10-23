use chrono::{DateTime, Utc};
use serde::Serialize;
use serde_json::Value;
use sqlx::FromRow;
use uuid::Uuid;

use agentrix_core::{
    RunId, StepId, WorkerId,
    workflow::{AttemptStatus, StepStatus, WorkflowStatus},
};

#[derive(Clone, Debug, PartialEq)]
pub struct StepCreate {
    pub id: StepId,
    pub name: String,
    pub handler_id: Option<String>,
    pub input: Option<Value>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct WorkflowCreate {
    pub id: RunId,
    pub name: String,
    pub input: Value,
    pub steps: Vec<StepCreate>,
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

#[derive(Clone, Debug, PartialEq)]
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
    pub fencing_token: i64,
    pub lease_expires_at: DateTime<Utc>,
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
}

#[derive(FromRow)]
pub(super) struct LeaseCheckRow {
    pub status: String,
    pub lease_owner: Option<Uuid>,
    pub current_attempt_id: Option<Uuid>,
    pub fencing_token: i64,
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

impl TryFrom<StepRow> for StepRecord {
    type Error = crate::persistence::PersistenceError;

    fn try_from(row: StepRow) -> Result<Self, Self::Error> {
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
        })
    }
}
