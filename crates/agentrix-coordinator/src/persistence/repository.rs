use std::collections::HashSet;
use std::time::Duration;

use agentrix_core::{
    RunId, StepId, WorkerId,
    workflow::{AttemptStatus, StepStatus, WorkflowStatus},
};
use chrono::{DateTime, Utc};
use serde_json::{Value, json};
use sqlx::{PgPool, Postgres, Row, Transaction, query_as, query_scalar};
use uuid::Uuid;

use super::{
    PersistenceError,
    models::{
        AttemptRow, ClaimCandidateRow, ClaimedStep, EventRow, LeaseCheckRow, StepAttemptRecord,
        StepRecord, StepRow, WorkflowCreate, WorkflowEvent, WorkflowRecord, WorkflowRow,
    },
};

const MAX_PAYLOAD_BYTES: usize = 1_048_576;
const MAX_STEPS: usize = 256;
const MAX_PAGE_SIZE: i64 = 100;
const MAX_OFFSET: i64 = 1_000_000;
const MAX_LEASE_MILLIS: i64 = 600_000;

#[derive(Clone)]
pub struct WorkflowRepository {
    pool: PgPool,
}

impl WorkflowRepository {
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    pub fn pool(&self) -> &PgPool {
        &self.pool
    }

    pub async fn close(&self) {
        self.pool.close().await;
    }

    pub async fn ping(&self) -> Result<(), PersistenceError> {
        sqlx::query("SELECT 1").execute(&self.pool).await?;
        Ok(())
    }

    pub async fn apply_migrations(&self) -> Result<(), PersistenceError> {
        static MIGRATOR: sqlx::migrate::Migrator = sqlx::migrate!("./migrations");
        match MIGRATOR.run(&self.pool).await {
            Ok(()) => Ok(()),
            Err(error) => {
                tracing::error!(error = %error, "PostgreSQL migrations failed");
                Err(PersistenceError::Migration)
            }
        }
    }

    pub async fn verify_migrations(&self) -> Result<(), PersistenceError> {
        static MIGRATOR: sqlx::migrate::Migrator = sqlx::migrate!("./migrations");
        let expected: Vec<(i64, Vec<u8>)> = MIGRATOR
            .iter()
            .map(|migration| (migration.version, migration.checksum.as_ref().to_vec()))
            .collect();
        let dirty_count =
            query_scalar::<_, i64>("SELECT count(*) FROM _sqlx_migrations WHERE NOT success")
                .fetch_one(&self.pool)
                .await
                .map_err(|_| PersistenceError::Migration)?;
        let applied = sqlx::query_as::<_, (i64, Vec<u8>)>(
            "SELECT version, checksum FROM _sqlx_migrations WHERE success ORDER BY version",
        )
        .fetch_all(&self.pool)
        .await
        .map_err(|_| PersistenceError::Migration)?;
        if dirty_count == 0 && applied == expected {
            Ok(())
        } else {
            Err(PersistenceError::Migration)
        }
    }

    pub async fn create_workflow(
        &self,
        request: WorkflowCreate,
    ) -> Result<WorkflowRecord, PersistenceError> {
        validate_name(&request.name)?;
        let mut payload_bytes = validate_json_size(&request.input)?;
        if request.steps.len() > MAX_STEPS {
            return Err(PersistenceError::TooManySteps);
        }

        let mut step_ids = HashSet::with_capacity(request.steps.len());
        let mut step_names = HashSet::with_capacity(request.steps.len());
        for step in &request.steps {
            validate_name(&step.name)?;
            if step
                .handler_id
                .as_deref()
                .is_some_and(|handler_id| !valid_handler_id(handler_id))
            {
                return Err(PersistenceError::InvalidHandler);
            }
            if !step_ids.insert(step.id.as_uuid()) {
                return Err(PersistenceError::DuplicateStepId);
            }
            if !step_names.insert(step.name.as_str()) {
                return Err(PersistenceError::DuplicateStepName);
            }
            if let Some(input) = &step.input {
                payload_bytes = payload_bytes.saturating_add(validate_json_size(input)?);
            }
        }
        if payload_bytes > MAX_PAYLOAD_BYTES {
            return Err(PersistenceError::PayloadTooLarge);
        }

        let mut transaction = self.pool.begin().await?;
        let created = query_as::<_, WorkflowRow>(
            "INSERT INTO workflow_runs (id, name, status, input) VALUES ($1, $2, 'PENDING', $3) RETURNING id, name, status, input, output, error_code, created_at, updated_at, completed_at, version",
        )
        .bind(request.id.as_uuid())
        .bind(&request.name)
        .bind(&request.input)
        .fetch_one(&mut *transaction)
        .await?;

        insert_event(
            &mut transaction,
            request.id.as_uuid(),
            None,
            1,
            "workflow.created",
            None,
            Some("PENDING"),
        )
        .await?;

        for (index, step) in request.steps.iter().enumerate() {
            sqlx::query(
                "INSERT INTO workflow_steps (id, workflow_run_id, ordinal, name, handler_id, status, input) VALUES ($1, $2, $3, $4, $5, 'PENDING', $6)",
            )
            .bind(step.id.as_uuid())
            .bind(request.id.as_uuid())
            .bind(index as i32)
            .bind(&step.name)
            .bind(&step.handler_id)
            .bind(&step.input)
            .execute(&mut *transaction)
            .await?;

            insert_event(
                &mut transaction,
                request.id.as_uuid(),
                Some(step.id.as_uuid()),
                index as i64 + 2,
                "step.created",
                None,
                Some("PENDING"),
            )
            .await?;
        }

        transaction.commit().await?;
        created.try_into()
    }

