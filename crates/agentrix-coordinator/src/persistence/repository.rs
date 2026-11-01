use std::collections::{HashMap, HashSet};
use std::time::Duration;

use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{
        AttemptOutcomeCategory, ExecutionErrorCategory, ExternalOperationStatus, RetryDecision,
        RetryPolicy,
    },
    workflow::{AttemptStatus, StepStatus, WorkflowStatus},
};
use chrono::{DateTime, Utc};
use serde_json::{Value, json};
use sqlx::{PgPool, Postgres, Row, Transaction, query_as, query_scalar};
use subtle::ConstantTimeEq;
use uuid::Uuid;

use crate::dataflow::{resolve_input, validate_input_bindings};
use agentrix_protocol::worker::{
    DiagnosticSpanBatch, WORKER_PROTOCOL_V1, WorkerCapabilities, WorkerFeature, WorkerRuntime,
};
use sha2::{Digest, Sha256};

use super::{
    PersistenceError,
    models::{
        AmbiguousInferenceAttempt, AttemptRow, ClaimCandidateRow, ClaimedStep,
        ConsoleActivityBucket, ConsoleAttentionItem, ConsoleCountBucket, ConsoleEvaluationActivity,
        ConsoleFailureCategory, ConsoleFailureCategoryRow, ConsoleLatencyBucket,
        ConsoleMetricsCoreRow, ConsoleMetricsSnapshot, ConsoleRetryBucket, DiagnosticSpanRecord,
        DiagnosticTraceCompleteness, EventRow, ExternalOperationRecord, ExternalOperationRow,
        LeaseCheckRow, StepAttemptRecord, StepRecord, StepRow, StrictReplayRecord, TimelineRecord,
        WorkflowCreate, WorkflowEvent, WorkflowGraphCreate, WorkflowGraphRecord, WorkflowListItem,
        WorkflowListOptions, WorkflowListPage, WorkflowListRow, WorkflowListSort,
        WorkflowListTimeBasis, WorkflowMetricsRecord, WorkflowOverviewRow, WorkflowOverviewSummary,
        WorkflowRecord, WorkflowRow,
    },
};

const MAX_PAYLOAD_BYTES: usize = 1_048_576;
const MAX_JSON_DEPTH: usize = 64;
const MAX_STEPS: usize = 256;
const MAX_PAGE_SIZE: i64 = 100;
const MAX_OFFSET: i64 = 1_000_000;
const MAX_CONSOLE_METRIC_WINDOW_SECONDS: i64 = 2_592_000;
const MAX_CONSOLE_METRIC_BUCKETS: i64 = 256;
const P95_MINIMUM_SAMPLES: i64 = 20;
const P99_MINIMUM_SAMPLES: i64 = 100;
const MAX_LEASE_MILLIS: i64 = 600_000;
const MAX_APPROVAL_TTL_SECONDS: i64 = 86_400;
const DEFAULT_APPROVAL_TTL_SECONDS: i64 = 1_800;

fn remote_handler_safety(handler_id: Option<&str>) -> agentrix_core::retry::HandlerRetrySafety {
    if handler_id == Some("python.agentrix.llm_model_call") {
        agentrix_core::retry::HandlerRetrySafety::NonRepeatable
    } else {
        agentrix_core::retry::HandlerRetrySafety::Pure
    }
}

const APPROVAL_RECORD_SELECT_FILTERED: &str = "SELECT a.id, a.workflow_run_id, w.name AS workflow_name, a.step_id, s.name AS step_name, s.handler_id, a.policy_id, a.policy_version, CASE WHEN a.status IN ('PENDING', 'APPROVED') AND a.expires_at <= clock_timestamp() THEN 'EXPIRED' ELSE a.status END AS status, a.version, a.expires_at, a.created_at, a.updated_at, a.decision_id, a.decision_action, a.actor_credential_id, a.decided_at FROM workflow_approvals a JOIN workflow_runs w ON w.id = a.workflow_run_id JOIN workflow_steps s ON s.id = a.step_id AND s.workflow_run_id = a.workflow_run_id WHERE ($1 = 'ALL' OR (CASE WHEN a.status IN ('PENDING', 'APPROVED') AND a.expires_at <= clock_timestamp() THEN 'EXPIRED' ELSE a.status END) = $1) ORDER BY a.created_at DESC, a.id DESC LIMIT $2 OFFSET $3";
const APPROVAL_RECORD_SELECT_BY_ID: &str = "SELECT a.id, a.workflow_run_id, w.name AS workflow_name, a.step_id, s.name AS step_name, s.handler_id, a.policy_id, a.policy_version, CASE WHEN a.status IN ('PENDING', 'APPROVED') AND a.expires_at <= clock_timestamp() THEN 'EXPIRED' ELSE a.status END AS status, a.version, a.expires_at, a.created_at, a.updated_at, a.decision_id, a.decision_action, a.actor_credential_id, a.decided_at FROM workflow_approvals a JOIN workflow_runs w ON w.id = a.workflow_run_id JOIN workflow_steps s ON s.id = a.step_id AND s.workflow_run_id = a.workflow_run_id WHERE a.id = $1";

#[derive(Clone)]
struct RemoteClaimContext {
    registration_generation: i64,
    authentication_fingerprint: [u8; 32],
    server_safe_handler_ids: Vec<String>,
    server_safe_python_handler_ids: Vec<String>,
}

#[derive(Clone)]
struct RemoteSubmissionContext {
    authentication_fingerprint: [u8; 32],
    outcome_fingerprint: [u8; 32],
}

#[derive(sqlx::FromRow)]
struct ReplaySourceRow {
    name: String,
    status: String,
    input: Value,
    output: Option<Value>,
    execution_mode: String,
    policy: Option<Value>,
    dataflow_version: i16,
    owner_credential_id: Option<Uuid>,
}

#[derive(sqlx::FromRow)]
struct ReplayStepRow {
    id: Uuid,
    ordinal: i32,
    name: String,
    handler_id: Option<String>,
    status: String,
    input: Option<Value>,
    output: Option<Value>,
    retry_policy: Value,
}

#[derive(sqlx::FromRow)]
struct ReplayInferenceRow {
    provider_id: String,
    model_id: String,
    request_id: Option<String>,
    input_tokens: Option<i64>,
    output_tokens: Option<i64>,
    reasoning_tokens: Option<i64>,
    latency_ms: Option<i64>,
    finish_reason: Option<String>,
    sanitized_result: Option<Value>,
}

#[derive(sqlx::FromRow)]
struct ReplayAttemptRow {
    id: Uuid,
    attempt_number: i64,
    resolved_input: Option<Value>,
}

#[derive(sqlx::FromRow)]
struct ReplayRecordRow {
    replay_workflow_id: Uuid,
    original_workflow_id: Uuid,
    owner_credential_id: Uuid,
    recording_manifest: Value,
    recording_sha256: Vec<u8>,
    created_at: DateTime<Utc>,
    replay_owner_id: Uuid,
    replay_status: String,
    replay_input: Value,
    replay_output: Option<Value>,
}

pub struct RemoteTaskContext {
    pub worker_id: WorkerId,
    pub registration_generation: u64,
    pub attempt_id: Uuid,
    pub fencing_token: i64,
    pub authentication_fingerprint: [u8; 32],
    pub outcome_fingerprint: [u8; 32],
}