    pub async fn get_workflow(&self, id: RunId) -> Result<WorkflowRecord, PersistenceError> {
        let row = query_as::<_, WorkflowRow>(
            "SELECT id, name, status, input, output, error_code, created_at, updated_at, completed_at, version FROM workflow_runs WHERE id = $1",
        )
        .bind(id.as_uuid())
        .fetch_optional(&self.pool)
        .await?
        .ok_or(PersistenceError::NotFound)?;
        row.try_into()
    }

    pub async fn list_steps(
        &self,
        run_id: RunId,
        limit: i64,
        offset: i64,
    ) -> Result<Vec<StepRecord>, PersistenceError> {
        validate_page(limit, offset)?;
        let rows = query_as::<_, StepRow>(
            "SELECT id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version FROM workflow_steps WHERE workflow_run_id = $1 ORDER BY ordinal LIMIT $2 OFFSET $3",
        )
        .bind(run_id.as_uuid())
        .bind(limit)
        .bind(offset)
        .fetch_all(&self.pool)
        .await?;
        rows.into_iter().map(TryInto::try_into).collect()
    }

    pub async fn list_events(
        &self,
        run_id: RunId,
        limit: i64,
        after_sequence: Option<i64>,
    ) -> Result<Vec<WorkflowEvent>, PersistenceError> {
        if !(1..=MAX_PAGE_SIZE).contains(&limit) || after_sequence.is_some_and(|value| value < 0) {
            return Err(PersistenceError::InvalidPagination);
        }
        let rows = query_as::<_, EventRow>(
            "SELECT id, workflow_run_id, workflow_step_id, sequence, event_type, previous_status, new_status, occurred_at, metadata FROM workflow_events WHERE workflow_run_id = $1 AND ($2::BIGINT IS NULL OR sequence > $2) ORDER BY sequence LIMIT $3",
        )
        .bind(run_id.as_uuid())
        .bind(after_sequence)
        .bind(limit)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows.into_iter().map(Into::into).collect())
    }

    pub async fn transition_workflow(
        &self,
        id: RunId,
        expected_version: i64,
        target: WorkflowStatus,
        output: Option<Value>,
        error_code: Option<String>,
    ) -> Result<WorkflowRecord, PersistenceError> {
        validate_version(expected_version)?;
        validate_optional_payload(output.as_ref())?;
        validate_error_code(error_code.as_deref())?;

        let mut transaction = self.pool.begin().await?;
        let row = query_as::<_, WorkflowRow>(
            "SELECT id, name, status, input, output, error_code, created_at, updated_at, completed_at, version FROM workflow_runs WHERE id = $1 FOR UPDATE",
        )
        .bind(id.as_uuid())
        .fetch_optional(&mut *transaction)
        .await?
        .ok_or(PersistenceError::NotFound)?;
        let current: WorkflowStatus = row
            .status
            .parse()
            .map_err(|_| PersistenceError::CorruptState)?;
        let version = row.version;
        if current == target {
            ensure_version(expected_version, version)?;
            transaction.commit().await?;
            return row.try_into();
        }
        ensure_version(expected_version, version)?;
        current
            .transition_to(target)
            .map_err(|_| PersistenceError::InvalidTransition)?;

        let updated = query_as::<_, WorkflowRow>(
            "UPDATE workflow_runs SET status = $2, output = COALESCE($3, output), error_code = $4, version = version + 1, updated_at = clock_timestamp(), completed_at = CASE WHEN $5 THEN clock_timestamp() ELSE NULL END WHERE id = $1 RETURNING id, name, status, input, output, error_code, created_at, updated_at, completed_at, version",
        )
        .bind(id.as_uuid())
        .bind(target.as_str())
        .bind(output)
        .bind(&error_code)
        .bind(target.is_terminal())
        .fetch_one(&mut *transaction)
        .await?;

        let sequence = next_sequence(&mut transaction, id.as_uuid()).await?;
        insert_event(
            &mut transaction,
            id.as_uuid(),
            None,
            sequence,
            "workflow.transitioned",
            Some(current.as_str()),
            Some(target.as_str()),
        )
        .await?;
        transaction.commit().await?;
        updated.try_into()
    }

    pub async fn transition_step(
        &self,
        run_id: RunId,
        step_id: StepId,
        expected_version: i64,
        target: StepStatus,
        output: Option<Value>,
        error_code: Option<String>,
    ) -> Result<StepRecord, PersistenceError> {
        validate_version(expected_version)?;
        validate_optional_payload(output.as_ref())?;
        validate_error_code(error_code.as_deref())?;

        let mut transaction = self.pool.begin().await?;
        let workflow_row = sqlx::query("SELECT status FROM workflow_runs WHERE id = $1 FOR UPDATE")
            .bind(run_id.as_uuid())
            .fetch_optional(&mut *transaction)
            .await?
            .ok_or(PersistenceError::NotFound)?;
        let workflow_status: String = workflow_row.try_get("status")?;
        let workflow_status: WorkflowStatus = workflow_status
            .parse()
            .map_err(|_| PersistenceError::CorruptState)?;
        if workflow_status != WorkflowStatus::Running {
            return Err(PersistenceError::InvalidTransition);
        }

        let row = query_as::<_, StepRow>(
            "SELECT id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version FROM workflow_steps WHERE id = $1 AND workflow_run_id = $2 FOR UPDATE",
        )
        .bind(step_id.as_uuid())
        .bind(run_id.as_uuid())
        .fetch_optional(&mut *transaction)
        .await?
        .ok_or(PersistenceError::NotFound)?;
        let current: StepStatus = row
            .status
            .parse()
            .map_err(|_| PersistenceError::CorruptState)?;
        let version = row.version;
        if current == target {
            ensure_version(expected_version, version)?;
            transaction.commit().await?;
            return row.try_into();
        }
        ensure_version(expected_version, version)?;
        current
            .transition_to(target)
            .map_err(|_| PersistenceError::InvalidTransition)?;

        let updated = query_as::<_, StepRow>(
            "UPDATE workflow_steps SET status = $3, output = COALESCE($4, output), error_code = $5, version = version + 1, updated_at = clock_timestamp(), completed_at = CASE WHEN $6 THEN clock_timestamp() ELSE NULL END WHERE id = $1 AND workflow_run_id = $2 RETURNING id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version",
        )
        .bind(step_id.as_uuid())
        .bind(run_id.as_uuid())
        .bind(target.as_str())
        .bind(output)
        .bind(&error_code)
        .bind(target.is_terminal())
        .fetch_one(&mut *transaction)
        .await?;
        let sequence = next_sequence(&mut transaction, run_id.as_uuid()).await?;
        insert_event(
            &mut transaction,
            run_id.as_uuid(),
            Some(step_id.as_uuid()),
            sequence,
            "step.transitioned",
            Some(current.as_str()),
            Some(target.as_str()),
        )
        .await?;
        transaction.commit().await?;
        updated.try_into()
    }

    pub async fn claim_next_step(
        &self,
        worker_id: WorkerId,
        lease_duration: Duration,
    ) -> Result<Option<ClaimedStep>, PersistenceError> {
        let lease_millis = validate_lease_duration(lease_duration)?;
        let mut transaction = self.pool.begin().await?;
        let workflow = sqlx::query(
            "SELECT w.id, w.status FROM workflow_runs w WHERE w.status IN ('PENDING', 'RUNNING') AND EXISTS (SELECT 1 FROM workflow_steps s WHERE s.workflow_run_id = w.id AND (s.status = 'PENDING' OR (s.status = 'RUNNING' AND (s.lease_expires_at IS NULL OR s.lease_expires_at <= clock_timestamp()))) AND NOT EXISTS (SELECT 1 FROM workflow_steps previous WHERE previous.workflow_run_id = s.workflow_run_id AND previous.ordinal < s.ordinal AND previous.status <> 'COMPLETED') AND NOT EXISTS (SELECT 1 FROM workflow_steps active WHERE active.workflow_run_id = w.id AND active.id <> s.id AND active.status = 'RUNNING' AND active.lease_expires_at > clock_timestamp())) ORDER BY w.created_at, w.id LIMIT 1 FOR UPDATE OF w SKIP LOCKED",
        )
        .fetch_optional(&mut *transaction)
        .await?;
        let Some(workflow) = workflow else {
            transaction.commit().await?;
            return Ok(None);
        };
        let workflow_id: Uuid = workflow.try_get("id")?;
        let workflow_status: String = workflow.try_get("status")?;

        let candidate = sqlx::query_as::<_, ClaimCandidateRow>(
            "SELECT s.id, s.ordinal, s.name, s.handler_id, s.status, s.input, s.fencing_token, s.current_attempt_id FROM workflow_steps s WHERE s.workflow_run_id = $1 AND (s.status = 'PENDING' OR (s.status = 'RUNNING' AND (s.lease_expires_at IS NULL OR s.lease_expires_at <= clock_timestamp()))) AND NOT EXISTS (SELECT 1 FROM workflow_steps previous WHERE previous.workflow_run_id = s.workflow_run_id AND previous.ordinal < s.ordinal AND previous.status <> 'COMPLETED') AND NOT EXISTS (SELECT 1 FROM workflow_steps active WHERE active.workflow_run_id = s.workflow_run_id AND active.id <> s.id AND active.status = 'RUNNING' AND active.lease_expires_at > clock_timestamp()) ORDER BY s.ordinal LIMIT 1 FOR UPDATE OF s",
        )
        .bind(workflow_id)
        .fetch_optional(&mut *transaction)
        .await?;
        let Some(candidate) = candidate else {
            transaction.commit().await?;
            return Ok(None);
        };

        let previous_step_status: StepStatus = candidate
            .status
            .parse()
            .map_err(|_| PersistenceError::CorruptState)?;
        if previous_step_status == StepStatus::Pending {
            previous_step_status
                .transition_to(StepStatus::Running)
                .map_err(|_| PersistenceError::InvalidTransition)?;
        }

        let previous_workflow_status: WorkflowStatus = workflow_status
            .parse()
            .map_err(|_| PersistenceError::CorruptState)?;
        if previous_workflow_status == WorkflowStatus::Pending {
            previous_workflow_status
                .transition_to(WorkflowStatus::Running)
                .map_err(|_| PersistenceError::InvalidTransition)?;
            sqlx::query(
                "UPDATE workflow_runs SET status = 'RUNNING', version = version + 1, updated_at = clock_timestamp() WHERE id = $1",
            )
            .bind(workflow_id)
            .execute(&mut *transaction)
            .await?;
            let sequence = next_sequence(&mut transaction, workflow_id).await?;
            insert_event(
                &mut transaction,
                workflow_id,
                None,
                sequence,
                "workflow.started",
                Some("PENDING"),
                Some("RUNNING"),
            )
            .await?;
        }

        let was_reclaimed = previous_step_status == StepStatus::Running;
        if let Some(previous_attempt_id) = candidate.current_attempt_id {
            let abandoned = sqlx::query(
                "UPDATE workflow_step_attempts SET status = 'ABANDONED', completed_at = clock_timestamp(), error_code = 'lease_expired' WHERE id = $1 AND status = 'RUNNING'",
            )
            .bind(previous_attempt_id)
            .execute(&mut *transaction)
            .await?;
            if abandoned.rows_affected() != 1 {
                return Err(PersistenceError::CorruptState);
            }
            let sequence = next_sequence(&mut transaction, workflow_id).await?;
            insert_execution_event(
                &mut transaction,
                ExecutionEvent {
                    run_id: workflow_id,
                    step_id: Some(candidate.id),
                    sequence,
                    event_type: "step.attempt_abandoned",
                    previous_status: Some("RUNNING"),
                    new_status: Some("RUNNING"),
                    metadata: json!({"attempt_id": previous_attempt_id, "reason": "lease_expired"}),
                },
            )
            .await?;
        }

        let attempt_number = query_scalar::<_, i64>(
            "SELECT COALESCE(MAX(attempt_number), 0) + 1 FROM workflow_step_attempts WHERE step_id = $1",
        )
        .bind(candidate.id)
        .fetch_one(&mut *transaction)
        .await?;
        let fencing_token = candidate
            .fencing_token
            .checked_add(1)
            .ok_or(PersistenceError::Database)?;
        let attempt_id = Uuid::new_v4();
        let attempt = query_as::<_, AttemptRow>(
            "INSERT INTO workflow_step_attempts (id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at) VALUES ($1, $2, $3, $4, $5, $6, 'RUNNING', clock_timestamp(), clock_timestamp(), clock_timestamp() + ($7 * INTERVAL '1 millisecond')) RETURNING id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at, completed_at, error_code",
        )
        .bind(attempt_id)
        .bind(workflow_id)
        .bind(candidate.id)
        .bind(attempt_number)
        .bind(worker_id.as_uuid())
        .bind(fencing_token)
        .bind(lease_millis)
        .fetch_one(&mut *transaction)
        .await?;

        sqlx::query(
            "UPDATE workflow_steps SET status = 'RUNNING', lease_owner = $2, lease_expires_at = $3, fencing_token = $4, current_attempt_id = $5, heartbeat_at = $6, version = version + 1, updated_at = clock_timestamp(), completed_at = NULL WHERE id = $1",
        )
        .bind(candidate.id)
        .bind(worker_id.as_uuid())
        .bind(attempt.lease_expires_at)
        .bind(fencing_token)
        .bind(attempt_id)
        .bind(attempt.heartbeat_at)
        .execute(&mut *transaction)
        .await?;

        let sequence = next_sequence(&mut transaction, workflow_id).await?;
        insert_execution_event(
            &mut transaction,
            ExecutionEvent {
                run_id: workflow_id,
                step_id: Some(candidate.id),
                sequence,
                event_type: if was_reclaimed {
                    "step.lease_reclaimed"
                } else {
                    "step.lease_claimed"
                },
                previous_status: Some(previous_step_status.as_str()),
                new_status: Some("RUNNING"),
                metadata: json!({
                    "attempt_id": attempt_id,
                    "attempt_number": attempt_number,
                    "worker_id": worker_id,
                    "fencing_token": fencing_token,
                }),
            },
        )
        .await?;
        transaction.commit().await?;

        Ok(Some(ClaimedStep {
            workflow_run_id: RunId::from_uuid(workflow_id),
            step_id: StepId::from_uuid(candidate.id),
            ordinal: candidate.ordinal,
            name: candidate.name,
            handler_id: candidate.handler_id,
            input: candidate.input,
            attempt_id,
            attempt_number,
            worker_id,
            fencing_token,
            lease_expires_at: attempt.lease_expires_at,
        }))
    }

    pub async fn renew_lease(
        &self,
        claim: &ClaimedStep,
        lease_duration: Duration,
    ) -> Result<DateTime<Utc>, PersistenceError> {
        let lease_millis = validate_lease_duration(lease_duration)?;
        let mut transaction = self.pool.begin().await?;
        lock_valid_claim(&mut transaction, claim).await?;
        let row = sqlx::query(
            "UPDATE workflow_steps SET lease_expires_at = clock_timestamp() + ($2 * INTERVAL '1 millisecond'), heartbeat_at = clock_timestamp(), updated_at = clock_timestamp() WHERE id = $1 RETURNING lease_expires_at, heartbeat_at",
        )
        .bind(claim.step_id.as_uuid())
        .bind(lease_millis)
        .fetch_one(&mut *transaction)
        .await?;
        let lease_expires_at: DateTime<Utc> = row.try_get("lease_expires_at")?;
        let heartbeat_at: DateTime<Utc> = row.try_get("heartbeat_at")?;
        let renewed = sqlx::query(
            "UPDATE workflow_step_attempts SET lease_expires_at = $2, heartbeat_at = $3 WHERE id = $1 AND status = 'RUNNING' AND worker_id = $4 AND fencing_token = $5",
        )
        .bind(claim.attempt_id)
        .bind(lease_expires_at)
        .bind(heartbeat_at)
        .bind(claim.worker_id.as_uuid())
        .bind(claim.fencing_token)
        .execute(&mut *transaction)
        .await?;
        if renewed.rows_affected() != 1 {
            return Err(PersistenceError::LeaseLost);
        }
        transaction.commit().await?;
        Ok(lease_expires_at)
    }

    pub async fn complete_step(
        &self,
        claim: &ClaimedStep,
        output: Value,
    ) -> Result<StepRecord, PersistenceError> {
        validate_json_size(&output)?;
        let mut transaction = self.pool.begin().await?;
        lock_valid_claim(&mut transaction, claim).await?;
        let completed_attempt = sqlx::query(
            "UPDATE workflow_step_attempts SET status = 'SUCCEEDED', completed_at = clock_timestamp(), error_code = NULL WHERE id = $1 AND status = 'RUNNING' AND worker_id = $2 AND fencing_token = $3",
        )
        .bind(claim.attempt_id)
        .bind(claim.worker_id.as_uuid())
        .bind(claim.fencing_token)
        .execute(&mut *transaction)
        .await?;
        if completed_attempt.rows_affected() != 1 {
            return Err(PersistenceError::LeaseLost);
        }
        let updated = query_as::<_, StepRow>(
            "UPDATE workflow_steps SET status = 'COMPLETED', output = $3, error_code = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2 RETURNING id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version",
        )
        .bind(claim.step_id.as_uuid())
        .bind(claim.workflow_run_id.as_uuid())
        .bind(output)
        .fetch_one(&mut *transaction)
        .await?;
        let sequence = next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
        insert_execution_event(
            &mut transaction,
            ExecutionEvent {
                run_id: claim.workflow_run_id.as_uuid(),
                step_id: Some(claim.step_id.as_uuid()),
                sequence,
                event_type: "step.completed",
                previous_status: Some("RUNNING"),
                new_status: Some("COMPLETED"),
                metadata: claim_event_metadata(claim),
            },
        )
        .await?;

        let remaining_steps: i64 = query_scalar(
            "SELECT count(*) FROM workflow_steps WHERE workflow_run_id = $1 AND status <> 'COMPLETED'",
        )
        .bind(claim.workflow_run_id.as_uuid())
        .fetch_one(&mut *transaction)
        .await?;
        if remaining_steps == 0 {
            sqlx::query(
                "UPDATE workflow_runs SET status = 'COMPLETED', version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp(), error_code = NULL WHERE id = $1 AND status = 'RUNNING'",
            )
            .bind(claim.workflow_run_id.as_uuid())
            .execute(&mut *transaction)
            .await?;
            let sequence = next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
            insert_event(
                &mut transaction,
                claim.workflow_run_id.as_uuid(),
                None,
                sequence,
                "workflow.completed",
                Some("RUNNING"),
                Some("COMPLETED"),
            )
            .await?;
        }
        transaction.commit().await?;
        updated.try_into()
    }

    pub async fn fail_step(
        &self,
        claim: &ClaimedStep,
        attempt_status: AttemptStatus,
        error_code: &str,
    ) -> Result<(), PersistenceError> {
        if !matches!(
            attempt_status,
            AttemptStatus::Failed | AttemptStatus::TimedOut
        ) {
            return Err(PersistenceError::InvalidTransition);
        }
        validate_error_code(Some(error_code))?;
        let mut transaction = self.pool.begin().await?;
        lock_valid_claim(&mut transaction, claim).await?;
        let attempt = sqlx::query(
            "UPDATE workflow_step_attempts SET status = $2, completed_at = clock_timestamp(), error_code = $3 WHERE id = $1 AND status = 'RUNNING' AND worker_id = $4 AND fencing_token = $5",
        )
        .bind(claim.attempt_id)
        .bind(attempt_status.as_str())
        .bind(error_code)
        .bind(claim.worker_id.as_uuid())
        .bind(claim.fencing_token)
        .execute(&mut *transaction)
        .await?;
        if attempt.rows_affected() != 1 {
            return Err(PersistenceError::LeaseLost);
        }
        sqlx::query(
            "UPDATE workflow_steps SET status = 'FAILED', error_code = $3, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2",
        )
        .bind(claim.step_id.as_uuid())
        .bind(claim.workflow_run_id.as_uuid())
        .bind(error_code)
        .execute(&mut *transaction)
        .await?;
        let sequence = next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
        insert_execution_event(
            &mut transaction,
            ExecutionEvent {
                run_id: claim.workflow_run_id.as_uuid(),
                step_id: Some(claim.step_id.as_uuid()),
                sequence,
                event_type: if attempt_status == AttemptStatus::TimedOut {
                    "step.timed_out"
                } else {
                    "step.failed"
                },
                previous_status: Some("RUNNING"),
                new_status: Some("FAILED"),
                metadata: json!({"error_code": error_code, "attempt_id": claim.attempt_id}),
            },
        )
        .await?;

        cancel_pending_steps(
            &mut transaction,
            claim.workflow_run_id.as_uuid(),
            "workflow_failed",
        )
        .await?;
        sqlx::query(
            "UPDATE workflow_runs SET status = 'FAILED', error_code = 'step_failed', version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND status = 'RUNNING'",
        )
        .bind(claim.workflow_run_id.as_uuid())
        .execute(&mut *transaction)
        .await?;
        let sequence = next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
        insert_event(
            &mut transaction,
            claim.workflow_run_id.as_uuid(),
            None,
            sequence,
            "workflow.failed",
            Some("RUNNING"),
            Some("FAILED"),
        )
        .await?;
        transaction.commit().await?;
        Ok(())
    }

    pub async fn cancel_workflow(&self, run_id: RunId) -> Result<WorkflowRecord, PersistenceError> {
        let mut transaction = self.pool.begin().await?;
        let row = query_as::<_, WorkflowRow>(
            "SELECT id, name, status, input, output, error_code, created_at, updated_at, completed_at, version FROM workflow_runs WHERE id = $1 FOR UPDATE",
        )
        .bind(run_id.as_uuid())
        .fetch_optional(&mut *transaction)
        .await?
        .ok_or(PersistenceError::NotFound)?;
        let current: WorkflowStatus = row
            .status
            .parse()
            .map_err(|_| PersistenceError::CorruptState)?;
        if current == WorkflowStatus::Cancelled {
            transaction.commit().await?;
            return row.try_into();
        }
        current
            .transition_to(WorkflowStatus::Cancelled)
            .map_err(|_| PersistenceError::InvalidTransition)?;

        let running_steps = query_as::<_, ClaimCandidateRow>(
            "SELECT id, ordinal, name, handler_id, status, input, fencing_token, current_attempt_id FROM workflow_steps WHERE workflow_run_id = $1 AND status IN ('PENDING', 'RUNNING') ORDER BY ordinal FOR UPDATE",
        )
        .bind(run_id.as_uuid())
        .fetch_all(&mut *transaction)
        .await?;
        for step in running_steps {
            let status: StepStatus = step
                .status
                .parse()
                .map_err(|_| PersistenceError::CorruptState)?;
            status
                .transition_to(StepStatus::Cancelled)
                .map_err(|_| PersistenceError::InvalidTransition)?;
            if let Some(attempt_id) = step.current_attempt_id {
                let _ = sqlx::query(
                    "UPDATE workflow_step_attempts SET status = 'CANCELLED', completed_at = clock_timestamp(), error_code = 'workflow_cancelled' WHERE id = $1 AND status = 'RUNNING'",
                )
                .bind(attempt_id)
                .execute(&mut *transaction)
                .await?;
            }
            sqlx::query(
                "UPDATE workflow_steps SET status = 'CANCELLED', error_code = 'workflow_cancelled', lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, fencing_token = CASE WHEN status = 'RUNNING' THEN fencing_token + 1 ELSE fencing_token END, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1",
            )
            .bind(step.id)
            .execute(&mut *transaction)
            .await?;
            let sequence = next_sequence(&mut transaction, run_id.as_uuid()).await?;
            insert_execution_event(
                &mut transaction,
                ExecutionEvent {
                    run_id: run_id.as_uuid(),
                    step_id: Some(step.id),
                    sequence,
                    event_type: "step.cancelled",
                    previous_status: Some(status.as_str()),
                    new_status: Some("CANCELLED"),
                    metadata: json!({"reason": "workflow_cancelled"}),
                },
            )
            .await?;
        }
        let updated = query_as::<_, WorkflowRow>(
            "UPDATE workflow_runs SET status = 'CANCELLED', error_code = 'workflow_cancelled', version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 RETURNING id, name, status, input, output, error_code, created_at, updated_at, completed_at, version",
        )
        .bind(run_id.as_uuid())
        .fetch_one(&mut *transaction)
        .await?;
        let sequence = next_sequence(&mut transaction, run_id.as_uuid()).await?;
        insert_event(
            &mut transaction,
            run_id.as_uuid(),
            None,
            sequence,
            "workflow.cancelled",
            Some(current.as_str()),
            Some("CANCELLED"),
        )
        .await?;
        transaction.commit().await?;
        updated.try_into()
    }

    pub async fn list_attempts(
        &self,
        run_id: RunId,
        step_id: StepId,
        limit: i64,
    ) -> Result<Vec<StepAttemptRecord>, PersistenceError> {
        if !(1..=MAX_PAGE_SIZE).contains(&limit) {
            return Err(PersistenceError::InvalidPagination);
        }
        let exists: bool = query_scalar(
            "SELECT EXISTS (SELECT 1 FROM workflow_steps WHERE workflow_run_id = $1 AND id = $2)",
        )
        .bind(run_id.as_uuid())
        .bind(step_id.as_uuid())
        .fetch_one(&self.pool)
        .await?;
        if !exists {
            return Err(PersistenceError::NotFound);
        }
        let rows = query_as::<_, AttemptRow>(
            "SELECT id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at, completed_at, error_code FROM workflow_step_attempts WHERE workflow_run_id = $1 AND step_id = $2 ORDER BY attempt_number LIMIT $3",
        )
        .bind(run_id.as_uuid())
        .bind(step_id.as_uuid())
        .bind(limit)
        .fetch_all(&self.pool)
        .await?;
        rows.into_iter().map(TryInto::try_into).collect()
    }
}

async fn lock_valid_claim(
    transaction: &mut Transaction<'_, Postgres>,
    claim: &ClaimedStep,
) -> Result<(), PersistenceError> {
    let workflow_status: Option<String> =
        sqlx::query_scalar("SELECT status FROM workflow_runs WHERE id = $1 FOR UPDATE")
            .bind(claim.workflow_run_id.as_uuid())
            .fetch_optional(&mut **transaction)
            .await?;
    if workflow_status.as_deref() != Some("RUNNING") {
        return Err(PersistenceError::LeaseLost);
    }
    let row = sqlx::query_as::<_, LeaseCheckRow>(
        "SELECT status, lease_owner, current_attempt_id, fencing_token, COALESCE(lease_expires_at > clock_timestamp(), FALSE) AS lease_valid FROM workflow_steps WHERE id = $1 AND workflow_run_id = $2 FOR UPDATE",
    )
    .bind(claim.step_id.as_uuid())
    .bind(claim.workflow_run_id.as_uuid())
    .fetch_optional(&mut **transaction)
    .await?
    .ok_or(PersistenceError::LeaseLost)?;
    if row.status != "RUNNING"
        || row.lease_owner != Some(claim.worker_id.as_uuid())
        || row.current_attempt_id != Some(claim.attempt_id)
        || row.fencing_token != claim.fencing_token
        || !row.lease_valid
    {
        return Err(PersistenceError::LeaseLost);
    }
    Ok(())
}