struct StepFailure<'a> {
    attempt_status: AttemptStatus,
    error_code: &'a str,
    category: ExecutionErrorCategory,
    outcome: AttemptOutcomeCategory,
    retry_safe: bool,
}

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

    /// Explicit one-time setup: the INSERT and existence check are atomic so a
    /// concurrent setup cannot replace the credential it just printed.
    pub async fn provision_operator_authority(
        &self,
        credential_id: Uuid,
        verifier: [u8; 32],
    ) -> Result<i64, PersistenceError> {
        let generation = query_scalar::<_, i64>(
            "INSERT INTO local_operator_authority (singleton, credential_id, verifier, generation) VALUES (TRUE, $1, $2, 1) ON CONFLICT (singleton) DO NOTHING RETURNING generation",
        )
        .bind(credential_id)
        .bind(verifier.to_vec())
        .fetch_optional(&self.pool)
        .await?
        .ok_or(PersistenceError::OperatorAuthorityExists)?;
        Ok(generation)
    }

    /// Explicit rotation never provisions a missing authority record.
    pub async fn rotate_operator_authority(
        &self,
        credential_id: Uuid,
        verifier: [u8; 32],
    ) -> Result<i64, PersistenceError> {
        let generation = query_scalar::<_, i64>(
            "UPDATE local_operator_authority SET credential_id = $1, verifier = $2, generation = generation + 1, updated_at = clock_timestamp() WHERE singleton = TRUE RETURNING generation",
        )
        .bind(credential_id)
        .bind(verifier.to_vec())
        .fetch_optional(&self.pool)
        .await?
        .ok_or(PersistenceError::OperatorAuthorityMissing)?;
        Ok(generation)
    }

    /// Returns only the active verifier and credential ID; callers must never
    /// serialize or log this value.
    pub async fn operator_authority(
        &self,
    ) -> Result<Option<(Uuid, [u8; 32], i64)>, PersistenceError> {
        let row = query_as::<_, (Uuid, Vec<u8>, i64)>(
            "SELECT credential_id, verifier, generation FROM local_operator_authority WHERE singleton = TRUE",
        )
        .fetch_optional(&self.pool)
        .await?;
        row.map(|(credential_id, verifier, generation)| {
            let verifier: [u8; 32] = verifier
                .try_into()
                .map_err(|_| PersistenceError::CorruptState)?;
            Ok((credential_id, verifier, generation))
        })
        .transpose()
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
        self.create_workflow_graph(WorkflowGraphCreate::legacy_chain(request))
            .await
    }

    pub async fn create_remote_workflow(
        &self,
        request: WorkflowCreate,
    ) -> Result<WorkflowRecord, PersistenceError> {
        self.create_remote_workflow_graph(WorkflowGraphCreate::legacy_chain(request))
            .await
    }

    pub async fn create_workflow_graph(
        &self,
        request: WorkflowGraphCreate,
    ) -> Result<WorkflowRecord, PersistenceError> {
        self.create_workflow_with_mode(request, "LOCAL").await
    }

    pub async fn create_remote_workflow_graph(
        &self,
        request: WorkflowGraphCreate,
    ) -> Result<WorkflowRecord, PersistenceError> {
        self.create_workflow_with_mode(request, "REMOTE").await
    }

    async fn create_workflow_with_mode(
        &self,
        graph: WorkflowGraphCreate,
        execution_mode: &str,
    ) -> Result<WorkflowRecord, PersistenceError> {
        let dataflow_version = graph.dataflow_version;
        if dataflow_version > 1 {
            return Err(PersistenceError::InvalidDataflow);
        }
        let request = graph.workflow;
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
            step.retry_policy
                .validate()
                .map_err(|_| PersistenceError::InvalidRetryPolicy)?;
            if let Some(input) = &step.input {
                payload_bytes = payload_bytes.saturating_add(validate_json_size(input)?);
                if dataflow_version == 1 {
                    let direct_dependencies = graph
                        .dependencies
                        .iter()
                        .filter(|(step_id, _)| *step_id == step.id)
                        .map(|(_, dependency_id)| dependency_id.as_uuid())
                        .collect::<HashSet<_>>();
                    validate_input_bindings(input, &request.input, &direct_dependencies)
                        .map_err(|_| PersistenceError::InvalidDataflow)?;
                }
            } else if dataflow_version == 1 {
                let direct_dependencies = graph
                    .dependencies
                    .iter()
                    .filter(|(step_id, _)| *step_id == step.id)
                    .map(|(_, dependency_id)| dependency_id.as_uuid())
                    .collect::<HashSet<_>>();
                validate_input_bindings(&Value::Null, &request.input, &direct_dependencies)
                    .map_err(|_| PersistenceError::InvalidDataflow)?;
            }
        }
        if payload_bytes > MAX_PAYLOAD_BYTES {
            return Err(PersistenceError::PayloadTooLarge);
        }

        let policy = graph.policy.as_ref();
        if let Some(policy) = policy {
            policy
                .validate()
                .map_err(|_| PersistenceError::InvalidPolicy)?;
        }
        let policy_json = policy
            .map(serde_json::to_value)
            .transpose()
            .map_err(|_| PersistenceError::InvalidPolicy)?;
        if let Some(policy) = policy_json.as_ref() {
            payload_bytes = payload_bytes.saturating_add(validate_json_size(policy)?);
        }
        if payload_bytes > MAX_PAYLOAD_BYTES {
            return Err(PersistenceError::PayloadTooLarge);
        }

        let mut transaction = self.pool.begin().await?;
        let created = query_as::<_, WorkflowRow>(
            "INSERT INTO workflow_runs (id, name, status, input, execution_mode, policy, dataflow_version, owner_credential_id) VALUES ($1, $2, 'PENDING', $3, $4, $5, $6, $7) RETURNING id, name, status, input, output, error_code, created_at, updated_at, completed_at, version",
        )
        .bind(request.id.as_uuid())
        .bind(&request.name)
        .bind(&request.input)
        .bind(execution_mode)
        .bind(policy_json)
        .bind(i16::from(dataflow_version))
        .bind(graph.owner_credential_id)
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
                "INSERT INTO workflow_steps (id, workflow_run_id, ordinal, name, handler_id, status, input, retry_policy) VALUES ($1, $2, $3, $4, $5, 'PENDING', $6, $7)",
            )
            .bind(step.id.as_uuid())
            .bind(request.id.as_uuid())
            .bind(index as i32)
            .bind(&step.name)
            .bind(&step.handler_id)
            .bind(&step.input)
            .bind(serde_json::to_value(&step.retry_policy).map_err(|_| PersistenceError::InvalidRetryPolicy)?)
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

        for (step_id, prerequisite_id) in graph.dependencies {
            sqlx::query(
                "INSERT INTO workflow_step_dependencies (workflow_run_id, step_id, depends_on_step_id) VALUES ($1, $2, $3)",
            )
            .bind(request.id.as_uuid())
            .bind(step_id.as_uuid())
            .bind(prerequisite_id.as_uuid())
            .execute(&mut *transaction)
            .await?;
        }

        transaction.commit().await?;
        created.try_into()
    }

    pub async fn get_workflow_graph(
        &self,
        run_id: RunId,
    ) -> Result<Vec<WorkflowGraphRecord>, PersistenceError> {
        // One statement provides a consistent snapshot, including empty workflows.
        let rows = sqlx::query(
            "SELECT s.id, s.name, s.ordinal, ARRAY(SELECT d.depends_on_step_id FROM workflow_step_dependencies d JOIN workflow_steps p ON p.id = d.depends_on_step_id AND p.workflow_run_id = d.workflow_run_id WHERE d.workflow_run_id = w.id AND d.step_id = s.id ORDER BY p.ordinal LIMIT $2) AS depends_on FROM workflow_runs w LEFT JOIN workflow_steps s ON s.workflow_run_id = w.id WHERE w.id = $1 ORDER BY s.ordinal LIMIT $2",
        )
        .bind(run_id.as_uuid())
        .bind(MAX_STEPS as i64 + 1)
        .fetch_all(&self.pool)
        .await?;
        if rows.is_empty() {
            return Err(PersistenceError::NotFound);
        }
        if rows.len() > MAX_STEPS {
            return Err(PersistenceError::CorruptState);
        }
        let mut graph = Vec::with_capacity(rows.len());
        for row in rows {
            let Some(id) = row.try_get::<Option<Uuid>, _>("id")? else {
                continue;
            };
            let dependencies: Vec<Uuid> = row.try_get("depends_on")?;
            if dependencies.len() >= MAX_STEPS {
                return Err(PersistenceError::CorruptState);
            }
            graph.push(WorkflowGraphRecord {
                id: StepId::from_uuid(id),
                name: row.try_get("name")?,
                ordinal: row.try_get("ordinal")?,
                depends_on: dependencies.into_iter().map(StepId::from_uuid).collect(),
            });
        }
        Ok(graph)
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

    /// Creates a coordinator-owned replay by restoring only immutable,
    /// successfully persisted outputs from a completed owner-bound run. No
    /// worker is claimed and no provider credential or external call is used.
    pub async fn create_strict_replay(
        &self,
        original_id: RunId,
        owner_id: Uuid,
    ) -> Result<StrictReplayRecord, PersistenceError> {
        let mut transaction = self.pool.begin().await?;
        let source = query_as::<_, ReplaySourceRow>(
            "SELECT name, status, input, output, execution_mode, policy, dataflow_version, owner_credential_id FROM workflow_runs WHERE id = $1 FOR SHARE",
        )
        .bind(original_id.as_uuid())
        .fetch_optional(&mut *transaction)
        .await?
        .filter(|record| record.owner_credential_id == Some(owner_id))
        .ok_or(PersistenceError::NotFound)?;
        if source.status != "COMPLETED"
            || !matches!(source.execution_mode.as_str(), "LOCAL" | "REMOTE")
            || !(0..=1).contains(&source.dataflow_version)
        {
            return Err(PersistenceError::ReplayNotEligible);
        }

        let steps = sqlx::query_as::<_, ReplayStepRow>(
            "SELECT id, ordinal, name, handler_id, status, input, output, retry_policy FROM workflow_steps WHERE workflow_run_id = $1 ORDER BY ordinal FOR SHARE",
        )
        .bind(original_id.as_uuid())
        .fetch_all(&mut *transaction)
        .await?;
        if steps.is_empty() || steps.len() > MAX_STEPS {
            return Err(PersistenceError::ReplayNotEligible);
        }
        if steps
            .iter()
            .any(|step| step.status != "COMPLETED" || step.output.is_none())
        {
            return Err(PersistenceError::ReplayNotEligible);
        }
        let source_output = source
            .output
            .clone()
            .or_else(|| {
                steps.last().and_then(|step| {
                    (step.handler_id.as_deref() == Some("python.agentrix.workflow_output"))
                        .then(|| step.output.clone())
                        .flatten()
                })
            })
            .ok_or(PersistenceError::ReplayNotEligible)?;

        let mut step_ids = HashMap::with_capacity(steps.len());
        for step in &steps {
            step_ids.insert(step.id, Uuid::new_v4());
        }
        let mut manifest_steps = Vec::with_capacity(steps.len());
        let mut replay_steps = Vec::with_capacity(steps.len());
        for step in &steps {
            let source_attempt = query_as::<_, ReplayAttemptRow>(
                "SELECT id, attempt_number, resolved_input FROM workflow_step_attempts WHERE workflow_run_id = $1 AND step_id = $2 AND status = 'SUCCEEDED' ORDER BY attempt_number DESC LIMIT 1",
            )
            .bind(original_id.as_uuid())
            .bind(step.id)
            .fetch_optional(&mut *transaction)
            .await?
            .ok_or(PersistenceError::ReplayNotEligible)?;
            let resolved_input = source_attempt
                .resolved_input
                .or_else(|| {
                    (source.dataflow_version == 0)
                        .then(|| step.input.clone().unwrap_or(Value::Null))
                })
                .ok_or(PersistenceError::ReplayNotEligible)?;
            let dependencies: Vec<Uuid> = sqlx::query_scalar(
                "SELECT depends_on_step_id FROM workflow_step_dependencies WHERE workflow_run_id = $1 AND step_id = $2 ORDER BY depends_on_step_id",
            )
            .bind(original_id.as_uuid())
            .bind(step.id)
            .fetch_all(&mut *transaction)
            .await?;
            if dependencies.iter().any(|id| !step_ids.contains_key(id)) {
                return Err(PersistenceError::ReplayNotEligible);
            }
            let mut input = step.input.clone().unwrap_or(Value::Null);
            let output = step
                .output
                .clone()
                .ok_or(PersistenceError::ReplayNotEligible)?;
            let mut inference = Value::Null;
            if step.handler_id.as_deref() == Some("python.agentrix.llm_model_call") {
                let evidence = sqlx::query_as::<_, ReplayInferenceRow>(
                    "SELECT provider_id, model_id, request_id, input_tokens, output_tokens, reasoning_tokens, latency_ms, finish_reason, sanitized_result FROM workflow_inference_attempts WHERE workflow_run_id = $1 AND step_id = $2 AND owner_credential_id = $3 AND status = 'SUCCEEDED' ORDER BY completed_at DESC LIMIT 1",
                )
                .bind(original_id.as_uuid())
                .bind(step.id)
                .bind(owner_id)
                .fetch_optional(&mut *transaction)
                .await?
                .ok_or(PersistenceError::ReplayNotEligible)?;
                let recorded = evidence
                    .sanitized_result
                    .clone()
                    .ok_or(PersistenceError::ReplayNotEligible)?;
                if recorded != output
                    || recorded.get("provider_id").and_then(Value::as_str)
                        != Some(evidence.provider_id.as_str())
                    || recorded.get("model_id").and_then(Value::as_str)
                        != Some(evidence.model_id.as_str())
                {
                    return Err(PersistenceError::ReplayNotEligible);
                }
                inference = serde_json::to_value((
                    evidence.provider_id,
                    evidence.model_id,
                    evidence.request_id,
                    evidence.input_tokens,
                    evidence.output_tokens,
                    evidence.reasoning_tokens,
                    evidence.latency_ms,
                    evidence.finish_reason,
                ))
                .map_err(|_| PersistenceError::CorruptState)?;
            }
            input = redact_sensitive_json(input);
            let manifest_input = input.clone();
            let output = redact_sensitive_json(output);
            remap_dataflow_references(&mut input, &step_ids)?;
            let mapped_dependencies = dependencies
                .iter()
                .map(|id| {
                    step_ids
                        .get(id)
                        .copied()
                        .ok_or(PersistenceError::ReplayNotEligible)
                })
                .collect::<Result<Vec<_>, _>>()?;
            manifest_steps.push(serde_json::json!({
                "source_step_id": step.id,
                "ordinal": step.ordinal,
                "source_attempt_id": source_attempt.id,
                "source_attempt_number": source_attempt.attempt_number,
                "name": step.name,
                "handler_id": step.handler_id,
                "input": manifest_input,
                "resolved_input": redact_sensitive_json(resolved_input),
                "output": output.clone(),
                "dependencies": dependencies,
                "inference": inference,
            }));
            replay_steps.push((step, step_ids[&step.id], input, output, mapped_dependencies));
        }
        let source_input = redact_sensitive_json(source.input.clone());
        let source_output = redact_sensitive_json(source_output);
        let manifest = serde_json::json!({
            "format": "agentrix.strict-replay.v1",
            "original_workflow_id": original_id,
            "owner_credential_id": owner_id,
            "workflow_name": source.name.clone(),
            "workflow_input": source_input,
            "workflow_output": source_output,
            "dataflow_version": source.dataflow_version,
            "steps": manifest_steps,
        });
        let manifest_bytes =
            serde_json::to_vec(&manifest).map_err(|_| PersistenceError::CorruptState)?;
        if manifest_bytes.len() > MAX_PAYLOAD_BYTES {
            return Err(PersistenceError::ReplayNotEligible);
        }
        let digest = Sha256::digest(&manifest_bytes);
        let digest_hex = format!("{digest:x}");
        let replay_id = RunId::new();
        let replay_name = format!("Replay: {}", source.name);
        if replay_name.len() > 128 {
            return Err(PersistenceError::ReplayNotEligible);
        }
        sqlx::query(
            "INSERT INTO workflow_runs (id, name, status, input, output, error_code, execution_mode, policy, dataflow_version, owner_credential_id, completed_at) VALUES ($1, $2, 'COMPLETED', $3, $4, NULL, $5, $6, $7, $8, clock_timestamp())",
        )
        .bind(replay_id.as_uuid())
        .bind(replay_name)
        .bind(&source_input)
        .bind(&source_output)
        .bind(&source.execution_mode)
        .bind(&source.policy)
        .bind(source.dataflow_version)
        .bind(owner_id)
        .execute(&mut *transaction)
        .await?;

        sqlx::query(
            "INSERT INTO workflow_replay_records (replay_workflow_id, original_workflow_id, owner_credential_id, recording_manifest, recording_sha256, created_by) VALUES ($1, $2, $3, $4, $5, $3)",
        )
        .bind(replay_id.as_uuid())
        .bind(original_id.as_uuid())
        .bind(owner_id)
        .bind(&manifest)
        .bind(digest.as_slice())
        .execute(&mut *transaction)
        .await?;

        for (index, (step, replay_step_id, input, output, dependencies)) in
            replay_steps.into_iter().enumerate()
        {
            sqlx::query(
                "INSERT INTO workflow_steps (id, workflow_run_id, ordinal, name, handler_id, status, input, output, retry_policy, completed_at) VALUES ($1, $2, $3, $4, $5, 'COMPLETED', $6, $7, $8, clock_timestamp())",
            )
            .bind(replay_step_id)
            .bind(replay_id.as_uuid())
            .bind(step.ordinal)
            .bind(&step.name)
            .bind(&step.handler_id)
            .bind(input)
            .bind(output)
            .bind(&step.retry_policy)
            .execute(&mut *transaction)
            .await?;
            for dependency in dependencies {
                sqlx::query(
                    "INSERT INTO workflow_step_dependencies (workflow_run_id, step_id, depends_on_step_id) VALUES ($1, $2, $3)",
                )
                .bind(replay_id.as_uuid())
                .bind(replay_step_id)
                .bind(dependency)
                .execute(&mut *transaction)
                .await?;
            }
            sqlx::query(
                "INSERT INTO workflow_events (id, workflow_run_id, workflow_step_id, sequence, event_type, previous_status, new_status, metadata) VALUES ($1, $2, $3, $4, 'workflow.replay.restored', 'PENDING', 'COMPLETED', jsonb_build_object('original_workflow_id', $5::TEXT, 'recording_sha256', $6::TEXT))",
            )
            .bind(Uuid::new_v4())
            .bind(replay_id.as_uuid())
            .bind(replay_step_id)
            .bind(index as i64 + 1)
            .bind(original_id.as_uuid())
            .bind(&digest_hex)
            .execute(&mut *transaction)
            .await?;
        }
        transaction.commit().await?;
        Ok(StrictReplayRecord {
            replay_workflow_id: replay_id,
            original_workflow_id: original_id,
            recording_sha256: digest_hex,
            created_at: Utc::now(),
        })
    }

    pub async fn get_strict_replay(
        &self,
        replay_id: RunId,
        owner_id: Uuid,
    ) -> Result<StrictReplayRecord, PersistenceError> {
        let row = query_as::<_, ReplayRecordRow>(
            "SELECT r.replay_workflow_id, r.original_workflow_id, r.owner_credential_id, r.recording_manifest, r.recording_sha256, r.created_at, w.owner_credential_id AS replay_owner_id, w.status AS replay_status, w.input AS replay_input, w.output AS replay_output FROM workflow_replay_records r JOIN workflow_runs w ON w.id = r.replay_workflow_id WHERE r.replay_workflow_id = $1 AND r.owner_credential_id = $2",
        )
        .bind(replay_id.as_uuid())
        .bind(owner_id)
        .fetch_optional(&self.pool)
        .await?
        .ok_or(PersistenceError::NotFound)?;
        let actual = Sha256::digest(
            serde_json::to_vec(&row.recording_manifest)
                .map_err(|_| PersistenceError::CorruptState)?,
        );
        let recorded_steps = row
            .recording_manifest
            .get("steps")
            .and_then(Value::as_array)
            .ok_or(PersistenceError::ReplayNotEligible)?;
        let replay_steps: Vec<(i32, Option<Value>)> = sqlx::query_as(
            "SELECT ordinal, output FROM workflow_steps WHERE workflow_run_id = $1 ORDER BY ordinal",
        )
        .bind(replay_id.as_uuid())
        .fetch_all(&self.pool)
        .await?;
        let outputs_match = recorded_steps.len() == replay_steps.len()
            && recorded_steps
                .iter()
                .zip(&replay_steps)
                .all(|(recorded, replay)| {
                    recorded.get("ordinal").and_then(Value::as_i64) == Some(i64::from(replay.0))
                        && recorded.get("output") == replay.1.as_ref()
                });
        if row.owner_credential_id != owner_id
            || row.replay_owner_id != owner_id
            || row.replay_status != "COMPLETED"
            || actual.as_slice() != row.recording_sha256.as_slice()
            || row.recording_sha256.len() != 32
            || row.recording_manifest.get("workflow_input") != Some(&row.replay_input)
            || row.recording_manifest.get("workflow_output") != row.replay_output.as_ref()
            || !outputs_match
        {
            return Err(PersistenceError::ReplayNotEligible);
        }
        Ok(StrictReplayRecord {
            replay_workflow_id: RunId::from_uuid(row.replay_workflow_id),
            original_workflow_id: RunId::from_uuid(row.original_workflow_id),
            recording_sha256: format!("{:x}", actual),
            created_at: row.created_at,
        })
    }

    pub async fn list_ambiguous_inference_attempts(
        &self,
        owner_id: Uuid,
    ) -> Result<Vec<AmbiguousInferenceAttempt>, PersistenceError> {
        query_as::<_, AmbiguousInferenceAttempt>(
            "SELECT i.id, w.id AS workflow_id, w.name AS workflow_name, s.id AS step_id, s.name AS step_name, i.status, i.provider_id, i.model_id, i.request_id, i.dispatched_at, i.error_code, i.version, i.recovery_decision, (i.dispatched_at IS NOT NULL OR i.status IN ('DISPATCHED', 'OUTCOME_UNKNOWN')) AS dispatch_may_have_occurred, replacement.id AS replacement_attempt_id, replacement.status AS replacement_attempt_status, replacement.request_id AS replacement_attempt_request_id, replacement.updated_at AS replacement_attempt_updated_at, replacement.error_code AS replacement_attempt_error_code, i.created_at, i.updated_at FROM workflow_inference_attempts i JOIN workflow_runs w ON w.id = i.workflow_run_id JOIN workflow_steps s ON s.workflow_run_id = w.id AND s.id = i.step_id LEFT JOIN LATERAL (SELECT r.id, r.status, r.request_id, r.updated_at, r.error_code FROM workflow_inference_events e JOIN workflow_inference_attempts r ON r.workflow_run_id = i.workflow_run_id AND r.step_id = i.step_id AND r.owner_credential_id = i.owner_credential_id AND r.provider_id = i.provider_id AND r.step_attempt_id::TEXT = e.metadata->>'step_attempt_id' WHERE e.inference_attempt_id = i.id AND e.event_type = 'retry_authorization_consumed' ORDER BY e.occurred_at DESC, e.id DESC LIMIT 1) replacement ON TRUE WHERE i.owner_credential_id = $1 AND i.status IN ('OUTCOME_UNKNOWN', 'FAILED_CONFIRMED') ORDER BY i.updated_at DESC, i.id DESC LIMIT 100",
        )
        .bind(owner_id)
        .fetch_all(&self.pool)
        .await
        .map_err(Into::into)
    }

    pub async fn get_ambiguous_inference_attempt(
        &self,
        inference_id: Uuid,
        owner_id: Uuid,
    ) -> Result<AmbiguousInferenceAttempt, PersistenceError> {
        query_as::<_, AmbiguousInferenceAttempt>(
            "SELECT i.id, w.id AS workflow_id, w.name AS workflow_name, s.id AS step_id, s.name AS step_name, i.status, i.provider_id, i.model_id, i.request_id, i.dispatched_at, i.error_code, i.version, i.recovery_decision, (i.dispatched_at IS NOT NULL OR i.status IN ('DISPATCHED', 'OUTCOME_UNKNOWN')) AS dispatch_may_have_occurred, replacement.id AS replacement_attempt_id, replacement.status AS replacement_attempt_status, replacement.request_id AS replacement_attempt_request_id, replacement.updated_at AS replacement_attempt_updated_at, replacement.error_code AS replacement_attempt_error_code, i.created_at, i.updated_at FROM workflow_inference_attempts i JOIN workflow_runs w ON w.id = i.workflow_run_id JOIN workflow_steps s ON s.workflow_run_id = w.id AND s.id = i.step_id LEFT JOIN LATERAL (SELECT r.id, r.status, r.request_id, r.updated_at, r.error_code FROM workflow_inference_events e JOIN workflow_inference_attempts r ON r.workflow_run_id = i.workflow_run_id AND r.step_id = i.step_id AND r.owner_credential_id = i.owner_credential_id AND r.provider_id = i.provider_id AND r.step_attempt_id::TEXT = e.metadata->>'step_attempt_id' WHERE e.inference_attempt_id = i.id AND e.event_type = 'retry_authorization_consumed' ORDER BY e.occurred_at DESC, e.id DESC LIMIT 1) replacement ON TRUE WHERE i.id = $1 AND i.owner_credential_id = $2 AND i.status IN ('OUTCOME_UNKNOWN', 'FAILED_CONFIRMED')",
        )
        .bind(inference_id)
        .bind(owner_id)
        .fetch_optional(&self.pool)
        .await?
        .ok_or(PersistenceError::NotFound)
    }

    /// Appends an operator decision under row locks. Retry authorization is
    /// explicit and only changes a workflow from NEEDS_ATTENTION after the
    /// stale version, owner and step state have all been checked.
    pub async fn recover_ambiguous_inference(
        &self,
        inference_id: Uuid,
        owner_id: Uuid,
        expected_version: i64,
        action: &str,
        reason: &str,
        evidence_reference: Option<&str>,
    ) -> Result<(), PersistenceError> {
        if expected_version <= 0
            || reason.trim().len() < 8
            || reason.len() > 500
            || reason.chars().any(char::is_control)
            || !matches!(
                action,
                "acknowledge_unknown" | "confirm_failed_no_effect" | "authorize_retry"
            )
        {
            return Err(PersistenceError::InvalidTransition);
        }
        if action == "confirm_failed_no_effect"
            && evidence_reference.is_none_or(|value| {
                value.len() < 3
                    || value.len() > 200
                    || value
                        .bytes()
                        .any(|byte| !(byte.is_ascii_alphanumeric() || b"-_.:/".contains(&byte)))
            })
        {
            return Err(PersistenceError::InvalidTransition);
        }
        if action != "confirm_failed_no_effect" && evidence_reference.is_some() {
            return Err(PersistenceError::InvalidTransition);
        }

        let mut transaction = self.pool.begin().await?;
        let row = sqlx::query(
            "SELECT workflow_run_id, step_id, status, version FROM workflow_inference_attempts WHERE id = $1 AND owner_credential_id = $2 FOR UPDATE",
        )
        .bind(inference_id)
        .bind(owner_id)
        .fetch_optional(&mut *transaction)
        .await?
        .ok_or(PersistenceError::NotFound)?;
        let workflow_id: Uuid = row.try_get("workflow_run_id")?;
        let step_id: Uuid = row.try_get("step_id")?;
        let status: String = row.try_get("status")?;
        let version: i64 = row.try_get("version")?;
        if version != expected_version {
            return Err(PersistenceError::VersionConflict);
        }
        match action {
            "acknowledge_unknown" | "confirm_failed_no_effect" if status != "OUTCOME_UNKNOWN" => {
                return Err(PersistenceError::InvalidTransition);
            }
            "authorize_retry"
                if !matches!(status.as_str(), "OUTCOME_UNKNOWN" | "FAILED_CONFIRMED") =>
            {
                return Err(PersistenceError::InvalidTransition);
            }
            _ => {}
        }

        let decision = serde_json::json!({
            "action": action,
            "actor_credential_id": owner_id,
            "reason": reason,
            "evidence_reference": evidence_reference,
        });
        let target_status = if action == "confirm_failed_no_effect" {
            Some("FAILED_CONFIRMED")
        } else {
            None
        };
        let updated = sqlx::query(
            "UPDATE workflow_inference_attempts SET status = COALESCE($2, status), recovery_decision = $3, version = version + 1, completed_at = CASE WHEN $2 = 'FAILED_CONFIRMED' THEN clock_timestamp() ELSE completed_at END, updated_at = clock_timestamp() WHERE id = $1 AND owner_credential_id = $4 AND version = $5 AND status = $6",
        )
        .bind(inference_id)
        .bind(target_status)
        .bind(&decision)
        .bind(owner_id)
        .bind(expected_version)
        .bind(&status)
        .execute(&mut *transaction)
        .await?;
        if updated.rows_affected() != 1 {
            return Err(PersistenceError::VersionConflict);
        }
        let event_type = if action == "confirm_failed_no_effect" {
            "failed_confirmed"
        } else {
            "recovery_authorized"
        };
        sqlx::query(
            "INSERT INTO workflow_inference_events (inference_attempt_id, event_type, actor, metadata) VALUES ($1, $2, 'local_operator', $3)",
        )
        .bind(inference_id)
        .bind(event_type)
        .bind(&decision)
        .execute(&mut *transaction)
        .await?;

        if action == "authorize_retry" {
            let locked = sqlx::query(
                "SELECT w.status AS workflow_status, s.status AS step_status, s.current_attempt_id, s.lease_owner FROM workflow_runs w JOIN workflow_steps s ON s.workflow_run_id = w.id WHERE w.id = $1 AND s.id = $2 FOR UPDATE OF w, s",
            )
            .bind(workflow_id)
            .bind(step_id)
            .fetch_one(&mut *transaction)
            .await?;
            let workflow_status: String = locked.try_get("workflow_status")?;
            let step_status: String = locked.try_get("step_status")?;
            let current_attempt_id: Option<Uuid> = locked.try_get("current_attempt_id")?;
            let lease_owner: Option<Uuid> = locked.try_get("lease_owner")?;
            if workflow_status != "NEEDS_ATTENTION"
                || step_status != "NEEDS_ATTENTION"
                || current_attempt_id.is_some()
                || lease_owner.is_some()
            {
                return Err(PersistenceError::InvalidTransition);
            }
            let changed = sqlx::query(
                "UPDATE workflow_steps SET status = 'PENDING', error_code = NULL, next_eligible_at = NULL, version = version + 1, updated_at = clock_timestamp() WHERE workflow_run_id = $1 AND id = $2 AND status = 'NEEDS_ATTENTION' AND current_attempt_id IS NULL AND lease_owner IS NULL",
            )
            .bind(workflow_id)
            .bind(step_id)
            .execute(&mut *transaction)
            .await?;
            if changed.rows_affected() != 1 {
                return Err(PersistenceError::VersionConflict);
            }
            sqlx::query(
                "UPDATE workflow_runs SET status = 'RUNNING', error_code = NULL, completed_at = NULL, version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND status = 'NEEDS_ATTENTION'",
            )
            .bind(workflow_id)
            .execute(&mut *transaction)
            .await?;
            let sequence = next_sequence(&mut transaction, workflow_id).await?;
            insert_event(
                &mut transaction,
                workflow_id,
                Some(step_id),
                sequence,
                "step.inference_retry_authorized",
                Some("NEEDS_ATTENTION"),
                Some("PENDING"),
            )
            .await?;
        }
        transaction.commit().await?;
        Ok(())
    }

    pub async fn get_workflow_policy(
        &self,
        id: RunId,
    ) -> Result<Option<crate::policy::WorkflowPolicy>, PersistenceError> {
        let policy =
            query_scalar::<_, Option<Value>>("SELECT policy FROM workflow_runs WHERE id = $1")
                .bind(id.as_uuid())
                .fetch_optional(&self.pool)
                .await?
                .ok_or(PersistenceError::NotFound)?;
        policy
            .map(|value| {
                let policy: crate::policy::WorkflowPolicy =
                    serde_json::from_value(value).map_err(|_| PersistenceError::CorruptState)?;
                policy
                    .validate()
                    .map_err(|_| PersistenceError::CorruptState)?;
                Ok(policy)
            })
            .transpose()
    }

    pub async fn list_pending_approvals(
        &self,
        limit: i64,
        offset: i64,
    ) -> Result<Vec<super::models::ApprovalRecord>, PersistenceError> {
        self.list_approvals("PENDING", limit, offset).await
    }

    pub async fn list_approvals(
        &self,
        status: &str,
        limit: i64,
        offset: i64,
    ) -> Result<Vec<super::models::ApprovalRecord>, PersistenceError> {
        validate_approval_page(limit, offset)?;
        if !matches!(
            status,
            "PENDING" | "APPROVED" | "REJECTED" | "EXPIRED" | "SUPERSEDED" | "ALL"
        ) {
            return Err(PersistenceError::InvalidPagination);
        }
        self.expire_due_approvals().await?;
        let rows = query_as::<_, super::models::ApprovalRecord>(APPROVAL_RECORD_SELECT_FILTERED)
            .bind(status)
            .bind(limit)
            .bind(offset)
            .fetch_all(&self.pool)
            .await?;
        Ok(rows)
    }

    pub async fn get_approval(
        &self,
        approval_id: Uuid,
    ) -> Result<super::models::ApprovalDetail, PersistenceError> {
        self.expire_due_approvals().await?;
        let approval = query_as::<_, super::models::ApprovalRecord>(APPROVAL_RECORD_SELECT_BY_ID)
            .bind(approval_id)
            .fetch_optional(&self.pool)
            .await?
            .ok_or(PersistenceError::ApprovalNotFound)?;
        let workflow_id = RunId::from_uuid(approval.workflow_run_id);
        let policy = self
            .get_workflow_policy(workflow_id)
            .await?
            .ok_or(PersistenceError::CorruptState)?;
        let events = query_as::<_, super::models::ApprovalEventRecord>(
            "SELECT id, approval_id, event_type, from_status, to_status, actor_credential_id, decision_id, occurred_at, metadata FROM workflow_approval_events WHERE approval_id = $1 ORDER BY id LIMIT 100",
        )
        .bind(approval_id)
        .fetch_all(&self.pool)
        .await?;
        let execution = query_as::<_, ApprovalExecutionProjection>(
            "SELECT w.status AS workflow_status, s.status AS step_status, COALESCE((SELECT a.handler_started_at IS NOT NULL FROM workflow_step_attempts a WHERE a.step_id = s.id ORDER BY a.attempt_number DESC LIMIT 1), FALSE) AS handler_dispatched, EXISTS(SELECT 1 FROM workflow_step_attempts a WHERE a.step_id = s.id AND a.handler_started_at IS NOT NULL) AS handler_ever_dispatched, (SELECT op.status FROM workflow_external_operations op WHERE op.step_id = s.id) AS external_operation_status FROM workflow_runs w JOIN workflow_steps s ON s.workflow_run_id = w.id WHERE w.id = $1 AND s.id = $2",
        )
        .bind(approval.workflow_run_id)
        .bind(approval.step_id)
        .fetch_optional(&self.pool)
        .await?
        .ok_or(PersistenceError::CorruptState)?;
        Ok(super::models::ApprovalDetail {
            approval,
            policy,
            events,
            workflow_status: execution.workflow_status,
            step_status: execution.step_status,
            handler_dispatched: execution.handler_dispatched,
            handler_ever_dispatched: execution.handler_ever_dispatched,
            external_operation_status: execution.external_operation_status,
        })
    }

    pub async fn list_workflow_approval_history(
        &self,
        workflow_id: RunId,
        limit: i64,
        offset: i64,
    ) -> Result<Vec<super::models::ApprovalEventRecord>, PersistenceError> {
        validate_approval_page(limit, offset)?;
        let events = query_as::<_, super::models::ApprovalEventRecord>(
            "SELECT e.id, e.approval_id, e.event_type, e.from_status, e.to_status, e.actor_credential_id, e.decision_id, e.occurred_at, e.metadata FROM workflow_approval_events e JOIN workflow_approvals a ON a.id = e.approval_id WHERE a.workflow_run_id = $1 ORDER BY e.id DESC LIMIT $2 OFFSET $3",
        )
        .bind(workflow_id.as_uuid())
        .bind(limit)
        .bind(offset)
        .fetch_all(&self.pool)
        .await?;
        Ok(events)
    }

    pub async fn list_approval_history(
        &self,
        approval_id: Uuid,
        limit: i64,
        offset: i64,
    ) -> Result<Vec<super::models::ApprovalEventRecord>, PersistenceError> {
        validate_approval_page(limit, offset)?;
        let exists: bool =
            query_scalar("SELECT EXISTS(SELECT 1 FROM workflow_approvals WHERE id = $1)")
                .bind(approval_id)
                .fetch_one(&self.pool)
                .await?;
        if !exists {
            return Err(PersistenceError::ApprovalNotFound);
        }
        self.expire_due_approvals().await?;
        let events = query_as::<_, super::models::ApprovalEventRecord>(
            "SELECT id, approval_id, event_type, from_status, to_status, actor_credential_id, decision_id, occurred_at, metadata FROM workflow_approval_events WHERE approval_id = $1 ORDER BY id DESC LIMIT $2 OFFSET $3",
        )
        .bind(approval_id)
        .bind(limit)
        .bind(offset)
        .fetch_all(&self.pool)
        .await?;
        Ok(events)
    }

    /// Apply one authenticated operator decision. The supplied actor ID must
    /// come from operator credential verification, not request content.
    pub async fn decide_approval(
        &self,
        approval_id: Uuid,
        decision_id: Uuid,
        expected_version: i64,
        action: super::models::ApprovalAction,
        actor_credential_id: Uuid,
        actor_generation: i64,
    ) -> Result<super::models::ApprovalDecisionReceipt, PersistenceError> {
        if expected_version <= 0 || actor_generation <= 0 {
            return Err(PersistenceError::ApprovalConflict);
        }
        let decision_fingerprint = approval_decision_fingerprint(
            approval_id,
            decision_id,
            expected_version,
            action,
            actor_generation,
        );
        let mut transaction = self.pool.begin().await?;
        let identity = query_as::<_, (Uuid, Uuid)>(
            "SELECT workflow_run_id, step_id FROM workflow_approvals WHERE id = $1",
        )
        .bind(approval_id)
        .fetch_optional(&mut *transaction)
        .await?
        .ok_or(PersistenceError::ApprovalNotFound)?;
        let workflow_id = identity.0;
        let step_id = identity.1;

        let workflow_status: String =
            query_scalar("SELECT status FROM workflow_runs WHERE id = $1 FOR UPDATE")
                .bind(workflow_id)
                .fetch_optional(&mut *transaction)
                .await?
                .ok_or(PersistenceError::ApprovalNotFound)?;
        let current_operator: (Uuid, i64) = query_as(
            "SELECT credential_id, generation FROM local_operator_authority WHERE singleton = TRUE FOR SHARE",
        )
        .fetch_optional(&mut *transaction)
        .await?
        .ok_or(PersistenceError::OperatorAuthorityMissing)?;
        if current_operator.0 != actor_credential_id || current_operator.1 != actor_generation {
            return Err(PersistenceError::ApprovalConflict);
        }
        let step_status: String = query_scalar(
            "SELECT status FROM workflow_steps WHERE id = $1 AND workflow_run_id = $2 FOR UPDATE",
        )
        .bind(step_id)
        .bind(workflow_id)
        .fetch_optional(&mut *transaction)
        .await?
        .ok_or(PersistenceError::ApprovalNotFound)?;
        let approval = query_as::<_, ApprovalDecisionRow>(
            "SELECT status, version, expires_at <= clock_timestamp() AS expired, decision_id, decision_fingerprint, decision_action, policy_fingerprint, request_fingerprint, operation_key, policy_id, policy_version FROM workflow_approvals WHERE id = $1 FOR UPDATE",
        )
        .bind(approval_id)
        .fetch_optional(&mut *transaction)
        .await?
        .ok_or(PersistenceError::ApprovalNotFound)?;

        if approval.decision_id == Some(decision_id) {
            let stored = approval
                .decision_fingerprint
                .as_deref()
                .and_then(|bytes| <[u8; 32]>::try_from(bytes).ok())
                .ok_or(PersistenceError::CorruptState)?;
            if stored.ct_eq(&decision_fingerprint).unwrap_u8() == 1 {
                let record = approval_record_in_transaction(&mut transaction, approval_id).await?;
                transaction.commit().await?;
                return Ok(super::models::ApprovalDecisionReceipt {
                    approval: record,
                    duplicate: true,
                });
            }
            return Err(PersistenceError::ApprovalConflict);
        }
        let reused_id: Option<Uuid> =
            query_scalar("SELECT id FROM workflow_approvals WHERE decision_id = $1 AND id <> $2")
                .bind(decision_id)
                .bind(approval_id)
                .fetch_optional(&mut *transaction)
                .await?;
        if reused_id.is_some() {
            return Err(PersistenceError::ApprovalConflict);
        }
        if approval.status != "PENDING" || approval.version != expected_version {
            return Err(PersistenceError::ApprovalConflict);
        }

        if approval.expired {
            transition_approval_status(
                &mut transaction,
                approval_id,
                "PENDING",
                "EXPIRED",
                None,
                None,
                json!({"reason":"approval_expired_before_decision"}),
            )
            .await?;
            if step_status == "WAITING_APPROVAL"
                && !matches!(
                    workflow_status.as_str(),
                    "COMPLETED" | "FAILED" | "CANCELLED"
                )
            {
                sqlx::query("UPDATE workflow_steps SET status = 'PENDING', error_code = NULL, version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2 AND status = 'WAITING_APPROVAL'")
                    .bind(step_id)
                    .bind(workflow_id)
                    .execute(&mut *transaction)
                    .await?;
            }
            transaction.commit().await?;
            return Err(PersistenceError::ApprovalConflict);
        }

        let current = current_approval_binding(&mut transaction, workflow_id, step_id).await?;
        let policy: crate::policy::WorkflowPolicy =
            serde_json::from_value(current.policy.ok_or(PersistenceError::CorruptState)?)
                .map_err(|_| PersistenceError::CorruptState)?;
        policy
            .validate()
            .map_err(|_| PersistenceError::CorruptState)?;
        let effective_input = current.input.unwrap_or(Value::Null);
        let current_fingerprint = crate::policy::operation_fingerprint(
            workflow_id,
            step_id,
            current.operation_key,
            current.handler_id.as_deref(),
            &effective_input,
            &policy,
        )
        .map_err(|_| PersistenceError::CorruptState)?;
        let stored_fingerprint: [u8; 32] = approval
            .request_fingerprint
            .as_slice()
            .try_into()
            .map_err(|_| PersistenceError::CorruptState)?;
        let current_policy_fingerprint = policy
            .fingerprint()
            .map_err(|_| PersistenceError::CorruptState)?;
        let stored_policy_fingerprint: [u8; 32] = approval
            .policy_fingerprint
            .as_slice()
            .try_into()
            .map_err(|_| PersistenceError::CorruptState)?;
        if current_fingerprint.ct_eq(&stored_fingerprint).unwrap_u8() != 1
            || current_policy_fingerprint
                .ct_eq(&stored_policy_fingerprint)
                .unwrap_u8()
                != 1
            || policy.policy_id != approval.policy_id
            || i32::try_from(policy.version).ok() != Some(approval.policy_version)
            || approval.operation_key != current.operation_key
        {
            transition_approval_status(
                &mut transaction,
                approval_id,
                "PENDING",
                "SUPERSEDED",
                None,
                None,
                json!({"reason":"operation_binding_changed"}),
            )
            .await?;
            if step_status == "WAITING_APPROVAL"
                && !matches!(
                    workflow_status.as_str(),
                    "COMPLETED" | "FAILED" | "CANCELLED"
                )
            {
                sqlx::query("UPDATE workflow_steps SET status = 'PENDING', error_code = NULL, version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2 AND status = 'WAITING_APPROVAL'")
                    .bind(step_id)
                    .bind(workflow_id)
                    .execute(&mut *transaction)
                    .await?;
            }
            transaction.commit().await?;
            return Err(PersistenceError::ApprovalConflict);
        }

        if matches!(
            workflow_status.as_str(),
            "COMPLETED" | "FAILED" | "CANCELLED"
        ) || step_status != "WAITING_APPROVAL"
        {
            transition_approval_status(
                &mut transaction,
                approval_id,
                "PENDING",
                "SUPERSEDED",
                None,
                None,
                json!({"reason":"workflow_or_step_no_longer_waiting"}),
            )
            .await?;
            transaction.commit().await?;
            return Err(PersistenceError::ApprovalConflict);
        }

        let next_status = action.status().as_str();
        let updated = sqlx::query(
            "UPDATE workflow_approvals SET status = $2, version = version + 1, updated_at = clock_timestamp(), decision_id = $3, decision_fingerprint = $4, decision_action = $5, actor_credential_id = $6, decided_at = clock_timestamp() WHERE id = $1 AND status = 'PENDING' AND version = $7",
        )
        .bind(approval_id)
        .bind(next_status)
        .bind(decision_id)
        .bind(decision_fingerprint.to_vec())
        .bind(action.as_str())
        .bind(actor_credential_id)
        .bind(expected_version)
        .execute(&mut *transaction)
        .await?;
        if updated.rows_affected() != 1 {
            return Err(PersistenceError::ApprovalConflict);
        }
        insert_approval_event(
            &mut transaction,
            approval_id,
            next_status,
            Some("PENDING"),
            next_status,
            Some(actor_credential_id),
            Some(decision_id),
            json!({"policy_id":approval.policy_id,"policy_version":approval.policy_version,"authority_generation":actor_generation}),
        )
        .await?;

        if action == super::models::ApprovalAction::Approve {
            sqlx::query("UPDATE workflow_steps SET status = 'PENDING', error_code = NULL, completed_at = NULL, version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2 AND status = 'WAITING_APPROVAL'")
                .bind(step_id)
                .bind(workflow_id)
                .execute(&mut *transaction)
                .await?;
            let sequence = next_sequence(&mut transaction, workflow_id).await?;
            insert_execution_event(
                &mut transaction,
                ExecutionEvent {
                    run_id: workflow_id,
                    step_id: Some(step_id),
                    sequence,
                    event_type: "approval.granted",
                    previous_status: Some("WAITING_APPROVAL"),
                    new_status: Some("PENDING"),
                    metadata: json!({"approval_id":approval_id,"policy_id":approval.policy_id,"policy_version":approval.policy_version}),
                },
            )
            .await?;
        } else {
            sqlx::query("UPDATE workflow_steps SET status = 'FAILED', error_code = 'approval_rejected', next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2 AND status = 'WAITING_APPROVAL'")
                .bind(step_id)
                .bind(workflow_id)
                .execute(&mut *transaction)
                .await?;
            cancel_pending_steps(&mut transaction, workflow_id, "workflow_failed").await?;
            sqlx::query("UPDATE workflow_runs SET status = 'FAILED', error_code = 'approval_rejected', version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND status IN ('PENDING', 'RUNNING')")
                .bind(workflow_id)
                .execute(&mut *transaction)
                .await?;
            let sequence = next_sequence(&mut transaction, workflow_id).await?;
            insert_execution_event(
                &mut transaction,
                ExecutionEvent {
                    run_id: workflow_id,
                    step_id: Some(step_id),
                    sequence,
                    event_type: "approval.rejected",
                    previous_status: Some("WAITING_APPROVAL"),
                    new_status: Some("FAILED"),
                    metadata: json!({"approval_id":approval_id,"policy_id":approval.policy_id,"policy_version":approval.policy_version}),
                },
            )
            .await?;
            let sequence = next_sequence(&mut transaction, workflow_id).await?;
            insert_event(
                &mut transaction,
                workflow_id,
                None,
                sequence,
                "workflow.failed",
                Some(&workflow_status),
                Some("FAILED"),
            )
            .await?;
        }

        let record = approval_record_in_transaction(&mut transaction, approval_id).await?;
        transaction.commit().await?;
        Ok(super::models::ApprovalDecisionReceipt {
            approval: record,
            duplicate: false,
        })
    }

    async fn expire_due_approvals(&self) -> Result<(), PersistenceError> {
        let mut transaction = self.pool.begin().await?;
        let due = query_as::<_, ExpiredApprovalRow>(
            "SELECT a.id, a.workflow_run_id, a.step_id, a.status, a.decision_id, a.actor_credential_id, s.status AS step_status, w.status AS workflow_status FROM workflow_runs w JOIN workflow_steps s ON s.workflow_run_id = w.id JOIN workflow_approvals a ON a.workflow_run_id = w.id AND a.step_id = s.id WHERE a.status IN ('PENDING', 'APPROVED') AND a.expires_at <= clock_timestamp() ORDER BY w.id, s.id, a.id LIMIT 100 FOR UPDATE OF w, s, a",
        )
        .fetch_all(&mut *transaction)
        .await?;
        for row in due {
            let old_status = row.status.as_str();
            sqlx::query("UPDATE workflow_approvals SET status = 'EXPIRED', version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND status = $2")
                .bind(row.id)
                .bind(old_status)
                .execute(&mut *transaction)
                .await?;
            insert_approval_event(
                &mut transaction,
                row.id,
                "EXPIRED",
                Some(old_status),
                "EXPIRED",
                row.actor_credential_id,
                row.decision_id,
                json!({"reason":"approval_ttl_elapsed"}),
            )
            .await?;
            if old_status == "PENDING"
                && row.step_status == "WAITING_APPROVAL"
                && !matches!(
                    row.workflow_status.as_str(),
                    "COMPLETED" | "FAILED" | "CANCELLED"
                )
            {
                sqlx::query("UPDATE workflow_steps SET status = 'PENDING', error_code = NULL, version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND status = 'WAITING_APPROVAL'")
                    .bind(row.step_id)
                    .execute(&mut *transaction)
                    .await?;
            }
        }
        transaction.commit().await?;
        Ok(())
    }

    pub async fn list_workflows(
        &self,
        limit: i64,
        cursor: Option<(DateTime<Utc>, Uuid)>,
        status: Option<WorkflowStatus>,
        created_after: Option<DateTime<Utc>>,
        created_before: Option<DateTime<Utc>>,
        id: Option<RunId>,
    ) -> Result<Vec<WorkflowListItem>, PersistenceError> {
        if !(1..=MAX_PAGE_SIZE).contains(&limit)
            || created_after
                .zip(created_before)
                .is_some_and(|(after, before)| after >= before)
        {
            return Err(PersistenceError::InvalidPagination);
        }
        let cursor_created_at = cursor.map(|(created_at, _)| created_at);
        let cursor_id = cursor.map(|(_, id)| id);
        let rows = query_as::<_, WorkflowListRow>(
            "SELECT w.id, w.name, w.status, started.started_at, w.created_at, w.updated_at, w.completed_at, CASE WHEN w.completed_at >= started.started_at THEN floor(extract(epoch FROM (w.completed_at - started.started_at)) * 1000)::BIGINT END AS duration_ms, w.error_code, latest.worker_id, (SELECT count(*) FROM workflow_steps AS s WHERE s.workflow_run_id = w.id) AS step_count, (SELECT count(*) FROM workflow_step_attempts AS a WHERE a.workflow_run_id = w.id) AS attempt_count, (SELECT count(*) FROM workflow_step_attempts AS a WHERE a.workflow_run_id = w.id AND a.attempt_number > 1) AS retry_count FROM workflow_runs AS w LEFT JOIN LATERAL (SELECT min(e.occurred_at) AS started_at FROM workflow_events AS e WHERE e.workflow_run_id = w.id AND e.event_type = 'workflow.started') AS started ON TRUE LEFT JOIN LATERAL (SELECT a.worker_id FROM workflow_step_attempts AS a WHERE a.workflow_run_id = w.id ORDER BY a.started_at DESC, a.id DESC LIMIT 1) AS latest ON TRUE WHERE ($1::TEXT IS NULL OR w.status = $1) AND ($2::TIMESTAMPTZ IS NULL OR w.created_at >= $2) AND ($3::TIMESTAMPTZ IS NULL OR w.created_at < $3) AND ($4::UUID IS NULL OR w.id = $4) AND ($5::TIMESTAMPTZ IS NULL OR w.created_at < $5 OR (w.created_at = $5 AND w.id < $6)) ORDER BY w.created_at DESC, w.id DESC LIMIT $7",
        )
        .bind(status.map(WorkflowStatus::as_str))
        .bind(created_after)
        .bind(created_before)
        .bind(id.map(|value| value.as_uuid()))
        .bind(cursor_created_at)
        .bind(cursor_id)
        .bind(limit + 1)
        .fetch_all(&self.pool)
        .await?;
        rows.into_iter().map(TryInto::try_into).collect()
    }

    /// Return a bounded sortable workflow page with count and rows from one
    /// repeatable-read snapshot. Sort SQL is selected only from this enum.
    pub async fn list_workflows_sorted(
        &self,
        options: WorkflowListOptions,
    ) -> Result<WorkflowListPage, PersistenceError> {
        let WorkflowListOptions {
            limit,
            offset,
            status,
            window_start,
            window_end,
            time_basis,
            sort,
        } = options;
        if !(1..=MAX_PAGE_SIZE).contains(&limit)
            || !(0..=100_000).contains(&offset)
            || window_start
                .zip(window_end)
                .is_some_and(|(after, before)| after >= before)
        {
            return Err(PersistenceError::InvalidPagination);
        }

        let mut transaction = self.pool.begin().await?;
        sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            .execute(&mut *transaction)
            .await?;

        let status_filter = status.map(WorkflowStatus::as_str);
        let window_column = match time_basis {
            WorkflowListTimeBasis::CreatedAt => "w.created_at",
            WorkflowListTimeBasis::CompletedAt => "w.completed_at",
        };
        let total_query = format!(
            "SELECT count(*) FROM workflow_runs AS w WHERE ($1::TEXT IS NULL OR w.status = $1) AND ($2::TIMESTAMPTZ IS NULL OR {window_column} >= $2) AND ($3::TIMESTAMPTZ IS NULL OR {window_column} < $3)"
        );
        let total: i64 = query_scalar(&total_query)
            .bind(status_filter)
            .bind(window_start)
            .bind(window_end)
            .fetch_one(&mut *transaction)
            .await?;

        let order_by = match sort {
            WorkflowListSort::CreatedAtDesc => "w.created_at DESC, w.id DESC",
            WorkflowListSort::CreatedAtAsc => "w.created_at ASC, w.id ASC",
            WorkflowListSort::CompletedAtDesc => "w.completed_at DESC NULLS LAST, w.id DESC",
            WorkflowListSort::CompletedAtAsc => "w.completed_at ASC NULLS LAST, w.id ASC",
        };
        let statement = format!(
            "SELECT w.id, w.name, w.status, started.started_at, w.created_at, w.updated_at, w.completed_at, CASE WHEN w.completed_at >= started.started_at THEN floor(extract(epoch FROM (w.completed_at - started.started_at)) * 1000)::BIGINT END AS duration_ms, w.error_code, latest.worker_id, (SELECT count(*) FROM workflow_steps AS s WHERE s.workflow_run_id = w.id) AS step_count, (SELECT count(*) FROM workflow_step_attempts AS a WHERE a.workflow_run_id = w.id) AS attempt_count, (SELECT count(*) FROM workflow_step_attempts AS a WHERE a.workflow_run_id = w.id AND a.attempt_number > 1) AS retry_count FROM workflow_runs AS w LEFT JOIN LATERAL (SELECT min(e.occurred_at) AS started_at FROM workflow_events AS e WHERE e.workflow_run_id = w.id AND e.event_type = 'workflow.started') AS started ON TRUE LEFT JOIN LATERAL (SELECT a.worker_id FROM workflow_step_attempts AS a WHERE a.workflow_run_id = w.id ORDER BY a.started_at DESC, a.id DESC LIMIT 1) AS latest ON TRUE WHERE ($1::TEXT IS NULL OR w.status = $1) AND ($2::TIMESTAMPTZ IS NULL OR {window_column} >= $2) AND ($3::TIMESTAMPTZ IS NULL OR {window_column} < $3) ORDER BY {order_by} LIMIT $4 OFFSET $5"
        );
        let rows = query_as::<_, WorkflowListRow>(&statement)
            .bind(status_filter)
            .bind(window_start)
            .bind(window_end)
            .bind(limit)
            .bind(offset)
            .fetch_all(&mut *transaction)
            .await?;
        transaction.commit().await?;

        Ok(WorkflowListPage {
            items: rows
                .into_iter()
                .map(TryInto::try_into)
                .collect::<Result<_, _>>()?,
            total,
            limit,
            offset,
            sort,
        })
    }

    pub async fn list_recent_failures(
        &self,
        since: DateTime<Utc>,
        as_of: DateTime<Utc>,
        limit: i64,
    ) -> Result<Vec<WorkflowListItem>, PersistenceError> {
        if !(1..=MAX_PAGE_SIZE).contains(&limit) || since >= as_of {
            return Err(PersistenceError::InvalidPagination);
        }
        let rows = query_as::<_, WorkflowListRow>(
            "SELECT w.id, w.name, w.status, started.started_at, w.created_at, w.updated_at, w.completed_at, CASE WHEN w.completed_at >= started.started_at THEN floor(extract(epoch FROM (w.completed_at - started.started_at)) * 1000)::BIGINT END AS duration_ms, w.error_code, latest.worker_id, (SELECT count(*) FROM workflow_steps AS s WHERE s.workflow_run_id = w.id) AS step_count, (SELECT count(*) FROM workflow_step_attempts AS a WHERE a.workflow_run_id = w.id) AS attempt_count, (SELECT count(*) FROM workflow_step_attempts AS a WHERE a.workflow_run_id = w.id AND a.attempt_number > 1) AS retry_count FROM workflow_runs AS w LEFT JOIN LATERAL (SELECT min(e.occurred_at) AS started_at FROM workflow_events AS e WHERE e.workflow_run_id = w.id AND e.event_type = 'workflow.started') AS started ON TRUE LEFT JOIN LATERAL (SELECT a.worker_id FROM workflow_step_attempts AS a WHERE a.workflow_run_id = w.id ORDER BY a.started_at DESC, a.id DESC LIMIT 1) AS latest ON TRUE WHERE w.status IN ('FAILED', 'NEEDS_ATTENTION') AND w.updated_at >= $1 AND w.updated_at <= $2 ORDER BY w.updated_at DESC, w.id DESC LIMIT $3",
        )
        .bind(since)
        .bind(as_of)
        .bind(limit)
        .fetch_all(&self.pool)
        .await?;
        rows.into_iter().map(TryInto::try_into).collect()
    }

    pub async fn workflow_overview(
        &self,
        window_seconds: i64,
    ) -> Result<WorkflowOverviewSummary, PersistenceError> {
        if !(1..=604_800).contains(&window_seconds) {
            return Err(PersistenceError::InvalidPagination);
        }
        let row = query_as::<_, WorkflowOverviewRow>(
            "WITH clock AS MATERIALIZED (SELECT clock_timestamp() AS as_of), bounds AS MATERIALIZED (SELECT as_of, as_of - ($1::BIGINT * INTERVAL '1 second') AS window_start FROM clock), workflow_counts AS (SELECT count(*) FILTER (WHERE w.status = 'PENDING')::BIGINT AS pending, count(*) FILTER (WHERE w.status = 'RUNNING')::BIGINT AS running, count(*) FILTER (WHERE w.status = 'NEEDS_ATTENTION')::BIGINT AS needs_attention, count(*) FILTER (WHERE w.status = 'COMPLETED')::BIGINT AS completed, count(*) FILTER (WHERE w.status = 'FAILED')::BIGINT AS failed, count(*) FILTER (WHERE w.status = 'CANCELLED')::BIGINT AS cancelled FROM workflow_runs AS w CROSS JOIN bounds AS b WHERE w.created_at >= b.window_start AND w.created_at <= b.as_of), diagnostic_counts AS (SELECT count(*)::BIGINT AS span_count, max(d.recorded_at) AS latest_recorded_at FROM workflow_diagnostic_spans AS d CROSS JOIN bounds AS b WHERE d.recorded_at >= b.window_start AND d.recorded_at <= b.as_of) SELECT b.as_of, b.window_start, wc.pending, wc.running, wc.needs_attention, wc.completed, wc.failed, wc.cancelled, dc.span_count, dc.latest_recorded_at FROM bounds AS b CROSS JOIN workflow_counts AS wc CROSS JOIN diagnostic_counts AS dc",
        )
        .bind(window_seconds)
        .fetch_one(&self.pool)
        .await?;
        Ok(row.into())
    }

    /// Build bounded real operational metrics from one PostgreSQL snapshot.
    /// The workflow state database remains authoritative; no Redis or client
    /// history is consulted for these values.
    pub async fn console_metrics(
        &self,
        window_seconds: i64,
        bucket_seconds: i64,
    ) -> Result<ConsoleMetricsSnapshot, PersistenceError> {
        if !(1..=MAX_CONSOLE_METRIC_WINDOW_SECONDS).contains(&window_seconds)
            || !(1..=window_seconds).contains(&bucket_seconds)
            || metric_bucket_count(window_seconds, bucket_seconds) > MAX_CONSOLE_METRIC_BUCKETS
        {
            return Err(PersistenceError::InvalidPagination);
        }

        let mut transaction = self.pool.begin().await?;
        sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            .execute(&mut *transaction)
            .await?;

        let core = query_as::<_, ConsoleMetricsCoreRow>(
            r#"WITH clock AS MATERIALIZED (
                   SELECT clock_timestamp() AS as_of
               ), bounds AS MATERIALIZED (
                   SELECT as_of,
                          as_of - ($1::BIGINT * INTERVAL '1 second') AS window_start
                   FROM clock
               ), created_runs AS (
                   SELECT count(*)::BIGINT AS total_runs
                   FROM workflow_runs w CROSS JOIN bounds b
                   WHERE w.created_at >= b.window_start AND w.created_at < b.as_of
               ), terminal_runs AS MATERIALIZED (
                   SELECT w.id, w.status, w.completed_at
                   FROM workflow_runs w CROSS JOIN bounds b
                   WHERE w.status IN ('COMPLETED', 'FAILED', 'CANCELLED')
                     AND w.completed_at >= b.window_start AND w.completed_at < b.as_of
               ), terminal_counts AS (
                   SELECT count(*) FILTER (WHERE status = 'COMPLETED')::BIGINT AS terminal_completed,
                          count(*) FILTER (WHERE status = 'FAILED')::BIGINT AS terminal_failed,
                          count(*) FILTER (WHERE status = 'CANCELLED')::BIGINT AS terminal_cancelled,
                          count(*)::BIGINT AS terminal_sample_count
                   FROM terminal_runs
               ), duration_observations AS MATERIALIZED (
                   SELECT r.id,
                          r.status,
                          (extract(epoch FROM (r.completed_at - started.started_at)) * 1000)::DOUBLE PRECISION AS duration_ms
                   FROM terminal_runs r
                   JOIN LATERAL (
                       SELECT min(e.occurred_at) AS started_at
                       FROM workflow_events e
                       WHERE e.workflow_run_id = r.id AND e.event_type = 'workflow.started'
                   ) started ON started.started_at IS NOT NULL
                   WHERE r.completed_at >= started.started_at
               ), latency AS (
                   SELECT count(*)::BIGINT AS latency_sample_count,
                          percentile_cont(0.50) WITHIN GROUP (ORDER BY duration_ms) AS p50_latency_ms,
                          CASE WHEN count(*) >= $2 THEN
                              percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms)
                          END AS p95_latency_ms,
                          CASE WHEN count(*) >= $3 THEN
                              percentile_cont(0.99) WITHIN GROUP (ORDER BY duration_ms)
                          END AS p99_latency_ms
                   FROM duration_observations
               ), attempts AS (
                   SELECT count(*) FILTER (WHERE a.attempt_number > 1)::BIGINT AS retry_attempt_count,
                          count(*)::BIGINT AS started_attempt_count
                   FROM workflow_step_attempts a CROSS JOIN bounds b
                   WHERE a.started_at >= b.window_start AND a.started_at < b.as_of
               ), scheduled_retries AS (
                   SELECT count(*)::BIGINT AS scheduled_retry_count
                   FROM workflow_events e CROSS JOIN bounds b
                   WHERE e.event_type = 'step.retry_scheduled'
                     AND e.occurred_at >= b.window_start AND e.occurred_at < b.as_of
               ), workers AS (
                   SELECT count(*) FILTER (
                              WHERE w.lifecycle_status IN ('REGISTERED', 'ACTIVE', 'DRAINING')
                                AND w.lease_expires_at > b.as_of
                          )::BIGINT AS registered_workers,
                          count(*) FILTER (
                              WHERE w.lifecycle_status = 'ACTIVE'
                                AND w.last_heartbeat_at IS NOT NULL
                                AND w.lease_expires_at > b.as_of
                          )::BIGINT AS healthy_workers,
                          CASE
                              WHEN count(*) FILTER (
                                  WHERE w.lifecycle_status = 'ACTIVE'
                                    AND w.last_heartbeat_at IS NOT NULL
                                    AND w.lease_expires_at > b.as_of
                              ) = count(*) FILTER (
                                  WHERE w.lifecycle_status = 'ACTIVE'
                                    AND w.last_heartbeat_at IS NOT NULL
                                    AND w.lease_expires_at > b.as_of
                                    AND w.capabilities->>'max_concurrency' ~ '^[0-9]{1,4}$'
                              )
                              THEN COALESCE(sum(CASE
                                  WHEN w.lifecycle_status = 'ACTIVE'
                                   AND w.last_heartbeat_at IS NOT NULL
                                   AND w.lease_expires_at > b.as_of
                                   AND w.capabilities->>'max_concurrency' ~ '^[0-9]{1,4}$'
                                   AND (w.capabilities->>'max_concurrency')::INTEGER BETWEEN 1 AND 1024
                                  THEN (w.capabilities->>'max_concurrency')::BIGINT
                              END), 0)::BIGINT
                          END AS capacity_slots
                   FROM worker_registrations w CROSS JOIN bounds b
               ), active_slots AS (
                   SELECT count(*)::BIGINT AS active_slots
                   FROM workflow_steps s CROSS JOIN bounds b
                   WHERE s.status = 'RUNNING' AND s.lease_expires_at > b.as_of
               ), approvals AS (
                   SELECT count(*)::BIGINT AS pending_approvals
                   FROM workflow_approvals a CROSS JOIN bounds b
                   WHERE a.status = 'PENDING' AND a.expires_at > b.as_of
               ), ready_candidates AS MATERIALIZED (
                   SELECT s.id, s.workflow_run_id, s.handler_id, s.status, s.lease_expires_at,
                          s.next_eligible_at, s.operation_key, w.policy,
                          COALESCE(
                              (
                                  SELECT rule.value->>'decision'
                                  FROM jsonb_array_elements(
                                      CASE WHEN jsonb_typeof(w.policy->'rules') = 'array'
                                          THEN w.policy->'rules' ELSE '[]'::JSONB END
                                  ) AS rule(value)
                                  WHERE rule.value->>'handler_id' = s.handler_id
                                  LIMIT 1
                              ),
                              w.policy->>'default_decision',
                              'DENY'
                          ) AS policy_decision
                   FROM workflow_steps s
                   JOIN workflow_runs w ON w.id = s.workflow_run_id
                   CROSS JOIN bounds b
                   WHERE w.status IN ('PENDING', 'RUNNING')
                     AND (
                         s.status = 'PENDING'
                         OR (s.status = 'RETRY_WAIT' AND s.next_eligible_at <= b.as_of)
                         OR (s.status = 'RUNNING' AND (s.lease_expires_at IS NULL OR s.lease_expires_at <= b.as_of))
                     )
                     AND NOT EXISTS (
                         SELECT 1
                         FROM workflow_step_dependencies dependency
                         JOIN workflow_steps prerequisite
                           ON prerequisite.workflow_run_id = dependency.workflow_run_id
                          AND prerequisite.id = dependency.depends_on_step_id
                         WHERE dependency.workflow_run_id = s.workflow_run_id
                           AND dependency.step_id = s.id
                           AND prerequisite.status <> 'COMPLETED'
                     )
                     AND NOT EXISTS (
                         SELECT 1 FROM workflow_steps active
                         WHERE active.workflow_run_id = s.workflow_run_id
                           AND active.id <> s.id
                           AND active.status = 'RUNNING'
                           AND active.lease_expires_at > b.as_of
                     )
               ), queue_counts AS (
                   SELECT count(*) FILTER (
                              WHERE candidate.policy IS NULL OR candidate.policy_decision = 'ALLOW'
                          )::BIGINT AS directly_runnable,
                          count(*) FILTER (
                              WHERE candidate.policy_decision = 'REQUIRE_APPROVAL'
                                AND EXISTS (
                                    SELECT 1 FROM workflow_approvals approval
                                    WHERE approval.step_id = candidate.id
                                      AND approval.operation_key = candidate.operation_key
                                      AND approval.policy_id = candidate.policy->>'policy_id'
                                      AND approval.policy_version::TEXT = candidate.policy->>'version'
                                      AND approval.status = 'APPROVED'
                                      AND approval.expires_at > b.as_of
                                )
                          )::BIGINT AS approval_bound_candidates
                   FROM ready_candidates candidate CROSS JOIN bounds b
               ), queue AS (
                   SELECT CASE WHEN queue_counts.approval_bound_candidates = 0
                               THEN queue_counts.directly_runnable END AS queue_depth,
                          CASE WHEN queue_counts.approval_bound_candidates = 0
                               THEN 'available' ELSE 'unavailable' END::TEXT AS queue_depth_availability
                   FROM queue_counts
               )
               SELECT b.as_of,
                      b.window_start,
                      created.total_runs,
                      terminal.terminal_completed,
                      terminal.terminal_failed,
                      terminal.terminal_cancelled,
                      terminal.terminal_sample_count,
                      CASE WHEN terminal.terminal_sample_count > 0
                          THEN (100.0 * terminal.terminal_completed / terminal.terminal_sample_count)::DOUBLE PRECISION
                      END AS success_rate,
                      latency.p50_latency_ms,
                      latency.p95_latency_ms,
                      latency.p99_latency_ms,
                      latency.latency_sample_count,
                      attempts.retry_attempt_count,
                      attempts.started_attempt_count,
                      retries.scheduled_retry_count,
                      CASE WHEN attempts.started_attempt_count > 0
                          THEN (100.0 * attempts.retry_attempt_count / attempts.started_attempt_count)::DOUBLE PRECISION
                      END AS retry_rate,
                      workers.registered_workers,
                      workers.healthy_workers,
                      active_slots.active_slots,
                      workers.capacity_slots,
                      approvals.pending_approvals,
                      queue.queue_depth,
                      queue.queue_depth_availability
               FROM bounds b
               CROSS JOIN created_runs created
               CROSS JOIN terminal_counts terminal
               CROSS JOIN latency
               CROSS JOIN attempts
               CROSS JOIN scheduled_retries retries
               CROSS JOIN workers
               CROSS JOIN active_slots
               CROSS JOIN approvals
               CROSS JOIN queue"#,
        )
        .bind(window_seconds)
        .bind(P95_MINIMUM_SAMPLES)
        .bind(P99_MINIMUM_SAMPLES)
        .fetch_one(&mut *transaction)
        .await?;

        let categories = query_as::<_, ConsoleFailureCategoryRow>(
            r#"WITH bounds AS MATERIALIZED (
                   SELECT $1::TIMESTAMPTZ AS as_of,
                          $1::TIMESTAMPTZ - ($2::BIGINT * INTERVAL '1 second') AS window_start
               ), failed_runs AS MATERIALIZED (
                   SELECT w.id
                   FROM workflow_runs w CROSS JOIN bounds b
                   WHERE w.status = 'FAILED'
                     AND w.completed_at >= b.window_start AND w.completed_at < b.as_of
               ), latest_attempt AS (
                   SELECT DISTINCT ON (a.workflow_run_id)
                          a.workflow_run_id, a.id AS attempt_id, a.error_code, a.retry_decision
                   FROM workflow_step_attempts a
                   JOIN failed_runs failed ON failed.id = a.workflow_run_id
                   WHERE a.status IN ('FAILED', 'TIMED_OUT', 'AMBIGUOUS')
                   ORDER BY a.workflow_run_id, a.completed_at DESC, a.started_at DESC, a.id DESC
               ), latest_diagnostic AS (
                   SELECT DISTINCT ON (d.workflow_run_id)
                          d.workflow_run_id, d.error_category
                   FROM workflow_diagnostic_spans d
                   JOIN latest_attempt attempt ON attempt.attempt_id = d.attempt_id
                   WHERE d.status = 'error' AND d.error_category IS NOT NULL
                   ORDER BY d.workflow_run_id, d.recorded_at DESC, d.event_id DESC
               ), classified AS (
                   SELECT failed.id,
                          CASE
                              WHEN attempt.retry_decision = 'EXHAUSTED' OR attempt.error_code = 'retry_exhausted'
                                  THEN 'retry_exhaustion'
                              WHEN diagnostic.error_category IN ('timeout', 'retrieval_timeout')
                                   OR attempt.error_code = 'handler_timeout'
                                  THEN 'timeout'
                              WHEN diagnostic.error_category = 'tool_failure'
                                  THEN 'tool_failure'
                              WHEN diagnostic.error_category = 'model_failure'
                                  THEN 'model_failure'
                              WHEN diagnostic.error_category IN ('retrieval_failure', 'citation_validation_failed')
                                   OR attempt.error_code = 'citation_validation_failed'
                                  THEN 'retrieval_failure'
                              WHEN diagnostic.error_category = 'worker_failure'
                                   OR attempt.error_code IN ('step_lease_expired', 'worker_unavailable')
                                  THEN 'worker_failure'
                              ELSE 'unknown_unclassified'
                          END AS category,
                          diagnostic.error_category IS NOT NULL AS diagnostic_evidence_used
                   FROM failed_runs failed
                   LEFT JOIN latest_attempt attempt ON attempt.workflow_run_id = failed.id
                   LEFT JOIN latest_diagnostic diagnostic ON diagnostic.workflow_run_id = failed.id
               ), labels(category) AS (
                   VALUES ('timeout'), ('tool_failure'), ('model_failure'), ('retrieval_failure'),
                          ('worker_failure'), ('retry_exhaustion'), ('unknown_unclassified')
               )
               SELECT labels.category,
                      count(classified.id)::BIGINT AS count,
                      COALESCE(bool_or(classified.diagnostic_evidence_used)
                          FILTER (WHERE classified.id IS NOT NULL), FALSE) AS diagnostic_evidence_used
               FROM labels
               LEFT JOIN classified ON classified.category = labels.category
               GROUP BY labels.category
               ORDER BY CASE labels.category
                   WHEN 'timeout' THEN 1 WHEN 'tool_failure' THEN 2 WHEN 'model_failure' THEN 3
                   WHEN 'retrieval_failure' THEN 4 WHEN 'worker_failure' THEN 5
                   WHEN 'retry_exhaustion' THEN 6 ELSE 7 END"#,
        )
        .bind(core.as_of)
        .bind(window_seconds)
        .fetch_all(&mut *transaction)
        .await?;

        let activity = query_as::<_, ConsoleActivityBucket>(
            r#"WITH bounds AS MATERIALIZED (
                   SELECT $1::TIMESTAMPTZ AS as_of,
                          $2::TIMESTAMPTZ AS window_start,
                          $3::BIGINT AS bucket_seconds,
                          $4::BIGINT AS bucket_count
               ), buckets AS (
                   SELECT b.window_start + (n * b.bucket_seconds) * INTERVAL '1 second' AS bucket_start,
                          LEAST(b.as_of, b.window_start + ((n + 1) * b.bucket_seconds) * INTERVAL '1 second') AS bucket_end
                   FROM bounds b
                   CROSS JOIN LATERAL generate_series(0::BIGINT, b.bucket_count - 1) AS series(n)
               )
               SELECT buckets.bucket_start,
                      count(w.id)::BIGINT AS sample_count,
                      count(w.id) FILTER (WHERE w.status = 'COMPLETED')::BIGINT AS completed,
                      count(w.id) FILTER (WHERE w.status = 'FAILED')::BIGINT AS failed,
                      count(w.id) FILTER (WHERE w.status = 'CANCELLED')::BIGINT AS cancelled
               FROM buckets
               LEFT JOIN workflow_runs w
                 ON w.completed_at >= buckets.bucket_start
                AND w.completed_at < buckets.bucket_end
                AND w.status IN ('COMPLETED', 'FAILED', 'CANCELLED')
               GROUP BY buckets.bucket_start
               ORDER BY buckets.bucket_start"#,
        )
        .bind(core.as_of)
        .bind(core.window_start)
        .bind(bucket_seconds)
        .bind(metric_bucket_count(window_seconds, bucket_seconds))
        .fetch_all(&mut *transaction)
        .await?;

        let latency_series = query_as::<_, ConsoleLatencyBucket>(
            r#"WITH bounds AS MATERIALIZED (
                   SELECT $1::TIMESTAMPTZ AS as_of,
                          $2::TIMESTAMPTZ AS window_start,
                          $3::BIGINT AS bucket_seconds,
                          $4::BIGINT AS bucket_count
               ), buckets AS (
                   SELECT n AS bucket_number,
                          b.window_start + (n * b.bucket_seconds) * INTERVAL '1 second' AS bucket_start,
                          LEAST(b.as_of, b.window_start + ((n + 1) * b.bucket_seconds) * INTERVAL '1 second') AS bucket_end
                   FROM bounds b
                   CROSS JOIN LATERAL generate_series(0::BIGINT, b.bucket_count - 1) AS series(n)
               ), durations AS MATERIALIZED (
                   SELECT r.completed_at,
                          (extract(epoch FROM (r.completed_at - started.started_at)) * 1000)::DOUBLE PRECISION AS duration_ms
                   FROM workflow_runs r
                   CROSS JOIN bounds b
                   JOIN LATERAL (
                       SELECT min(e.occurred_at) AS started_at
                       FROM workflow_events e
                       WHERE e.workflow_run_id = r.id AND e.event_type = 'workflow.started'
                   ) started ON started.started_at IS NOT NULL
                   WHERE r.status IN ('COMPLETED', 'FAILED', 'CANCELLED')
                     AND r.completed_at >= b.window_start AND r.completed_at < b.as_of
                     AND r.completed_at >= started.started_at
               ), grouped AS (
                   SELECT floor(extract(epoch FROM (durations.completed_at - b.window_start)) / b.bucket_seconds)::BIGINT AS bucket_number,
                          count(*)::BIGINT AS sample_count,
                          percentile_cont(0.50) WITHIN GROUP (ORDER BY durations.duration_ms) AS p50_latency_ms,
                          CASE WHEN count(*) >= $5 THEN percentile_cont(0.95) WITHIN GROUP (ORDER BY durations.duration_ms) END AS p95_latency_ms,
                          CASE WHEN count(*) >= $6 THEN percentile_cont(0.99) WITHIN GROUP (ORDER BY durations.duration_ms) END AS p99_latency_ms
                   FROM durations CROSS JOIN bounds b
                   GROUP BY floor(extract(epoch FROM (durations.completed_at - b.window_start)) / b.bucket_seconds)::BIGINT
               )
               SELECT buckets.bucket_start,
                      COALESCE(grouped.sample_count, 0)::BIGINT AS sample_count,
                      CASE WHEN grouped.sample_count >= 1 THEN grouped.p50_latency_ms END AS p50_latency_ms,
                      CASE WHEN grouped.sample_count >= $5 THEN grouped.p95_latency_ms END AS p95_latency_ms,
                      CASE WHEN grouped.sample_count >= $6 THEN grouped.p99_latency_ms END AS p99_latency_ms
               FROM buckets
               LEFT JOIN grouped ON grouped.bucket_number = buckets.bucket_number
               ORDER BY buckets.bucket_start"#,
        )
        .bind(core.as_of)
        .bind(core.window_start)
        .bind(bucket_seconds)
        .bind(metric_bucket_count(window_seconds, bucket_seconds))
        .bind(P95_MINIMUM_SAMPLES)
        .bind(P99_MINIMUM_SAMPLES)
        .fetch_all(&mut *transaction)
        .await?;

        let run_creation_series = query_as::<_, ConsoleCountBucket>(
            r#"WITH bounds AS MATERIALIZED (
                   SELECT $1::TIMESTAMPTZ AS as_of,
                          $2::TIMESTAMPTZ AS window_start,
                          $3::BIGINT AS bucket_seconds,
                          $4::BIGINT AS bucket_count
               ), buckets AS (
                   SELECT b.window_start + (n * b.bucket_seconds) * INTERVAL '1 second' AS bucket_start,
                          LEAST(b.as_of, b.window_start + ((n + 1) * b.bucket_seconds) * INTERVAL '1 second') AS bucket_end
                   FROM bounds b
                   CROSS JOIN LATERAL generate_series(0::BIGINT, b.bucket_count - 1) AS series(n)
               )
               SELECT buckets.bucket_start,
                      count(w.id)::BIGINT AS count,
                      count(w.id)::BIGINT AS sample_count
               FROM buckets
               LEFT JOIN workflow_runs w
                 ON w.created_at >= buckets.bucket_start AND w.created_at < buckets.bucket_end
               GROUP BY buckets.bucket_start
               ORDER BY buckets.bucket_start"#,
        )
        .bind(core.as_of)
        .bind(core.window_start)
        .bind(bucket_seconds)
        .bind(metric_bucket_count(window_seconds, bucket_seconds))
        .fetch_all(&mut *transaction)
        .await?;

        let retry_series = query_as::<_, ConsoleRetryBucket>(
            r#"WITH bounds AS MATERIALIZED (
                   SELECT $1::TIMESTAMPTZ AS as_of,
                          $2::TIMESTAMPTZ AS window_start,
                          $3::BIGINT AS bucket_seconds,
                          $4::BIGINT AS bucket_count
               ), buckets AS (
                   SELECT b.window_start + (n * b.bucket_seconds) * INTERVAL '1 second' AS bucket_start,
                          LEAST(b.as_of, b.window_start + ((n + 1) * b.bucket_seconds) * INTERVAL '1 second') AS bucket_end
                   FROM bounds b
                   CROSS JOIN LATERAL generate_series(0::BIGINT, b.bucket_count - 1) AS series(n)
               )
               SELECT buckets.bucket_start,
                      count(a.id) FILTER (WHERE a.attempt_number > 1)::BIGINT AS retry_attempt_count,
                      count(a.id)::BIGINT AS started_attempt_count,
                      CASE WHEN count(a.id) > 0
                          THEN (100.0 * count(a.id) FILTER (WHERE a.attempt_number > 1) / count(a.id))::DOUBLE PRECISION
                      END AS retry_rate
               FROM buckets
               LEFT JOIN workflow_step_attempts a
                 ON a.started_at >= buckets.bucket_start AND a.started_at < buckets.bucket_end
               GROUP BY buckets.bucket_start
               ORDER BY buckets.bucket_start"#,
        )
        .bind(core.as_of)
        .bind(core.window_start)
        .bind(bucket_seconds)
        .bind(metric_bucket_count(window_seconds, bucket_seconds))
        .fetch_all(&mut *transaction)
        .await?;

        let pending_approval_series = query_as::<_, ConsoleCountBucket>(
            r#"WITH bounds AS MATERIALIZED (
                   SELECT $1::TIMESTAMPTZ AS as_of,
                          $2::TIMESTAMPTZ AS window_start,
                          $3::BIGINT AS bucket_seconds,
                          $4::BIGINT AS bucket_count
               ), buckets AS (
                   SELECT b.window_start + (n * b.bucket_seconds) * INTERVAL '1 second' AS bucket_start
                   FROM bounds b
                   CROSS JOIN LATERAL generate_series(0::BIGINT, b.bucket_count - 1) AS series(n)
               )
               SELECT buckets.bucket_start,
                      count(approval.id) FILTER (
                          WHERE approval.created_at <= buckets.bucket_start
                            AND approval.expires_at > buckets.bucket_start
                            AND NOT EXISTS (
                                SELECT 1 FROM workflow_approval_events event
                                WHERE event.approval_id = approval.id
                                  AND event.to_status <> 'PENDING'
                                  AND event.occurred_at <= buckets.bucket_start
                            )
                      )::BIGINT AS count,
                      1::BIGINT AS sample_count
               FROM buckets
               CROSS JOIN bounds
               LEFT JOIN workflow_approvals approval
                 ON approval.created_at <= buckets.bucket_start
                AND approval.expires_at > buckets.bucket_start
                -- M7 approval TTL is bounded at 24 hours, so older requests cannot be pending.
                AND approval.created_at >= buckets.bucket_start - INTERVAL '24 hours'
               GROUP BY buckets.bucket_start
               ORDER BY buckets.bucket_start"#,
        )
        .bind(core.as_of)
        .bind(core.window_start)
        .bind(bucket_seconds)
        .bind(metric_bucket_count(window_seconds, bucket_seconds))
        .fetch_all(&mut *transaction)
        .await?;

        transaction.commit().await?;

        Ok(ConsoleMetricsSnapshot {
            as_of: core.as_of,
            window_start: core.window_start,
            window_seconds,
            bucket_seconds,
            total_runs: core.total_runs,
            terminal_completed: core.terminal_completed,
            terminal_failed: core.terminal_failed,
            terminal_cancelled: core.terminal_cancelled,
            terminal_sample_count: core.terminal_sample_count,
            success_rate: core.success_rate,
            p50_latency_ms: core.p50_latency_ms,
            p95_latency_ms: core.p95_latency_ms,
            p99_latency_ms: core.p99_latency_ms,
            latency_sample_count: core.latency_sample_count,
            p95_latency_sample_count: core.latency_sample_count,
            p99_latency_sample_count: core.latency_sample_count,
            retry_attempt_count: core.retry_attempt_count,
            started_attempt_count: core.started_attempt_count,
            scheduled_retry_count: core.scheduled_retry_count,
            retry_rate: core.retry_rate,
            registered_workers: core.registered_workers,
            healthy_workers: core.healthy_workers,
            active_slots: core.active_slots,
            capacity_slots: core.capacity_slots,
            pending_approvals: core.pending_approvals,
            queue_depth: core.queue_depth,
            queue_depth_availability: core.queue_depth_availability,
            failure_categories: categories
                .into_iter()
                .map(|row| ConsoleFailureCategory {
                    category: row.category,
                    count: row.count,
                    diagnostic_evidence_used: row.diagnostic_evidence_used,
                })
                .collect(),
            activity,
            latency_series,
            run_creation_series,
            retry_series,
            pending_approval_series,
            worker_utilization_availability: "unavailable".to_owned(),
            queue_history_availability: "unavailable".to_owned(),
        })
    }

    /// Return a bounded evidence-only attention feed. Every row links to a
    /// persisted object or a server-side filter; no payload or raw diagnostic
    /// text is selected.
    pub async fn console_attention(
        &self,
        limit: i64,
        window_seconds: i64,
    ) -> Result<super::models::ConsoleAttentionSnapshot, PersistenceError> {
        if !(1..=100).contains(&limit)
            || !(1..=MAX_CONSOLE_METRIC_WINDOW_SECONDS).contains(&window_seconds)
        {
            return Err(PersistenceError::InvalidPagination);
        }

        let mut transaction = self.pool.begin().await?;
        sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            .execute(&mut *transaction)
            .await?;
        let (as_of, window_start): (DateTime<Utc>, DateTime<Utc>) = query_as(
            "WITH clock AS MATERIALIZED (SELECT clock_timestamp() AS as_of) SELECT as_of, as_of - ($1::BIGINT * INTERVAL '1 second') AS window_start FROM clock",
        )
        .bind(window_seconds)
        .fetch_one(&mut *transaction)
        .await?;

        let mut items = query_as::<_, ConsoleAttentionItem>(
            r#"WITH bounds AS MATERIALIZED (
                   SELECT $1::TIMESTAMPTZ AS as_of,
                          $2::TIMESTAMPTZ AS window_start
               ), failed_workflows AS (
                   SELECT 'failed_workflow'::TEXT AS category,
                          'Workflow failed'::TEXT AS title,
                          w.name AS subtitle,
                          'danger'::TEXT AS severity,
                          'workflow_run'::TEXT AS evidence_kind,
                          w.id::TEXT AS evidence_id,
                          w.id AS workflow_id,
                          NULL::UUID AS step_id,
                          NULL::UUID AS worker_id,
                          w.completed_at AS observed_at,
                          1::BIGINT AS count,
                          'workflow'::TEXT AS link_kind
                   FROM workflow_runs w CROSS JOIN bounds b
                   WHERE w.status = 'FAILED'
                     AND w.completed_at >= b.window_start AND w.completed_at < b.as_of
                   ORDER BY w.completed_at DESC, w.id DESC
                   LIMIT $3
               ), needs_attention_workflows AS (
                   SELECT 'workflow_needs_attention'::TEXT AS category,
                          'Workflow needs attention'::TEXT AS title,
                          w.name AS subtitle,
                          'warning'::TEXT AS severity,
                          'workflow_run'::TEXT AS evidence_kind,
                          w.id::TEXT AS evidence_id,
                          w.id AS workflow_id,
                          NULL::UUID AS step_id,
                          NULL::UUID AS worker_id,
                          w.updated_at AS observed_at,
                          1::BIGINT AS count,
                          'workflow'::TEXT AS link_kind
                   FROM workflow_runs w CROSS JOIN bounds b
                   WHERE w.status = 'NEEDS_ATTENTION'
                     AND w.updated_at < b.as_of
                   ORDER BY w.updated_at DESC, w.id DESC
                   LIMIT $3
               ), pending_approvals AS (
                   SELECT 'pending_approvals'::TEXT AS category,
                          'Pending approvals'::TEXT AS title,
                          'Awaiting authenticated operator decision'::TEXT AS subtitle,
                          'warning'::TEXT AS severity,
                          'approval_queue'::TEXT AS evidence_kind,
                          'pending-approvals'::TEXT AS evidence_id,
                          NULL::UUID AS workflow_id,
                          NULL::UUID AS step_id,
                          NULL::UUID AS worker_id,
                          b.as_of AS observed_at,
                          count(a.id)::BIGINT AS count,
                          'approvals'::TEXT AS link_kind
                   FROM workflow_approvals a CROSS JOIN bounds b
                   WHERE a.status = 'PENDING' AND a.expires_at > b.as_of
                   GROUP BY b.as_of
                   HAVING count(a.id) > 0
               ), ambiguous_operations AS (
                   SELECT 'ambiguous_external_effect'::TEXT AS category,
                          'Ambiguous external effect'::TEXT AS title,
                          w.name || ' · ' || s.name AS subtitle,
                          'danger'::TEXT AS severity,
                          'external_operation'::TEXT AS evidence_kind,
                          s.id::TEXT AS evidence_id,
                          w.id AS workflow_id,
                          s.id AS step_id,
                          NULL::UUID AS worker_id,
                          operation.updated_at AS observed_at,
                          1::BIGINT AS count,
                          'workflow'::TEXT AS link_kind
                   FROM workflow_external_operations operation
                   JOIN workflow_runs w ON w.id = operation.workflow_run_id
                   JOIN workflow_steps s ON s.id = operation.step_id
                   WHERE operation.status = 'UNKNOWN'
                   ORDER BY operation.updated_at DESC, operation.step_id
                   LIMIT $3
               ), expired_step_leases AS (
                   SELECT 'expired_step_lease'::TEXT AS category,
                          'Step lease expired'::TEXT AS title,
                          w.name || ' · ' || s.name AS subtitle,
                          'warning'::TEXT AS severity,
                          'workflow_step'::TEXT AS evidence_kind,
                          s.id::TEXT AS evidence_id,
                          w.id AS workflow_id,
                          s.id AS step_id,
                          s.lease_owner AS worker_id,
                          s.lease_expires_at AS observed_at,
                          1::BIGINT AS count,
                          'workflow'::TEXT AS link_kind
                   FROM workflow_steps s
                   JOIN workflow_runs w ON w.id = s.workflow_run_id
                   CROSS JOIN bounds b
                   WHERE s.status = 'RUNNING'
                     AND s.lease_expires_at <= b.as_of
                     AND w.status IN ('PENDING', 'RUNNING')
                   ORDER BY s.lease_expires_at, s.id
                   LIMIT $3
               ), expired_workers AS (
                   SELECT 'worker_disconnected'::TEXT AS category,
                          'Worker lease expired'::TEXT AS title,
                          w.worker_id::TEXT AS subtitle,
                          'warning'::TEXT AS severity,
                          'worker_registration'::TEXT AS evidence_kind,
                          w.worker_id::TEXT AS evidence_id,
                          NULL::UUID AS workflow_id,
                          NULL::UUID AS step_id,
                          w.worker_id AS worker_id,
                          COALESCE(w.lease_expires_at, w.last_heartbeat_at, w.registered_at) AS observed_at,
                          1::BIGINT AS count,
                          'worker'::TEXT AS link_kind
                   FROM worker_registrations w CROSS JOIN bounds b
                   WHERE (w.lifecycle_status = 'EXPIRED'
                      OR (w.lifecycle_status IN ('REGISTERED', 'ACTIVE', 'DRAINING')
                          AND w.lease_expires_at <= b.as_of))
                     AND COALESCE(w.lease_expires_at, w.last_heartbeat_at, w.registered_at) >= b.window_start
                   ORDER BY COALESCE(w.lease_expires_at, w.last_heartbeat_at, w.registered_at) DESC, w.worker_id
                   LIMIT $3
               ), exhausted_retries AS (
                   SELECT 'retry_exhausted'::TEXT AS category,
                          'Retry attempts exhausted'::TEXT AS title,
                          w.name || ' · ' || s.name AS subtitle,
                          'warning'::TEXT AS severity,
                          'workflow_attempt'::TEXT AS evidence_kind,
                          a.id::TEXT AS evidence_id,
                          w.id AS workflow_id,
                          s.id AS step_id,
                          a.worker_id AS worker_id,
                          a.completed_at AS observed_at,
                          1::BIGINT AS count,
                          'workflow'::TEXT AS link_kind
                   FROM workflow_step_attempts a
                   JOIN workflow_runs w ON w.id = a.workflow_run_id
                   JOIN workflow_steps s ON s.id = a.step_id
                   CROSS JOIN bounds b
                   WHERE a.retry_decision = 'EXHAUSTED'
                     AND a.completed_at >= b.window_start AND a.completed_at < b.as_of
                   ORDER BY a.completed_at DESC, a.id DESC
                   LIMIT $3
               ), recovery_events AS (
                   SELECT 'worker_recovery'::TEXT AS category,
                          'Expired attempt recovered'::TEXT AS title,
                          w.name || COALESCE(' · ' || s.name, '') AS subtitle,
                          'info'::TEXT AS severity,
                          'workflow_event'::TEXT AS evidence_kind,
                          e.id::TEXT AS evidence_id,
                          w.id AS workflow_id,
                          e.workflow_step_id AS step_id,
                          NULL::UUID AS worker_id,
                          e.occurred_at AS observed_at,
                          1::BIGINT AS count,
                          'workflow'::TEXT AS link_kind
                   FROM workflow_events e
                   JOIN workflow_runs w ON w.id = e.workflow_run_id
                   LEFT JOIN workflow_steps s ON s.id = e.workflow_step_id
                   CROSS JOIN bounds b
                   WHERE e.event_type = 'step.attempt_abandoned'
                     AND e.occurred_at >= b.window_start AND e.occurred_at < b.as_of
                   ORDER BY e.occurred_at DESC, e.id DESC
                   LIMIT $3
               ), items AS (
                   SELECT * FROM failed_workflows
                   UNION ALL SELECT * FROM needs_attention_workflows
                   UNION ALL SELECT * FROM pending_approvals
                   UNION ALL SELECT * FROM ambiguous_operations
                   UNION ALL SELECT * FROM expired_step_leases
                   UNION ALL SELECT * FROM expired_workers
                   UNION ALL SELECT * FROM exhausted_retries
                   UNION ALL SELECT * FROM recovery_events
               )
               SELECT item.category, item.title,
                      CASE WHEN item.category = 'worker_recovery' AND related_run.name IS NOT NULL
                           THEN related_run.name || COALESCE(' · ' || related_step.name, '')
                           WHEN item.category = 'worker_disconnected' AND current_step.run_name IS NOT NULL
                           THEN current_step.run_name || ' · ' || current_step.step_name
                           ELSE item.subtitle END AS subtitle,
                      item.severity, item.evidence_kind, item.evidence_id,
                      COALESCE(item.workflow_id, current_step.workflow_id) AS workflow_id,
                      COALESCE(item.step_id, current_step.step_id) AS step_id,
                      COALESCE(item.worker_id, previous_attempt.worker_id, current_step.worker_id) AS worker_id,
                      item.observed_at, item.count, item.link_kind,
                      CASE
                          WHEN item.category = 'worker_recovery'
                               AND (replacement_attempt.id IS NOT NULL
                                    OR related_run.status IN ('COMPLETED', 'FAILED', 'CANCELLED')) THEN 'resolved'
                          WHEN item.category = 'worker_disconnected'
                               AND current_step.step_id IS NULL THEN 'resolved'
                          ELSE 'active'
                      END AS state,
                      CASE
                          WHEN item.category = 'worker_recovery'
                               AND (replacement_attempt.id IS NOT NULL
                                    OR related_run.status IN ('COMPLETED', 'FAILED', 'CANCELLED'))
                              THEN COALESCE(replacement_attempt.started_at, related_run.updated_at)
                          WHEN item.category = 'worker_disconnected'
                               AND current_step.step_id IS NULL THEN item.observed_at
                          ELSE NULL
                      END AS resolved_at,
                      CASE
                          WHEN item.category = 'worker_recovery' AND replacement_attempt.id IS NOT NULL
                              THEN 'A replacement attempt was recorded.'
                          WHEN item.category = 'worker_recovery' AND related_run.status IN ('COMPLETED', 'FAILED', 'CANCELLED')
                              THEN 'The workflow reached a terminal state.'
                          WHEN item.category = 'worker_recovery'
                              THEN 'No replacement attempt has been recorded.'
                          WHEN item.category = 'worker_disconnected' AND current_step.step_id IS NULL
                              THEN 'No active workflow step remains assigned to this worker.'
                          WHEN item.category = 'worker_disconnected'
                              THEN 'An active workflow step remains assigned to this worker.'
                          ELSE NULL
                      END AS resolution_reason,
                      COALESCE(related_run.name, current_step.run_name) AS run_name,
                      replacement_attempt.worker_id AS recovery_worker_id
               FROM items item
               LEFT JOIN workflow_runs related_run ON related_run.id = item.workflow_id
               LEFT JOIN workflow_steps related_step ON related_step.id = item.step_id
               LEFT JOIN workflow_events recovery_event
                 ON item.category = 'worker_recovery'
                AND recovery_event.id::TEXT = item.evidence_id
               LEFT JOIN LATERAL (
                   SELECT attempt.id, attempt.workflow_run_id, attempt.step_id,
                          attempt.attempt_number, attempt.worker_id, attempt.completed_at
                   FROM workflow_step_attempts attempt
                   WHERE attempt.id::TEXT = recovery_event.metadata ->> 'attempt_id'
                     AND attempt.workflow_run_id = item.workflow_id
                     AND attempt.step_id = item.step_id
                   LIMIT 1
               ) previous_attempt ON TRUE
               LEFT JOIN LATERAL (
                   SELECT attempt.id, attempt.worker_id, attempt.started_at
                   FROM workflow_step_attempts attempt
                   WHERE attempt.workflow_run_id = previous_attempt.workflow_run_id
                     AND attempt.step_id = previous_attempt.step_id
                     AND attempt.attempt_number > previous_attempt.attempt_number
                   ORDER BY attempt.attempt_number
                   LIMIT 1
               ) replacement_attempt ON TRUE
               LEFT JOIN LATERAL (
                   SELECT step.id AS step_id, step.workflow_run_id AS workflow_id,
                          step.lease_owner AS worker_id, run.name AS run_name, step.name AS step_name
                   FROM workflow_steps step
                   JOIN workflow_runs run ON run.id = step.workflow_run_id
                   WHERE item.category = 'worker_disconnected'
                     AND step.lease_owner = item.worker_id
                     AND step.status = 'RUNNING'
                     AND run.status IN ('PENDING', 'RUNNING')
                   ORDER BY step.lease_expires_at, step.id
                   LIMIT 1
               ) current_step ON TRUE
               ORDER BY observed_at DESC, category, evidence_id
               LIMIT $3"#,
        )
        .bind(as_of)
        .bind(window_start)
        .bind(limit + 1)
        .fetch_all(&mut *transaction)
        .await?;
        transaction.commit().await?;

        let has_more = items.len() > limit as usize;
        items.truncate(limit as usize);

        Ok(super::models::ConsoleAttentionSnapshot {
            as_of,
            window_start,
            window_seconds,
            items,
            has_more,
        })
    }

    pub async fn list_console_evaluation_activity(
        &self,
        limit: i64,
        cursor: Option<(DateTime<Utc>, Uuid)>,
        operation: Option<&str>,
        status: Option<&str>,
        fault_injected: Option<bool>,
    ) -> Result<Vec<ConsoleEvaluationActivity>, PersistenceError> {
        if !(1..=MAX_PAGE_SIZE).contains(&limit)
            || operation.is_some_and(|value| !matches!(value, "retrieval" | "evaluation"))
            || status.is_some_and(|value| !matches!(value, "ok" | "error" | "cancelled"))
        {
            return Err(PersistenceError::InvalidPagination);
        }
        let cursor_recorded_at = cursor.map(|(recorded_at, _)| recorded_at);
        let cursor_event_id = cursor.map(|(_, id)| id);
        sqlx::query_as::<_, ConsoleEvaluationActivity>(
            "SELECT event_id, workflow_run_id AS workflow_id, step_id, attempt_id, worker_id, registration_generation, fencing_token, trace_id, span_id, parent_span_id, recorded_at, operation, target, status, error_category, fault_injected, result_count, top_k, dropped_count, capture_complete FROM workflow_diagnostic_spans WHERE operation IN ('retrieval', 'evaluation') AND ($1::TEXT IS NULL OR operation = $1) AND ($2::TEXT IS NULL OR status = $2) AND ($3::BOOLEAN IS NULL OR fault_injected = $3) AND ($4::TIMESTAMPTZ IS NULL OR recorded_at < $4 OR (recorded_at = $4 AND event_id < $5)) ORDER BY recorded_at DESC, event_id DESC LIMIT $6",
        )
        .bind(operation)
        .bind(status)
        .bind(fault_injected)
        .bind(cursor_recorded_at)
        .bind(cursor_event_id)
        .bind(limit + 1)
        .fetch_all(&self.pool)
        .await
        .map_err(Into::into)
    }

    pub async fn list_steps(
        &self,
        run_id: RunId,
        limit: i64,
        offset: i64,
    ) -> Result<Vec<StepRecord>, PersistenceError> {
        validate_page(limit, offset)?;
        let rows = query_as::<_, StepRow>(
            "SELECT id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version, retry_policy, next_eligible_at, operation_key FROM workflow_steps WHERE workflow_run_id = $1 ORDER BY ordinal LIMIT $2 OFFSET $3",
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

    pub async fn latest_event(
        &self,
        run_id: RunId,
    ) -> Result<Option<WorkflowEvent>, PersistenceError> {
        let row = query_as::<_, EventRow>(
            "SELECT id, workflow_run_id, workflow_step_id, sequence, event_type, previous_status, new_status, occurred_at, metadata FROM workflow_events WHERE workflow_run_id = $1 ORDER BY sequence DESC LIMIT 1",
        )
        .bind(run_id.as_uuid())
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(Into::into))
    }

    pub async fn record_diagnostic_spans(
        &self,
        worker_id: WorkerId,
        authentication_fingerprint: [u8; 32],
        batch: DiagnosticSpanBatch,
    ) -> Result<usize, PersistenceError> {
        batch
            .validate()
            .map_err(|_| PersistenceError::InvalidDiagnostic)?;
        let generation = i64::try_from(batch.registration_generation)
            .map_err(|_| PersistenceError::InvalidDiagnostic)?;
        let mut transaction = self.pool.begin().await?;
        lock_remote_registration(
            &mut transaction,
            worker_id,
            generation,
            &authentication_fingerprint,
        )
        .await?;

        let mut accepted = 0;
        for span in &batch.spans {
            let span_generation = i64::try_from(span.registration_generation)
                .map_err(|_| PersistenceError::InvalidDiagnostic)?;
            let fencing_token = span.fencing_token;
            let operation_matches: bool = query_scalar(
                "SELECT EXISTS (SELECT 1 FROM workflow_steps WHERE id = $1 AND workflow_run_id = $2 AND operation_key = $3)",
            )
            .bind(span.step_id.as_uuid())
            .bind(span.workflow_id.as_uuid())
            .bind(span.operation_id)
            .fetch_one(&mut *transaction)
            .await?;
            if !operation_matches {
                return Err(PersistenceError::InvalidDiagnostic);
            }
            let attempt_matches: bool = query_scalar(
                "SELECT EXISTS (SELECT 1 FROM workflow_step_attempts WHERE id = $1 AND workflow_run_id = $2 AND step_id = $3 AND worker_id = $4 AND fencing_token = $5 AND worker_registration_generation = $6)",
            )
            .bind(span.attempt_id)
            .bind(span.workflow_id.as_uuid())
            .bind(span.step_id.as_uuid())
            .bind(worker_id.as_uuid())
            .bind(fencing_token)
            .bind(span_generation)
            .fetch_one(&mut *transaction)
            .await?;
            if !attempt_matches {
                return Err(PersistenceError::InvalidDiagnostic);
            }
            let safe_target = sanitize_diagnostic_label(span.target.as_deref());
            let safe_error_category = sanitize_diagnostic_label(span.error_category.as_deref());
            let mut persisted_span = span.clone();
            persisted_span.target = safe_target.map(str::to_owned);
            persisted_span.error_category = safe_error_category.map(str::to_owned);
            let payload =
                serde_json::to_vec(&(batch.dropped_count, batch.capture_complete, &persisted_span))
                    .map_err(|_| PersistenceError::InvalidDiagnostic)?;
            let fingerprint: [u8; 32] = Sha256::digest(payload).into();
            let operation_fingerprint: [u8; 32] =
                Sha256::digest(span.operation_id.as_bytes()).into();
            let result = sqlx::query(
                "INSERT INTO workflow_diagnostic_spans (event_id, workflow_run_id, step_id, attempt_id, operation_fingerprint, worker_id, registration_generation, fencing_token, trace_id, span_id, parent_span_id, span_sequence, operation, target, status, duration_ms, error_category, fault_injected, result_count, top_k, dropped_count, payload_fingerprint, capture_complete) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23) ON CONFLICT DO NOTHING",
            )
            .bind(span.event_id)
            .bind(span.workflow_id.as_uuid())
            .bind(span.step_id.as_uuid())
            .bind(span.attempt_id)
            .bind(operation_fingerprint.as_slice())
            .bind(worker_id.as_uuid())
            .bind(span_generation)
            .bind(fencing_token)
            .bind(&span.trace_id)
            .bind(&span.span_id)
            .bind(&span.parent_span_id)
            .bind(i16::try_from(span.sequence).map_err(|_| PersistenceError::InvalidDiagnostic)?)
            .bind(serde_json::to_value(span.operation).map_err(|_| PersistenceError::InvalidDiagnostic)?.as_str().ok_or(PersistenceError::InvalidDiagnostic)?)
            .bind(safe_target)
            .bind(serde_json::to_value(span.status).map_err(|_| PersistenceError::InvalidDiagnostic)?.as_str().ok_or(PersistenceError::InvalidDiagnostic)?)
            .bind(span.duration_ms.map(i64::try_from).transpose().map_err(|_| PersistenceError::InvalidDiagnostic)?)
            .bind(safe_error_category)
            .bind(span.fault_injected)
            .bind(span.result_count.map(i32::try_from).transpose().map_err(|_| PersistenceError::InvalidDiagnostic)?)
            .bind(span.top_k.map(i32::try_from).transpose().map_err(|_| PersistenceError::InvalidDiagnostic)?)
            .bind(i16::try_from(batch.dropped_count).map_err(|_| PersistenceError::InvalidDiagnostic)?)
            .bind(fingerprint.as_slice())
            .bind(batch.capture_complete)
            .execute(&mut *transaction)
            .await?;
            if result.rows_affected() == 0 {
                let stored: Option<Vec<u8>> = query_scalar(
                    "SELECT payload_fingerprint FROM workflow_diagnostic_spans WHERE event_id = $1 OR (attempt_id = $2 AND span_sequence = $3) LIMIT 1",
                )
                .bind(span.event_id)
                .bind(span.attempt_id)
                .bind(i16::try_from(span.sequence).map_err(|_| PersistenceError::InvalidDiagnostic)?)
                .fetch_optional(&mut *transaction)
                .await?;
                if stored.as_deref() != Some(fingerprint.as_slice()) {
                    return Err(PersistenceError::DiagnosticConflict);
                }
            } else {
                accepted += 1;
            }
        }
        transaction.commit().await?;
        Ok(accepted)
    }

    pub async fn list_diagnostic_spans(
        &self,
        run_id: RunId,
        limit: i64,
        offset: i64,
    ) -> Result<Vec<DiagnosticSpanRecord>, PersistenceError> {
        validate_page(limit, offset)?;
        let rows = sqlx::query_as::<_, DiagnosticSpanRecord>(
            "SELECT event_id, workflow_run_id, step_id, attempt_id, encode(operation_fingerprint, 'hex') AS operation_ref, worker_id, registration_generation, fencing_token, trace_id, span_id, parent_span_id, span_sequence, operation, target, status, duration_ms, error_category, fault_injected, result_count, top_k, dropped_count, capture_complete, recorded_at FROM workflow_diagnostic_spans WHERE workflow_run_id = $1 ORDER BY recorded_at, attempt_id, span_sequence, event_id LIMIT $2 OFFSET $3",
        )
        .bind(run_id.as_uuid())
        .bind(limit)
        .bind(offset)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows)
    }

    pub async fn diagnostic_trace_completeness(
        &self,
        run_id: RunId,
    ) -> Result<DiagnosticTraceCompleteness, PersistenceError> {
        let row = sqlx::query_as::<_, (i64, i64, Option<bool>, bool, i64)>(
            "SELECT count(DISTINCT attempts.id), count(DISTINCT spans.attempt_id), bool_and(spans.capture_complete), COALESCE(bool_or(spans.dropped_count > 0), FALSE), count(DISTINCT spans.attempt_id) FILTER (WHERE spans.operation = 'attempt') FROM workflow_step_attempts AS attempts LEFT JOIN workflow_diagnostic_spans AS spans ON spans.attempt_id = attempts.id WHERE attempts.workflow_run_id = $1",
        )
        .bind(run_id.as_uuid())
        .fetch_one(&self.pool)
        .await?;
        let (
            attempt_count,
            diagnostic_attempt_count,
            capture_complete,
            has_drops,
            attempt_root_count,
        ) = row;
        Ok(trace_completeness_from_evidence(
            attempt_count,
            diagnostic_attempt_count,
            capture_complete,
            has_drops,
            attempt_root_count,
        ))
    }

    pub async fn latest_diagnostic_failure(
        &self,
        run_id: RunId,
        attempt_id: Option<Uuid>,
    ) -> Result<Option<DiagnosticSpanRecord>, PersistenceError> {
        let row = sqlx::query_as::<_, DiagnosticSpanRecord>(
            "SELECT event_id, workflow_run_id, step_id, attempt_id, encode(operation_fingerprint, 'hex') AS operation_ref, worker_id, registration_generation, fencing_token, trace_id, span_id, parent_span_id, span_sequence, operation, target, status, duration_ms, error_category, fault_injected, result_count, top_k, dropped_count, capture_complete, recorded_at FROM workflow_diagnostic_spans WHERE workflow_run_id = $1 AND status = 'error' AND ($2::UUID IS NULL OR attempt_id = $2) ORDER BY recorded_at DESC, event_id DESC LIMIT 1",
        )
        .bind(run_id.as_uuid())
        .bind(attempt_id)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row)
    }

    pub async fn delete_diagnostic_spans_before(
        &self,
        cutoff: DateTime<Utc>,
        limit: i64,
    ) -> Result<u64, PersistenceError> {
        if !(1..=10_000).contains(&limit) {
            return Err(PersistenceError::InvalidPagination);
        }
        let result = sqlx::query(
            "WITH expired AS (SELECT event_id FROM workflow_diagnostic_spans WHERE recorded_at < $1 ORDER BY recorded_at, event_id LIMIT $2 FOR UPDATE SKIP LOCKED) DELETE FROM workflow_diagnostic_spans AS spans USING expired WHERE spans.event_id = expired.event_id",
        )
        .bind(cutoff)
        .bind(limit)
        .execute(&self.pool)
        .await?;
        Ok(result.rows_affected())
    }

    pub async fn workflow_timeline(
        &self,
        run_id: RunId,
        limit: i64,
        offset: i64,
    ) -> Result<Vec<TimelineRecord>, PersistenceError> {
        validate_page(limit, offset)?;
        let rows = sqlx::query_as::<_, TimelineRecord>(
            "WITH timeline AS (\
                SELECT e.id AS event_id, e.id AS sort_id, e.occurred_at AS occurred_at, e.occurred_at AS recorded_at, e.event_type, e.workflow_step_id AS step_id, NULL::UUID AS attempt_id, NULL::TEXT AS operation_ref, NULL::UUID AS worker_id, e.sequence, COALESCE(e.new_status, e.previous_status) AS status, 'workflow_event'::TEXT AS source, replace($1::TEXT, '-', '') AS trace_id, NULL::TEXT AS span_id, NULL::TEXT AS parent_span_id, NULL::BIGINT AS duration_ms, NULL::TEXT AS error_category, NULL::BOOLEAN AS fault_injected, NULL::INTEGER AS result_count, NULL::INTEGER AS top_k, NULL::SMALLINT AS span_sequence \
                FROM workflow_events e WHERE e.workflow_run_id = $1 \
                UNION ALL \
                SELECT NULL::UUID AS event_id, a.id AS sort_id, lifecycle.occurred_at AS occurred_at, lifecycle.occurred_at AS recorded_at, lifecycle.event_type, a.step_id, a.id AS attempt_id, NULL::TEXT AS operation_ref, a.worker_id, NULL::BIGINT AS sequence, a.status AS status, 'attempt_record'::TEXT AS source, replace($1::TEXT, '-', '') AS trace_id, NULL::TEXT AS span_id, NULL::TEXT AS parent_span_id, NULL::BIGINT AS duration_ms, a.error_code AS error_category, NULL::BOOLEAN AS fault_injected, NULL::INTEGER AS result_count, NULL::INTEGER AS top_k, NULL::SMALLINT AS span_sequence \
                FROM workflow_step_attempts a CROSS JOIN LATERAL (VALUES ('attempt.started'::TEXT, a.started_at), ('attempt.completed'::TEXT, a.completed_at), ('attempt.lease_lost'::TEXT, a.lease_lost_at)) AS lifecycle(event_type, occurred_at) \
                WHERE a.workflow_run_id = $1 AND lifecycle.occurred_at IS NOT NULL \
                UNION ALL \
                SELECT d.event_id, d.event_id AS sort_id, NULL::TIMESTAMPTZ AS occurred_at, d.recorded_at AS recorded_at, 'span.' || d.operation AS event_type, d.step_id, d.attempt_id, encode(d.operation_fingerprint, 'hex') AS operation_ref, d.worker_id, NULL::BIGINT AS sequence, d.status AS status, 'diagnostic_span'::TEXT AS source, d.trace_id, d.span_id, d.parent_span_id, d.duration_ms, d.error_category, d.fault_injected, d.result_count, d.top_k, d.span_sequence \
                FROM workflow_diagnostic_spans d WHERE d.workflow_run_id = $1 \
            ) SELECT event_id, sort_id, occurred_at, recorded_at, event_type, step_id, attempt_id, operation_ref, worker_id, sequence, status, source, trace_id, span_id, parent_span_id, duration_ms, error_category, fault_injected, result_count, top_k, span_sequence FROM timeline \
              ORDER BY recorded_at, source, COALESCE(sequence, 0), COALESCE(attempt_id, sort_id), COALESCE(span_sequence, 0), sort_id LIMIT $2 OFFSET $3",
        )
        .bind(run_id.as_uuid())
        .bind(limit)
        .bind(offset)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows)
    }

    pub async fn workflow_metrics(
        &self,
        run_id: RunId,
    ) -> Result<WorkflowMetricsRecord, PersistenceError> {
        let row = sqlx::query_as::<_, WorkflowMetricsRecord>(
            "SELECT w.status AS workflow_status, COALESCE(a.attempt_count, 0)::BIGINT AS attempt_count, COALESCE(a.scheduled_retry_count, 0)::BIGINT AS scheduled_retry_count, a.mean_attempt_duration_ms, a.mean_claim_latency_ms, a.mean_step_execution_duration_ms, COALESCE(a.worker_lease_expiration_count, 0)::BIGINT AS worker_lease_expiration_count, NULL::DOUBLE PRECISION AS mean_queue_wait_ms, NULL::DOUBLE PRECISION AS mean_result_submission_latency_ms, COALESCE(d.tool_count, 0)::BIGINT AS tool_count, COALESCE(d.model_count, 0)::BIGINT AS model_count, COALESCE(d.retrieval_count, 0)::BIGINT AS retrieval_count, d.mean_tool_duration_ms, d.mean_model_duration_ms, d.mean_retrieval_duration_ms, COALESCE(d.retrieval_failure_count, 0)::BIGINT AS retrieval_failure_count, COALESCE(d.evaluation_failure_count, 0)::BIGINT AS evaluation_failure_count FROM workflow_runs w LEFT JOIN LATERAL (SELECT count(*) AS attempt_count, count(*) FILTER (WHERE retry_decision = 'SCHEDULED') AS scheduled_retry_count, AVG((EXTRACT(EPOCH FROM (COALESCE(completed_at, clock_timestamp()) - started_at)) * 1000)::DOUBLE PRECISION) AS mean_attempt_duration_ms, AVG((EXTRACT(EPOCH FROM (handler_started_at - started_at)) * 1000)::DOUBLE PRECISION) FILTER (WHERE handler_started_at IS NOT NULL) AS mean_claim_latency_ms, AVG((EXTRACT(EPOCH FROM (completed_at - handler_started_at)) * 1000)::DOUBLE PRECISION) FILTER (WHERE completed_at IS NOT NULL AND handler_started_at IS NOT NULL) AS mean_step_execution_duration_ms, count(*) FILTER (WHERE lease_lost_at IS NOT NULL) AS worker_lease_expiration_count FROM workflow_step_attempts WHERE workflow_run_id = w.id) a ON TRUE LEFT JOIN LATERAL (SELECT count(*) FILTER (WHERE operation = 'tool') AS tool_count, count(*) FILTER (WHERE operation = 'model') AS model_count, count(*) FILTER (WHERE operation = 'retrieval') AS retrieval_count, AVG(duration_ms::DOUBLE PRECISION) FILTER (WHERE operation = 'tool') AS mean_tool_duration_ms, AVG(duration_ms::DOUBLE PRECISION) FILTER (WHERE operation = 'model') AS mean_model_duration_ms, AVG(duration_ms::DOUBLE PRECISION) FILTER (WHERE operation = 'retrieval') AS mean_retrieval_duration_ms, count(*) FILTER (WHERE operation = 'retrieval' AND status = 'error') AS retrieval_failure_count, count(*) FILTER (WHERE operation = 'evaluation' AND status = 'error') AS evaluation_failure_count FROM workflow_diagnostic_spans WHERE workflow_run_id = w.id) d ON TRUE WHERE w.id = $1",
        )
        .bind(run_id.as_uuid())
        .fetch_optional(&self.pool)
        .await?
        .ok_or(PersistenceError::NotFound)?;
        Ok(row)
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
        if target == WorkflowStatus::Cancelled {
            return Err(PersistenceError::InvalidTransition);
        }
        if target == WorkflowStatus::Running && current != WorkflowStatus::Pending
            || target == WorkflowStatus::NeedsAttention
            || current == WorkflowStatus::NeedsAttention
        {
            return Err(PersistenceError::InvalidTransition);
        }
        if target == WorkflowStatus::Completed {
            let incomplete_steps: i64 = query_scalar(
                "SELECT count(*) FROM workflow_steps WHERE workflow_run_id = $1 AND status <> 'COMPLETED'",
            )
            .bind(id.as_uuid())
            .fetch_one(&mut *transaction)
            .await?;
            if incomplete_steps != 0 {
                return Err(PersistenceError::InvalidTransition);
            }
        }
        if target == WorkflowStatus::Failed {
            let invalid_steps: i64 = query_scalar(
                "SELECT count(*) FROM workflow_steps WHERE workflow_run_id = $1 AND status NOT IN ('FAILED', 'CANCELLED', 'COMPLETED')",
            )
            .bind(id.as_uuid())
            .fetch_one(&mut *transaction)
            .await?;
            let failed_steps: i64 = query_scalar(
                "SELECT count(*) FROM workflow_steps WHERE workflow_run_id = $1 AND status = 'FAILED'",
            )
            .bind(id.as_uuid())
            .fetch_one(&mut *transaction)
            .await?;
            if invalid_steps != 0 || failed_steps == 0 {
                return Err(PersistenceError::InvalidTransition);
            }
        }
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
            "SELECT id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version, retry_policy, next_eligible_at, operation_key FROM workflow_steps WHERE id = $1 AND workflow_run_id = $2 FOR UPDATE",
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
        if target != StepStatus::Running || current != StepStatus::Pending {
            return Err(PersistenceError::InvalidTransition);
        }
        current
            .transition_to(target)
            .map_err(|_| PersistenceError::InvalidTransition)?;

        let updated = query_as::<_, StepRow>(
            "UPDATE workflow_steps SET status = $3, output = COALESCE($4, output), error_code = $5, next_eligible_at = NULL, version = version + 1, updated_at = clock_timestamp(), completed_at = CASE WHEN $6 THEN clock_timestamp() ELSE NULL END WHERE id = $1 AND workflow_run_id = $2 RETURNING id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version, retry_policy, next_eligible_at, operation_key",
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
        self.claim_next_step_inner(worker_id, lease_duration, None)
            .await
    }

    pub async fn claim_next_remote_step(
        &self,
        worker_id: WorkerId,
        registration_generation: u64,
        authentication_fingerprint: [u8; 32],
        server_safe_handler_ids: Vec<String>,
        server_safe_python_handler_ids: Vec<String>,
        lease_duration: Duration,
    ) -> Result<Option<ClaimedStep>, PersistenceError> {
        let registration_generation = i64::try_from(registration_generation)
            .map_err(|_| PersistenceError::WorkerRegistrationLost)?;
        self.claim_next_step_inner(
            worker_id,
            lease_duration,
            Some(RemoteClaimContext {
                registration_generation,
                authentication_fingerprint,
                server_safe_handler_ids,
                server_safe_python_handler_ids,
            }),
        )
        .await
    }

    async fn claim_next_step_inner(
        &self,
        worker_id: WorkerId,
        lease_duration: Duration,
        remote: Option<RemoteClaimContext>,
    ) -> Result<Option<ClaimedStep>, PersistenceError> {
        let lease_millis = validate_lease_duration(lease_duration)?;
        let mut transaction = self.pool.begin().await?;
        let remote_capabilities = if let Some(remote) = &remote {
            Some(
                lock_remote_registration(
                    &mut transaction,
                    worker_id,
                    remote.registration_generation,
                    &remote.authentication_fingerprint,
                )
                .await?,
            )
        } else {
            None
        };
        if let (Some(remote), Some(capabilities)) = (&remote, &remote_capabilities) {
            let active_assignments: i64 = sqlx::query_scalar(
                "SELECT count(*) FROM workflow_step_attempts a JOIN workflow_steps s ON s.id = a.step_id WHERE a.worker_id = $1 AND a.worker_registration_generation = $2 AND a.status = 'RUNNING' AND s.status = 'RUNNING' AND s.lease_expires_at > clock_timestamp()",
            )
            .bind(worker_id.as_uuid())
            .bind(remote.registration_generation)
            .fetch_one(&mut *transaction)
            .await?;
            if active_assignments >= i64::from(capabilities.max_concurrency) {
                transaction.commit().await?;
                return Ok(None);
            }
        }
        let eligible_handler_ids = remote_capabilities.as_ref().map(|capabilities| {
            let Some(remote) = remote.as_ref() else {
                return Vec::new();
            };
            let server_safe_handler_ids = match capabilities.runtime {
                WorkerRuntime::Rust => &remote.server_safe_handler_ids,
                WorkerRuntime::Python => {
                    if !capabilities
                        .protocol_features
                        .contains(&WorkerFeature::PythonExecutionV1)
                    {
                        return Vec::new();
                    }
                    &remote.server_safe_python_handler_ids
                }
            };
            capabilities
                .handler_ids
                .iter()
                .filter(|identifier| server_safe_handler_ids.contains(identifier))
                .cloned()
                .collect::<Vec<_>>()
        });
        if eligible_handler_ids.as_ref().is_some_and(Vec::is_empty) {
            transaction.commit().await?;
            return Ok(None);
        }
        let workflow_sql = if eligible_handler_ids.is_some() {
            "SELECT w.id, w.status, w.policy, w.dataflow_version FROM workflow_runs w WHERE w.execution_mode = 'REMOTE' AND w.status IN ('PENDING', 'RUNNING') AND EXISTS (SELECT 1 FROM workflow_steps s WHERE s.workflow_run_id = w.id AND (s.status = 'PENDING' OR (s.status = 'RETRY_WAIT' AND s.next_eligible_at <= clock_timestamp()) OR (s.status = 'RUNNING' AND (s.lease_expires_at IS NULL OR s.lease_expires_at <= clock_timestamp()))) AND s.handler_id = ANY($1) AND NOT EXISTS (SELECT 1 FROM workflow_step_dependencies dependency JOIN workflow_steps prerequisite ON prerequisite.workflow_run_id = dependency.workflow_run_id AND prerequisite.id = dependency.depends_on_step_id WHERE dependency.workflow_run_id = s.workflow_run_id AND dependency.step_id = s.id AND prerequisite.status <> 'COMPLETED') AND NOT EXISTS (SELECT 1 FROM workflow_steps active WHERE active.workflow_run_id = w.id AND active.id <> s.id AND active.status = 'RUNNING' AND active.lease_expires_at > clock_timestamp())) ORDER BY w.created_at, w.id LIMIT 1 FOR UPDATE OF w SKIP LOCKED"
        } else {
            "SELECT w.id, w.status, w.policy, w.dataflow_version FROM workflow_runs w WHERE w.execution_mode = 'LOCAL' AND w.status IN ('PENDING', 'RUNNING') AND EXISTS (SELECT 1 FROM workflow_steps s WHERE s.workflow_run_id = w.id AND (s.status = 'PENDING' OR (s.status = 'RETRY_WAIT' AND s.next_eligible_at <= clock_timestamp()) OR (s.status = 'RUNNING' AND (s.lease_expires_at IS NULL OR s.lease_expires_at <= clock_timestamp()))) AND NOT EXISTS (SELECT 1 FROM workflow_step_dependencies dependency JOIN workflow_steps prerequisite ON prerequisite.workflow_run_id = dependency.workflow_run_id AND prerequisite.id = dependency.depends_on_step_id WHERE dependency.workflow_run_id = s.workflow_run_id AND dependency.step_id = s.id AND prerequisite.status <> 'COMPLETED') AND NOT EXISTS (SELECT 1 FROM workflow_steps active WHERE active.workflow_run_id = w.id AND active.id <> s.id AND active.status = 'RUNNING' AND active.lease_expires_at > clock_timestamp())) ORDER BY w.created_at, w.id LIMIT 1 FOR UPDATE OF w SKIP LOCKED"
        };
        let workflow_query = sqlx::query(workflow_sql);
        let workflow_query = if let Some(handler_ids) = &eligible_handler_ids {
            workflow_query.bind(handler_ids)
        } else {
            workflow_query
        };
        let workflow = workflow_query.fetch_optional(&mut *transaction).await?;
        let Some(workflow) = workflow else {
            transaction.commit().await?;
            return Ok(None);
        };
        let workflow_id: Uuid = workflow.try_get("id")?;
        let workflow_status: String = workflow.try_get("status")?;
        let policy_json: Option<Value> = workflow.try_get("policy")?;
        let dataflow_version: i16 = workflow.try_get("dataflow_version")?;

        let candidate_sql = if eligible_handler_ids.is_some() {
            "SELECT s.id, s.ordinal, s.name, s.handler_id, s.status, s.input, s.fencing_token, s.current_attempt_id, s.retry_policy, s.operation_key, s.next_eligible_at FROM workflow_steps s WHERE s.workflow_run_id = $1 AND ((s.status = 'PENDING') OR (s.status = 'RETRY_WAIT' AND s.next_eligible_at <= clock_timestamp()) OR (s.status = 'RUNNING' AND (s.lease_expires_at IS NULL OR s.lease_expires_at <= clock_timestamp()))) AND s.handler_id = ANY($2) AND NOT EXISTS (SELECT 1 FROM workflow_step_dependencies dependency JOIN workflow_steps prerequisite ON prerequisite.workflow_run_id = dependency.workflow_run_id AND prerequisite.id = dependency.depends_on_step_id WHERE dependency.workflow_run_id = s.workflow_run_id AND dependency.step_id = s.id AND prerequisite.status <> 'COMPLETED') AND NOT EXISTS (SELECT 1 FROM workflow_steps active WHERE active.workflow_run_id = s.workflow_run_id AND active.id <> s.id AND active.status = 'RUNNING' AND active.lease_expires_at > clock_timestamp()) ORDER BY s.ordinal LIMIT 1 FOR UPDATE OF s"
        } else {
            "SELECT s.id, s.ordinal, s.name, s.handler_id, s.status, s.input, s.fencing_token, s.current_attempt_id, s.retry_policy, s.operation_key, s.next_eligible_at FROM workflow_steps s WHERE s.workflow_run_id = $1 AND ((s.status = 'PENDING') OR (s.status = 'RETRY_WAIT' AND s.next_eligible_at <= clock_timestamp()) OR (s.status = 'RUNNING' AND (s.lease_expires_at IS NULL OR s.lease_expires_at <= clock_timestamp()))) AND NOT EXISTS (SELECT 1 FROM workflow_step_dependencies dependency JOIN workflow_steps prerequisite ON prerequisite.workflow_run_id = dependency.workflow_run_id AND prerequisite.id = dependency.depends_on_step_id WHERE dependency.workflow_run_id = s.workflow_run_id AND dependency.step_id = s.id AND prerequisite.status <> 'COMPLETED') AND NOT EXISTS (SELECT 1 FROM workflow_steps active WHERE active.workflow_run_id = s.workflow_run_id AND active.id <> s.id AND active.status = 'RUNNING' AND active.lease_expires_at > clock_timestamp()) ORDER BY s.ordinal LIMIT 1 FOR UPDATE OF s"
        };
        let candidate_query =
            sqlx::query_as::<_, ClaimCandidateRow>(candidate_sql).bind(workflow_id);
        let candidate_query = if let Some(handler_ids) = &eligible_handler_ids {
            candidate_query.bind(handler_ids)
        } else {
            candidate_query
        };
        let candidate = candidate_query.fetch_optional(&mut *transaction).await?;
        let Some(candidate) = candidate else {
            transaction.commit().await?;
            return Ok(None);
        };

        let previous_step_status: StepStatus = candidate
            .status
            .parse()
            .map_err(|_| PersistenceError::CorruptState)?;
        if previous_step_status == StepStatus::RetryWait {
            previous_step_status
                .transition_to(StepStatus::Running)
                .map_err(|_| PersistenceError::InvalidTransition)?;
        } else if previous_step_status == StepStatus::Pending {
            previous_step_status
                .transition_to(StepStatus::Running)
                .map_err(|_| PersistenceError::InvalidTransition)?;
        }
        let mut retry_policy: RetryPolicy = serde_json::from_value(candidate.retry_policy.clone())
            .map_err(|_| PersistenceError::CorruptState)?;
        if remote.is_some() {
            retry_policy.handler_safety = remote_handler_safety(candidate.handler_id.as_deref());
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
        let mut prior_handler_started = false;
        let mut llm_dispatch_may_have_started = false;
        if let Some(previous_attempt_id) = candidate.current_attempt_id {
            let handler_started: bool = query_scalar(
                "SELECT handler_started_at IS NOT NULL FROM workflow_step_attempts WHERE id = $1",
            )
            .bind(previous_attempt_id)
            .fetch_one(&mut *transaction)
            .await?;
            prior_handler_started = handler_started;
            if candidate.handler_id.as_deref() == Some("python.agentrix.llm_model_call") {
                llm_dispatch_may_have_started = query_scalar(
                    "SELECT EXISTS (SELECT 1 FROM workflow_inference_attempts WHERE step_attempt_id = $1 AND status IN ('DISPATCHED', 'OUTCOME_UNKNOWN'))",
                )
                .bind(previous_attempt_id)
                .fetch_one(&mut *transaction)
                .await?;
            }
            let operation = sqlx::query_as::<_, (String, Option<Value>)>("SELECT status, result FROM workflow_external_operations WHERE step_id = $1 FOR UPDATE")
                .bind(candidate.id)
                .fetch_optional(&mut *transaction)
                .await?;
            if let Some((status, result)) = &operation
                && status == ExternalOperationStatus::ConfirmedApplied.as_str()
            {
                AttemptStatus::Running
                    .transition_to(AttemptStatus::Succeeded)
                    .map_err(|_| PersistenceError::InvalidTransition)?;
                StepStatus::Running
                    .transition_to(StepStatus::Completed)
                    .map_err(|_| PersistenceError::InvalidTransition)?;
                let result = result.clone().ok_or(PersistenceError::CorruptState)?;
                sqlx::query("UPDATE workflow_step_attempts SET status = 'SUCCEEDED', outcome_category = 'CONFIRMED_APPLIED', retry_decision = 'COMPLETED_FROM_EVIDENCE', completed_at = clock_timestamp(), error_code = NULL WHERE id = $1 AND status = 'RUNNING'")
                    .bind(previous_attempt_id)
                    .execute(&mut *transaction)
                    .await?;
                sqlx::query("UPDATE workflow_steps SET status = 'COMPLETED', output = $2, error_code = NULL, next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, fencing_token = fencing_token + 1, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1")
                    .bind(candidate.id)
                    .bind(result)
                    .execute(&mut *transaction)
                    .await?;
                let sequence = next_sequence(&mut transaction, workflow_id).await?;
                insert_execution_event(
                    &mut transaction,
                    ExecutionEvent {
                        run_id: workflow_id,
                        step_id: Some(candidate.id),
                        sequence,
                        event_type: "step.completed_from_external_evidence",
                        previous_status: Some("RUNNING"),
                        new_status: Some("COMPLETED"),
                        metadata: json!({"attempt_id": previous_attempt_id}),
                    },
                )
                .await?;
                let incomplete: i64 = query_scalar("SELECT count(*) FROM workflow_steps WHERE workflow_run_id = $1 AND status <> 'COMPLETED'")
                    .bind(workflow_id)
                    .fetch_one(&mut *transaction)
                    .await?;
                if incomplete == 0 {
                    WorkflowStatus::Running
                        .transition_to(WorkflowStatus::Completed)
                        .map_err(|_| PersistenceError::InvalidTransition)?;
                    sqlx::query("UPDATE workflow_runs SET status = 'COMPLETED', error_code = NULL, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND status = 'RUNNING'")
                        .bind(workflow_id)
                        .execute(&mut *transaction)
                        .await?;
                    let sequence = next_sequence(&mut transaction, workflow_id).await?;
                    insert_event(
                        &mut transaction,
                        workflow_id,
                        None,
                        sequence,
                        "workflow.completed",
                        Some("RUNNING"),
                        Some("COMPLETED"),
                    )
                    .await?;
                }
                transaction.commit().await?;
                return Ok(None);
            }
            if (if candidate.handler_id.as_deref() == Some("python.agentrix.llm_model_call") {
                llm_dispatch_may_have_started
            } else {
                handler_started
            }) && retry_policy.handler_safety
                == agentrix_core::retry::HandlerRetrySafety::NonRepeatable
                && !operation.as_ref().is_some_and(|(status, _)| {
                    status == ExternalOperationStatus::ConfirmedNotApplied.as_str()
                })
            {
                AttemptStatus::Running
                    .transition_to(AttemptStatus::Ambiguous)
                    .map_err(|_| PersistenceError::InvalidTransition)?;
                StepStatus::Running
                    .transition_to(StepStatus::NeedsAttention)
                    .map_err(|_| PersistenceError::InvalidTransition)?;
                WorkflowStatus::Running
                    .transition_to(WorkflowStatus::NeedsAttention)
                    .map_err(|_| PersistenceError::InvalidTransition)?;
                sqlx::query("UPDATE workflow_step_attempts SET status = 'AMBIGUOUS', outcome_category = 'LEASE_EXPIRED', retry_decision = 'BLOCKED_AMBIGUOUS', lease_lost_at = clock_timestamp(), completed_at = clock_timestamp(), error_code = 'lease_expired' WHERE id = $1 AND status = 'RUNNING'")
                    .bind(previous_attempt_id)
                    .execute(&mut *transaction)
                    .await?;
                sqlx::query("INSERT INTO workflow_external_operations (workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, evidence) VALUES ($1, $2, $3, 'UNKNOWN', $4, $4, '{\"reason\":\"lease_expired\"}'::jsonb) ON CONFLICT (step_id) DO UPDATE SET status = 'UNKNOWN', last_attempt_id = EXCLUDED.last_attempt_id, result = NULL, evidence = workflow_external_operations.evidence || EXCLUDED.evidence, version = workflow_external_operations.version + 1, updated_at = clock_timestamp(), resolved_at = NULL")
                    .bind(workflow_id)
                    .bind(candidate.id)
                    .bind(candidate.operation_key)
                    .bind(previous_attempt_id)
                    .execute(&mut *transaction)
                    .await?;
                if candidate.handler_id.as_deref() == Some("python.agentrix.llm_model_call") {
                    let unknown = sqlx::query("UPDATE workflow_inference_attempts SET status = 'OUTCOME_UNKNOWN', error_code = 'lease_expired', updated_at = clock_timestamp() WHERE step_attempt_id = $1 AND status = 'DISPATCHED' RETURNING id")
                        .bind(previous_attempt_id)
                        .fetch_optional(&mut *transaction)
                        .await?;
                    if let Some(row) = unknown {
                        let inference_id: Uuid = row.try_get("id")?;
                        sqlx::query("INSERT INTO workflow_inference_events (inference_attempt_id, event_type, actor, metadata) VALUES ($1, 'outcome_unknown', 'coordinator', '{\"reason\":\"lease_expired\"}'::jsonb)")
                            .bind(inference_id)
                            .execute(&mut *transaction)
                            .await?;
                    }
                    let cancelled = sqlx::query("UPDATE workflow_inference_attempts SET status = 'CANCELLED_BEFORE_DISPATCH', error_code = 'lease_expired_before_dispatch', completed_at = clock_timestamp(), updated_at = clock_timestamp() WHERE step_attempt_id = $1 AND status IN ('PREPARED', 'DISPATCH_RESERVED') RETURNING id")
                        .bind(previous_attempt_id)
                        .fetch_optional(&mut *transaction)
                        .await?;
                    if let Some(row) = cancelled {
                        let inference_id: Uuid = row.try_get("id")?;
                        sqlx::query("INSERT INTO workflow_inference_events (inference_attempt_id, event_type, actor, metadata) VALUES ($1, 'cancelled_before_dispatch', 'coordinator', '{\"reason\":\"lease_expired_before_dispatch\"}'::jsonb)")
                            .bind(inference_id)
                            .execute(&mut *transaction)
                            .await?;
                    }
                }
                sqlx::query("UPDATE workflow_steps SET status = 'NEEDS_ATTENTION', error_code = 'external_outcome_unknown', next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, fencing_token = fencing_token + 1, version = version + 1, updated_at = clock_timestamp(), completed_at = NULL WHERE id = $1")
                    .bind(candidate.id)
                    .execute(&mut *transaction)
                    .await?;
                sqlx::query("UPDATE workflow_runs SET status = 'NEEDS_ATTENTION', error_code = 'external_outcome_unknown', version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND status = 'RUNNING'")
                    .bind(workflow_id)
                    .execute(&mut *transaction)
                    .await?;
                let sequence = next_sequence(&mut transaction, workflow_id).await?;
                insert_execution_event(&mut transaction, ExecutionEvent { run_id: workflow_id, step_id: Some(candidate.id), sequence, event_type: "step.outcome_ambiguous", previous_status: Some("RUNNING"), new_status: Some("NEEDS_ATTENTION"), metadata: json!({"attempt_id": previous_attempt_id, "reason": "lease_expired"}) }).await?;
                let sequence = next_sequence(&mut transaction, workflow_id).await?;
                insert_event(
                    &mut transaction,
                    workflow_id,
                    None,
                    sequence,
                    "workflow.needs_attention",
                    Some("RUNNING"),
                    Some("NEEDS_ATTENTION"),
                )
                .await?;
                transaction.commit().await?;
                return Ok(None);
            }
            if handler_started
                && matches!(
                    retry_policy.handler_safety,
                    agentrix_core::retry::HandlerRetrySafety::Reconciliable
                        | agentrix_core::retry::HandlerRetrySafety::ProviderIdempotent
                )
            {
                sqlx::query("INSERT INTO workflow_external_operations (workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, evidence) VALUES ($1, $2, $3, 'UNKNOWN', $4, $4, '{\"reason\":\"lease_expired_reconciliation_required\"}'::jsonb) ON CONFLICT (step_id) DO UPDATE SET status = 'UNKNOWN', last_attempt_id = EXCLUDED.last_attempt_id, result = NULL, evidence = workflow_external_operations.evidence || EXCLUDED.evidence, version = workflow_external_operations.version + 1, updated_at = clock_timestamp(), resolved_at = NULL")
                    .bind(workflow_id)
                    .bind(candidate.id)
                    .bind(candidate.operation_key)
                    .bind(previous_attempt_id)
                    .execute(&mut *transaction)
                    .await?;
                let sequence = next_sequence(&mut transaction, workflow_id).await?;
                insert_execution_event(
                    &mut transaction,
                    ExecutionEvent {
                        run_id: workflow_id,
                        step_id: Some(candidate.id),
                        sequence,
                        event_type: "external_operation.reconciliation_required",
                        previous_status: None,
                        new_status: Some("UNKNOWN"),
                        metadata: json!({"attempt_id": previous_attempt_id}),
                    },
                )
                .await?;
            }
            AttemptStatus::Running
                .transition_to(AttemptStatus::Abandoned)
                .map_err(|_| PersistenceError::InvalidTransition)?;
            let abandoned = sqlx::query(
                "UPDATE workflow_step_attempts SET status = 'ABANDONED', outcome_category = CASE WHEN handler_started_at IS NULL OR $2 THEN 'NOT_INVOKED' ELSE 'LEASE_EXPIRED' END, retry_decision = 'SCHEDULED', lease_lost_at = clock_timestamp(), completed_at = clock_timestamp(), error_code = 'lease_expired' WHERE id = $1 AND status = 'RUNNING'",
            )
            .bind(previous_attempt_id)
            .bind(candidate.handler_id.as_deref() == Some("python.agentrix.llm_model_call") && !llm_dispatch_may_have_started)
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
                    metadata: json!({"attempt_id": previous_attempt_id, "reason": "lease_expired", "handler_invocation_started": handler_started}),
                },
            )
            .await?;
        }

        let resolved_input = if dataflow_version == 1 {
            let workflow_input: Value =
                query_scalar("SELECT input FROM workflow_runs WHERE id = $1")
                    .bind(workflow_id)
                    .fetch_one(&mut *transaction)
                    .await?;
            let dependency_rows = sqlx::query(
                "SELECT prerequisite.id, prerequisite.output FROM workflow_step_dependencies AS dependency JOIN workflow_steps AS prerequisite ON prerequisite.workflow_run_id = dependency.workflow_run_id AND prerequisite.id = dependency.depends_on_step_id WHERE dependency.workflow_run_id = $1 AND dependency.step_id = $2 AND prerequisite.status = 'COMPLETED'",
            )
            .bind(workflow_id)
            .bind(candidate.id)
            .fetch_all(&mut *transaction)
            .await?;
            let mut direct_dependencies = HashSet::with_capacity(dependency_rows.len());
            let mut dependency_outputs = HashMap::with_capacity(dependency_rows.len());
            for row in dependency_rows {
                let dependency_id: Uuid = row.try_get("id")?;
                direct_dependencies.insert(dependency_id);
                if let Some(output) = row.try_get::<Option<Value>, _>("output")? {
                    dependency_outputs.insert(dependency_id, output);
                }
            }
            let authored_input = candidate.input.as_ref().unwrap_or(&Value::Null);
            match resolve_input(
                authored_input,
                &workflow_input,
                &dependency_outputs,
                &direct_dependencies,
            ) {
                Ok(value) => {
                    validate_json_size(&value)?;
                    Some(value)
                }
                Err(_) => {
                    fail_dataflow_resolution(&mut transaction, workflow_id, &candidate).await?;
                    transaction.commit().await?;
                    return Ok(None);
                }
            }
        } else if dataflow_version == 0 {
            candidate.input.clone()
        } else {
            return Err(PersistenceError::CorruptState);
        };

        if let Some(policy_value) = policy_json.as_ref() {
            let policy: crate::policy::WorkflowPolicy =
                serde_json::from_value(policy_value.clone())
                    .map_err(|_| PersistenceError::CorruptState)?;
            policy
                .validate()
                .map_err(|_| PersistenceError::CorruptState)?;
            if !gate_claim_for_policy(
                &mut transaction,
                workflow_id,
                WorkflowStatus::Running.as_str(),
                &candidate,
                resolved_input.as_ref().unwrap_or(&Value::Null),
                &policy,
            )
            .await?
            {
                transaction.commit().await?;
                return Ok(None);
            }
        }

        let attempt_number = query_scalar::<_, i64>(
            "SELECT COALESCE(MAX(attempt_number), 0) + 1 FROM workflow_step_attempts WHERE step_id = $1",
        )
        .bind(candidate.id)
        .fetch_one(&mut *transaction)
        .await?;
        let attempt_budget_used = if policy_json.is_some() {
            query_scalar::<_, i64>(
                "SELECT count(*) FROM workflow_step_attempts WHERE step_id = $1 AND handler_started_at IS NOT NULL",
            )
            .bind(candidate.id)
            .fetch_one(&mut *transaction)
            .await?
        } else {
            attempt_number.saturating_sub(1)
        };
        let authorized_inference_retry: Option<Uuid> = if candidate.handler_id.as_deref()
            == Some("python.agentrix.llm_model_call")
        {
            sqlx::query_scalar(
                    "SELECT i.id FROM workflow_inference_attempts i WHERE i.workflow_run_id = $1 AND i.step_id = $2 AND i.status IN ('OUTCOME_UNKNOWN', 'FAILED_CONFIRMED') AND i.recovery_decision->>'action' = 'authorize_retry' AND NOT EXISTS (SELECT 1 FROM workflow_inference_events e WHERE e.inference_attempt_id = i.id AND e.event_type = 'retry_authorization_consumed') ORDER BY i.updated_at DESC LIMIT 1 FOR UPDATE OF i",
                )
                .bind(workflow_id)
                .bind(candidate.id)
                .fetch_optional(&mut *transaction)
                .await?
        } else {
            None
        };
        if attempt_budget_used >= i64::from(retry_policy.max_attempts)
            && authorized_inference_retry.is_none()
        {
            let operation_status: Option<String> =
                query_scalar("SELECT status FROM workflow_external_operations WHERE step_id = $1")
                    .bind(candidate.id)
                    .fetch_optional(&mut *transaction)
                    .await?;
            let prior_outcome: Option<String> =
                if let Some(attempt_id) = candidate.current_attempt_id {
                    query_scalar::<_, Option<String>>(
                        "SELECT outcome_category FROM workflow_step_attempts WHERE id = $1",
                    )
                    .bind(attempt_id)
                    .fetch_optional(&mut *transaction)
                    .await?
                    .flatten()
                } else {
                    None
                };
            let unresolved_effect = retry_policy.handler_safety
                != agentrix_core::retry::HandlerRetrySafety::Pure
                && operation_status.as_deref()
                    != Some(ExternalOperationStatus::ConfirmedNotApplied.as_str())
                && prior_outcome.as_deref() != Some(AttemptOutcomeCategory::NotInvoked.as_str());
            if unresolved_effect {
                previous_step_status
                    .transition_to(StepStatus::NeedsAttention)
                    .map_err(|_| PersistenceError::InvalidTransition)?;
                WorkflowStatus::Running
                    .transition_to(WorkflowStatus::NeedsAttention)
                    .map_err(|_| PersistenceError::InvalidTransition)?;
                if let Some(previous_attempt_id) = candidate.current_attempt_id {
                    AttemptStatus::Running
                        .transition_to(AttemptStatus::Ambiguous)
                        .map_err(|_| PersistenceError::InvalidTransition)?;
                    sqlx::query("UPDATE workflow_step_attempts SET status = 'AMBIGUOUS', outcome_category = 'AMBIGUOUS', retry_decision = 'BLOCKED_AMBIGUOUS', lease_lost_at = COALESCE(lease_lost_at, clock_timestamp()), completed_at = COALESCE(completed_at, clock_timestamp()), error_code = 'lease_expired' WHERE id = $1")
                        .bind(previous_attempt_id)
                        .execute(&mut *transaction)
                        .await?;
                }
                sqlx::query("UPDATE workflow_steps SET status = 'NEEDS_ATTENTION', error_code = 'external_outcome_unknown', next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, fencing_token = fencing_token + 1, version = version + 1, updated_at = clock_timestamp(), completed_at = NULL WHERE id = $1")
                    .bind(candidate.id)
                    .execute(&mut *transaction)
                    .await?;
                sqlx::query("UPDATE workflow_runs SET status = 'NEEDS_ATTENTION', error_code = 'external_outcome_unknown', version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND status = 'RUNNING'")
                    .bind(workflow_id)
                    .execute(&mut *transaction)
                    .await?;
                let sequence = next_sequence(&mut transaction, workflow_id).await?;
                insert_execution_event(&mut transaction, ExecutionEvent { run_id: workflow_id, step_id: Some(candidate.id), sequence, event_type: "step.retry_budget_exhausted_ambiguous", previous_status: Some("RUNNING"), new_status: Some("NEEDS_ATTENTION"), metadata: json!({"attempts": attempt_number - 1, "max_attempts": retry_policy.max_attempts}) }).await?;
                let sequence = next_sequence(&mut transaction, workflow_id).await?;
                insert_event(
                    &mut transaction,
                    workflow_id,
                    None,
                    sequence,
                    "workflow.needs_attention",
                    Some("RUNNING"),
                    Some("NEEDS_ATTENTION"),
                )
                .await?;
                transaction.commit().await?;
                return Ok(None);
            }
            previous_step_status
                .transition_to(StepStatus::Failed)
                .map_err(|_| PersistenceError::InvalidTransition)?;
            WorkflowStatus::Running
                .transition_to(WorkflowStatus::Failed)
                .map_err(|_| PersistenceError::InvalidTransition)?;
            if let Some(previous_attempt_id) = candidate.current_attempt_id {
                sqlx::query("UPDATE workflow_step_attempts SET retry_decision = 'EXHAUSTED' WHERE id = $1 AND outcome_category IN ('LEASE_EXPIRED', 'NOT_INVOKED')")
                    .bind(previous_attempt_id)
                    .execute(&mut *transaction)
                    .await?;
            }
            sqlx::query("UPDATE workflow_steps SET status = 'FAILED', error_code = 'retry_exhausted', next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1")
                .bind(candidate.id)
                .execute(&mut *transaction)
                .await?;
            let sequence = next_sequence(&mut transaction, workflow_id).await?;
            insert_execution_event(&mut transaction, ExecutionEvent { run_id: workflow_id, step_id: Some(candidate.id), sequence, event_type: "step.retry_exhausted", previous_status: Some(previous_step_status.as_str()), new_status: Some("FAILED"), metadata: json!({"attempts": attempt_number - 1, "max_attempts": retry_policy.max_attempts, "reason": "lease_recovery_budget_exhausted"}) }).await?;
            cancel_pending_steps(&mut transaction, workflow_id, "workflow_failed").await?;
            sqlx::query("UPDATE workflow_runs SET status = 'FAILED', error_code = 'retry_exhausted', version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND status = 'RUNNING'")
                .bind(workflow_id)
                .execute(&mut *transaction)
                .await?;
            let sequence = next_sequence(&mut transaction, workflow_id).await?;
            insert_event(
                &mut transaction,
                workflow_id,
                None,
                sequence,
                "workflow.failed",
                Some("RUNNING"),
                Some("FAILED"),
            )
            .await?;
            transaction.commit().await?;
            return Ok(None);
        }
        let fencing_token = candidate
            .fencing_token
            .checked_add(1)
            .ok_or(PersistenceError::Database)?;
        let attempt_id = Uuid::new_v4();
        let attempt = query_as::<_, AttemptRow>(
            "INSERT INTO workflow_step_attempts (id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at, worker_registration_generation, resolved_input) VALUES ($1, $2, $3, $4, $5, $6, 'RUNNING', clock_timestamp(), clock_timestamp(), clock_timestamp() + ($7 * INTERVAL '1 millisecond'), $8, $9) RETURNING id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at, completed_at, error_code, outcome_category, retry_decision, next_eligible_at, lease_lost_at, handler_started_at",
        )
        .bind(attempt_id)
        .bind(workflow_id)
        .bind(candidate.id)
        .bind(attempt_number)
        .bind(worker_id.as_uuid())
        .bind(fencing_token)
        .bind(lease_millis)
        .bind(remote.as_ref().map(|value| value.registration_generation))
        .bind(&resolved_input)
        .fetch_one(&mut *transaction)
        .await?;

        if let Some(inference_id) = authorized_inference_retry {
            sqlx::query(
                "INSERT INTO workflow_inference_events (inference_attempt_id, event_type, actor, metadata) VALUES ($1, 'retry_authorization_consumed', 'coordinator', jsonb_build_object('step_attempt_id', $2::TEXT, 'worker_id', $3::TEXT, 'registration_generation', $4::BIGINT, 'fencing_token', $5::BIGINT))",
            )
            .bind(inference_id)
            .bind(attempt_id)
            .bind(worker_id.as_uuid())
            .bind(remote.as_ref().map(|value| value.registration_generation))
            .bind(fencing_token)
            .execute(&mut *transaction)
            .await?;
        }

        sqlx::query(
            "UPDATE workflow_steps SET status = 'RUNNING', next_eligible_at = NULL, lease_owner = $2, lease_expires_at = $3, fencing_token = $4, current_attempt_id = $5, heartbeat_at = $6, version = version + 1, updated_at = clock_timestamp(), completed_at = NULL WHERE id = $1",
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
            input: resolved_input,
            attempt_id,
            attempt_number,
            worker_id,
            registration_generation: remote.map(|value| value.registration_generation),
            fencing_token,
            lease_expires_at: attempt.lease_expires_at,
            retry_policy,
            operation_key: candidate.operation_key,
            reclaimed: was_reclaimed,
            reconciliation_required: was_reclaimed && prior_handler_started,
        }))
    }

    pub async fn renew_lease(
        &self,
        claim: &ClaimedStep,
        lease_duration: Duration,
    ) -> Result<DateTime<Utc>, PersistenceError> {
        self.renew_lease_inner(claim, lease_duration, None).await
    }

    pub async fn renew_remote_lease(
        &self,
        claim: &ClaimedStep,
        lease_duration: Duration,
        authentication_fingerprint: [u8; 32],
    ) -> Result<DateTime<Utc>, PersistenceError> {
        self.renew_lease_inner(claim, lease_duration, Some(authentication_fingerprint))
            .await
    }

    pub async fn renew_remote_lease_by_attempt(
        &self,
        worker_id: WorkerId,
        registration_generation: u64,
        attempt_id: Uuid,
        fencing_token: i64,
        authentication_fingerprint: [u8; 32],
        lease_duration: Duration,
    ) -> Result<DateTime<Utc>, PersistenceError> {
        let generation = i64::try_from(registration_generation)
            .map_err(|_| PersistenceError::WorkerRegistrationLost)?;
        let mut transaction = self.pool.begin().await?;
        lock_remote_registration(
            &mut transaction,
            worker_id,
            generation,
            &authentication_fingerprint,
        )
        .await?;
        let mut claim = load_remote_claim(
            &mut transaction,
            worker_id,
            generation,
            attempt_id,
            fencing_token,
        )
        .await?;
        claim.retry_policy.handler_safety = remote_handler_safety(claim.handler_id.as_deref());
        transaction.commit().await?;
        self.renew_remote_lease(&claim, lease_duration, authentication_fingerprint)
            .await
    }

    async fn renew_lease_inner(
        &self,
        claim: &ClaimedStep,
        lease_duration: Duration,
        remote_fingerprint: Option<[u8; 32]>,
    ) -> Result<DateTime<Utc>, PersistenceError> {
        let lease_millis = validate_lease_duration(lease_duration)?;
        let mut transaction = self.pool.begin().await?;
        if let Some(fingerprint) = remote_fingerprint {
            let generation = claim
                .registration_generation
                .ok_or(PersistenceError::WorkerRegistrationLost)?;
            lock_remote_registration(&mut transaction, claim.worker_id, generation, &fingerprint)
                .await?;
        }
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

    pub async fn mark_handler_invocation_started(
        &self,
        claim: &ClaimedStep,
    ) -> Result<(), PersistenceError> {
        self.mark_handler_invocation_started_inner(claim, None)
            .await
    }

    pub async fn mark_remote_handler_invocation_started(
        &self,
        claim: &ClaimedStep,
        authentication_fingerprint: [u8; 32],
    ) -> Result<(), PersistenceError> {
        self.mark_handler_invocation_started_inner(claim, Some(authentication_fingerprint))
            .await
    }

    pub async fn mark_remote_handler_invocation_started_by_attempt(
        &self,
        worker_id: WorkerId,
        registration_generation: u64,
        attempt_id: Uuid,
        fencing_token: i64,
        authentication_fingerprint: [u8; 32],
    ) -> Result<(), PersistenceError> {
        let generation = i64::try_from(registration_generation)
            .map_err(|_| PersistenceError::WorkerRegistrationLost)?;
        let mut transaction = self.pool.begin().await?;
        lock_remote_registration(
            &mut transaction,
            worker_id,
            generation,
            &authentication_fingerprint,
        )
        .await?;
        let mut claim = load_remote_claim(
            &mut transaction,
            worker_id,
            generation,
            attempt_id,
            fencing_token,
        )
        .await?;
        claim.retry_policy.handler_safety = remote_handler_safety(claim.handler_id.as_deref());
        transaction.commit().await?;
        self.mark_remote_handler_invocation_started(&claim, authentication_fingerprint)
            .await
    }

    async fn mark_handler_invocation_started_inner(
        &self,
        claim: &ClaimedStep,
        remote_fingerprint: Option<[u8; 32]>,
    ) -> Result<(), PersistenceError> {
        let mut transaction = self.pool.begin().await?;
        if let Some(fingerprint) = remote_fingerprint {
            let generation = claim
                .registration_generation
                .ok_or(PersistenceError::WorkerRegistrationLost)?;
            lock_remote_registration(&mut transaction, claim.worker_id, generation, &fingerprint)
                .await?;
        }
        lock_valid_claim(&mut transaction, claim).await?;
        let authorization = validate_handler_authorization(&mut transaction, claim).await?;
        if matches!(&authorization, HandlerAuthorization::Reparked) {
            transaction.commit().await?;
            return Err(PersistenceError::ApprovalConflict);
        }
        let (
            policy_fingerprint,
            request_fingerprint,
            approval_id,
            policy_id,
            policy_version,
            decision,
        ) = match authorization {
            HandlerAuthorization::Unprotected => (None, None, None, None, None, None),
            HandlerAuthorization::Authorized {
                policy_fingerprint,
                request_fingerprint,
                approval_id,
                policy_id,
                policy_version,
                decision,
            } => (
                Some(policy_fingerprint.to_vec()),
                Some(request_fingerprint.to_vec()),
                approval_id,
                Some(policy_id),
                Some(policy_version),
                Some(decision),
            ),
            HandlerAuthorization::Reparked => unreachable!("handled above"),
        };
        let started = sqlx::query("UPDATE workflow_step_attempts SET handler_started_at = clock_timestamp(), authorization_policy_fingerprint = $2, authorization_request_fingerprint = $3, authorization_approval_id = $4 WHERE id = $1 AND status = 'RUNNING' AND handler_started_at IS NULL")
            .bind(claim.attempt_id)
            .bind(policy_fingerprint)
            .bind(request_fingerprint)
            .bind(approval_id)
            .execute(&mut *transaction)
            .await?;
        if started.rows_affected() > 0 {
            let sequence = next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
            let mut metadata = claim_event_metadata(claim);
            if let Some(object) = metadata.as_object_mut() {
                if let (Some(policy_id), Some(policy_version), Some(decision)) =
                    (policy_id, policy_version, decision)
                {
                    object.insert("policy_id".to_owned(), Value::String(policy_id));
                    object.insert("policy_version".to_owned(), json!(policy_version));
                    object.insert("policy_decision".to_owned(), Value::String(decision));
                }
                if let Some(approval_id) = approval_id {
                    object.insert("approval_id".to_owned(), json!(approval_id));
                }
            }
            insert_execution_event(
                &mut transaction,
                ExecutionEvent {
                    run_id: claim.workflow_run_id.as_uuid(),
                    step_id: Some(claim.step_id.as_uuid()),
                    sequence,
                    event_type: "step.handler_invocation_started",
                    previous_status: Some("RUNNING"),
                    new_status: Some("RUNNING"),
                    metadata,
                },
            )
            .await?;
        }
        transaction.commit().await?;
        Ok(())
    }

    pub async fn complete_step(
        &self,
        claim: &ClaimedStep,
        output: Value,
    ) -> Result<StepRecord, PersistenceError> {
        validate_json_size(&output)?;
        let mut transaction = self.pool.begin().await?;
        let updated = complete_step_in_transaction(&mut transaction, claim, output).await?;
        transaction.commit().await?;
        updated.try_into()
    }

    pub async fn complete_remote_step(
        &self,
        remote: RemoteTaskContext,
        output: Value,
    ) -> Result<Value, PersistenceError> {
        validate_json_size(&output)?;
        let generation = i64::try_from(remote.registration_generation)
            .map_err(|_| PersistenceError::WorkerRegistrationLost)?;
        let mut transaction = self.pool.begin().await?;
        lock_remote_registration(
            &mut transaction,
            remote.worker_id,
            generation,
            &remote.authentication_fingerprint,
        )
        .await?;
        if let Some(acknowledgement) = existing_remote_result(
            &mut transaction,
            remote.worker_id,
            generation,
            remote.attempt_id,
            remote.fencing_token,
            &remote.outcome_fingerprint,
        )
        .await?
        {
            transaction.commit().await?;
            return Ok(acknowledgement);
        }
        let claim = load_remote_claim(
            &mut transaction,
            remote.worker_id,
            generation,
            remote.attempt_id,
            remote.fencing_token,
        )
        .await?;
        if claim.handler_id.as_deref() == Some("python.agentrix.llm_model_call") {
            let durable_output: Option<Value> = query_scalar::<_, Value>(
                "SELECT sanitized_result FROM workflow_inference_attempts WHERE step_attempt_id = $1 AND status = 'SUCCEEDED'",
            )
            .bind(remote.attempt_id)
            .fetch_optional(&mut *transaction)
            .await?;
            if durable_output.as_ref() != Some(&output) {
                return Err(PersistenceError::InvalidTransition);
            }

            // An explicitly authorized inference retry may succeed after the
            // original attempt left the external operation in UNKNOWN. Only
            // resolve that operation from the current fenced attempt's durable
            // SUCCEEDED inference record; never infer success from a worker
            // result alone. Keep the original evidence and attempt history.
            let inference_id: Option<Uuid> = query_scalar(
                "SELECT id FROM workflow_inference_attempts WHERE step_attempt_id = $1 AND status = 'SUCCEEDED'",
            )
            .bind(remote.attempt_id)
            .fetch_optional(&mut *transaction)
            .await?;
            if let Some(inference_id) = inference_id {
                sqlx::query(
                    "UPDATE workflow_external_operations SET status = 'CONFIRMED_APPLIED', last_attempt_id = $3, result = $4, evidence = evidence || jsonb_build_object('resolution', 'authorized_inference_retry_succeeded', 'inference_attempt_id', $5::TEXT), version = version + 1, updated_at = clock_timestamp(), resolved_at = clock_timestamp() WHERE workflow_run_id = $1 AND step_id = $2 AND status = 'UNKNOWN'",
                )
                .bind(claim.workflow_run_id.as_uuid())
                .bind(claim.step_id.as_uuid())
                .bind(remote.attempt_id)
                .bind(&output)
                .bind(inference_id)
                .execute(&mut *transaction)
                .await?;
            }
        }
        let updated = complete_step_in_transaction(&mut transaction, &claim, output).await?;
        let acknowledgement = remote_acknowledgement(remote.attempt_id, None);
        insert_remote_result(
            &mut transaction,
            &claim,
            &remote.outcome_fingerprint,
            &acknowledgement,
        )
        .await?;
        transaction.commit().await?;
        let _ = updated;
        Ok(acknowledgement)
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
        AttemptStatus::Running
            .transition_to(attempt_status)
            .map_err(|_| PersistenceError::InvalidTransition)?;
        validate_error_code(Some(error_code))?;
        let mut transaction = self.pool.begin().await?;
        lock_valid_claim(&mut transaction, claim).await?;
        ensure_authorized_attempt(
            &mut transaction,
            claim.workflow_run_id.as_uuid(),
            claim.step_id.as_uuid(),
            claim.attempt_id,
            true,
        )
        .await?;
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

    pub async fn fail_step_with_retry(
        &self,
        claim: &ClaimedStep,
        attempt_status: AttemptStatus,
        error_code: &str,
        category: ExecutionErrorCategory,
        outcome: AttemptOutcomeCategory,
        retry_safe: bool,
    ) -> Result<RetryDecision, PersistenceError> {
        self.fail_step_with_retry_inner(
            claim,
            StepFailure {
                attempt_status,
                error_code,
                category,
                outcome,
                retry_safe,
            },
            None,
        )
        .await
        .map(|(decision, _)| decision)
    }

    pub async fn fail_remote_step_with_retry(
        &self,
        remote: RemoteTaskContext,
        error_code: &str,
        category: ExecutionErrorCategory,
    ) -> Result<Value, PersistenceError> {
        let generation = i64::try_from(remote.registration_generation)
            .map_err(|_| PersistenceError::WorkerRegistrationLost)?;
        let mut transaction = self.pool.begin().await?;
        lock_remote_registration(
            &mut transaction,
            remote.worker_id,
            generation,
            &remote.authentication_fingerprint,
        )
        .await?;
        if let Some(acknowledgement) = existing_remote_result(
            &mut transaction,
            remote.worker_id,
            generation,
            remote.attempt_id,
            remote.fencing_token,
            &remote.outcome_fingerprint,
        )
        .await?
        {
            transaction.commit().await?;
            return Ok(acknowledgement);
        }
        let claim = load_remote_claim(
            &mut transaction,
            remote.worker_id,
            generation,
            remote.attempt_id,
            remote.fencing_token,
        )
        .await?;
        if claim.handler_id.as_deref() == Some("python.agentrix.llm_model_call") {
            let inference_status: Option<String> = query_scalar(
                "SELECT status FROM workflow_inference_attempts WHERE step_attempt_id = $1",
            )
            .bind(remote.attempt_id)
            .fetch_optional(&mut *transaction)
            .await?;
            if matches!(
                inference_status.as_deref(),
                Some("DISPATCHED" | "OUTCOME_UNKNOWN")
            ) {
                sqlx::query("UPDATE workflow_inference_attempts SET status = 'OUTCOME_UNKNOWN', error_code = $2, updated_at = clock_timestamp() WHERE step_attempt_id = $1 AND status = 'DISPATCHED'")
                    .bind(remote.attempt_id)
                    .bind(error_code)
                    .execute(&mut *transaction)
                    .await?;
                if inference_status.as_deref() == Some("DISPATCHED") {
                    let inference_id: Uuid = query_scalar(
                        "SELECT id FROM workflow_inference_attempts WHERE step_attempt_id = $1",
                    )
                    .bind(remote.attempt_id)
                    .fetch_one(&mut *transaction)
                    .await?;
                    sqlx::query("INSERT INTO workflow_inference_events (inference_attempt_id, event_type, actor, metadata) VALUES ($1, 'outcome_unknown', 'coordinator', jsonb_build_object('reason', 'worker_reported_failure', 'error_code', $2::TEXT))")
                        .bind(inference_id)
                        .bind(error_code)
                        .execute(&mut *transaction)
                        .await?;
                }
                sqlx::query("UPDATE workflow_step_attempts SET status = 'AMBIGUOUS', outcome_category = 'AMBIGUOUS', retry_decision = 'BLOCKED_AMBIGUOUS', completed_at = clock_timestamp(), error_code = $2 WHERE id = $1 AND status = 'RUNNING'")
                    .bind(remote.attempt_id)
                    .bind(error_code)
                    .execute(&mut *transaction)
                    .await?;
                sqlx::query("UPDATE workflow_steps SET status = 'NEEDS_ATTENTION', error_code = 'external_outcome_unknown', next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, fencing_token = fencing_token + 1, version = version + 1, updated_at = clock_timestamp(), completed_at = NULL WHERE id = $1 AND workflow_run_id = $2")
                    .bind(claim.step_id.as_uuid())
                    .bind(claim.workflow_run_id.as_uuid())
                    .execute(&mut *transaction)
                    .await?;
                sqlx::query("UPDATE workflow_runs SET status = 'NEEDS_ATTENTION', error_code = 'external_outcome_unknown', version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND status = 'RUNNING'")
                    .bind(claim.workflow_run_id.as_uuid())
                    .execute(&mut *transaction)
                    .await?;
                let sequence =
                    next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
                insert_execution_event(&mut transaction, ExecutionEvent { run_id: claim.workflow_run_id.as_uuid(), step_id: Some(claim.step_id.as_uuid()), sequence, event_type: "step.outcome_ambiguous", previous_status: Some("RUNNING"), new_status: Some("NEEDS_ATTENTION"), metadata: json!({"attempt_id": remote.attempt_id, "error_code": error_code}) }).await?;
                let sequence =
                    next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
                insert_event(
                    &mut transaction,
                    claim.workflow_run_id.as_uuid(),
                    None,
                    sequence,
                    "workflow.needs_attention",
                    Some("RUNNING"),
                    Some("NEEDS_ATTENTION"),
                )
                .await?;
                let acknowledgement = remote_acknowledgement(
                    remote.attempt_id,
                    Some(RetryDecision::BlockedAmbiguous.as_str()),
                );
                insert_remote_result(
                    &mut transaction,
                    &claim,
                    &remote.outcome_fingerprint,
                    &acknowledgement,
                )
                .await?;
                transaction.commit().await?;
                return Ok(acknowledgement);
            }
        }
        transaction.commit().await?;
        let (_, acknowledgement) = self
            .fail_step_with_retry_inner(
                &claim,
                StepFailure {
                    attempt_status: AttemptStatus::Failed,
                    error_code,
                    category,
                    outcome: AttemptOutcomeCategory::KnownNoEffect,
                    retry_safe: true,
                },
                Some(RemoteSubmissionContext {
                    authentication_fingerprint: remote.authentication_fingerprint,
                    outcome_fingerprint: remote.outcome_fingerprint,
                }),
            )
            .await?;
        acknowledgement.ok_or(PersistenceError::CorruptState)
    }

    async fn fail_step_with_retry_inner(
        &self,
        claim: &ClaimedStep,
        failure: StepFailure<'_>,
        remote_submission: Option<RemoteSubmissionContext>,
    ) -> Result<(RetryDecision, Option<Value>), PersistenceError> {
        let StepFailure {
            attempt_status,
            error_code,
            category,
            mut outcome,
            mut retry_safe,
        } = failure;
        if !matches!(
            attempt_status,
            AttemptStatus::Failed | AttemptStatus::TimedOut
        ) {
            return Err(PersistenceError::InvalidTransition);
        }
        AttemptStatus::Running
            .transition_to(attempt_status)
            .map_err(|_| PersistenceError::InvalidTransition)?;
        validate_error_code(Some(error_code))?;

        let operation = query_as::<_, ExternalOperationRow>("SELECT workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, result, evidence, version, created_at, updated_at, resolved_at FROM workflow_external_operations WHERE step_id = $1")
            .bind(claim.step_id.as_uuid())
            .fetch_optional(&self.pool)
            .await?;
        let has_external_operation = operation.is_some();
        if remote_submission.is_some()
            && (has_external_operation || outcome != AttemptOutcomeCategory::KnownNoEffect)
        {
            return Err(PersistenceError::RemoteExecutionNotAllowed);
        }
        if let Some(operation) = operation {
            match operation
                .status
                .parse::<ExternalOperationStatus>()
                .map_err(|_| PersistenceError::CorruptState)?
            {
                ExternalOperationStatus::ConfirmedApplied => {
                    let result = operation.result.ok_or(PersistenceError::CorruptState)?;
                    self.complete_step(claim, result).await?;
                    return Ok((RetryDecision::CompletedFromEvidence, None));
                }
                ExternalOperationStatus::ConfirmedNotApplied => {
                    outcome = AttemptOutcomeCategory::ConfirmedNotApplied;
                    retry_safe = true;
                }
                ExternalOperationStatus::Declared | ExternalOperationStatus::Unknown => {
                    outcome = AttemptOutcomeCategory::Ambiguous;
                }
            }
        }

        if claim.retry_policy.handler_safety == agentrix_core::retry::HandlerRetrySafety::Pure
            && outcome == AttemptOutcomeCategory::Ambiguous
            && !has_external_operation
        {
            outcome = AttemptOutcomeCategory::KnownNoEffect;
            retry_safe = true;
        }

        if outcome == AttemptOutcomeCategory::Ambiguous {
            if retry_safe
                && claim.retry_policy.allows(category)
                && claim.attempt_number < i64::from(claim.retry_policy.max_attempts)
            {
                let attempt_number = u16::try_from(claim.attempt_number)
                    .map_err(|_| PersistenceError::CorruptState)?;
                let delay_ms = claim
                    .retry_policy
                    .delay_after_attempt(attempt_number, claim.step_id)
                    .ok_or(PersistenceError::InvalidRetryPolicy)?;
                let mut transaction = self.pool.begin().await?;
                lock_valid_claim(&mut transaction, claim).await?;
                if let Some(result) = confirmed_operation_result(&mut transaction, claim).await? {
                    transaction.rollback().await?;
                    self.complete_step(claim, result).await?;
                    return Ok((RetryDecision::CompletedFromEvidence, None));
                }
                StepStatus::Running
                    .transition_to(StepStatus::RetryWait)
                    .map_err(|_| PersistenceError::InvalidTransition)?;
                let due = sqlx::query("UPDATE workflow_steps SET status = 'RETRY_WAIT', error_code = $3, next_eligible_at = clock_timestamp() + ($4 * INTERVAL '1 millisecond'), lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2 RETURNING next_eligible_at")
                    .bind(claim.step_id.as_uuid())
                    .bind(claim.workflow_run_id.as_uuid())
                    .bind(error_code)
                    .bind(i64::try_from(delay_ms).map_err(|_| PersistenceError::InvalidRetryPolicy)?)
                    .fetch_one(&mut *transaction)
                    .await?;
                let due_at: DateTime<Utc> = due.try_get("next_eligible_at")?;
                let changed = sqlx::query("UPDATE workflow_step_attempts SET status = 'AMBIGUOUS', outcome_category = 'AMBIGUOUS', retry_decision = 'SCHEDULED', next_eligible_at = $2, completed_at = clock_timestamp(), error_code = $3 WHERE id = $1 AND status = 'RUNNING'")
                    .bind(claim.attempt_id)
                    .bind(due_at)
                    .bind(error_code)
                    .execute(&mut *transaction)
                    .await?;
                if changed.rows_affected() != 1 {
                    return Err(PersistenceError::LeaseLost);
                }
                sqlx::query("INSERT INTO workflow_external_operations (workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, evidence) VALUES ($1, $2, $3, 'UNKNOWN', $4, $4, '{\"reason\":\"ambiguous_retry_scheduled\"}'::jsonb) ON CONFLICT (step_id) DO UPDATE SET status = 'UNKNOWN', last_attempt_id = EXCLUDED.last_attempt_id, result = NULL, evidence = workflow_external_operations.evidence || EXCLUDED.evidence, version = workflow_external_operations.version + 1, updated_at = clock_timestamp(), resolved_at = NULL")
                    .bind(claim.workflow_run_id.as_uuid())
                    .bind(claim.step_id.as_uuid())
                    .bind(claim.operation_key)
                    .bind(claim.attempt_id)
                    .execute(&mut *transaction)
                    .await?;
                let sequence =
                    next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
                insert_execution_event(&mut transaction, ExecutionEvent { run_id: claim.workflow_run_id.as_uuid(), step_id: Some(claim.step_id.as_uuid()), sequence, event_type: "step.retry_scheduled", previous_status: Some("RUNNING"), new_status: Some("RETRY_WAIT"), metadata: json!({"attempt_id": claim.attempt_id, "attempt_number": claim.attempt_number, "error_category": category.as_str(), "outcome": "AMBIGUOUS", "next_eligible_at": due_at, "provider_idempotency_required": true}) }).await?;
                transaction.commit().await?;
                return Ok((RetryDecision::Scheduled, None));
            }
            let mut transaction = self.pool.begin().await?;
            lock_valid_claim(&mut transaction, claim).await?;
            if let Some(result) = confirmed_operation_result(&mut transaction, claim).await? {
                transaction.rollback().await?;
                self.complete_step(claim, result).await?;
                return Ok((RetryDecision::CompletedFromEvidence, None));
            }
            StepStatus::Running
                .transition_to(StepStatus::NeedsAttention)
                .map_err(|_| PersistenceError::InvalidTransition)?;
            WorkflowStatus::Running
                .transition_to(WorkflowStatus::NeedsAttention)
                .map_err(|_| PersistenceError::InvalidTransition)?;
            let changed = sqlx::query("UPDATE workflow_step_attempts SET status = 'AMBIGUOUS', outcome_category = 'AMBIGUOUS', retry_decision = 'BLOCKED_AMBIGUOUS', completed_at = clock_timestamp(), error_code = $2 WHERE id = $1 AND status = 'RUNNING'")
                .bind(claim.attempt_id)
                .bind(error_code)
                .execute(&mut *transaction)
                .await?;
            if changed.rows_affected() != 1 {
                return Err(PersistenceError::LeaseLost);
            }
            sqlx::query("INSERT INTO workflow_external_operations (workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, evidence) VALUES ($1, $2, $3, 'UNKNOWN', $4, $4, '{\"reason\":\"ambiguous_handler_outcome\"}'::jsonb) ON CONFLICT (step_id) DO UPDATE SET status = 'UNKNOWN', last_attempt_id = EXCLUDED.last_attempt_id, result = NULL, evidence = workflow_external_operations.evidence || EXCLUDED.evidence, version = workflow_external_operations.version + 1, updated_at = clock_timestamp(), resolved_at = NULL")
                .bind(claim.workflow_run_id.as_uuid())
                .bind(claim.step_id.as_uuid())
                .bind(claim.operation_key)
                .bind(claim.attempt_id)
                .execute(&mut *transaction)
                .await?;
            sqlx::query("UPDATE workflow_steps SET status = 'NEEDS_ATTENTION', error_code = $3, next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, fencing_token = fencing_token + 1, version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2")
                .bind(claim.step_id.as_uuid())
                .bind(claim.workflow_run_id.as_uuid())
                .bind(error_code)
                .execute(&mut *transaction)
                .await?;
            sqlx::query("UPDATE workflow_runs SET status = 'NEEDS_ATTENTION', error_code = 'external_outcome_unknown', version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND status = 'RUNNING'")
                .bind(claim.workflow_run_id.as_uuid())
                .execute(&mut *transaction)
                .await?;
            let sequence = next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
            insert_execution_event(
                &mut transaction,
                ExecutionEvent {
                    run_id: claim.workflow_run_id.as_uuid(),
                    step_id: Some(claim.step_id.as_uuid()),
                    sequence,
                    event_type: "step.outcome_ambiguous",
                    previous_status: Some("RUNNING"),
                    new_status: Some("NEEDS_ATTENTION"),
                    metadata: json!({"error_code": error_code, "attempt_id": claim.attempt_id}),
                },
            )
            .await?;
            let sequence = next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
            insert_event(
                &mut transaction,
                claim.workflow_run_id.as_uuid(),
                None,
                sequence,
                "workflow.needs_attention",
                Some("RUNNING"),
                Some("NEEDS_ATTENTION"),
            )
            .await?;
            transaction.commit().await?;
            return Ok((RetryDecision::BlockedAmbiguous, None));
        }

        let can_schedule = retry_safe
            && claim.retry_policy.allows(category)
            && claim.attempt_number < i64::from(claim.retry_policy.max_attempts);
        if can_schedule {
            let attempt_number =
                u16::try_from(claim.attempt_number).map_err(|_| PersistenceError::CorruptState)?;
            let delay_ms = claim
                .retry_policy
                .delay_after_attempt(attempt_number, claim.step_id)
                .ok_or(PersistenceError::InvalidRetryPolicy)?;
            let mut transaction = self.pool.begin().await?;
            if let Some(remote) = &remote_submission {
                let generation = claim
                    .registration_generation
                    .ok_or(PersistenceError::WorkerRegistrationLost)?;
                lock_remote_registration(
                    &mut transaction,
                    claim.worker_id,
                    generation,
                    &remote.authentication_fingerprint,
                )
                .await?;
                if let Some(acknowledgement) = existing_remote_result(
                    &mut transaction,
                    claim.worker_id,
                    generation,
                    claim.attempt_id,
                    claim.fencing_token,
                    &remote.outcome_fingerprint,
                )
                .await?
                {
                    let decision = retry_decision_from_ack(&acknowledgement)?;
                    transaction.commit().await?;
                    return Ok((decision, Some(acknowledgement)));
                }
            }
            lock_valid_claim(&mut transaction, claim).await?;
            if let Some(result) = confirmed_operation_result(&mut transaction, claim).await? {
                transaction.rollback().await?;
                self.complete_step(claim, result).await?;
                return Ok((RetryDecision::CompletedFromEvidence, None));
            }
            StepStatus::Running
                .transition_to(StepStatus::RetryWait)
                .map_err(|_| PersistenceError::InvalidTransition)?;
            let row = sqlx::query("UPDATE workflow_steps SET status = 'RETRY_WAIT', error_code = $3, next_eligible_at = clock_timestamp() + ($4 * INTERVAL '1 millisecond'), lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, version = version + 1, updated_at = clock_timestamp(), completed_at = NULL WHERE id = $1 AND workflow_run_id = $2 RETURNING next_eligible_at")
                .bind(claim.step_id.as_uuid())
                .bind(claim.workflow_run_id.as_uuid())
                .bind(error_code)
                .bind(i64::try_from(delay_ms).map_err(|_| PersistenceError::InvalidRetryPolicy)?)
                .fetch_one(&mut *transaction)
                .await?;
            let next_eligible_at: DateTime<Utc> = row.try_get("next_eligible_at")?;
            let changed = sqlx::query("UPDATE workflow_step_attempts SET status = $2, outcome_category = $3, retry_decision = 'SCHEDULED', next_eligible_at = $4, completed_at = clock_timestamp(), error_code = $5 WHERE id = $1 AND status = 'RUNNING'")
                .bind(claim.attempt_id)
                .bind(attempt_status.as_str())
                .bind(outcome.as_str())
                .bind(next_eligible_at)
                .bind(error_code)
                .execute(&mut *transaction)
                .await?;
            if changed.rows_affected() != 1 {
                return Err(PersistenceError::LeaseLost);
            }
            let sequence = next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
            insert_execution_event(&mut transaction, ExecutionEvent { run_id: claim.workflow_run_id.as_uuid(), step_id: Some(claim.step_id.as_uuid()), sequence, event_type: "step.retry_scheduled", previous_status: Some("RUNNING"), new_status: Some("RETRY_WAIT"), metadata: json!({"attempt_id": claim.attempt_id, "attempt_number": claim.attempt_number, "error_category": category.as_str(), "next_eligible_at": next_eligible_at}) }).await?;
            let acknowledgement =
                remote_acknowledgement(claim.attempt_id, Some(RetryDecision::Scheduled.as_str()));
            if let Some(remote) = &remote_submission {
                insert_remote_result(
                    &mut transaction,
                    claim,
                    &remote.outcome_fingerprint,
                    &acknowledgement,
                )
                .await?;
            }
            transaction.commit().await?;
            return Ok((
                RetryDecision::Scheduled,
                remote_submission.map(|_| acknowledgement),
            ));
        }

        let decision = if retry_safe
            && claim.retry_policy.allows(category)
            && claim.attempt_number >= i64::from(claim.retry_policy.max_attempts)
        {
            RetryDecision::Exhausted
        } else {
            RetryDecision::NotRetryable
        };
        let mut transaction = self.pool.begin().await?;
        if let Some(remote) = &remote_submission {
            let generation = claim
                .registration_generation
                .ok_or(PersistenceError::WorkerRegistrationLost)?;
            lock_remote_registration(
                &mut transaction,
                claim.worker_id,
                generation,
                &remote.authentication_fingerprint,
            )
            .await?;
            if let Some(acknowledgement) = existing_remote_result(
                &mut transaction,
                claim.worker_id,
                generation,
                claim.attempt_id,
                claim.fencing_token,
                &remote.outcome_fingerprint,
            )
            .await?
            {
                let decision = retry_decision_from_ack(&acknowledgement)?;
                transaction.commit().await?;
                return Ok((decision, Some(acknowledgement)));
            }
        }
        lock_valid_claim(&mut transaction, claim).await?;
        if let Some(result) = confirmed_operation_result(&mut transaction, claim).await? {
            transaction.rollback().await?;
            self.complete_step(claim, result).await?;
            return Ok((RetryDecision::CompletedFromEvidence, None));
        }
        StepStatus::Running
            .transition_to(StepStatus::Failed)
            .map_err(|_| PersistenceError::InvalidTransition)?;
        WorkflowStatus::Running
            .transition_to(WorkflowStatus::Failed)
            .map_err(|_| PersistenceError::InvalidTransition)?;
        let changed = sqlx::query("UPDATE workflow_step_attempts SET status = $2, outcome_category = $3, retry_decision = $4, completed_at = clock_timestamp(), error_code = $5 WHERE id = $1 AND status = 'RUNNING'")
            .bind(claim.attempt_id)
            .bind(attempt_status.as_str())
            .bind(outcome.as_str())
            .bind(decision.as_str())
            .bind(error_code)
            .execute(&mut *transaction)
            .await?;
        if changed.rows_affected() != 1 {
            return Err(PersistenceError::LeaseLost);
        }
        sqlx::query("UPDATE workflow_steps SET status = 'FAILED', error_code = $3, next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2")
            .bind(claim.step_id.as_uuid())
            .bind(claim.workflow_run_id.as_uuid())
            .bind(if decision == RetryDecision::Exhausted { "retry_exhausted" } else { error_code })
            .execute(&mut *transaction)
            .await?;
        let sequence = next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
        insert_execution_event(&mut transaction, ExecutionEvent { run_id: claim.workflow_run_id.as_uuid(), step_id: Some(claim.step_id.as_uuid()), sequence, event_type: if decision == RetryDecision::Exhausted { "step.retry_exhausted" } else if attempt_status == AttemptStatus::TimedOut { "step.timed_out" } else { "step.failed" }, previous_status: Some("RUNNING"), new_status: Some("FAILED"), metadata: json!({"error_code": error_code, "attempt_id": claim.attempt_id, "retry_decision": decision.as_str()}) }).await?;
        cancel_pending_steps(
            &mut transaction,
            claim.workflow_run_id.as_uuid(),
            "workflow_failed",
        )
        .await?;
        sqlx::query("UPDATE workflow_runs SET status = 'FAILED', error_code = 'step_failed', version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND status = 'RUNNING'")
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
        let acknowledgement = remote_acknowledgement(claim.attempt_id, Some(decision.as_str()));
        if let Some(remote) = &remote_submission {
            insert_remote_result(
                &mut transaction,
                claim,
                &remote.outcome_fingerprint,
                &acknowledgement,
            )
            .await?;
        }
        transaction.commit().await?;
        Ok((decision, remote_submission.map(|_| acknowledgement)))
    }

    pub async fn declare_external_operation(
        &self,
        claim: &ClaimedStep,
    ) -> Result<ExternalOperationRecord, PersistenceError> {
        let mut transaction = self.pool.begin().await?;
        lock_valid_claim(&mut transaction, claim).await?;
        let existing = query_as::<_, ExternalOperationRow>("SELECT workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, result, evidence, version, created_at, updated_at, resolved_at FROM workflow_external_operations WHERE step_id = $1 FOR UPDATE")
            .bind(claim.step_id.as_uuid())
            .fetch_optional(&mut *transaction)
            .await?;
        let (row, previous_status, should_emit_event) = if let Some(row) = existing {
            if row.operation_key != claim.operation_key
                || row.status == ExternalOperationStatus::ConfirmedApplied.as_str()
            {
                return Err(PersistenceError::ExternalOperationConflict);
            }
            if row.last_attempt_id == claim.attempt_id {
                (row, None, false)
            } else {
                let previous_status = row.status.clone();
                let updated = query_as::<_, ExternalOperationRow>("UPDATE workflow_external_operations SET status = CASE WHEN status = 'CONFIRMED_NOT_APPLIED' THEN 'DECLARED' ELSE status END, last_attempt_id = $2, result = NULL, version = version + 1, updated_at = clock_timestamp(), resolved_at = CASE WHEN status = 'CONFIRMED_NOT_APPLIED' THEN NULL ELSE resolved_at END WHERE step_id = $1 RETURNING workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, result, evidence, version, created_at, updated_at, resolved_at")
                    .bind(claim.step_id.as_uuid())
                    .bind(claim.attempt_id)
                    .fetch_one(&mut *transaction)
                    .await?;
                (updated, Some(previous_status), true)
            }
        } else {
            (
                query_as::<_, ExternalOperationRow>("INSERT INTO workflow_external_operations (workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id) VALUES ($1, $2, $3, 'DECLARED', $4, $4) RETURNING workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, result, evidence, version, created_at, updated_at, resolved_at")
                    .bind(claim.workflow_run_id.as_uuid())
                    .bind(claim.step_id.as_uuid())
                    .bind(claim.operation_key)
                    .bind(claim.attempt_id)
                    .fetch_one(&mut *transaction)
                    .await?,
                None,
                true,
            )
        };
        if should_emit_event {
            let sequence = next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
            insert_execution_event(
                &mut transaction,
                ExecutionEvent {
                    run_id: claim.workflow_run_id.as_uuid(),
                    step_id: Some(claim.step_id.as_uuid()),
                    sequence,
                    event_type: "external_operation.declared",
                    previous_status: previous_status.as_deref(),
                    new_status: Some(row.status.as_str()),
                    metadata: json!({"attempt_id": claim.attempt_id}),
                },
            )
            .await?;
        }
        transaction.commit().await?;
        row.try_into()
    }

    pub async fn record_external_outcome(
        &self,
        claim: &ClaimedStep,
        status: ExternalOperationStatus,
        result: Option<Value>,
        evidence: Value,
    ) -> Result<ExternalOperationRecord, PersistenceError> {
        if !matches!(
            status,
            ExternalOperationStatus::ConfirmedApplied
                | ExternalOperationStatus::ConfirmedNotApplied
                | ExternalOperationStatus::Unknown
        ) || (status == ExternalOperationStatus::ConfirmedApplied) != result.is_some()
            || !evidence.is_object()
        {
            return Err(PersistenceError::ExternalOperationConflict);
        }
        let result = result.map(redact_sensitive_json);
        validate_optional_payload(result.as_ref())?;
        let evidence = redact_sensitive_json(evidence);
        validate_json_size(&evidence)?;
        let mut transaction = self.pool.begin().await?;
        lock_valid_claim(&mut transaction, claim).await?;
        let prior = query_as::<_, ExternalOperationRow>("SELECT workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, result, evidence, version, created_at, updated_at, resolved_at FROM workflow_external_operations WHERE step_id = $1 FOR UPDATE")
            .bind(claim.step_id.as_uuid())
            .fetch_optional(&mut *transaction)
            .await?
            .ok_or(PersistenceError::ExternalOperationNotFound)?;
        if prior.operation_key != claim.operation_key
            || prior.status == ExternalOperationStatus::ConfirmedApplied.as_str()
            || (status == ExternalOperationStatus::ConfirmedApplied && result.is_none())
        {
            return Err(PersistenceError::ExternalOperationConflict);
        }
        let row = query_as::<_, ExternalOperationRow>("UPDATE workflow_external_operations SET status = $2, last_attempt_id = $3, result = $4, evidence = $5, version = version + 1, updated_at = clock_timestamp(), resolved_at = CASE WHEN $2 IN ('CONFIRMED_APPLIED', 'CONFIRMED_NOT_APPLIED') THEN clock_timestamp() ELSE NULL END WHERE step_id = $1 RETURNING workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, result, evidence, version, created_at, updated_at, resolved_at")
            .bind(claim.step_id.as_uuid())
            .bind(status.as_str())
            .bind(claim.attempt_id)
            .bind(result.clone())
            .bind(&evidence)
            .fetch_one(&mut *transaction)
            .await?;
        let sequence = next_sequence(&mut transaction, claim.workflow_run_id.as_uuid()).await?;
        insert_execution_event(
            &mut transaction,
            ExecutionEvent {
                run_id: claim.workflow_run_id.as_uuid(),
                step_id: Some(claim.step_id.as_uuid()),
                sequence,
                event_type: "external_operation.outcome_observed",
                previous_status: Some(&prior.status),
                new_status: Some(status.as_str()),
                metadata: json!({"attempt_id": claim.attempt_id, "evidence": evidence}),
            },
        )
        .await?;
        transaction.commit().await?;
        row.try_into()
    }

    pub async fn get_external_operation(
        &self,
        run_id: RunId,
        step_id: StepId,
    ) -> Result<ExternalOperationRecord, PersistenceError> {
        query_as::<_, ExternalOperationRow>("SELECT workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, result, evidence, version, created_at, updated_at, resolved_at FROM workflow_external_operations WHERE workflow_run_id = $1 AND step_id = $2")
            .bind(run_id.as_uuid())
            .bind(step_id.as_uuid())
            .fetch_optional(&self.pool)
            .await?
            .ok_or(PersistenceError::ExternalOperationNotFound)?
            .try_into()
    }

    pub async fn resolve_external_operation(
        &self,
        run_id: RunId,
        step_id: StepId,
        expected_operation_version: i64,
        status: ExternalOperationStatus,
        result: Option<Value>,
        evidence: Value,
    ) -> Result<StepRecord, PersistenceError> {
        validate_version(expected_operation_version)?;
        if !matches!(
            status,
            ExternalOperationStatus::ConfirmedApplied
                | ExternalOperationStatus::ConfirmedNotApplied
        ) || (status == ExternalOperationStatus::ConfirmedApplied) != result.is_some()
            || !evidence.is_object()
        {
            return Err(PersistenceError::ExternalOperationConflict);
        }
        let result = result.map(redact_sensitive_json);
        validate_optional_payload(result.as_ref())?;
        let evidence = redact_sensitive_json(evidence);
        validate_json_size(&evidence)?;
        let mut transaction = self.pool.begin().await?;
        let workflow: WorkflowRow = query_as("SELECT id, name, status, input, output, error_code, created_at, updated_at, completed_at, version FROM workflow_runs WHERE id = $1 FOR UPDATE")
            .bind(run_id.as_uuid())
            .fetch_optional(&mut *transaction)
            .await?
            .ok_or(PersistenceError::NotFound)?;
        let workflow_status: WorkflowStatus = workflow
            .status
            .parse()
            .map_err(|_| PersistenceError::CorruptState)?;
        if workflow_status != WorkflowStatus::NeedsAttention {
            return Err(PersistenceError::ExternalOperationConflict);
        }
        let operation = query_as::<_, ExternalOperationRow>("SELECT workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, result, evidence, version, created_at, updated_at, resolved_at FROM workflow_external_operations WHERE workflow_run_id = $1 AND step_id = $2 FOR UPDATE")
            .bind(run_id.as_uuid())
            .bind(step_id.as_uuid())
            .fetch_optional(&mut *transaction)
            .await?
            .ok_or(PersistenceError::ExternalOperationNotFound)?;
        if operation.version != expected_operation_version
            || operation.status != ExternalOperationStatus::Unknown.as_str()
        {
            return Err(PersistenceError::VersionConflict);
        }
        let step = query_as::<_, StepRow>("SELECT id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version, retry_policy, next_eligible_at, operation_key FROM workflow_steps WHERE workflow_run_id = $1 AND id = $2 FOR UPDATE")
            .bind(run_id.as_uuid())
            .bind(step_id.as_uuid())
            .fetch_optional(&mut *transaction)
            .await?
            .ok_or(PersistenceError::NotFound)?;
        if step.status != StepStatus::NeedsAttention.as_str() {
            return Err(PersistenceError::ExternalOperationConflict);
        }
        if operation.operation_key != step.operation_key {
            return Err(PersistenceError::ExternalOperationConflict);
        }
        ensure_authorized_attempt(
            &mut transaction,
            run_id.as_uuid(),
            step_id.as_uuid(),
            operation.last_attempt_id,
            true,
        )
        .await?;
        let retry_policy: RetryPolicy = serde_json::from_value(step.retry_policy.clone())
            .map_err(|_| PersistenceError::CorruptState)?;
        let target_step_status = if status == ExternalOperationStatus::ConfirmedApplied {
            StepStatus::Completed
        } else {
            let attempts: i64 =
                query_scalar("SELECT count(*) FROM workflow_step_attempts WHERE step_id = $1")
                    .bind(step_id.as_uuid())
                    .fetch_one(&mut *transaction)
                    .await?;
            if attempts >= i64::from(retry_policy.max_attempts) {
                return Err(PersistenceError::ExternalOperationConflict);
            }
            StepStatus::RetryWait
        };
        StepStatus::NeedsAttention
            .transition_to(target_step_status)
            .map_err(|_| PersistenceError::InvalidTransition)?;
        let operation_update = sqlx::query("UPDATE workflow_external_operations SET status = $3, result = $4, evidence = $5, version = version + 1, updated_at = clock_timestamp(), resolved_at = clock_timestamp() WHERE workflow_run_id = $1 AND step_id = $2 AND version = $6")
            .bind(run_id.as_uuid())
            .bind(step_id.as_uuid())
            .bind(status.as_str())
            .bind(result.clone())
            .bind(&evidence)
            .bind(expected_operation_version)
            .execute(&mut *transaction)
            .await?;
        if operation_update.rows_affected() != 1 {
            return Err(PersistenceError::VersionConflict);
        }
        let updated_step = query_as::<_, StepRow>("UPDATE workflow_steps SET status = $3, output = CASE WHEN $3 = 'COMPLETED' THEN $4 ELSE output END, error_code = NULL, next_eligible_at = CASE WHEN $3 = 'RETRY_WAIT' THEN clock_timestamp() ELSE NULL END, version = version + 1, updated_at = clock_timestamp(), completed_at = CASE WHEN $3 = 'COMPLETED' THEN clock_timestamp() ELSE NULL END WHERE workflow_run_id = $1 AND id = $2 RETURNING id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version, retry_policy, next_eligible_at, operation_key")
            .bind(run_id.as_uuid())
            .bind(step_id.as_uuid())
            .bind(target_step_status.as_str())
            .bind(result)
            .fetch_one(&mut *transaction)
            .await?;
        let sequence = next_sequence(&mut transaction, run_id.as_uuid()).await?;
        insert_execution_event(
            &mut transaction,
            ExecutionEvent {
                run_id: run_id.as_uuid(),
                step_id: Some(step_id.as_uuid()),
                sequence,
                event_type: "external_operation.manually_resolved",
                previous_status: Some(ExternalOperationStatus::Unknown.as_str()),
                new_status: Some(status.as_str()),
                metadata: json!({"evidence": evidence}),
            },
        )
        .await?;
        let sequence = next_sequence(&mut transaction, run_id.as_uuid()).await?;
        insert_execution_event(
            &mut transaction,
            ExecutionEvent {
                run_id: run_id.as_uuid(),
                step_id: Some(step_id.as_uuid()),
                sequence,
                event_type: "step.resolved_from_external_evidence",
                previous_status: Some(StepStatus::NeedsAttention.as_str()),
                new_status: Some(target_step_status.as_str()),
                metadata: json!({"step_id": step_id}),
            },
        )
        .await?;
        let unfinished: i64 = query_scalar("SELECT count(*) FROM workflow_steps WHERE workflow_run_id = $1 AND status <> 'COMPLETED'")
            .bind(run_id.as_uuid())
            .fetch_one(&mut *transaction)
            .await?;
        let target_workflow_status = if unfinished == 0 {
            WorkflowStatus::Completed
        } else {
            WorkflowStatus::Running
        };
        workflow_status
            .transition_to(target_workflow_status)
            .map_err(|_| PersistenceError::InvalidTransition)?;
        let updated_workflow = query_as::<_, WorkflowRow>("UPDATE workflow_runs SET status = $2, error_code = NULL, version = version + 1, updated_at = clock_timestamp(), completed_at = CASE WHEN $2 = 'COMPLETED' THEN clock_timestamp() ELSE NULL END WHERE id = $1 AND status = 'NEEDS_ATTENTION' RETURNING id, name, status, input, output, error_code, created_at, updated_at, completed_at, version")
            .bind(run_id.as_uuid())
            .bind(target_workflow_status.as_str())
            .fetch_one(&mut *transaction)
            .await?;
        let sequence = next_sequence(&mut transaction, run_id.as_uuid()).await?;
        insert_event(
            &mut transaction,
            run_id.as_uuid(),
            None,
            sequence,
            "workflow.resolved",
            Some(WorkflowStatus::NeedsAttention.as_str()),
            Some(target_workflow_status.as_str()),
        )
        .await?;
        transaction.commit().await?;
        let _ = updated_workflow;
        updated_step.try_into()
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
            "SELECT id, ordinal, name, handler_id, status, input, fencing_token, current_attempt_id, retry_policy, operation_key, next_eligible_at FROM workflow_steps WHERE workflow_run_id = $1 AND status IN ('PENDING', 'RUNNING', 'RETRY_WAIT', 'NEEDS_ATTENTION', 'WAITING_APPROVAL') ORDER BY ordinal FOR UPDATE",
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
            supersede_unused_step_approvals(
                &mut transaction,
                run_id.as_uuid(),
                step.id,
                "workflow_cancelled",
            )
            .await?;
            if let Some(attempt_id) = step.current_attempt_id {
                let handler_started: bool = query_scalar(
                    "SELECT handler_started_at IS NOT NULL FROM workflow_step_attempts WHERE id = $1 FOR UPDATE",
                )
                .bind(attempt_id)
                .fetch_one(&mut *transaction)
                .await?;
                AttemptStatus::Running
                    .transition_to(AttemptStatus::Cancelled)
                    .map_err(|_| PersistenceError::InvalidTransition)?;
                let changed = sqlx::query(
                    "UPDATE workflow_step_attempts SET status = 'CANCELLED', outcome_category = $2, retry_decision = 'NOT_RETRYABLE', completed_at = clock_timestamp(), error_code = 'workflow_cancelled' WHERE id = $1 AND status = 'RUNNING'",
                )
                .bind(attempt_id)
                .bind(if handler_started { "CANCELLED" } else { "NOT_INVOKED" })
                .execute(&mut *transaction)
                .await?;
                if changed.rows_affected() != 1 {
                    return Err(PersistenceError::CorruptState);
                }
                let policy: RetryPolicy = serde_json::from_value(step.retry_policy.clone())
                    .map_err(|_| PersistenceError::CorruptState)?;
                if handler_started
                    && policy.handler_safety != agentrix_core::retry::HandlerRetrySafety::Pure
                {
                    let previous_operation_status = query_scalar::<_, String>(
                        "SELECT status FROM workflow_external_operations WHERE step_id = $1 FOR UPDATE",
                    )
                    .bind(step.id)
                    .fetch_optional(&mut *transaction)
                    .await?;
                    if !matches!(
                        previous_operation_status.as_deref(),
                        Some("CONFIRMED_APPLIED" | "CONFIRMED_NOT_APPLIED")
                    ) {
                        sqlx::query("INSERT INTO workflow_external_operations (workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, evidence) VALUES ($1, $2, $3, 'UNKNOWN', $4, $4, '{\"reason\":\"workflow_cancelled_after_handler_invocation\"}'::jsonb) ON CONFLICT (step_id) DO UPDATE SET status = 'UNKNOWN', last_attempt_id = EXCLUDED.last_attempt_id, result = NULL, evidence = workflow_external_operations.evidence || EXCLUDED.evidence, version = workflow_external_operations.version + 1, updated_at = clock_timestamp(), resolved_at = NULL")
                            .bind(run_id.as_uuid())
                            .bind(step.id)
                            .bind(step.operation_key)
                            .bind(attempt_id)
                            .execute(&mut *transaction)
                            .await?;
                        let sequence = next_sequence(&mut transaction, run_id.as_uuid()).await?;
                        insert_execution_event(
                            &mut transaction,
                            ExecutionEvent {
                                run_id: run_id.as_uuid(),
                                step_id: Some(step.id),
                                sequence,
                                event_type: "external_operation.cancellation_ambiguous",
                                previous_status: previous_operation_status.as_deref(),
                                new_status: Some("UNKNOWN"),
                                metadata: json!({"attempt_id": attempt_id}),
                            },
                        )
                        .await?;
                    }
                }
            }
            sqlx::query(
                "UPDATE workflow_steps SET status = 'CANCELLED', error_code = 'workflow_cancelled', next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, fencing_token = CASE WHEN status = 'RUNNING' THEN fencing_token + 1 ELSE fencing_token END, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1",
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
            "SELECT id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at, completed_at, error_code, outcome_category, retry_decision, next_eligible_at, lease_lost_at, handler_started_at FROM workflow_step_attempts WHERE workflow_run_id = $1 AND step_id = $2 ORDER BY attempt_number LIMIT $3",
        )
        .bind(run_id.as_uuid())
        .bind(step_id.as_uuid())
        .bind(limit)
        .fetch_all(&self.pool)
        .await?;
        rows.into_iter().map(TryInto::try_into).collect()
    }

    pub async fn latest_attempt(
        &self,
        run_id: RunId,
    ) -> Result<Option<StepAttemptRecord>, PersistenceError> {
        let row = query_as::<_, AttemptRow>(
            "SELECT id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at, completed_at, error_code, outcome_category, retry_decision, next_eligible_at, lease_lost_at, handler_started_at FROM workflow_step_attempts WHERE workflow_run_id = $1 ORDER BY started_at DESC, attempt_number DESC, id DESC LIMIT 1",
        )
        .bind(run_id.as_uuid())
        .fetch_optional(&self.pool)
        .await?;
        row.map(TryInto::try_into).transpose()
    }
}

fn remap_dataflow_references(
    value: &mut Value,
    step_ids: &HashMap<Uuid, Uuid>,
) -> Result<(), PersistenceError> {
    match value {
        Value::Object(object) if object.contains_key("$agentrix_ref") => {
            let envelope = object
                .get_mut("$agentrix_ref")
                .and_then(Value::as_object_mut)
                .ok_or(PersistenceError::ReplayNotEligible)?;
            if envelope.get("version").and_then(Value::as_u64) != Some(1) {
                return Err(PersistenceError::ReplayNotEligible);
            }
            let source = envelope
                .get_mut("source")
                .and_then(Value::as_object_mut)
                .ok_or(PersistenceError::ReplayNotEligible)?;
            if source.get("kind").and_then(Value::as_str) == Some("step_output") {
                let raw_id = source
                    .get("step_id")
                    .and_then(Value::as_str)
                    .ok_or(PersistenceError::ReplayNotEligible)?;
                let source_id =
                    Uuid::parse_str(raw_id).map_err(|_| PersistenceError::ReplayNotEligible)?;
                let replay_id = step_ids
                    .get(&source_id)
                    .ok_or(PersistenceError::ReplayNotEligible)?;
                source.insert("step_id".to_owned(), Value::String(replay_id.to_string()));
            }
            Ok(())
        }
        Value::Object(object) => object
            .values_mut()
            .try_for_each(|nested| remap_dataflow_references(nested, step_ids)),
        Value::Array(values) => values
            .iter_mut()
            .try_for_each(|nested| remap_dataflow_references(nested, step_ids)),
        _ => Ok(()),
    }
}

const TRACE_KNOWN_LIMITATIONS: [&str; 5] = [
    "worker_process_death_not_proven_by_lease_expiry",
    "otel_exporter_health_not_persisted",
    "unmanaged_operations_not_observed_by_contract",
    "distributed_recording_not_linked",
    "diagnostic_timestamps_are_database_receipt_times",
];

fn trace_completeness_from_evidence(
    attempt_count: i64,
    diagnostic_attempt_count: i64,
    capture_complete: Option<bool>,
    has_drops: bool,
    attempt_root_count: i64,
) -> DiagnosticTraceCompleteness {
    let mut reason_codes = Vec::new();
    let status = if attempt_count == 0 {
        reason_codes.push("no_attempts");
        "unavailable"
    } else if diagnostic_attempt_count == 0 {
        reason_codes.push("no_diagnostic_spans_available");
        "unavailable"
    } else {
        if attempt_count > diagnostic_attempt_count {
            reason_codes.push("diagnostic_evidence_missing_for_attempts");
        } else if attempt_count < diagnostic_attempt_count {
            reason_codes.push("diagnostic_attempt_count_mismatch");
        }
        if diagnostic_attempt_count > attempt_root_count {
            reason_codes.push("attempt_root_missing");
        }
        match capture_complete {
            Some(true) => {}
            Some(false) => reason_codes.push("worker_reported_incomplete_capture"),
            None => reason_codes.push("capture_completeness_unknown"),
        }
        if has_drops {
            reason_codes.push("worker_reported_dropped_events");
        }
        if reason_codes.is_empty() {
            "complete"
        } else {
            "partial"
        }
    };

    DiagnosticTraceCompleteness {
        status,
        reason_codes,
        known_limitations: TRACE_KNOWN_LIMITATIONS.to_vec(),
    }
}

async fn validate_handler_authorization(
    transaction: &mut Transaction<'_, Postgres>,
    claim: &ClaimedStep,
) -> Result<HandlerAuthorization, PersistenceError> {
    use crate::policy::{PolicyDecision, WorkflowPolicy};

    type HandlerStartReceiptRow = (
        Option<DateTime<Utc>>,
        Option<Vec<u8>>,
        Option<Vec<u8>>,
        Option<Uuid>,
    );
    let started: Option<HandlerStartReceiptRow> = query_as(
        "SELECT handler_started_at, authorization_policy_fingerprint, authorization_request_fingerprint, authorization_approval_id FROM workflow_step_attempts WHERE id = $1 AND status = 'RUNNING' FOR UPDATE",
    )
    .bind(claim.attempt_id)
    .fetch_optional(&mut **transaction)
    .await?;
    let (handler_started_at, receipt_fingerprint, receipt_request_fingerprint, receipt_approval_id) =
        started.ok_or(PersistenceError::LeaseLost)?;
    let policy_json =
        query_scalar::<_, Option<Value>>("SELECT policy FROM workflow_runs WHERE id = $1")
            .bind(claim.workflow_run_id.as_uuid())
            .fetch_one(&mut **transaction)
            .await?;
    let Some(policy_json) = policy_json else {
        if handler_started_at.is_some() {
            return Ok(HandlerAuthorization::Unprotected);
        }
        return Ok(HandlerAuthorization::Unprotected);
    };
    let policy: WorkflowPolicy =
        serde_json::from_value(policy_json).map_err(|_| PersistenceError::CorruptState)?;
    policy
        .validate()
        .map_err(|_| PersistenceError::CorruptState)?;
    if let Some(receipt) = receipt_fingerprint {
        let receipt: [u8; 32] = receipt
            .try_into()
            .map_err(|_| PersistenceError::CorruptState)?;
        let expected = policy
            .fingerprint()
            .map_err(|_| PersistenceError::CorruptState)?;
        if receipt.ct_eq(&expected).unwrap_u8() != 1 {
            return Err(PersistenceError::ApprovalConflict);
        }
        let request_fingerprint: [u8; 32] = receipt_request_fingerprint
            .ok_or(PersistenceError::ApprovalConflict)?
            .try_into()
            .map_err(|_| PersistenceError::CorruptState)?;
        return Ok(HandlerAuthorization::Authorized {
            policy_fingerprint: expected,
            request_fingerprint,
            approval_id: receipt_approval_id,
            policy_id: policy.policy_id,
            policy_version: policy.version,
            decision: if receipt_approval_id.is_some() {
                "REQUIRE_APPROVAL".to_owned()
            } else {
                "ALLOW".to_owned()
            },
        });
    }
    if handler_started_at.is_some() {
        return Err(PersistenceError::ApprovalConflict);
    }

    let current = current_approval_binding(
        transaction,
        claim.workflow_run_id.as_uuid(),
        claim.step_id.as_uuid(),
    )
    .await?;
    let effective_input = current.input.unwrap_or(Value::Null);
    let operation_fingerprint = crate::policy::operation_fingerprint(
        claim.workflow_run_id.as_uuid(),
        claim.step_id.as_uuid(),
        current.operation_key,
        current.handler_id.as_deref(),
        &effective_input,
        &policy,
    )
    .map_err(|_| PersistenceError::CorruptState)?;
    let policy_fingerprint = policy
        .fingerprint()
        .map_err(|_| PersistenceError::CorruptState)?;
    match policy.decision_for_handler(current.handler_id.as_deref()) {
        PolicyDecision::Deny => Err(PersistenceError::ApprovalConflict),
        PolicyDecision::Allow => Ok(HandlerAuthorization::Authorized {
            policy_fingerprint,
            request_fingerprint: operation_fingerprint,
            approval_id: None,
            policy_id: policy.policy_id,
            policy_version: policy.version,
            decision: "ALLOW".to_owned(),
        }),
        PolicyDecision::RequireApproval => {
            let approval = query_as::<_, (Uuid, bool)>(
                "SELECT id, expires_at > clock_timestamp() AS valid FROM workflow_approvals WHERE step_id = $1 AND request_fingerprint = $2 AND policy_fingerprint = $3 AND status = 'APPROVED' FOR UPDATE",
            )
            .bind(claim.step_id.as_uuid())
            .bind(operation_fingerprint.to_vec())
            .bind(policy_fingerprint.to_vec())
            .fetch_optional(&mut **transaction)
            .await?;
            if let Some((approval_id, true)) = approval {
                return Ok(HandlerAuthorization::Authorized {
                    policy_fingerprint,
                    request_fingerprint: operation_fingerprint,
                    approval_id: Some(approval_id),
                    policy_id: policy.policy_id,
                    policy_version: policy.version,
                    decision: "REQUIRE_APPROVAL".to_owned(),
                });
            }
            repark_claim_for_approval(
                transaction,
                claim,
                &policy,
                operation_fingerprint,
                policy_fingerprint,
            )
            .await?;
            Ok(HandlerAuthorization::Reparked)
        }
    }
}

async fn repark_claim_for_approval(
    transaction: &mut Transaction<'_, Postgres>,
    claim: &ClaimedStep,
    policy: &crate::policy::WorkflowPolicy,
    request_fingerprint: [u8; 32],
    policy_fingerprint: [u8; 32],
) -> Result<(), PersistenceError> {
    let active = query_as::<_, ApprovalGateRow>(
        "SELECT id, status, request_fingerprint, policy_fingerprint, expires_at <= clock_timestamp() AS expired FROM workflow_approvals WHERE step_id = $1 AND status IN ('PENDING', 'APPROVED') ORDER BY created_at, id FOR UPDATE",
    )
    .bind(claim.step_id.as_uuid())
    .fetch_all(&mut **transaction)
    .await?;
    let mut matching_pending = false;
    for approval in active {
        let matches = approval.request_fingerprint.as_slice() == request_fingerprint
            && approval.policy_fingerprint.as_slice() == policy_fingerprint;
        if matches && !approval.expired && approval.status == "PENDING" {
            matching_pending = true;
            continue;
        }
        let status = if approval.expired {
            "EXPIRED"
        } else {
            "SUPERSEDED"
        };
        transition_approval_status(
            transaction,
            approval.id,
            &approval.status,
            status,
            None,
            None,
            json!({"reason":if approval.expired {"approval_ttl_elapsed"} else {"operation_binding_changed"}}),
        )
        .await?;
    }
    if !matching_pending {
        let approval_id = Uuid::new_v4();
        sqlx::query("INSERT INTO workflow_approvals (id, workflow_run_id, step_id, operation_key, policy_id, policy_version, policy_fingerprint, request_fingerprint, status, expires_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'PENDING', clock_timestamp() + ($9 * INTERVAL '1 second'))")
            .bind(approval_id)
            .bind(claim.workflow_run_id.as_uuid())
            .bind(claim.step_id.as_uuid())
            .bind(claim.operation_key)
            .bind(&policy.policy_id)
            .bind(i32::try_from(policy.version).map_err(|_| PersistenceError::InvalidPolicy)?)
            .bind(policy_fingerprint.to_vec())
            .bind(request_fingerprint.to_vec())
            .bind(validate_approval_ttl_seconds(DEFAULT_APPROVAL_TTL_SECONDS)?)
            .execute(&mut **transaction)
            .await?;
        insert_approval_event(
            transaction,
            approval_id,
            "REQUESTED",
            None,
            "PENDING",
            None,
            None,
            json!({"policy_id":policy.policy_id,"policy_version":policy.version}),
        )
        .await?;
    }
    AttemptStatus::Running
        .transition_to(AttemptStatus::Abandoned)
        .map_err(|_| PersistenceError::InvalidTransition)?;
    sqlx::query("UPDATE workflow_step_attempts SET status = 'ABANDONED', outcome_category = 'NOT_INVOKED', retry_decision = 'NOT_RETRYABLE', lease_lost_at = clock_timestamp(), completed_at = clock_timestamp(), error_code = 'approval_expired' WHERE id = $1 AND status = 'RUNNING' AND handler_started_at IS NULL")
        .bind(claim.attempt_id)
        .execute(&mut **transaction)
        .await?;
    StepStatus::Running
        .transition_to(StepStatus::WaitingApproval)
        .map_err(|_| PersistenceError::InvalidTransition)?;
    sqlx::query("UPDATE workflow_steps SET status = 'WAITING_APPROVAL', error_code = NULL, next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, fencing_token = fencing_token + 1, version = version + 1, updated_at = clock_timestamp(), completed_at = NULL WHERE id = $1 AND workflow_run_id = $2 AND status = 'RUNNING'")
        .bind(claim.step_id.as_uuid())
        .bind(claim.workflow_run_id.as_uuid())
        .execute(&mut **transaction)
        .await?;
    let sequence = next_sequence(transaction, claim.workflow_run_id.as_uuid()).await?;
    insert_execution_event(
        transaction,
        ExecutionEvent {
            run_id: claim.workflow_run_id.as_uuid(),
            step_id: Some(claim.step_id.as_uuid()),
            sequence,
            event_type: "step.waiting_for_approval",
            previous_status: Some("RUNNING"),
            new_status: Some("WAITING_APPROVAL"),
            metadata: json!({"policy_id":policy.policy_id,"policy_version":policy.version,"reason":"approval_expired_before_handler_start"}),
        },
    )
    .await?;
    Ok(())
}

enum HandlerAuthorization {
    Unprotected,
    Authorized {
        policy_fingerprint: [u8; 32],
        request_fingerprint: [u8; 32],
        approval_id: Option<Uuid>,
        policy_id: String,
        policy_version: u32,
        decision: String,
    },
    Reparked,
}

async fn ensure_authorized_attempt(
    transaction: &mut Transaction<'_, Postgres>,
    workflow_id: Uuid,
    step_id: Uuid,
    attempt_id: Uuid,
    require_started: bool,
) -> Result<(), PersistenceError> {
    use crate::policy::{PolicyDecision, WorkflowPolicy};

    let attempt = query_as::<
        _,
        (
            Option<DateTime<Utc>>,
            Option<Vec<u8>>,
            Option<Vec<u8>>,
            Option<Uuid>,
        ),
    >(
        "SELECT handler_started_at, authorization_policy_fingerprint, authorization_request_fingerprint, authorization_approval_id FROM workflow_step_attempts WHERE id = $1 AND workflow_run_id = $2 AND step_id = $3",
    )
    .bind(attempt_id)
    .bind(workflow_id)
    .bind(step_id)
    .fetch_optional(&mut **transaction)
    .await?
    .ok_or(PersistenceError::LeaseLost)?;
    let (handler_started_at, receipt, request_receipt, approval_id) = attempt;
    let policy_json =
        query_scalar::<_, Option<Value>>("SELECT policy FROM workflow_runs WHERE id = $1")
            .bind(workflow_id)
            .fetch_one(&mut **transaction)
            .await?;
    let Some(policy_json) = policy_json else {
        return Ok(());
    };
    if handler_started_at.is_none() {
        return if require_started {
            Err(PersistenceError::ApprovalConflict)
        } else {
            Ok(())
        };
    }
    let receipt = receipt.ok_or(PersistenceError::ApprovalConflict)?;
    let receipt: [u8; 32] = receipt
        .try_into()
        .map_err(|_| PersistenceError::CorruptState)?;
    let policy: WorkflowPolicy =
        serde_json::from_value(policy_json).map_err(|_| PersistenceError::CorruptState)?;
    policy
        .validate()
        .map_err(|_| PersistenceError::CorruptState)?;
    let policy_fingerprint = policy
        .fingerprint()
        .map_err(|_| PersistenceError::CorruptState)?;
    if receipt.ct_eq(&policy_fingerprint).unwrap_u8() != 1 {
        return Err(PersistenceError::ApprovalConflict);
    }
    let binding = current_approval_binding(transaction, workflow_id, step_id).await?;
    let effective_input = binding.input.unwrap_or(Value::Null);
    let request_fingerprint = crate::policy::operation_fingerprint(
        workflow_id,
        step_id,
        binding.operation_key,
        binding.handler_id.as_deref(),
        &effective_input,
        &policy,
    )
    .map_err(|_| PersistenceError::CorruptState)?;
    let request_receipt: [u8; 32] = request_receipt
        .ok_or(PersistenceError::ApprovalConflict)?
        .try_into()
        .map_err(|_| PersistenceError::CorruptState)?;
    if request_receipt.ct_eq(&request_fingerprint).unwrap_u8() != 1 {
        return Err(PersistenceError::ApprovalConflict);
    }
    match policy.decision_for_handler(binding.handler_id.as_deref()) {
        PolicyDecision::Deny => Err(PersistenceError::ApprovalConflict),
        PolicyDecision::Allow if approval_id.is_none() => Ok(()),
        PolicyDecision::RequireApproval => {
            let Some(approval_id) = approval_id else {
                return Err(PersistenceError::ApprovalConflict);
            };
            // A durable immutable attempt receipt records that this specific
            // handler start was authorized. Expiration after that start does
            // not cancel an already-running invocation; no expired request can
            // pass the start-time gate that writes this receipt.
            let authorized: bool = query_scalar(
                "SELECT EXISTS(SELECT 1 FROM workflow_approvals a WHERE a.id = $1 AND a.workflow_run_id = $2 AND a.step_id = $3 AND a.operation_key = $4 AND a.policy_id = $5 AND a.policy_version = $6 AND a.policy_fingerprint = $7 AND a.request_fingerprint = $8 AND a.decision_action = 'APPROVE' AND a.decided_at <= $9 AND a.expires_at >= $9 AND EXISTS (SELECT 1 FROM workflow_approval_events e WHERE e.approval_id = a.id AND e.event_type = 'APPROVED' AND e.actor_credential_id = a.actor_credential_id AND e.occurred_at <= $9))",
            )
            .bind(approval_id)
            .bind(workflow_id)
            .bind(step_id)
            .bind(binding.operation_key)
            .bind(&policy.policy_id)
            .bind(i32::try_from(policy.version).map_err(|_| PersistenceError::InvalidPolicy)?)
            .bind(policy_fingerprint.to_vec())
            .bind(request_fingerprint.to_vec())
            .bind(handler_started_at)
            .fetch_one(&mut **transaction)
            .await?;
            if authorized {
                Ok(())
            } else {
                Err(PersistenceError::ApprovalConflict)
            }
        }
        PolicyDecision::Allow => Err(PersistenceError::ApprovalConflict),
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
        "SELECT s.status, s.lease_owner, s.current_attempt_id, s.fencing_token, a.worker_registration_generation, COALESCE(s.lease_expires_at > clock_timestamp(), FALSE) AS lease_valid FROM workflow_steps s JOIN workflow_step_attempts a ON a.id = s.current_attempt_id WHERE s.id = $1 AND s.workflow_run_id = $2 FOR UPDATE OF s, a",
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
        || row.worker_registration_generation != claim.registration_generation
        || !row.lease_valid
    {
        return Err(PersistenceError::LeaseLost);
    }
    ensure_authorized_attempt(
        transaction,
        claim.workflow_run_id.as_uuid(),
        claim.step_id.as_uuid(),
        claim.attempt_id,
        false,
    )
    .await?;
    Ok(())
}

async fn approval_record_in_transaction(
    transaction: &mut Transaction<'_, Postgres>,
    approval_id: Uuid,
) -> Result<super::models::ApprovalRecord, PersistenceError> {
    query_as::<_, super::models::ApprovalRecord>(APPROVAL_RECORD_SELECT_BY_ID)
        .bind(approval_id)
        .fetch_optional(&mut **transaction)
        .await?
        .ok_or(PersistenceError::ApprovalNotFound)
}

async fn current_approval_binding(
    transaction: &mut Transaction<'_, Postgres>,
    workflow_id: Uuid,
    step_id: Uuid,
) -> Result<CurrentApprovalBinding, PersistenceError> {
    query_as::<_, CurrentApprovalBinding>(
        "SELECT w.policy, s.input, s.handler_id, s.operation_key FROM workflow_runs w JOIN workflow_steps s ON s.workflow_run_id = w.id WHERE w.id = $1 AND s.id = $2",
    )
    .bind(workflow_id)
    .bind(step_id)
    .fetch_optional(&mut **transaction)
    .await?
    .ok_or(PersistenceError::ApprovalNotFound)
}

async fn gate_claim_for_policy(
    transaction: &mut Transaction<'_, Postgres>,
    workflow_id: Uuid,
    workflow_status: &str,
    candidate: &ClaimCandidateRow,
    resolved_input: &Value,
    policy: &crate::policy::WorkflowPolicy,
) -> Result<bool, PersistenceError> {
    use crate::policy::PolicyDecision;

    let decision = policy.decision_for_handler(candidate.handler_id.as_deref());
    if decision == PolicyDecision::Deny {
        fail_policy_denied(transaction, workflow_id, candidate, workflow_status, policy).await?;
        return Ok(false);
    }
    if decision == PolicyDecision::Allow {
        return Ok(true);
    }

    let policy_fingerprint = policy
        .fingerprint()
        .map_err(|_| PersistenceError::CorruptState)?;
    let request_fingerprint = crate::policy::operation_fingerprint(
        workflow_id,
        candidate.id,
        candidate.operation_key,
        candidate.handler_id.as_deref(),
        resolved_input,
        policy,
    )
    .map_err(|_| PersistenceError::CorruptState)?;
    let existing = query_as::<_, ApprovalGateRow>(
        "SELECT id, status, request_fingerprint, policy_fingerprint, expires_at <= clock_timestamp() AS expired FROM workflow_approvals WHERE step_id = $1 AND status IN ('PENDING', 'APPROVED') ORDER BY created_at, id FOR UPDATE",
    )
    .bind(candidate.id)
    .fetch_all(&mut **transaction)
    .await?;
    let mut matching_pending = false;
    let mut matching_approved = false;
    for approval in existing {
        let matches = approval.request_fingerprint.as_slice() == request_fingerprint
            && approval.policy_fingerprint.as_slice() == policy_fingerprint;
        if matches && !approval.expired {
            if approval.status == "PENDING" {
                matching_pending = true;
            } else if approval.status == "APPROVED" {
                matching_approved = true;
            }
            continue;
        }
        let next = if approval.expired {
            "EXPIRED"
        } else {
            "SUPERSEDED"
        };
        transition_approval_status(
            transaction,
            approval.id,
            &approval.status,
            next,
            None,
            None,
            json!({"reason":if approval.expired {"approval_ttl_elapsed"} else {"operation_binding_changed"}}),
        )
        .await?;
    }
    if matching_approved {
        return Ok(true);
    }

    if !matching_pending {
        let approval_id = Uuid::new_v4();
        let ttl = validate_approval_ttl_seconds(DEFAULT_APPROVAL_TTL_SECONDS)?;
        sqlx::query("INSERT INTO workflow_approvals (id, workflow_run_id, step_id, operation_key, policy_id, policy_version, policy_fingerprint, request_fingerprint, status, expires_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'PENDING', clock_timestamp() + ($9 * INTERVAL '1 second'))")
            .bind(approval_id)
            .bind(workflow_id)
            .bind(candidate.id)
            .bind(candidate.operation_key)
            .bind(&policy.policy_id)
            .bind(i32::try_from(policy.version).map_err(|_| PersistenceError::InvalidPolicy)?)
            .bind(policy_fingerprint.to_vec())
            .bind(request_fingerprint.to_vec())
            .bind(ttl)
            .execute(&mut **transaction)
            .await?;
        insert_approval_event(
            transaction,
            approval_id,
            "REQUESTED",
            None,
            "PENDING",
            None,
            None,
            json!({"policy_id":policy.policy_id,"policy_version":policy.version}),
        )
        .await?;
    }

    let previous_status: StepStatus = candidate
        .status
        .parse()
        .map_err(|_| PersistenceError::CorruptState)?;
    previous_status
        .transition_to(StepStatus::WaitingApproval)
        .map_err(|_| PersistenceError::InvalidTransition)?;
    sqlx::query("UPDATE workflow_steps SET status = 'WAITING_APPROVAL', error_code = NULL, next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, fencing_token = fencing_token + 1, version = version + 1, updated_at = clock_timestamp(), completed_at = NULL WHERE id = $1 AND workflow_run_id = $2")
        .bind(candidate.id)
        .bind(workflow_id)
        .execute(&mut **transaction)
        .await?;
    let sequence = next_sequence(transaction, workflow_id).await?;
    insert_execution_event(
        transaction,
        ExecutionEvent {
            run_id: workflow_id,
            step_id: Some(candidate.id),
            sequence,
            event_type: "step.waiting_for_approval",
            previous_status: Some(previous_status.as_str()),
            new_status: Some(StepStatus::WaitingApproval.as_str()),
            metadata: json!({"policy_id":policy.policy_id,"policy_version":policy.version}),
        },
    )
    .await?;
    let _ = workflow_status;
    Ok(false)
}

async fn fail_policy_denied(
    transaction: &mut Transaction<'_, Postgres>,
    workflow_id: Uuid,
    candidate: &ClaimCandidateRow,
    workflow_status: &str,
    policy: &crate::policy::WorkflowPolicy,
) -> Result<(), PersistenceError> {
    let previous_status: StepStatus = candidate
        .status
        .parse()
        .map_err(|_| PersistenceError::CorruptState)?;
    previous_status
        .transition_to(StepStatus::Failed)
        .map_err(|_| PersistenceError::InvalidTransition)?;
    sqlx::query("UPDATE workflow_steps SET status = 'FAILED', error_code = 'policy_denied', next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, fencing_token = fencing_token + 1, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2")
        .bind(candidate.id)
        .bind(workflow_id)
        .execute(&mut **transaction)
        .await?;
    let sequence = next_sequence(transaction, workflow_id).await?;
    insert_execution_event(
        transaction,
        ExecutionEvent {
            run_id: workflow_id,
            step_id: Some(candidate.id),
            sequence,
            event_type: "policy.denied",
            previous_status: Some(previous_status.as_str()),
            new_status: Some("FAILED"),
            metadata: json!({"policy_id":policy.policy_id,"policy_version":policy.version,"decision":"DENY"}),
        },
    )
    .await?;
    cancel_pending_steps(transaction, workflow_id, "workflow_failed").await?;
    sqlx::query("UPDATE workflow_runs SET status = 'FAILED', error_code = 'policy_denied', version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND status = 'RUNNING'")
        .bind(workflow_id)
        .execute(&mut **transaction)
        .await?;
    let sequence = next_sequence(transaction, workflow_id).await?;
    insert_event(
        transaction,
        workflow_id,
        None,
        sequence,
        "workflow.failed",
        Some(workflow_status),
        Some("FAILED"),
    )
    .await?;
    Ok(())
}

async fn transition_approval_status(
    transaction: &mut Transaction<'_, Postgres>,
    approval_id: Uuid,
    expected_status: &str,
    status: &str,
    actor_credential_id: Option<Uuid>,
    decision_id: Option<Uuid>,
    metadata: Value,
) -> Result<(), PersistenceError> {
    let changed = sqlx::query(
        "UPDATE workflow_approvals SET status = $3, version = version + 1, updated_at = clock_timestamp() WHERE id = $1 AND status = $2",
    )
    .bind(approval_id)
    .bind(expected_status)
    .bind(status)
    .execute(&mut **transaction)
    .await?;
    if changed.rows_affected() != 1 {
        return Err(PersistenceError::ApprovalConflict);
    }
    insert_approval_event(
        transaction,
        approval_id,
        status,
        Some(expected_status),
        status,
        actor_credential_id,
        decision_id,
        metadata,
    )
    .await
}

#[allow(clippy::too_many_arguments)]
async fn insert_approval_event(
    transaction: &mut Transaction<'_, Postgres>,
    approval_id: Uuid,
    event_type: &str,
    from_status: Option<&str>,
    to_status: &str,
    actor_credential_id: Option<Uuid>,
    decision_id: Option<Uuid>,
    metadata: Value,
) -> Result<(), PersistenceError> {
    sqlx::query("INSERT INTO workflow_approval_events (approval_id, event_type, from_status, to_status, actor_credential_id, decision_id, metadata) VALUES ($1, $2, $3, $4, $5, $6, $7)")
        .bind(approval_id)
        .bind(event_type)
        .bind(from_status)
        .bind(to_status)
        .bind(actor_credential_id)
        .bind(decision_id)
        .bind(metadata)
        .execute(&mut **transaction)
        .await?;
    Ok(())
}

fn approval_decision_fingerprint(
    approval_id: Uuid,
    decision_id: Uuid,
    expected_version: i64,
    action: super::models::ApprovalAction,
    actor_generation: i64,
) -> [u8; 32] {
    let mut hasher = Sha256::new();
    hasher.update(b"agentrix:approval-decision:v1\0");
    hasher.update(approval_id.as_bytes());
    hasher.update(decision_id.as_bytes());
    hasher.update(expected_version.to_be_bytes());
    hasher.update(action.as_str().as_bytes());
    hasher.update(actor_generation.to_be_bytes());
    hasher.finalize().into()
}

fn validate_approval_page(limit: i64, offset: i64) -> Result<(), PersistenceError> {
    if !(1..=MAX_PAGE_SIZE).contains(&limit) || !(0..=MAX_OFFSET).contains(&offset) {
        Err(PersistenceError::InvalidPagination)
    } else {
        Ok(())
    }
}

fn validate_approval_ttl_seconds(value: i64) -> Result<i64, PersistenceError> {
    if !(60..=MAX_APPROVAL_TTL_SECONDS).contains(&value) {
        Err(PersistenceError::InvalidPagination)
    } else {
        Ok(value)
    }
}

#[derive(sqlx::FromRow)]
struct ApprovalGateRow {
    id: Uuid,
    status: String,
    request_fingerprint: Vec<u8>,
    policy_fingerprint: Vec<u8>,
    expired: bool,
}

#[derive(sqlx::FromRow)]
struct ApprovalDecisionRow {
    status: String,
    version: i64,
    expired: bool,
    decision_id: Option<Uuid>,
    decision_fingerprint: Option<Vec<u8>>,
    #[allow(dead_code)]
    decision_action: Option<String>,
    policy_fingerprint: Vec<u8>,
    request_fingerprint: Vec<u8>,
    operation_key: Uuid,
    policy_id: String,
    policy_version: i32,
}

#[derive(sqlx::FromRow)]
struct ExpiredApprovalRow {
    id: Uuid,
    #[allow(dead_code)]
    workflow_run_id: Uuid,
    step_id: Uuid,
    status: String,
    decision_id: Option<Uuid>,
    actor_credential_id: Option<Uuid>,
    step_status: String,
    workflow_status: String,
}

#[derive(sqlx::FromRow)]
struct CurrentApprovalBinding {
    policy: Option<Value>,
    input: Option<Value>,
    handler_id: Option<String>,
    operation_key: Uuid,
}

#[derive(sqlx::FromRow)]
struct ApprovalExecutionProjection {
    workflow_status: String,
    step_status: String,
    handler_dispatched: bool,
    handler_ever_dispatched: bool,
    external_operation_status: Option<String>,
}

async fn complete_step_in_transaction(
    transaction: &mut Transaction<'_, Postgres>,
    claim: &ClaimedStep,
    output: Value,
) -> Result<StepRow, PersistenceError> {
    lock_valid_claim(transaction, claim).await?;
    ensure_authorized_attempt(
        transaction,
        claim.workflow_run_id.as_uuid(),
        claim.step_id.as_uuid(),
        claim.attempt_id,
        true,
    )
    .await?;
    let operation = sqlx::query(
        "SELECT status FROM workflow_external_operations WHERE step_id = $1 FOR UPDATE",
    )
    .bind(claim.step_id.as_uuid())
    .fetch_optional(&mut **transaction)
    .await?;
    if operation.as_ref().is_some_and(|row| {
        row.get::<String, _>("status") != ExternalOperationStatus::ConfirmedApplied.as_str()
    }) {
        return Err(PersistenceError::ExternalOperationConflict);
    }
    StepStatus::Running
        .transition_to(StepStatus::Completed)
        .map_err(|_| PersistenceError::InvalidTransition)?;
    AttemptStatus::Running
        .transition_to(AttemptStatus::Succeeded)
        .map_err(|_| PersistenceError::InvalidTransition)?;
    let completed_attempt = sqlx::query(
        "UPDATE workflow_step_attempts SET status = 'SUCCEEDED', outcome_category = CASE WHEN EXISTS (SELECT 1 FROM workflow_external_operations WHERE step_id = $4 AND status = 'CONFIRMED_APPLIED') THEN 'CONFIRMED_APPLIED' ELSE outcome_category END, completed_at = clock_timestamp(), error_code = NULL WHERE id = $1 AND status = 'RUNNING' AND worker_id = $2 AND fencing_token = $3",
    )
    .bind(claim.attempt_id)
    .bind(claim.worker_id.as_uuid())
    .bind(claim.fencing_token)
    .bind(claim.step_id.as_uuid())
    .execute(&mut **transaction)
    .await?;
    if completed_attempt.rows_affected() != 1 {
        return Err(PersistenceError::LeaseLost);
    }
    let updated = query_as::<_, StepRow>(
        "UPDATE workflow_steps SET status = 'COMPLETED', output = $3, error_code = NULL, next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2 RETURNING id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version, retry_policy, next_eligible_at, operation_key",
    )
    .bind(claim.step_id.as_uuid())
    .bind(claim.workflow_run_id.as_uuid())
    .bind(output)
    .fetch_one(&mut **transaction)
    .await?;
    let sequence = next_sequence(transaction, claim.workflow_run_id.as_uuid()).await?;
    insert_execution_event(
        transaction,
        ExecutionEvent {
            run_id: claim.workflow_run_id.as_uuid(),
            step_id: Some(claim.step_id.as_uuid()),
            sequence,
            event_type: if operation.is_some() {
                "step.completed_from_external_evidence"
            } else {
                "step.completed"
            },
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
    .fetch_one(&mut **transaction)
    .await?;
    if remaining_steps == 0 {
        WorkflowStatus::Running
            .transition_to(WorkflowStatus::Completed)
            .map_err(|_| PersistenceError::InvalidTransition)?;
        sqlx::query(
            "UPDATE workflow_runs SET status = 'COMPLETED', version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp(), error_code = NULL WHERE id = $1 AND status = 'RUNNING'",
        )
        .bind(claim.workflow_run_id.as_uuid())
        .execute(&mut **transaction)
        .await?;
        let sequence = next_sequence(transaction, claim.workflow_run_id.as_uuid()).await?;
        insert_event(
            transaction,
            claim.workflow_run_id.as_uuid(),
            None,
            sequence,
            "workflow.completed",
            Some("RUNNING"),
            Some("COMPLETED"),
        )
        .await?;
    }
    Ok(updated)
}

async fn load_remote_claim(
    transaction: &mut Transaction<'_, Postgres>,
    worker_id: WorkerId,
    generation: i64,
    attempt_id: Uuid,
    fencing_token: i64,
) -> Result<ClaimedStep, PersistenceError> {
    let row = sqlx::query(
        "SELECT s.workflow_run_id, s.id AS step_id, s.ordinal, s.name, s.handler_id, COALESCE(a.resolved_input, s.input) AS resolved_input, a.attempt_number, a.worker_id, a.fencing_token, a.lease_expires_at, a.worker_registration_generation, s.retry_policy, s.operation_key FROM workflow_step_attempts a JOIN workflow_steps s ON s.id = a.step_id AND s.workflow_run_id = a.workflow_run_id JOIN workflow_runs w ON w.id = s.workflow_run_id WHERE a.id = $1 AND a.worker_id = $2 AND a.fencing_token = $3 AND a.worker_registration_generation = $4 AND a.status = 'RUNNING' AND s.status = 'RUNNING' AND s.current_attempt_id = a.id AND s.lease_expires_at > clock_timestamp() AND w.status = 'RUNNING'",
    )
    .bind(attempt_id)
    .bind(worker_id.as_uuid())
    .bind(fencing_token)
    .bind(generation)
    .fetch_optional(&mut **transaction)
    .await?
    .ok_or(PersistenceError::LeaseLost)?;
    let retry_policy: Value = row.try_get("retry_policy")?;
    Ok(ClaimedStep {
        workflow_run_id: RunId::from_uuid(row.try_get("workflow_run_id")?),
        step_id: StepId::from_uuid(row.try_get("step_id")?),
        ordinal: row.try_get("ordinal")?,
        name: row.try_get("name")?,
        handler_id: row.try_get("handler_id")?,
        input: row.try_get("resolved_input")?,
        attempt_id,
        attempt_number: row.try_get("attempt_number")?,
        worker_id,
        registration_generation: Some(generation),
        fencing_token,
        lease_expires_at: row.try_get("lease_expires_at")?,
        retry_policy: serde_json::from_value(retry_policy)
            .map_err(|_| PersistenceError::CorruptState)?,
        operation_key: row.try_get("operation_key")?,
        reclaimed: false,
        reconciliation_required: false,
    })
}

async fn existing_remote_result(
    transaction: &mut Transaction<'_, Postgres>,
    worker_id: WorkerId,
    generation: i64,
    attempt_id: Uuid,
    fencing_token: i64,
    outcome_fingerprint: &[u8; 32],
) -> Result<Option<Value>, PersistenceError> {
    let row = sqlx::query(
        "SELECT worker_id, registration_generation, fencing_token, outcome_fingerprint, acknowledgement FROM worker_task_result_receipts WHERE attempt_id = $1 FOR UPDATE",
    )
    .bind(attempt_id)
    .fetch_optional(&mut **transaction)
    .await?;
    let Some(row) = row else {
        return Ok(None);
    };
    let stored_worker: Uuid = row.try_get("worker_id")?;
    let stored_generation: i64 = row.try_get("registration_generation")?;
    let stored_fence: i64 = row.try_get("fencing_token")?;
    let stored_fingerprint: Vec<u8> = row.try_get("outcome_fingerprint")?;
    let stored_fingerprint: [u8; 32] = stored_fingerprint
        .try_into()
        .map_err(|_| PersistenceError::CorruptState)?;
    if stored_worker != worker_id.as_uuid()
        || stored_generation != generation
        || stored_fence != fencing_token
        || stored_fingerprint.ct_eq(outcome_fingerprint).unwrap_u8() != 1
    {
        return Err(PersistenceError::RemoteResultConflict);
    }
    let mut acknowledgement: Value = row.try_get("acknowledgement")?;
    if let Some(object) = acknowledgement.as_object_mut() {
        object.insert("duplicate".to_owned(), Value::Bool(true));
    }
    Ok(Some(acknowledgement))
}

async fn insert_remote_result(
    transaction: &mut Transaction<'_, Postgres>,
    claim: &ClaimedStep,
    outcome_fingerprint: &[u8; 32],
    acknowledgement: &Value,
) -> Result<(), PersistenceError> {
    let generation = claim
        .registration_generation
        .ok_or(PersistenceError::WorkerRegistrationLost)?;
    sqlx::query(
        "INSERT INTO worker_task_result_receipts (attempt_id, worker_id, registration_generation, fencing_token, outcome_fingerprint, acknowledgement) VALUES ($1, $2, $3, $4, $5, $6)",
    )
    .bind(claim.attempt_id)
    .bind(claim.worker_id.as_uuid())
    .bind(generation)
    .bind(claim.fencing_token)
    .bind(outcome_fingerprint.as_slice())
    .bind(acknowledgement)
    .execute(&mut **transaction)
    .await?;
    Ok(())
}

fn remote_acknowledgement(attempt_id: Uuid, retry_decision: Option<&str>) -> Value {
    json!({
        "protocol_version": WORKER_PROTOCOL_V1,
        "attempt_id": attempt_id,
        "accepted": true,
        "duplicate": false,
        "retry_decision": retry_decision,
    })
}

fn retry_decision_from_ack(value: &Value) -> Result<RetryDecision, PersistenceError> {
    value
        .get("retry_decision")
        .and_then(Value::as_str)
        .ok_or(PersistenceError::CorruptState)?
        .parse()
        .map_err(|_| PersistenceError::CorruptState)
}

async fn lock_remote_registration(
    transaction: &mut Transaction<'_, Postgres>,
    worker_id: WorkerId,
    generation: i64,
    expected_fingerprint: &[u8; 32],
) -> Result<WorkerCapabilities, PersistenceError> {
    let row = sqlx::query(
        "SELECT authentication_fingerprint, protocol_version, capabilities, registration_generation, lifecycle_status, lease_expires_at > clock_timestamp() AS lease_valid FROM worker_registrations WHERE worker_id = $1 FOR UPDATE",
    )
    .bind(worker_id.as_uuid())
    .fetch_optional(&mut **transaction)
    .await?
    .ok_or(PersistenceError::WorkerRegistrationLost)?;
    let stored_generation: i64 = row.try_get("registration_generation")?;
    let status: String = row.try_get("lifecycle_status")?;
    let lease_valid: bool = row.try_get("lease_valid")?;
    let stored_fingerprint: Vec<u8> = row.try_get("authentication_fingerprint")?;
    let stored_fingerprint: [u8; 32] = stored_fingerprint
        .try_into()
        .map_err(|_| PersistenceError::CorruptState)?;
    let protocol_version: String = row.try_get("protocol_version")?;
    if stored_generation != generation
        || status != "ACTIVE"
        || !lease_valid
        || protocol_version != WORKER_PROTOCOL_V1
        || stored_fingerprint.ct_eq(expected_fingerprint).unwrap_u8() != 1
    {
        return Err(PersistenceError::WorkerRegistrationLost);
    }
    let capabilities: Value = row.try_get("capabilities")?;
    let capabilities: WorkerCapabilities =
        serde_json::from_value(capabilities).map_err(|_| PersistenceError::CorruptState)?;
    if !capabilities
        .protocol_features
        .contains(&WorkerFeature::TaskExecutionV1)
    {
        return Err(PersistenceError::RemoteExecutionNotAllowed);
    }
    if capabilities.runtime == WorkerRuntime::Python
        && !capabilities
            .protocol_features
            .contains(&WorkerFeature::PythonExecutionV1)
    {
        return Err(PersistenceError::RemoteExecutionNotAllowed);
    }
    Ok(capabilities)
}

async fn confirmed_operation_result(
    transaction: &mut Transaction<'_, Postgres>,
    claim: &ClaimedStep,
) -> Result<Option<Value>, PersistenceError> {
    let operation = sqlx::query_as::<_, (String, Uuid, Option<Value>)>(
        "SELECT status, operation_key, result FROM workflow_external_operations WHERE step_id = $1 FOR UPDATE",
    )
    .bind(claim.step_id.as_uuid())
    .fetch_optional(&mut **transaction)
    .await?;
    let Some((status, operation_key, result)) = operation else {
        return Ok(None);
    };
    if operation_key != claim.operation_key {
        return Err(PersistenceError::ExternalOperationConflict);
    }
    if status == ExternalOperationStatus::ConfirmedApplied.as_str() {
        result.map(Some).ok_or(PersistenceError::CorruptState)
    } else {
        Ok(None)
    }
}

async fn cancel_pending_steps(
    transaction: &mut Transaction<'_, Postgres>,
    run_id: Uuid,
    reason: &str,
) -> Result<(), PersistenceError> {
    let pending_steps = query_as::<_, StepRow>(
        "SELECT id, workflow_run_id, ordinal, name, handler_id, status, input, output, error_code, created_at, updated_at, completed_at, version, retry_policy, next_eligible_at, operation_key FROM workflow_steps WHERE workflow_run_id = $1 AND status IN ('PENDING', 'RETRY_WAIT', 'WAITING_APPROVAL') ORDER BY ordinal FOR UPDATE",
    )
    .bind(run_id)
    .fetch_all(&mut **transaction)
    .await?;
    for step in pending_steps {
        let previous_status: StepStatus = step
            .status
            .parse()
            .map_err(|_| PersistenceError::CorruptState)?;
        previous_status
            .transition_to(StepStatus::Cancelled)
            .map_err(|_| PersistenceError::InvalidTransition)?;
        supersede_unused_step_approvals(transaction, run_id, step.id, reason).await?;
        sqlx::query(
            "UPDATE workflow_steps SET status = 'CANCELLED', error_code = $2, next_eligible_at = NULL, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1",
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
                previous_status: Some(previous_status.as_str()),
                new_status: Some("CANCELLED"),
                metadata: json!({"reason": reason}),
            },
        )
        .await?;
    }
    Ok(())
}

async fn fail_dataflow_resolution(
    transaction: &mut Transaction<'_, Postgres>,
    workflow_id: Uuid,
    candidate: &ClaimCandidateRow,
) -> Result<(), PersistenceError> {
    let previous_status: StepStatus = candidate
        .status
        .parse()
        .map_err(|_| PersistenceError::CorruptState)?;
    previous_status
        .transition_to(StepStatus::Failed)
        .map_err(|_| PersistenceError::InvalidTransition)?;

    if let Some(attempt_id) = candidate.current_attempt_id {
        sqlx::query("UPDATE workflow_step_attempts SET status = 'ABANDONED', outcome_category = CASE WHEN handler_started_at IS NULL THEN 'NOT_INVOKED' ELSE 'LEASE_EXPIRED' END, completed_at = COALESCE(completed_at, clock_timestamp()), lease_lost_at = COALESCE(lease_lost_at, clock_timestamp()), error_code = 'data_reference_invalid' WHERE id = $1 AND status = 'RUNNING'")
            .bind(attempt_id)
            .execute(&mut **transaction)
            .await?;
    }

    sqlx::query("UPDATE workflow_steps SET status = 'FAILED', error_code = 'data_reference_invalid', next_eligible_at = NULL, lease_owner = NULL, lease_expires_at = NULL, current_attempt_id = NULL, heartbeat_at = NULL, fencing_token = fencing_token + 1, version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND workflow_run_id = $2")
        .bind(candidate.id)
        .bind(workflow_id)
        .execute(&mut **transaction)
        .await?;
    let sequence = next_sequence(transaction, workflow_id).await?;
    insert_execution_event(
        transaction,
        ExecutionEvent {
            run_id: workflow_id,
            step_id: Some(candidate.id),
            sequence,
            event_type: "step.data_reference_failed",
            previous_status: Some(previous_status.as_str()),
            new_status: Some(StepStatus::Failed.as_str()),
            metadata: json!({"error_code": "data_reference_invalid"}),
        },
    )
    .await?;

    cancel_pending_steps(transaction, workflow_id, "workflow_failed").await?;
    WorkflowStatus::Running
        .transition_to(WorkflowStatus::Failed)
        .map_err(|_| PersistenceError::InvalidTransition)?;
    let failed = sqlx::query("UPDATE workflow_runs SET status = 'FAILED', error_code = 'data_reference_invalid', version = version + 1, updated_at = clock_timestamp(), completed_at = clock_timestamp() WHERE id = $1 AND status = 'RUNNING'")
        .bind(workflow_id)
        .execute(&mut **transaction)
        .await?;
    if failed.rows_affected() != 1 {
        return Err(PersistenceError::InvalidTransition);
    }
    let sequence = next_sequence(transaction, workflow_id).await?;
    insert_event(
        transaction,
        workflow_id,
        None,
        sequence,
        "workflow.failed",
        Some(WorkflowStatus::Running.as_str()),
        Some(WorkflowStatus::Failed.as_str()),
    )
    .await?;
    Ok(())
}

async fn supersede_unused_step_approvals(
    transaction: &mut Transaction<'_, Postgres>,
    workflow_id: Uuid,
    step_id: Uuid,
    reason: &str,
) -> Result<(), PersistenceError> {
    let rows = query_as::<_, (Uuid, String, Option<Uuid>)>(
        "SELECT a.id, a.status, a.decision_id FROM workflow_approvals a WHERE a.workflow_run_id = $1 AND a.step_id = $2 AND a.status IN ('PENDING', 'APPROVED') AND NOT EXISTS (SELECT 1 FROM workflow_step_attempts attempt WHERE attempt.step_id = a.step_id AND attempt.authorization_approval_id = a.id AND attempt.handler_started_at IS NOT NULL) ORDER BY a.created_at, a.id FOR UPDATE",
    )
    .bind(workflow_id)
    .bind(step_id)
    .fetch_all(&mut **transaction)
    .await?;
    for (approval_id, status, decision_id) in rows {
        transition_approval_status(
            transaction,
            approval_id,
            &status,
            "SUPERSEDED",
            None,
            decision_id,
            json!({"reason":reason}),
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
    let mut pending = vec![(value, 0usize)];
    while let Some((current, depth)) = pending.pop() {
        if depth > MAX_JSON_DEPTH {
            return Err(PersistenceError::JsonTooDeep);
        }
        match current {
            Value::Object(object) => {
                pending.extend(object.values().map(|child| (child, depth + 1)))
            }
            Value::Array(array) => pending.extend(array.iter().map(|child| (child, depth + 1))),
            _ => {}
        }
    }
    let size = serde_json::to_vec(value)
        .map_err(|_| PersistenceError::PayloadTooLarge)?
        .len();
    if size > MAX_PAYLOAD_BYTES {
        return Err(PersistenceError::PayloadTooLarge);
    }
    Ok(size)
}

#[cfg(test)]
mod json_bounds_tests {
    use super::{PersistenceError, validate_json_size};
    use serde_json::{Value, json};

    #[test]
    fn enforces_the_64_level_json_nesting_limit() {
        let mut value = json!(null);
        for _ in 0..65 {
            value = json!([value]);
        }
        assert_eq!(
            validate_json_size(&value),
            Err(PersistenceError::JsonTooDeep)
        );

        let mut supported = json!(null);
        for _ in 0..64 {
            supported = json!([supported]);
        }
        assert!(validate_json_size(&supported).is_ok());
        assert_eq!(validate_json_size(&Value::Null).unwrap(), 4);
    }
}

pub(crate) fn redact_sensitive_json(value: Value) -> Value {
    match value {
        Value::Object(object) => Value::Object(
            object
                .into_iter()
                .map(|(key, value)| {
                    let normalized: String = key
                        .chars()
                        .filter(|character| character.is_ascii_alphanumeric())
                        .flat_map(char::to_lowercase)
                        .collect();
                    let non_secret_token_field = [
                        "maxtokens",
                        "prompttokens",
                        "completiontokens",
                        "totaltokens",
                        "tokencount",
                        "tokenusage",
                    ]
                    .contains(&normalized.as_str());
                    let sensitive = !non_secret_token_field
                        && [
                            "password",
                            "passwd",
                            "secret",
                            "token",
                            "credential",
                            "authorization",
                            "cookie",
                            "apikey",
                            "privatekey",
                            "accesskey",
                            "cardnumber",
                            "securitycode",
                            "ssn",
                            "idempotencykey",
                        ]
                        .iter()
                        .any(|part| normalized.contains(part));
                    (
                        key,
                        if sensitive {
                            Value::String("[REDACTED]".to_owned())
                        } else {
                            redact_sensitive_json(value)
                        },
                    )
                })
                .collect(),
        ),
        Value::Array(values) => {
            Value::Array(values.into_iter().map(redact_sensitive_json).collect())
        }
        other => other,
    }
}

fn sanitize_diagnostic_label(value: Option<&str>) -> Option<&str> {
    value.filter(|value| !looks_like_sensitive_diagnostic_label(value))
}

fn looks_like_sensitive_diagnostic_label(value: &str) -> bool {
    let normalized = value.to_ascii_lowercase();
    let key_prefixes = [
        "sk_live_",
        "sk_test_",
        "rk_live_",
        "rk_test_",
        "sk-proj-",
        "sk-svcacct-",
        "ghp_",
        "gho_",
        "ghu_",
        "ghs_",
        "ghr_",
        "github_pat_",
        "xoxb-",
        "xoxp-",
        "xoxa-",
        "xoxr-",
        "xoxs-",
        "ya29.",
    ];
    if key_prefixes
        .iter()
        .any(|prefix| normalized.starts_with(prefix))
    {
        return true;
    }

    value.len() >= 32
        && value.bytes().all(|byte| byte.is_ascii_alphanumeric())
        && value.bytes().any(|byte| byte.is_ascii_alphabetic())
        && value.bytes().any(|byte| byte.is_ascii_digit())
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

fn metric_bucket_count(window_seconds: i64, bucket_seconds: i64) -> i64 {
    window_seconds / bucket_seconds + i64::from(window_seconds % bucket_seconds != 0)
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

#[cfg(test)]
mod trace_completeness_tests {
    use super::{sanitize_diagnostic_label, trace_completeness_from_evidence};

    #[test]
    fn opaque_secret_shaped_diagnostic_labels_are_removed() {
        assert_eq!(
            sanitize_diagnostic_label(Some("syntheticsecret0123456789abcdef0")),
            None
        );
        assert_eq!(
            sanitize_diagnostic_label(Some("python.agent.echo")),
            Some("python.agent.echo")
        );
        assert_eq!(sanitize_diagnostic_label(None), None);
    }

    #[test]
    fn underscore_bearing_key_shaped_diagnostic_labels_are_removed() {
        for secret in ["sk_live_abcd1234", "sk_test_abcd1234", "ghp_abcd1234"] {
            assert_eq!(sanitize_diagnostic_label(Some(secret)), None);
        }
        assert_eq!(
            sanitize_diagnostic_label(Some("citation_validation_failed")),
            Some("citation_validation_failed")
        );
        assert_eq!(
            sanitize_diagnostic_label(Some("python.agent.echo")),
            Some("python.agent.echo")
        );
    }

    #[test]
    fn complete_trace_is_scoped_and_has_no_failure_reasons() {
        let completeness = trace_completeness_from_evidence(2, 2, Some(true), false, 2);

        assert_eq!(completeness.status, "complete");
        assert!(completeness.reason_codes.is_empty());
        assert!(
            completeness
                .known_limitations
                .contains(&"otel_exporter_health_not_persisted")
        );
        assert!(
            completeness
                .known_limitations
                .contains(&"distributed_recording_not_linked")
        );
    }

    #[test]
    fn partial_trace_explains_missing_roots_drops_and_incomplete_capture() {
        let completeness = trace_completeness_from_evidence(3, 2, Some(false), true, 1);

        assert_eq!(completeness.status, "partial");
        assert_eq!(
            completeness.reason_codes,
            [
                "diagnostic_evidence_missing_for_attempts",
                "attempt_root_missing",
                "worker_reported_incomplete_capture",
                "worker_reported_dropped_events",
            ]
        );
    }

    #[test]
    fn unavailable_trace_distinguishes_no_attempts_from_missing_diagnostics() {
        let before_execution = trace_completeness_from_evidence(0, 0, None, false, 0);
        let missing = trace_completeness_from_evidence(1, 0, None, false, 0);

        assert_eq!(before_execution.status, "unavailable");
        assert_eq!(before_execution.reason_codes, ["no_attempts"]);
        assert_eq!(missing.status, "unavailable");
        assert_eq!(missing.reason_codes, ["no_diagnostic_spans_available"]);
    }
}