async fn cancel_pending_steps(
    transaction: &mut Transaction<'_, Postgres>,
    run_id: Uuid,
    reason: &str,
) -> Result<(), PersistenceError> {
    let pending_steps = query_as::<_, StepRow>(
        "SELECT id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version FROM workflow_steps WHERE workflow_run_id = $1 AND status = 'PENDING' ORDER BY ordinal FOR UPDATE",
    )
    .bind(run_id)
    .fetch_all(&mut **transaction)
    .await?;
    for step in pending_steps {
        sqlx::query(
            "UPDATE workflow_steps SET status = 'CANCELLED', error_code = $2, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1",
        )
        .bind(step.id)
        .bind(reason)
        .execute(&mut **transaction)
        .await?;
        let sequence = next_sequence(transaction, run_id).await?;
        insert_execution_event(
            transaction,
            ExecutionEvent {
                run_id,
                step_id: Some(step.id),
                sequence,
                event_type: "step.cancelled",
                previous_status: Some("PENDING"),
                new_status: Some("CANCELLED"),
                metadata: json!({"reason": reason}),
            },
        )
        .await?;
    }
    Ok(())
}

fn claim_event_metadata(claim: &ClaimedStep) -> Value {
    json!({
        "attempt_id": claim.attempt_id,
        "attempt_number": claim.attempt_number,
        "worker_id": claim.worker_id,
        "fencing_token": claim.fencing_token,
    })
}

fn validate_lease_duration(duration: Duration) -> Result<i64, PersistenceError> {
    let milliseconds =
        i64::try_from(duration.as_millis()).map_err(|_| PersistenceError::InvalidLeaseDuration)?;
    if !(1..=MAX_LEASE_MILLIS).contains(&milliseconds) {
        return Err(PersistenceError::InvalidLeaseDuration);
    }
    Ok(milliseconds)
}

fn validate_name(name: &str) -> Result<(), PersistenceError> {
    if name.is_empty()
        || name.trim() != name
        || name.chars().count() > 128
        || name.chars().any(char::is_control)
    {
        return Err(PersistenceError::InvalidName);
    }
    Ok(())
}

fn valid_handler_id(identifier: &str) -> bool {
    let bytes = identifier.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= 64
        && matches!(bytes[0], b'a'..=b'z' | b'0'..=b'9')
        && bytes
            .iter()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || b"._-".contains(byte))
}

fn validate_json_size(value: &Value) -> Result<usize, PersistenceError> {
    let size = serde_json::to_vec(value)
        .map_err(|_| PersistenceError::PayloadTooLarge)?
        .len();
    if size > MAX_PAYLOAD_BYTES {
        return Err(PersistenceError::PayloadTooLarge);
    }
    Ok(size)
}

fn validate_optional_payload(value: Option<&Value>) -> Result<(), PersistenceError> {
    if let Some(value) = value {
        validate_json_size(value)?;
    }
    Ok(())
}

fn validate_version(version: i64) -> Result<(), PersistenceError> {
    if version < 1 {
        Err(PersistenceError::VersionConflict)
    } else {
        Ok(())
    }
}

fn ensure_version(expected: i64, actual: i64) -> Result<(), PersistenceError> {
    if expected == actual {
        Ok(())
    } else {
        Err(PersistenceError::VersionConflict)
    }
}

fn validate_error_code(value: Option<&str>) -> Result<(), PersistenceError> {
    if value.is_some_and(|value| {
        value.is_empty()
            || value.len() > 64
            || !value
                .bytes()
                .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'_')
    }) {
        Err(PersistenceError::InvalidErrorCode)
    } else {
        Ok(())
    }
}

fn validate_page(limit: i64, offset: i64) -> Result<(), PersistenceError> {
    if !(1..=MAX_PAGE_SIZE).contains(&limit) || !(0..=MAX_OFFSET).contains(&offset) {
        Err(PersistenceError::InvalidPagination)
    } else {
        Ok(())
    }
}

async fn next_sequence(
    transaction: &mut Transaction<'_, Postgres>,
    run_id: Uuid,
) -> Result<i64, PersistenceError> {
    let sequence = query_scalar::<_, i64>(
        "SELECT COALESCE(MAX(sequence), 0) + 1 FROM workflow_events WHERE workflow_run_id = $1",
    )
    .bind(run_id)
    .fetch_one(&mut **transaction)
    .await?;
    Ok(sequence)
}

async fn insert_event(
    transaction: &mut Transaction<'_, Postgres>,
    run_id: Uuid,
    step_id: Option<Uuid>,
    sequence: i64,
    event_type: &str,
    previous_status: Option<&str>,
    new_status: Option<&str>,
) -> Result<(), PersistenceError> {
    insert_execution_event(
        transaction,
        ExecutionEvent {
            run_id,
            step_id,
            sequence,
            event_type,
            previous_status,
            new_status,
            metadata: json!({}),
        },
    )
    .await
}

struct ExecutionEvent<'a> {
    run_id: Uuid,
    step_id: Option<Uuid>,
    sequence: i64,
    event_type: &'a str,
    previous_status: Option<&'a str>,
    new_status: Option<&'a str>,
    metadata: Value,
}

async fn insert_execution_event(
    transaction: &mut Transaction<'_, Postgres>,
    event: ExecutionEvent<'_>,
) -> Result<(), PersistenceError> {
    sqlx::query(
        "INSERT INTO workflow_events (id, workflow_run_id, workflow_step_id, sequence, event_type, previous_status, new_status, metadata) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
    )
    .bind(Uuid::new_v4())
    .bind(event.run_id)
    .bind(event.step_id)
    .bind(event.sequence)
    .bind(event.event_type)
    .bind(event.previous_status)
    .bind(event.new_status)
    .bind(event.metadata)
    .execute(&mut **transaction)
    .await?;
    Ok(())
}
