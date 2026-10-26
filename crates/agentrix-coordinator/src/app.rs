use std::time::Duration;

use axum::{
    Extension, Json, Router,
    body::Body,
    extract::{
        DefaultBodyLimit, Path, Query, State,
        rejection::{JsonRejection, PathRejection, QueryRejection},
    },
    http::{HeaderMap, Request, Response, StatusCode, header},
    middleware::{self, Next},
    response::IntoResponse,
    routing::{get, post},
};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::Digest;
use tower_http::trace::TraceLayer;
use tracing::{Level, Span, field};

use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{ExternalOperationStatus, RetryPolicy},
    workflow::WorkflowStatus,
};
use agentrix_protocol::worker::{
    DiagnosticSpanBatch, StepLeaseHeartbeatRequest, StepLeaseHeartbeatResponse, TaskAssignment,
    TaskClaimRequest, TaskClaimResponse, TaskResultAcknowledgement, TaskResultOutcome,
    TaskResultSubmission, WorkerCapabilities, WorkerHeartbeatRequest, WorkerHeartbeatResponse,
    WorkerLifecycleEvent, WorkerLifecycleStatus, WorkerProtocolVersion, WorkerRecord,
    WorkerRegisterRequest, WorkerRegistrationResponse,
};

use crate::{
    config::{AppConfig, PersistenceMode, WorkflowExecutionMode},
    errors::{self, ApiError},
    execution::{ExecutionConfig, StepHandlerRegistry, WorkerReadiness},
    health,
    operator_auth::{AuthenticatedOperator, OperatorAuthority},
    persistence::{
        ApprovalAction, ApprovalEventRecord, ApprovalRecord, ConsoleEvaluationActivity,
        DiagnosticActivitySummary, DiagnosticSpanRecord, ExternalOperationRecord, PersistenceError,
        RemoteTaskContext, StepCreate, StepRecord, TimelineRecord, WorkflowCreate, WorkflowEvent,
        WorkflowGraphCreate, WorkflowListItem, WorkflowMetricsRecord, WorkflowRecord,
        WorkflowRepository, WorkflowStateCounts,
    },
    policy::{PolicyDecision, WorkflowPolicy},
    redis_wake::RedisWakePublisher,
    worker_auth::WorkerCredential,
    worker_registry::{WorkerRegistry, WorkerRegistryError},
};

#[derive(Clone)]
pub struct AppState {
    pub(crate) service_name: String,
    pub(crate) version: &'static str,
    pub(crate) persistence_required: bool,
    pub(crate) execution_required: bool,
    pub(crate) repository: Option<WorkflowRepository>,
    pub(crate) handlers: Option<StepHandlerRegistry>,
    pub(crate) workers: Option<WorkerReadiness>,
    pub(crate) worker_registry: Option<WorkerRegistry>,
    pub(crate) worker_auth: Option<WorkerCredential>,
    pub(crate) worker_page_size: i64,
    pub(crate) remote_execution_enabled: bool,
    pub(crate) python_remote_handler_ids: Vec<String>,
    pub(crate) execution: ExecutionConfig,
    pub(crate) redis_wake: Option<RedisWakePublisher>,
}

pub fn build_router(config: AppConfig) -> Router {
    build_router_with_repository(config, None)
}

pub fn build_router_with_repository(
    config: AppConfig,
    repository: Option<WorkflowRepository>,
) -> Router {
    build_router_internal(config, repository, None, None)
}

pub fn build_router_with_execution(
    config: AppConfig,
    repository: Option<WorkflowRepository>,
    handlers: StepHandlerRegistry,
    workers: WorkerReadiness,
) -> Router {
    build_router_internal(config, repository, Some(handlers), Some(workers))
}

pub fn build_router_with_execution_and_redis(
    config: AppConfig,
    repository: Option<WorkflowRepository>,
    handlers: StepHandlerRegistry,
    workers: WorkerReadiness,
    redis_wake: Option<RedisWakePublisher>,
) -> Router {
    build_router_internal_with_redis(
        config,
        repository,
        Some(handlers),
        Some(workers),
        redis_wake,
    )
}

fn build_router_internal(
    config: AppConfig,
    repository: Option<WorkflowRepository>,
    handlers: Option<StepHandlerRegistry>,
    workers: Option<WorkerReadiness>,
) -> Router {
    build_router_internal_with_redis(config, repository, handlers, workers, None)
}

fn build_router_internal_with_redis(
    config: AppConfig,
    repository: Option<WorkflowRepository>,
    handlers: Option<StepHandlerRegistry>,
    workers: Option<WorkerReadiness>,
    redis_wake: Option<RedisWakePublisher>,
) -> Router {
    let worker_registry = if config.worker_control.enabled {
        repository.as_ref().map(|repository| {
            WorkerRegistry::new(
                repository.pool().clone(),
                config.worker_control.heartbeat_interval,
                config.worker_control.lease_duration,
                config.worker_control.max_metadata_bytes,
                config
                    .worker_control
                    .credential
                    .as_ref()
                    .expect("worker-control configuration requires authentication")
                    .fingerprint(),
            )
        })
    } else {
        None
    };
    let state = AppState {
        service_name: config.service_name,
        version: env!("CARGO_PKG_VERSION"),
        persistence_required: config.persistence_mode == PersistenceMode::Postgres,
        execution_required: config.execution_mode == WorkflowExecutionMode::Enabled,
        repository,
        handlers,
        workers,
        worker_registry,
        worker_auth: config.worker_control.credential.clone(),
        worker_page_size: 100,
        remote_execution_enabled: config.execution_mode == WorkflowExecutionMode::Remote,
        python_remote_handler_ids: config.worker_control.python_handler_allowlist.clone(),
        execution: config.execution.clone(),
        redis_wake,
    };

    let mut router = Router::new()
        .route("/health/live", get(health::live))
        .route("/health/ready", get(health::ready))
        .route("/version", get(health::version))
        .route("/v1/workflows", get(list_workflows).post(create_workflow))
        .route("/v1/workflow-handlers", get(list_workflow_handlers))
        .route("/v1/workflows/{id}", get(get_workflow))
        .route("/v1/workflows/{id}/graph", get(get_workflow_graph))
        .route("/v1/workflows/{id}/cancel", post(cancel_workflow))
        .route("/v1/workflows/{id}/steps", get(list_steps))
        .route("/v1/workflows/{id}/results", get(list_results))
        .route(
            "/v1/workflows/{id}/steps/{step_id}/attempts",
            get(list_attempts),
        )
        .route(
            "/v1/workflows/{id}/steps/{step_id}/external-operation",
            get(get_external_operation),
        )
        .route(
            "/v1/workflows/{id}/steps/{step_id}/resolve",
            post(resolve_external_operation),
        )
        .route("/v1/workflows/{id}/events", get(list_events))
        .route("/v1/workflows/{id}/timeline", get(workflow_timeline))
        .route("/v1/workflows/{id}/trace", get(workflow_trace))
        .route("/v1/workflows/{id}/metrics", get(workflow_metrics))
        .route("/v1/workflows/{id}/explain", get(explain_workflow))
        .route("/v1/console/overview", get(console_overview))
        .route("/v1/console/workers", get(list_console_workers))
        .route("/v1/console/workers/{id}", get(get_console_worker))
        .route("/v1/console/evaluations", get(list_console_evaluations));

    let operator_routes = Router::new()
        .route("/v1/approvals", get(list_pending_approvals))
        .route("/v1/approvals/{id}", get(get_approval))
        .route("/v1/approvals/{id}/history", get(list_approval_history))
        .route("/v1/approvals/{id}/approve", post(approve_request))
        .route("/v1/approvals/{id}/reject", post(reject_request))
        .route("/v1/workflows/{id}/policy", get(get_workflow_policy))
        .with_state(state.clone())
        .layer(middleware::from_fn_with_state(
            state.clone(),
            operator_authentication,
        ));
    router = router.merge(operator_routes);

    if let Some(credential) = state.worker_auth.clone() {
        let worker_routes = Router::new()
            .route("/v1/workers/register", post(register_worker))
            .route("/v1/workers", get(list_workers))
            .route("/v1/workers/{id}", get(get_worker))
            .route("/v1/workers/{id}/heartbeat", post(worker_heartbeat))
            .route("/v1/workers/{id}/tasks/claim", post(claim_remote_task))
            .route(
                "/v1/workers/{id}/tasks/{attempt_id}/start",
                post(start_remote_task),
            )
            .route(
                "/v1/workers/{id}/tasks/{attempt_id}/heartbeat",
                post(heartbeat_remote_task),
            )
            .route(
                "/v1/workers/{id}/tasks/{attempt_id}/result",
                post(submit_remote_result),
            )
            .route("/v1/workers/{id}/diagnostics", post(ingest_diagnostics))
            .route("/v1/workers/{id}/events", get(list_worker_events))
            .with_state(state.clone())
            .layer(middleware::from_fn_with_state(
                credential,
                worker_authentication,
            ));
        router = router.merge(worker_routes);
    }

    router
        .fallback(errors::not_found)
        .method_not_allowed_fallback(errors::method_not_allowed)
        .with_state(state)
        .layer(DefaultBodyLimit::max(2 * 1024 * 1024))
        .layer(
            TraceLayer::new_for_http()
                .make_span_with(|request: &Request<Body>| {
                    tracing::info_span!(
                        "http.request",
                        method = %request.method(),
                        route = route_label(request.uri().path()),
                        status = field::Empty,
                        latency_ms = field::Empty,
                    )
                })
                .on_request(|_request: &Request<Body>, _span: &Span| {})
                .on_response(
                    |response: &Response<Body>, latency: Duration, span: &Span| {
                        let latency_ms = latency.as_millis();
                        span.record("status", field::display(response.status()));
                        span.record("latency_ms", latency_ms);
                        tracing::event!(
                            parent: span,
                            Level::INFO,
                            status = %response.status(),
                            latency_ms,
                            "request completed"
                        );
                    },
                ),
        )
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CreateWorkflowRequest {
    name: String,
    input: Value,
    #[serde(default)]
    steps: Vec<CreateStepRequest>,
    #[serde(default)]
    policy: Option<WorkflowPolicy>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CreateStepRequest {
    id: Option<StepId>,
    #[serde(default, deserialize_with = "deserialize_dependencies")]
    depends_on: Option<Vec<StepId>>,
    name: String,
    #[serde(default)]
    handler_id: Option<String>,
    #[serde(default, deserialize_with = "deserialize_present_json")]
    input: Option<Value>,
    #[serde(default)]
    retry_policy: RetryPolicy,
}

fn deserialize_dependencies<'de, D>(deserializer: D) -> Result<Option<Vec<StepId>>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    // Missing is legacy mode; an explicit null must not silently become missing.
    Vec::<StepId>::deserialize(deserializer).map(Some)
}

fn deserialize_present_json<'de, D>(deserializer: D) -> Result<Option<Value>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    Value::deserialize(deserializer).map(Some)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PageQuery {
    limit: Option<i64>,
    offset: Option<i64>,
    after_sequence: Option<i64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct OffsetPageQuery {
    limit: Option<i64>,
    offset: Option<i64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ApprovalPageQuery {
    limit: Option<i64>,
    offset: Option<i64>,
    status: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct WorkerPageQuery {
    limit: Option<i64>,
    offset: Option<i64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct WorkflowListQuery {
    limit: Option<i64>,
    cursor: Option<String>,
    status: Option<String>,
    created_after: Option<DateTime<Utc>>,
    created_before: Option<DateTime<Utc>>,
    id: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ConsoleOverviewQuery {
    window_seconds: Option<i64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ConsoleEvaluationQuery {
    limit: Option<i64>,
    cursor: Option<String>,
    operation: Option<String>,
    status: Option<String>,
    fault_injected: Option<bool>,
}

#[derive(Serialize)]
struct WorkerPage<T> {
    items: Vec<T>,
    limit: i64,
    offset: i64,
}

#[derive(Serialize)]
struct ApprovalPage {
    items: Vec<ApprovalRecord>,
    limit: i64,
    offset: i64,
}

#[derive(Serialize)]
struct ApprovalHistoryPage {
    items: Vec<ApprovalEventRecord>,
    limit: i64,
    offset: i64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ApprovalDecisionRequest {
    decision_id: uuid::Uuid,
    expected_version: i64,
}

#[derive(Serialize)]
struct WorkflowPolicyEvidence {
    workflow_id: RunId,
    policy: Option<WorkflowPolicy>,
}

#[derive(Serialize)]
struct ApprovalDetailResponse {
    approval: ApprovalRecord,
    policy: WorkflowPolicy,
    events: Vec<ApprovalEventRecord>,
    workflow_status: String,
    step_status: String,
    handler_dispatched: bool,
    handler_ever_dispatched: bool,
    external_operation_status: Option<String>,
    decision_reason: String,
}

#[derive(Serialize)]
struct WorkflowListPage {
    items: Vec<WorkflowListItem>,
    limit: i64,
    next_cursor: Option<String>,
}

#[derive(Serialize)]
struct ConsoleOverview {
    as_of: DateTime<Utc>,
    window_seconds: i64,
    window_start: DateTime<Utc>,
    workflow_counts: WorkflowStateCounts,
    recent_workflows: Vec<WorkflowListItem>,
    recent_failures: Vec<WorkflowListItem>,
    worker_counts: Option<crate::worker_registry::WorkerRegistryCounts>,
    diagnostics: DiagnosticActivitySummary,
}

#[derive(Serialize)]
struct ConsoleWorkerSummary {
    worker_id: WorkerId,
    runtime_version: String,
    registration_generation: u64,
    capabilities: WorkerCapabilities,
    status: WorkerLifecycleStatus,
    available: bool,
    registered_at: DateTime<Utc>,
    last_heartbeat_at: Option<DateTime<Utc>>,
    lease_expires_at: DateTime<Utc>,
    active_attempt_count: u64,
}

impl From<WorkerRecord> for ConsoleWorkerSummary {
    fn from(worker: WorkerRecord) -> Self {
        Self {
            worker_id: worker.worker_id,
            runtime_version: worker.runtime_version,
            registration_generation: worker.registration_generation,
            capabilities: worker.capabilities,
            status: worker.status,
            available: worker.available,
            registered_at: worker.registered_at,
            last_heartbeat_at: worker.last_heartbeat_at,
            lease_expires_at: worker.lease_expires_at,
            active_attempt_count: worker.active_attempt_count,
        }
    }
}

#[derive(Serialize)]
struct ConsoleEvaluationPage {
    items: Vec<ConsoleEvaluationActivity>,
    limit: i64,
    next_cursor: Option<String>,
}

const MAX_CONSOLE_PAGE_SIZE: i64 = 100;
const MAX_CONSOLE_WORKFLOW_WINDOW_SECONDS: i64 = 604_800;
const DEFAULT_CONSOLE_WORKFLOW_WINDOW_SECONDS: i64 = 86_400;

#[derive(Serialize)]
struct WorkerErrorEnvelope {
    error: WorkerErrorDetail,
}

#[derive(Serialize)]
struct WorkerErrorDetail {
    code: &'static str,
    message: &'static str,
}

async fn worker_authentication(
    State(credential): State<WorkerCredential>,
    request: Request<Body>,
    next: Next,
) -> Response<Body> {
    if credential.verify_headers(request.headers()) {
        next.run(request).await
    } else {
        tracing::warn!("worker control-plane authentication rejected");
        (
            StatusCode::UNAUTHORIZED,
            [(header::WWW_AUTHENTICATE, "Bearer")],
            Json(WorkerErrorEnvelope {
                error: WorkerErrorDetail {
                    code: "worker_unauthorized",
                    message: "Valid worker authentication is required.",
                },
            }),
        )
            .into_response()
    }
}

async fn operator_authentication(
    State(state): State<AppState>,
    mut request: Request<Body>,
    next: Next,
) -> Response<Body> {
    let repository = match state.repository.as_ref() {
        Some(repository) => repository,
        None => return ApiError::OperatorAuthorityUnconfigured.into_response(),
    };
    let authority = match repository.operator_authority().await {
        Ok(Some((credential_id, verifier, generation))) => {
            OperatorAuthority::new(credential_id, verifier, generation)
        }
        Ok(None) => return ApiError::OperatorAuthorityUnconfigured.into_response(),
        Err(error) => return ApiError::Persistence(error).into_response(),
    };
    let Some(operator) = authority.authenticate(request.headers()) else {
        return ApiError::OperatorUnauthorized.into_response();
    };
    request.extensions_mut().insert(operator);
    let mut response = next.run(request).await;
    response.headers_mut().insert(
        header::CACHE_CONTROL,
        axum::http::HeaderValue::from_static("no-store"),
    );
    response
}

async fn authenticate_operator(
    headers: &HeaderMap,
    repository: &WorkflowRepository,
) -> Result<AuthenticatedOperator, ApiError> {
    let (credential_id, verifier, generation) = repository
        .operator_authority()
        .await
        .map_err(ApiError::Persistence)?
        .ok_or(ApiError::OperatorAuthorityUnconfigured)?;
    OperatorAuthority::new(credential_id, verifier, generation)
        .authenticate(headers)
        .ok_or(ApiError::OperatorUnauthorized)
}

async fn register_worker(
    State(state): State<AppState>,
    payload: Result<Json<WorkerRegisterRequest>, JsonRejection>,
) -> Result<(StatusCode, Json<WorkerRegistrationResponse>), ApiError> {
    let Json(request) = payload.map_err(|rejection| {
        if rejection.status() == StatusCode::PAYLOAD_TOO_LARGE {
            ApiError::WorkerRegistry(WorkerRegistryError::MetadataTooLarge)
        } else {
            ApiError::BadRequest
        }
    })?;
    let registry = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let response = match registry.register(request).await {
        Ok(response) => response,
        Err(error) => {
            tracing::warn!(reason = %error, "worker registration rejected");
            return Err(ApiError::WorkerRegistry(error));
        }
    };
    Ok((StatusCode::OK, Json(response)))
}

async fn worker_heartbeat(
    State(state): State<AppState>,
    path: Result<Path<WorkerId>, PathRejection>,
    payload: Result<Json<WorkerHeartbeatRequest>, JsonRejection>,
) -> Result<Json<WorkerHeartbeatResponse>, ApiError> {
    let Path(worker_id) = path.map_err(|_| ApiError::BadRequest)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    let registry = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let response = match registry.heartbeat(worker_id, request).await {
        Ok(response) => response,
        Err(error) => {
            tracing::warn!(worker_id = %worker_id, reason = %error, "worker heartbeat rejected");
            return Err(ApiError::WorkerRegistry(error));
        }
    };
    Ok(Json(response))
}

async fn claim_remote_task(
    State(state): State<AppState>,
    path: Result<Path<WorkerId>, PathRejection>,
    payload: Result<Json<TaskClaimRequest>, JsonRejection>,
) -> Result<Json<TaskClaimResponse>, ApiError> {
    ensure_remote_execution(&state)?;
    let Path(worker_id) = path.map_err(|_| ApiError::BadRequest)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    request.validate().map_err(|_| ApiError::BadRequest)?;
    let registry = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let repository = state
        .repository
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let handlers = state
        .handlers
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let claim = repository
        .claim_next_remote_step(
            worker_id,
            request.registration_generation,
            registry.authentication_fingerprint(),
            handlers.remote_pure_identifiers(),
            state.python_remote_handler_ids.clone(),
            state.execution.lease_duration,
        )
        .await
        .map_err(ApiError::Persistence)?;
    match claim {
        Some(claim) => {
            let handler_id = claim
                .handler_id
                .clone()
                .ok_or(ApiError::WorkerExecutionDisabled)?;
            let generation = claim
                .registration_generation
                .ok_or(ApiError::WorkerExecutionDisabled)?;
            Ok(Json(TaskClaimResponse::Assigned {
                task: Box::new(TaskAssignment {
                    protocol_version: WorkerProtocolVersion::V1,
                    worker_id,
                    registration_generation: generation as u64,
                    workflow_id: claim.workflow_run_id,
                    step_id: claim.step_id,
                    attempt_id: claim.attempt_id,
                    attempt_number: u64::try_from(claim.attempt_number)
                        .map_err(|_| ApiError::internal())?,
                    handler_id,
                    input: claim.input,
                    operation_id: claim.operation_key,
                    fencing_token: claim.fencing_token,
                    lease_expires_at: claim.lease_expires_at,
                    lease_heartbeat_interval_ms: u64::try_from(
                        state.execution.heartbeat_interval.as_millis(),
                    )
                    .map_err(|_| ApiError::internal())?,
                    execution_deadline_at: chrono::Utc::now() + state.execution.handler_timeout,
                    execution_timeout_ms: u64::try_from(
                        state.execution.handler_timeout.as_millis(),
                    )
                    .map_err(|_| ApiError::internal())?,
                    retry_policy: claim.retry_policy,
                    trace_id: claim.workflow_run_id.as_uuid().simple().to_string(),
                    traceparent: Some(format!(
                        "00-{}-{}-01",
                        claim.workflow_run_id.as_uuid().simple(),
                        &claim.attempt_id.simple().to_string()[..16]
                    )),
                }),
            }))
        }
        None => Ok(Json(TaskClaimResponse::NoWorkAvailable {
            retry_after_ms: u64::try_from(state.execution.poll_interval.as_millis()).unwrap_or(250),
        })),
    }
}

async fn start_remote_task(
    State(state): State<AppState>,
    path: Result<Path<(WorkerId, uuid::Uuid)>, PathRejection>,
    payload: Result<Json<StepLeaseHeartbeatRequest>, JsonRejection>,
) -> Result<StatusCode, ApiError> {
    ensure_remote_execution(&state)?;
    let Path((worker_id, attempt_id)) = path.map_err(|_| ApiError::BadRequest)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    validate_remote_heartbeat(&request)?;
    if request.attempt_id != attempt_id {
        return Err(ApiError::BadRequest);
    }
    let registry = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    state
        .repository
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?
        .mark_remote_handler_invocation_started_by_attempt(
            worker_id,
            request.registration_generation,
            attempt_id,
            request.fencing_token,
            registry.authentication_fingerprint(),
        )
        .await
        .map_err(ApiError::Persistence)?;
    Ok(StatusCode::NO_CONTENT)
}

async fn heartbeat_remote_task(
    State(state): State<AppState>,
    path: Result<Path<(WorkerId, uuid::Uuid)>, PathRejection>,
    payload: Result<Json<StepLeaseHeartbeatRequest>, JsonRejection>,
) -> Result<Json<StepLeaseHeartbeatResponse>, ApiError> {
    ensure_remote_execution(&state)?;
    let Path((worker_id, attempt_id)) = path.map_err(|_| ApiError::BadRequest)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    validate_remote_heartbeat(&request)?;
    if request.attempt_id != attempt_id {
        return Err(ApiError::BadRequest);
    }
    let repository = state
        .repository
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let fingerprint = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?
        .authentication_fingerprint();
    match repository
        .renew_remote_lease_by_attempt(
            worker_id,
            request.registration_generation,
            attempt_id,
            request.fencing_token,
            fingerprint,
            state.execution.lease_duration,
        )
        .await
    {
        Ok(lease_expires_at) => Ok(Json(StepLeaseHeartbeatResponse::Renewed {
            lease_expires_at,
        })),
        Err(PersistenceError::LeaseLost) => Ok(Json(StepLeaseHeartbeatResponse::LeaseLost)),
        Err(error) => Err(ApiError::Persistence(error)),
    }
}

async fn submit_remote_result(
    State(state): State<AppState>,
    path: Result<Path<(WorkerId, uuid::Uuid)>, PathRejection>,
    payload: Result<Json<TaskResultSubmission>, JsonRejection>,
) -> Result<Json<TaskResultAcknowledgement>, ApiError> {
    ensure_remote_execution(&state)?;
    let Path((worker_id, attempt_id)) = path.map_err(|_| ApiError::BadRequest)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    request.validate().map_err(|_| ApiError::BadRequest)?;
    if request.attempt_id != attempt_id {
        return Err(ApiError::BadRequest);
    }
    let bytes = serde_json::to_vec(&request).map_err(|_| ApiError::BadRequest)?;
    let outcome_fingerprint: [u8; 32] = sha2::Sha256::digest(bytes).into();
    let registry = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let authentication_fingerprint = registry.authentication_fingerprint();
    let repository = state
        .repository
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let remote_context = RemoteTaskContext {
        worker_id,
        registration_generation: request.registration_generation,
        attempt_id,
        fencing_token: request.fencing_token,
        authentication_fingerprint,
        outcome_fingerprint,
    };
    let acknowledgement = match request.outcome {
        TaskResultOutcome::Succeeded { output } => repository
            .complete_remote_step(remote_context, output)
            .await
            .map_err(ApiError::Persistence)?,
        TaskResultOutcome::Failed {
            error_code,
            category,
        } => repository
            .fail_remote_step_with_retry(remote_context, &error_code, category)
            .await
            .map_err(ApiError::Persistence)?,
    };
    let acknowledgement =
        serde_json::from_value(acknowledgement).map_err(|_| ApiError::internal())?;
    if let Some(publisher) = &state.redis_wake {
        publisher.notify();
    }
    Ok(Json(acknowledgement))
}

#[derive(Serialize)]
struct DiagnosticAcknowledgement {
    accepted: bool,
    stored: usize,
}

async fn ingest_diagnostics(
    State(state): State<AppState>,
    path: Result<Path<WorkerId>, PathRejection>,
    payload: Result<Json<DiagnosticSpanBatch>, JsonRejection>,
) -> Result<Json<DiagnosticAcknowledgement>, ApiError> {
    let Path(worker_id) = path.map_err(|_| ApiError::BadRequest)?;
    let Json(batch) = payload.map_err(|_| ApiError::BadRequest)?;
    batch.validate().map_err(|_| ApiError::BadRequest)?;
    let registry = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let stored = required_repository(&state)?
        .record_diagnostic_spans(worker_id, registry.authentication_fingerprint(), batch)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(DiagnosticAcknowledgement {
        accepted: true,
        stored,
    }))
}

fn ensure_remote_execution(state: &AppState) -> Result<(), ApiError> {
    if state.remote_execution_enabled {
        Ok(())
    } else {
        Err(ApiError::WorkerExecutionDisabled)
    }
}

fn validate_remote_heartbeat(request: &StepLeaseHeartbeatRequest) -> Result<(), ApiError> {
    if request.registration_generation == 0 || request.fencing_token <= 0 {
        return Err(ApiError::BadRequest);
    }
    Ok(())
}

async fn get_worker(
    State(state): State<AppState>,
    path: Result<Path<WorkerId>, PathRejection>,
) -> Result<Json<WorkerRecord>, ApiError> {
    let Path(worker_id) = path.map_err(|_| ApiError::BadRequest)?;
    let registry = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    Ok(Json(
        registry
            .get(worker_id)
            .await
            .map_err(ApiError::WorkerRegistry)?,
    ))
}

async fn list_workers(
    State(state): State<AppState>,
    query: Result<Query<WorkerPageQuery>, QueryRejection>,
) -> Result<Json<WorkerPage<WorkerRecord>>, ApiError> {
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let limit = query.limit.unwrap_or(50).min(state.worker_page_size);
    let offset = query.offset.unwrap_or(0);
    let registry = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let items = registry
        .list(limit, offset)
        .await
        .map_err(ApiError::WorkerRegistry)?;
    Ok(Json(WorkerPage {
        items,
        limit,
        offset,
    }))
}

async fn console_overview(
    State(state): State<AppState>,
    query: Result<Query<ConsoleOverviewQuery>, QueryRejection>,
) -> Result<Json<ConsoleOverview>, ApiError> {
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let window_seconds = query
        .window_seconds
        .unwrap_or(DEFAULT_CONSOLE_WORKFLOW_WINDOW_SECONDS);
    if !(1..=MAX_CONSOLE_WORKFLOW_WINDOW_SECONDS).contains(&window_seconds) {
        return Err(ApiError::BadRequest);
    }
    let repository = required_repository(&state)?;
    let summary = repository
        .workflow_overview(window_seconds)
        .await
        .map_err(ApiError::Persistence)?;
    let mut recent_workflows = repository
        .list_workflows(
            8,
            None,
            None,
            Some(summary.window_start),
            Some(summary.as_of),
            None,
        )
        .await
        .map_err(ApiError::Persistence)?;
    recent_workflows.truncate(8);
    let recent_failures = repository
        .list_recent_failures(summary.window_start, summary.as_of, 8)
        .await
        .map_err(ApiError::Persistence)?;
    let worker_counts = match state.worker_registry.as_ref() {
        Some(registry) => Some(registry.counts().await.map_err(ApiError::WorkerRegistry)?),
        None => None,
    };
    Ok(Json(ConsoleOverview {
        as_of: summary.as_of,
        window_seconds,
        window_start: summary.window_start,
        workflow_counts: summary.workflow_counts,
        recent_workflows,
        recent_failures,
        worker_counts,
        diagnostics: summary.diagnostics,
    }))
}

async fn list_console_workers(
    State(state): State<AppState>,
    query: Result<Query<WorkerPageQuery>, QueryRejection>,
) -> Result<Json<WorkerPage<ConsoleWorkerSummary>>, ApiError> {
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let limit = query.limit.unwrap_or(50);
    let offset = query.offset.unwrap_or(0);
    if !(1..=MAX_CONSOLE_PAGE_SIZE).contains(&limit) || !(0..=100_000).contains(&offset) {
        return Err(ApiError::BadRequest);
    }
    let registry = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let items = registry
        .list(limit, offset)
        .await
        .map_err(ApiError::WorkerRegistry)?
        .into_iter()
        .map(ConsoleWorkerSummary::from)
        .collect();
    Ok(Json(WorkerPage {
        items,
        limit,
        offset,
    }))
}

async fn get_console_worker(
    State(state): State<AppState>,
    path: Result<Path<WorkerId>, PathRejection>,
) -> Result<Json<ConsoleWorkerSummary>, ApiError> {
    let Path(worker_id) = path.map_err(|_| ApiError::BadRequest)?;
    let registry = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let worker = registry
        .get(worker_id)
        .await
        .map_err(ApiError::WorkerRegistry)?;
    Ok(Json(worker.into()))
}

async fn list_console_evaluations(
    State(state): State<AppState>,
    query: Result<Query<ConsoleEvaluationQuery>, QueryRejection>,
) -> Result<Json<ConsoleEvaluationPage>, ApiError> {
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let limit = query.limit.unwrap_or(50);
    if !(1..=MAX_CONSOLE_PAGE_SIZE).contains(&limit)
        || query
            .operation
            .as_deref()
            .is_some_and(|value| !matches!(value, "retrieval" | "evaluation"))
        || query
            .status
            .as_deref()
            .is_some_and(|value| !matches!(value, "ok" | "error" | "cancelled"))
    {
        return Err(ApiError::BadRequest);
    }
    let cursor = query.cursor.as_deref().map(decode_cursor).transpose()?;
    let mut items = required_repository(&state)?
        .list_console_evaluation_activity(
            limit,
            cursor,
            query.operation.as_deref(),
            query.status.as_deref(),
            query.fault_injected,
        )
        .await
        .map_err(ApiError::Persistence)?;
    let has_more = items.len() > usize::try_from(limit).map_err(|_| ApiError::internal())?;
    if has_more {
        items.truncate(usize::try_from(limit).map_err(|_| ApiError::internal())?);
    }
    let next_cursor = has_more
        .then(|| items.last())
        .flatten()
        .map(|item| encode_cursor(item.recorded_at, item.event_id));
    Ok(Json(ConsoleEvaluationPage {
        items,
        limit,
        next_cursor,
    }))
}

async fn list_worker_events(
    State(state): State<AppState>,
    path: Result<Path<WorkerId>, PathRejection>,
    query: Result<Query<WorkerPageQuery>, QueryRejection>,
) -> Result<Json<WorkerPage<WorkerLifecycleEvent>>, ApiError> {
    let Path(worker_id) = path.map_err(|_| ApiError::BadRequest)?;
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let limit = query.limit.unwrap_or(50).min(state.worker_page_size);
    let offset = query.offset.unwrap_or(0);
    let registry = state
        .worker_registry
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let items = registry
        .events(worker_id, limit, offset)
        .await
        .map_err(ApiError::WorkerRegistry)?;
    Ok(Json(WorkerPage {
        items,
        limit,
        offset,
    }))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ResolveExternalOperationRequest {
    expected_version: i64,
    status: ExternalOperationStatus,
    #[serde(default)]
    result: Option<Value>,
    evidence: Value,
}

#[derive(Serialize)]
struct WorkflowSummary {
    id: RunId,
    name: String,
    status: agentrix_core::workflow::WorkflowStatus,
    created_at: chrono::DateTime<chrono::Utc>,
    updated_at: chrono::DateTime<chrono::Utc>,
    completed_at: Option<chrono::DateTime<chrono::Utc>>,
    version: i64,
}

#[derive(Serialize)]
struct StepSummary {
    id: StepId,
    workflow_run_id: RunId,
    ordinal: i32,
    name: String,
    handler_id: Option<String>,
    status: agentrix_core::workflow::StepStatus,
    retry_policy: RetryPolicy,
    next_eligible_at: Option<chrono::DateTime<chrono::Utc>>,
    created_at: chrono::DateTime<chrono::Utc>,
    updated_at: chrono::DateTime<chrono::Utc>,
    completed_at: Option<chrono::DateTime<chrono::Utc>>,
    version: i64,
}

#[derive(Serialize)]
struct StepResultSummary {
    step_id: StepId,
    status: agentrix_core::workflow::StepStatus,
    has_output: bool,
    output: Option<Value>,
}

#[derive(Serialize)]
struct WorkflowGraphSummary {
    workflow_id: RunId,
    nodes: Vec<WorkflowGraphNode>,
}

#[derive(Serialize)]
struct WorkflowGraphNode {
    step_id: StepId,
    name: String,
    ordinal: i32,
    depends_on: Vec<StepId>,
}

fn workflow_handler_ids(state: &AppState) -> Vec<String> {
    let mut identifiers = if state.remote_execution_enabled {
        let mut identifiers = state
            .handlers
            .as_ref()
            .map(StepHandlerRegistry::remote_pure_identifiers)
            .unwrap_or_default();
        identifiers.extend(state.python_remote_handler_ids.iter().cloned());
        identifiers
    } else if state.execution_required {
        state
            .handlers
            .as_ref()
            .map(StepHandlerRegistry::identifiers)
            .unwrap_or_default()
    } else {
        Vec::new()
    };
    identifiers.sort();
    identifiers.dedup();
    identifiers
}

async fn list_workflow_handlers(
    State(state): State<AppState>,
    query: Result<Query<WorkerPageQuery>, QueryRejection>,
) -> Result<Json<WorkerPage<String>>, ApiError> {
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let limit = query.limit.unwrap_or(50);
    let offset = query.offset.unwrap_or(0);
    if !(1..=100).contains(&limit) || !(0..=1_000_000).contains(&offset) {
        return Err(ApiError::BadRequest);
    }
    let items = workflow_handler_ids(&state)
        .into_iter()
        .skip(offset as usize)
        .take(limit as usize)
        .collect();
    Ok(Json(WorkerPage {
        items,
        limit,
        offset,
    }))
}

async fn get_workflow_graph(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
) -> Result<Json<WorkflowGraphSummary>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let id = parse_run_id(&raw_id)?;
    let nodes = required_repository(&state)?
        .get_workflow_graph(id)
        .await
        .map_err(ApiError::Persistence)?
        .into_iter()
        .map(|node| WorkflowGraphNode {
            step_id: node.id,
            name: node.name,
            ordinal: node.ordinal,
            depends_on: node.depends_on,
        })
        .collect();
    Ok(Json(WorkflowGraphSummary {
        workflow_id: id,
        nodes,
    }))
}

async fn create_workflow(
    State(state): State<AppState>,
    headers: HeaderMap,
    payload: Result<Json<CreateWorkflowRequest>, JsonRejection>,
) -> Result<impl IntoResponse, ApiError> {
    let Json(request) = payload.map_err(|rejection| {
        if rejection.status() == StatusCode::PAYLOAD_TOO_LARGE {
            ApiError::Persistence(PersistenceError::PayloadTooLarge)
        } else {
            ApiError::BadRequest
        }
    })?;
    if request.steps.len() > 256 {
        return Err(ApiError::Persistence(PersistenceError::TooManySteps));
    }
    if let Some(policy) = &request.policy {
        policy
            .validate()
            .map_err(|_| ApiError::Persistence(PersistenceError::InvalidPolicy))?;
        authenticate_operator(&headers, required_repository(&state)?).await?;
    }
    let graph_mode = request.steps.iter().any(|step| step.depends_on.is_some());
    if graph_mode
        && request
            .steps
            .iter()
            .any(|step| step.depends_on.is_none() || step.id.is_none())
    {
        return Err(ApiError::BadRequest);
    }
    if state.execution_required || state.remote_execution_enabled {
        if request.steps.is_empty() {
            return Err(ApiError::Persistence(
                PersistenceError::EmptyExecutableWorkflow,
            ));
        }
        state.handlers.as_ref().ok_or(ApiError::Persistence(
            PersistenceError::ExecutionUnavailable,
        ))?;
        let available_handlers = workflow_handler_ids(&state);
        if request.steps.iter().any(|step| {
            step.handler_id.as_deref().is_none_or(|identifier| {
                !available_handlers
                    .iter()
                    .any(|available| available == identifier)
            })
        }) {
            return Err(ApiError::Persistence(PersistenceError::InvalidHandler));
        }
    }
    let mut dependencies = Vec::new();
    let steps = request
        .steps
        .into_iter()
        .map(|step| {
            let id = step.id.unwrap_or_default();
            dependencies.extend(
                step.depends_on
                    .unwrap_or_default()
                    .into_iter()
                    .map(|dependency| (id, dependency)),
            );
            StepCreate {
                id,
                name: step.name,
                handler_id: step.handler_id,
                input: step.input,
                retry_policy: step.retry_policy,
            }
        })
        .collect();
    let workflow = WorkflowCreate {
        id: RunId::new(),
        name: request.name,
        input: request.input,
        steps,
    };
    let policy = request.policy;
    let policy_was_configured = policy.is_some();
    let record = if graph_mode {
        let mut graph =
            WorkflowGraphCreate::new(workflow, dependencies).map_err(|_| ApiError::BadRequest)?;
        if let Some(policy) = policy {
            graph = graph
                .with_policy(policy)
                .map_err(|_| ApiError::Persistence(PersistenceError::InvalidPolicy))?;
        }
        let repository = required_repository(&state)?;
        if state.remote_execution_enabled {
            repository.create_remote_workflow_graph(graph).await
        } else {
            repository.create_workflow_graph(graph).await
        }
    } else if let Some(policy) = policy {
        let step_ids: Vec<_> = workflow.steps.iter().map(|step| step.id).collect();
        let dependencies = step_ids.windows(2).map(|pair| (pair[1], pair[0])).collect();
        let graph = WorkflowGraphCreate::new(workflow, dependencies)
            .map_err(|_| ApiError::BadRequest)?
            .with_policy(policy)
            .map_err(|_| ApiError::Persistence(PersistenceError::InvalidPolicy))?;
        let repository = required_repository(&state)?;
        if state.remote_execution_enabled {
            repository.create_remote_workflow_graph(graph).await
        } else {
            repository.create_workflow_graph(graph).await
        }
    } else {
        let repository = required_repository(&state)?;
        if state.remote_execution_enabled {
            repository.create_remote_workflow(workflow).await
        } else {
            repository.create_workflow(workflow).await
        }
    }
    .map_err(ApiError::Persistence)?;
    if let Some(publisher) = &state.redis_wake {
        publisher.notify();
    }
    #[cfg(feature = "test-support")]
    if std::env::var("AGENTRIX_TEST_HOLD_AFTER_CREATE_COMMIT").is_ok_and(|value| value == "1") {
        std::future::pending::<()>().await;
    }
    let mut response = (StatusCode::CREATED, Json(WorkflowSummary::from(record))).into_response();
    if policy_was_configured {
        response.headers_mut().insert(
            header::CACHE_CONTROL,
            axum::http::HeaderValue::from_static("no-store"),
        );
    }
    Ok(response)
}

async fn list_pending_approvals(
    State(state): State<AppState>,
    query: Result<Query<ApprovalPageQuery>, QueryRejection>,
) -> Result<Json<ApprovalPage>, ApiError> {
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let limit = query.limit.unwrap_or(50);
    let offset = query.offset.unwrap_or(0);
    let status = query.status.as_deref().unwrap_or("PENDING");
    if !matches!(
        status,
        "PENDING" | "APPROVED" | "REJECTED" | "EXPIRED" | "SUPERSEDED" | "ALL"
    ) {
        return Err(ApiError::BadRequest);
    }
    let items = required_repository(&state)?
        .list_approvals(status, limit, offset)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(ApprovalPage {
        items,
        limit,
        offset,
    }))
}

async fn get_approval(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
) -> Result<Json<ApprovalDetailResponse>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let id = raw_id.parse().map_err(|_| ApiError::BadRequest)?;
    let detail = required_repository(&state)?
        .get_approval(id)
        .await
        .map_err(ApiError::Persistence)?;
    let decision_reason =
        policy_decision_reason(&detail.policy, detail.approval.handler_id.as_deref());
    Ok(Json(ApprovalDetailResponse {
        approval: detail.approval,
        policy: detail.policy,
        events: detail.events,
        workflow_status: detail.workflow_status,
        step_status: detail.step_status,
        handler_dispatched: detail.handler_dispatched,
        handler_ever_dispatched: detail.handler_ever_dispatched,
        external_operation_status: detail.external_operation_status,
        decision_reason,
    }))
}

async fn list_approval_history(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
    query: Result<Query<OffsetPageQuery>, QueryRejection>,
) -> Result<Json<ApprovalHistoryPage>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let approval_id = raw_id.parse().map_err(|_| ApiError::BadRequest)?;
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let limit = query.limit.unwrap_or(50);
    let offset = query.offset.unwrap_or(0);
    let items = required_repository(&state)?
        .list_approval_history(approval_id, limit, offset)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(ApprovalHistoryPage {
        items,
        limit,
        offset,
    }))
}

async fn get_workflow_policy(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
) -> Result<Json<WorkflowPolicyEvidence>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let workflow_id = parse_run_id(&raw_id)?;
    let policy = required_repository(&state)?
        .get_workflow_policy(workflow_id)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(WorkflowPolicyEvidence {
        workflow_id,
        policy,
    }))
}

async fn approve_request(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
    path: Result<Path<String>, PathRejection>,
    payload: Result<Json<ApprovalDecisionRequest>, JsonRejection>,
) -> Result<Json<ApprovalRecord>, ApiError> {
    decide_approval(state, operator, path, payload, ApprovalAction::Approve).await
}

async fn reject_request(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
    path: Result<Path<String>, PathRejection>,
    payload: Result<Json<ApprovalDecisionRequest>, JsonRejection>,
) -> Result<Json<ApprovalRecord>, ApiError> {
    decide_approval(state, operator, path, payload, ApprovalAction::Reject).await
}

async fn decide_approval(
    state: AppState,
    operator: AuthenticatedOperator,
    path: Result<Path<String>, PathRejection>,
    payload: Result<Json<ApprovalDecisionRequest>, JsonRejection>,
    action: ApprovalAction,
) -> Result<Json<ApprovalRecord>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let approval_id = raw_id.parse().map_err(|_| ApiError::BadRequest)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    let receipt = required_repository(&state)?
        .decide_approval(
            approval_id,
            request.decision_id,
            request.expected_version,
            action,
            operator.credential_id,
            operator.generation,
        )
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(receipt.approval))
}

fn policy_decision_reason(policy: &WorkflowPolicy, handler_id: Option<&str>) -> String {
    if let Some(rule) = policy
        .rules
        .iter()
        .find(|rule| Some(rule.handler_id.as_str()) == handler_id)
    {
        format!(
            "Exact handler rule '{}' selected {}.",
            rule.handler_id,
            policy_decision_name(rule.decision)
        )
    } else {
        format!(
            "No exact handler rule matched; policy default {} applied.",
            policy_decision_name(policy.default_decision)
        )
    }
}

const fn policy_decision_name(decision: PolicyDecision) -> &'static str {
    match decision {
        PolicyDecision::Allow => "ALLOW",
        PolicyDecision::Deny => "DENY",
        PolicyDecision::RequireApproval => "REQUIRE_APPROVAL",
    }
}

async fn get_workflow(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
) -> Result<Json<WorkflowSummary>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let id = parse_run_id(&raw_id)?;
    let record = required_repository(&state)?
        .get_workflow(id)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(record.into()))
}

async fn list_workflows(
    State(state): State<AppState>,
    query: Result<Query<WorkflowListQuery>, QueryRejection>,
) -> Result<Json<WorkflowListPage>, ApiError> {
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let limit = query.limit.unwrap_or(50);
    if !(1..=MAX_CONSOLE_PAGE_SIZE).contains(&limit) {
        return Err(ApiError::BadRequest);
    }
    let status = query
        .status
        .as_deref()
        .map(str::parse::<WorkflowStatus>)
        .transpose()
        .map_err(|_| ApiError::BadRequest)?;
    let id = query.id.as_deref().map(parse_run_id).transpose()?;
    let cursor = query.cursor.as_deref().map(decode_cursor).transpose()?;
    let repository = required_repository(&state)?;
    let mut items = repository
        .list_workflows(
            limit,
            cursor,
            status,
            query.created_after,
            query.created_before,
            id,
        )
        .await
        .map_err(ApiError::Persistence)?;
    let has_more = items.len() > usize::try_from(limit).map_err(|_| ApiError::internal())?;
    if has_more {
        items.truncate(usize::try_from(limit).map_err(|_| ApiError::internal())?);
    }
    let next_cursor = has_more
        .then(|| items.last())
        .flatten()
        .map(|item| encode_cursor(item.created_at, item.id.as_uuid()));
    Ok(Json(WorkflowListPage {
        items,
        limit,
        next_cursor,
    }))
}

async fn list_steps(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
    query: Result<Query<PageQuery>, QueryRejection>,
) -> Result<Json<Vec<StepSummary>>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    if query.after_sequence.is_some() {
        return Err(ApiError::Persistence(PersistenceError::InvalidPagination));
    }
    let id = parse_run_id(&raw_id)?;
    let repository = required_repository(&state)?;
    repository
        .get_workflow(id)
        .await
        .map_err(ApiError::Persistence)?;
    let records = repository
        .list_steps(id, query.limit.unwrap_or(50), query.offset.unwrap_or(0))
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(records.into_iter().map(Into::into).collect()))
}

async fn list_results(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
    query: Result<Query<PageQuery>, QueryRejection>,
) -> Result<Json<Vec<StepResultSummary>>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    if query.after_sequence.is_some() {
        return Err(ApiError::Persistence(PersistenceError::InvalidPagination));
    }
    let id = parse_run_id(&raw_id)?;
    let repository = required_repository(&state)?;
    repository
        .get_workflow(id)
        .await
        .map_err(ApiError::Persistence)?;
    let records = repository
        .list_steps(id, query.limit.unwrap_or(50), query.offset.unwrap_or(0))
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(
        records
            .into_iter()
            .map(|record| StepResultSummary {
                step_id: record.id,
                status: record.status,
                has_output: record.output.is_some(),
                output: record.output,
            })
            .collect(),
    ))
}

async fn list_events(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
    query: Result<Query<PageQuery>, QueryRejection>,
) -> Result<Json<Vec<WorkflowEvent>>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    if query.offset.is_some() {
        return Err(ApiError::Persistence(PersistenceError::InvalidPagination));
    }
    let id = parse_run_id(&raw_id)?;
    let repository = required_repository(&state)?;
    repository
        .get_workflow(id)
        .await
        .map_err(ApiError::Persistence)?;
    let records = repository
        .list_events(id, query.limit.unwrap_or(50), query.after_sequence)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(records))
}

#[derive(Serialize)]
struct TimelinePage {
    workflow_id: RunId,
    trace_id: String,
    entries: Vec<TimelineRecord>,
    limit: i64,
    offset: i64,
    diagnostic_status: &'static str,
    diagnostic_reason_codes: Vec<&'static str>,
    diagnostic_known_limitations: Vec<&'static str>,
}

async fn workflow_timeline(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
    query: Result<Query<PageQuery>, QueryRejection>,
) -> Result<Json<TimelinePage>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    if query.after_sequence.is_some() {
        return Err(ApiError::Persistence(PersistenceError::InvalidPagination));
    }
    let id = parse_run_id(&raw_id)?;
    let repository = required_repository(&state)?;
    repository
        .get_workflow(id)
        .await
        .map_err(ApiError::Persistence)?;
    let limit = query.limit.unwrap_or(50);
    let offset = query.offset.unwrap_or(0);
    let entries = repository
        .workflow_timeline(id, limit, offset)
        .await
        .map_err(ApiError::Persistence)?;
    let diagnostic_status = repository
        .diagnostic_trace_completeness(id)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(TimelinePage {
        workflow_id: id,
        trace_id: id.as_uuid().simple().to_string(),
        entries,
        limit,
        offset,
        diagnostic_status: diagnostic_status.status,
        diagnostic_reason_codes: diagnostic_status.reason_codes,
        diagnostic_known_limitations: diagnostic_status.known_limitations,
    }))
}

#[derive(Serialize)]
struct TracePage {
    workflow_id: RunId,
    trace_id: String,
    spans: Vec<DiagnosticSpanRecord>,
    limit: i64,
    offset: i64,
    status: &'static str,
    reason_codes: Vec<&'static str>,
    known_limitations: Vec<&'static str>,
}

async fn workflow_trace(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
    query: Result<Query<PageQuery>, QueryRejection>,
) -> Result<Json<TracePage>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    if query.after_sequence.is_some() {
        return Err(ApiError::Persistence(PersistenceError::InvalidPagination));
    }
    let id = parse_run_id(&raw_id)?;
    let repository = required_repository(&state)?;
    repository
        .get_workflow(id)
        .await
        .map_err(ApiError::Persistence)?;
    let limit = query.limit.unwrap_or(50);
    let offset = query.offset.unwrap_or(0);
    let spans = repository
        .list_diagnostic_spans(id, limit, offset)
        .await
        .map_err(ApiError::Persistence)?;
    let completeness = repository
        .diagnostic_trace_completeness(id)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(TracePage {
        workflow_id: id,
        trace_id: id.as_uuid().simple().to_string(),
        spans,
        limit,
        offset,
        status: completeness.status,
        reason_codes: completeness.reason_codes,
        known_limitations: completeness.known_limitations,
    }))
}

#[derive(Serialize)]
struct MetricsResponse {
    workflow_id: RunId,
    aggregation_scope: &'static str,
    definitions: &'static str,
    metrics: WorkflowMetricsRecord,
}

async fn workflow_metrics(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
) -> Result<Json<MetricsResponse>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let id = parse_run_id(&raw_id)?;
    let metrics = required_repository(&state)?
        .workflow_metrics(id)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(MetricsResponse {
        workflow_id: id,
        aggregation_scope: "one_workflow",
        definitions: "Counts are per workflow; mean durations use observed attempts or persisted diagnostic spans only. Missing diagnostics are not zero-latency observations.",
        metrics,
    }))
}

#[derive(Serialize)]
struct FailureExplanation {
    workflow_id: RunId,
    status: String,
    reason_code: String,
    message: String,
    evidence_status: &'static str,
    evidence_ids: Vec<uuid::Uuid>,
}

async fn explain_workflow(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
) -> Result<Json<FailureExplanation>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let id = parse_run_id(&raw_id)?;
    let record = required_repository(&state)?
        .get_workflow(id)
        .await
        .map_err(ApiError::Persistence)?;
    let latest = required_repository(&state)?
        .latest_event(id)
        .await
        .map_err(ApiError::Persistence)?;
    let latest_attempt = required_repository(&state)?
        .latest_attempt(id)
        .await
        .map_err(ApiError::Persistence)?;
    let latest_diagnostic_failure = required_repository(&state)?
        .latest_diagnostic_failure(id, latest_attempt.as_ref().map(|attempt| attempt.id))
        .await
        .map_err(ApiError::Persistence)?;
    let (reason_code, message) = match record.status.as_str() {
        "COMPLETED" => ("workflow_completed", "The persisted workflow completed."),
        "CANCELLED" => (
            "workflow_cancelled",
            "The persisted workflow was cancelled.",
        ),
        "NEEDS_ATTENTION" => (
            "external_effect_ambiguous",
            "The workflow is blocked pending resolution of an external outcome.",
        ),
        "FAILED"
            if latest_attempt
                .as_ref()
                .is_some_and(|attempt| attempt.lease_lost_at.is_some()) =>
        {
            (
                "step_lease_expired",
                "The latest persisted attempt lost its execution lease.",
            )
        }
        "FAILED"
            if latest_attempt.as_ref().is_some_and(|attempt| {
                attempt.retry_decision == Some(agentrix_core::retry::RetryDecision::Exhausted)
            }) =>
        {
            (
                "retry_exhausted",
                "The persisted attempt history shows that the retry budget was exhausted.",
            )
        }
        "FAILED"
            if latest_diagnostic_failure.as_ref().is_some_and(|span| {
                span.operation == "retrieval"
                    && matches!(
                        span.error_category.as_deref(),
                        Some("timeout" | "retrieval_timeout")
                    )
            }) =>
        {
            (
                "retrieval_timeout",
                "A persisted retrieval diagnostic for the latest attempt reported a timeout.",
            )
        }
        "FAILED"
            if latest_diagnostic_failure.as_ref().is_some_and(|span| {
                span.operation == "evaluation"
                    && matches!(
                        span.error_category.as_deref(),
                        Some("citation_validation" | "citation_validation_failed")
                    )
            }) =>
        {
            (
                "citation_validation_failed",
                "A persisted evaluation diagnostic for the latest attempt reported citation validation failure.",
            )
        }
        "FAILED"
            if latest_attempt.as_ref().is_some_and(|attempt| {
                attempt.status == agentrix_core::workflow::AttemptStatus::TimedOut
            }) =>
        {
            (
                "handler_timeout",
                "The latest persisted handler attempt timed out.",
            )
        }
        "FAILED"
            if latest_attempt.as_ref().is_some_and(|attempt| {
                attempt.status == agentrix_core::workflow::AttemptStatus::Failed
            }) =>
        {
            (
                if record.error_code.as_deref() == Some("handler_error") {
                    "handler_exception"
                } else {
                    "handler_failed"
                },
                "The latest persisted handler attempt failed; raw exception details are intentionally unavailable.",
            )
        }
        "FAILED" => (
            "insufficient_evidence",
            "The workflow failed, but persisted evidence does not identify a specific cause.",
        ),
        _ => (
            "workflow_in_progress",
            "The workflow has not reached a terminal status.",
        ),
    };
    let mut evidence_ids = latest_attempt
        .as_ref()
        .filter(|_| {
            record.status.as_str() == "FAILED" || record.status.as_str() == "NEEDS_ATTENTION"
        })
        .map(|attempt| vec![attempt.id])
        .unwrap_or_default();
    evidence_ids.extend(
        latest
            .as_ref()
            .filter(|event| event.new_status.as_deref() == Some(record.status.as_str()))
            .map(|event| vec![event.id])
            .unwrap_or_default(),
    );
    evidence_ids.extend(
        latest_diagnostic_failure
            .as_ref()
            .map(|span| vec![span.event_id])
            .unwrap_or_default(),
    );
    evidence_ids.sort_unstable();
    evidence_ids.dedup();
    let evidence_status = if reason_code == "insufficient_evidence" || evidence_ids.is_empty() {
        "insufficient"
    } else {
        "sufficient"
    };
    Ok(Json(FailureExplanation {
        workflow_id: id,
        status: record.status.as_str().to_owned(),
        reason_code: reason_code.to_owned(),
        message: message.to_owned(),
        evidence_status,
        evidence_ids,
    }))
}

async fn cancel_workflow(
    State(state): State<AppState>,
    path: Result<Path<String>, PathRejection>,
) -> Result<Json<WorkflowSummary>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let id = parse_run_id(&raw_id)?;
    let record = required_repository(&state)?
        .cancel_workflow(id)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(record.into()))
}

async fn list_attempts(
    State(state): State<AppState>,
    path: Result<Path<(String, String)>, PathRejection>,
    query: Result<Query<PageQuery>, QueryRejection>,
) -> Result<Json<Vec<crate::persistence::StepAttemptRecord>>, ApiError> {
    let Path((raw_run_id, raw_step_id)) = path.map_err(|_| ApiError::BadRequest)?;
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    if query.offset.is_some() || query.after_sequence.is_some() {
        return Err(ApiError::Persistence(PersistenceError::InvalidPagination));
    }
    let run_id = parse_run_id(&raw_run_id)?;
    let step_id = raw_step_id.parse().map_err(|_| ApiError::BadRequest)?;
    let attempts = required_repository(&state)?
        .list_attempts(run_id, step_id, query.limit.unwrap_or(50))
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(attempts))
}

async fn get_external_operation(
    State(state): State<AppState>,
    path: Result<Path<(String, String)>, PathRejection>,
) -> Result<Json<ExternalOperationRecord>, ApiError> {
    let Path((raw_run_id, raw_step_id)) = path.map_err(|_| ApiError::BadRequest)?;
    let run_id = parse_run_id(&raw_run_id)?;
    let step_id = raw_step_id.parse().map_err(|_| ApiError::BadRequest)?;
    let operation = required_repository(&state)?
        .get_external_operation(run_id, step_id)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(operation))
}

async fn resolve_external_operation(
    State(state): State<AppState>,
    headers: HeaderMap,
    path: Result<Path<(String, String)>, PathRejection>,
    payload: Result<Json<ResolveExternalOperationRequest>, JsonRejection>,
) -> Result<Response<Body>, ApiError> {
    let Path((raw_run_id, raw_step_id)) = path.map_err(|_| ApiError::BadRequest)?;
    let run_id = parse_run_id(&raw_run_id)?;
    let repository = required_repository(&state)?;
    let protected = repository
        .get_workflow_policy(run_id)
        .await
        .map_err(ApiError::Persistence)?
        .is_some();
    if protected {
        authenticate_operator(&headers, repository).await?;
    }
    let Json(request) = payload.map_err(|rejection| {
        if rejection.status() == StatusCode::PAYLOAD_TOO_LARGE {
            ApiError::Persistence(PersistenceError::PayloadTooLarge)
        } else {
            ApiError::BadRequest
        }
    })?;
    let step_id = raw_step_id.parse().map_err(|_| ApiError::BadRequest)?;
    let record = repository
        .resolve_external_operation(
            run_id,
            step_id,
            request.expected_version,
            request.status,
            request.result,
            request.evidence,
        )
        .await
        .map_err(ApiError::Persistence)?;
    let mut response = Json(StepSummary::from(record)).into_response();
    if protected {
        response.headers_mut().insert(
            header::CACHE_CONTROL,
            axum::http::HeaderValue::from_static("no-store"),
        );
    }
    Ok(response)
}

fn encode_cursor(timestamp: DateTime<Utc>, id: uuid::Uuid) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut bytes = [0_u8; 24];
    bytes[..8].copy_from_slice(&timestamp.timestamp_micros().to_be_bytes());
    bytes[8..].copy_from_slice(id.as_bytes());
    let mut encoded = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        encoded.push(char::from(HEX[usize::from(byte >> 4)]));
        encoded.push(char::from(HEX[usize::from(byte & 0x0f)]));
    }
    encoded
}

fn decode_cursor(cursor: &str) -> Result<(DateTime<Utc>, uuid::Uuid), ApiError> {
    if cursor.len() != 48 || !cursor.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(ApiError::BadRequest);
    }
    let mut bytes = [0_u8; 24];
    for (index, chunk) in cursor.as_bytes().chunks_exact(2).enumerate() {
        let pair = std::str::from_utf8(chunk).map_err(|_| ApiError::BadRequest)?;
        bytes[index] = u8::from_str_radix(pair, 16).map_err(|_| ApiError::BadRequest)?;
    }
    let micros = i64::from_be_bytes(bytes[..8].try_into().map_err(|_| ApiError::BadRequest)?);
    let seconds = micros.div_euclid(1_000_000);
    let nanoseconds = (micros.rem_euclid(1_000_000) as u32) * 1_000;
    let timestamp =
        DateTime::<Utc>::from_timestamp(seconds, nanoseconds).ok_or(ApiError::BadRequest)?;
    let id = uuid::Uuid::from_slice(&bytes[8..]).map_err(|_| ApiError::BadRequest)?;
    Ok((timestamp, id))
}

fn parse_run_id(raw_id: &str) -> Result<RunId, ApiError> {
    raw_id.parse().map_err(|_| ApiError::BadRequest)
}

fn required_repository(state: &AppState) -> Result<&WorkflowRepository, ApiError> {
    state
        .repository
        .as_ref()
        .ok_or(ApiError::Persistence(PersistenceError::Database))
}

impl From<WorkflowRecord> for WorkflowSummary {
    fn from(record: WorkflowRecord) -> Self {
        Self {
            id: record.id,
            name: record.name,
            status: record.status,
            created_at: record.created_at,
            updated_at: record.updated_at,
            completed_at: record.completed_at,
            version: record.version,
        }
    }
}

impl From<StepRecord> for StepSummary {
    fn from(record: StepRecord) -> Self {
        Self {
            id: record.id,
            workflow_run_id: record.workflow_run_id,
            ordinal: record.ordinal,
            name: record.name,
            handler_id: record.handler_id,
            status: record.status,
            retry_policy: record.retry_policy,
            next_eligible_at: record.next_eligible_at,
            created_at: record.created_at,
            updated_at: record.updated_at,
            completed_at: record.completed_at,
            version: record.version,
        }
    }
}

fn route_label(path: &str) -> &'static str {
    match path {
        "/health/live" => "/health/live",
        "/health/ready" => "/health/ready",
        "/version" => "/version",
        "/v1/workflows" => "/v1/workflows",
        "/v1/approvals" => "/v1/approvals",
        "/v1/workflow-handlers" => "/v1/workflow-handlers",
        "/v1/console/overview" => "/v1/console/overview",
        "/v1/console/evaluations" => "/v1/console/evaluations",
        "/v1/console/workers" => "/v1/console/workers",
        _ if path
            .strip_prefix("/v1/workflows/")
            .is_some_and(|tail| tail.ends_with("/policy") && tail.matches('/').count() == 1) =>
        {
            "/v1/workflows/:id/policy"
        }
        _ if path
            .strip_prefix("/v1/approvals/")
            .is_some_and(|tail| tail.ends_with("/approve") && tail.matches('/').count() == 1) =>
        {
            "/v1/approvals/:id/approve"
        }
        _ if path
            .strip_prefix("/v1/approvals/")
            .is_some_and(|tail| tail.ends_with("/reject") && tail.matches('/').count() == 1) =>
        {
            "/v1/approvals/:id/reject"
        }
        _ if path
            .strip_prefix("/v1/approvals/")
            .is_some_and(|tail| tail.ends_with("/history") && tail.matches('/').count() == 1) =>
        {
            "/v1/approvals/:id/history"
        }
        _ if path
            .strip_prefix("/v1/approvals/")
            .is_some_and(|tail| !tail.contains('/')) =>
        {
            "/v1/approvals/:id"
        }
        _ if path
            .strip_prefix("/v1/workflows/")
            .is_some_and(|tail| tail.ends_with("/graph") && tail.matches('/').count() == 1) =>
        {
            "/v1/workflows/:id/graph"
        }
        _ if path
            .strip_prefix("/v1/console/workers/")
            .is_some_and(|tail| !tail.contains('/')) =>
        {
            "/v1/console/workers/:id"
        }
        _ if path
            .strip_prefix("/v1/workflows/")
            .is_some_and(|tail| !tail.contains('/')) =>
        {
            "/v1/workflows/:id"
        }
        _ if path
            .strip_prefix("/v1/workflows/")
            .is_some_and(|tail| tail.ends_with("/steps") && tail.matches('/').count() == 1) =>
        {
            "/v1/workflows/:id/steps"
        }
        _ if path
            .strip_prefix("/v1/workflows/")
            .is_some_and(|tail| tail.ends_with("/results") && tail.matches('/').count() == 1) =>
        {
            "/v1/workflows/:id/results"
        }
        _ if path
            .strip_prefix("/v1/workflows/")
            .is_some_and(|tail| tail.ends_with("/cancel") && tail.matches('/').count() == 1) =>
        {
            "/v1/workflows/:id/cancel"
        }
        _ if path
            .strip_prefix("/v1/workflows/")
            .is_some_and(|tail| tail.ends_with("/attempts") && tail.matches('/').count() == 3) =>
        {
            "/v1/workflows/:id/steps/:step_id/attempts"
        }
        _ if path.strip_prefix("/v1/workflows/").is_some_and(|tail| {
            tail.ends_with("/external-operation") && tail.matches('/').count() == 3
        }) =>
        {
            "/v1/workflows/:id/steps/:step_id/external-operation"
        }
        _ if path
            .strip_prefix("/v1/workflows/")
            .is_some_and(|tail| tail.ends_with("/resolve") && tail.matches('/').count() == 3) =>
        {
            "/v1/workflows/:id/steps/:step_id/resolve"
        }
        _ if path
            .strip_prefix("/v1/workflows/")
            .is_some_and(|tail| tail.ends_with("/events") && tail.matches('/').count() == 1) =>
        {
            "/v1/workflows/:id/events"
        }
        _ => "/unmatched",
    }
}

#[cfg(test)]
mod tests {
    use super::{build_router, decode_cursor, encode_cursor, route_label};
    use crate::config::{AppConfig, PersistenceMode};
    use axum::{
        body::Body,
        http::{Request, StatusCode},
    };
    use chrono::Utc;
    use tower::ServiceExt;

    #[test]
    fn unknown_paths_are_not_reflected_in_trace_labels() {
        assert_eq!(route_label("/token/secret-value"), "/unmatched");
    }

    #[test]
    fn approval_routes_do_not_reflect_identifiers_in_trace_labels() {
        assert_eq!(route_label("/v1/approvals"), "/v1/approvals");
        assert_eq!(
            route_label("/v1/approvals/8e04c6ea-3c56-442b-88f0-a451a906af93/approve"),
            "/v1/approvals/:id/approve"
        );
        assert_eq!(
            route_label("/v1/approvals/8e04c6ea-3c56-442b-88f0-a451a906af93/history"),
            "/v1/approvals/:id/history"
        );
        assert_eq!(
            route_label("/v1/workflows/8e04c6ea-3c56-442b-88f0-a451a906af93/policy"),
            "/v1/workflows/:id/policy"
        );
    }

    #[tokio::test]
    async fn approval_routes_fail_closed_when_authority_is_unconfigured() {
        let app = build_router(AppConfig::default());
        let response = app
            .oneshot(
                Request::builder()
                    .uri("/v1/approvals")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
        assert_eq!(response.headers()["cache-control"], "no-store");
    }

    #[test]
    fn workflow_ids_are_not_reflected_in_trace_labels() {
        assert_eq!(
            route_label("/v1/workflows/8e04c6ea-3c56-442b-88f0-a451a906af93/events"),
            "/v1/workflows/:id/events"
        );
        assert_eq!(
            route_label(
                "/v1/workflows/8e04c6ea-3c56-442b-88f0-a451a906af93/steps/cc9fa3f0-ae44-4ec4-a4b7-003c7e93fcfd/attempts"
            ),
            "/v1/workflows/:id/steps/:step_id/attempts"
        );
    }

    #[test]
    fn console_route_labels_do_not_reflect_worker_ids_or_cursor_values() {
        assert_eq!(route_label("/v1/console/overview"), "/v1/console/overview");
        assert_eq!(
            route_label("/v1/console/evaluations"),
            "/v1/console/evaluations"
        );
        assert_eq!(route_label("/v1/console/workers"), "/v1/console/workers");
        assert_eq!(
            route_label("/v1/console/workers/8e04c6ea-3c56-442b-88f0-a451a906af93"),
            "/v1/console/workers/:id"
        );
    }

    #[test]
    fn console_cursor_round_trips_and_rejects_malformed_values() {
        let timestamp = chrono::DateTime::parse_from_rfc3339("2026-10-25T04:00:00.123456Z")
            .unwrap()
            .with_timezone(&Utc);
        let id = uuid::Uuid::new_v4();
        let cursor = encode_cursor(timestamp, id);
        assert_eq!(cursor.len(), 48);
        assert_eq!(decode_cursor(&cursor).unwrap(), (timestamp, id));
        assert!(decode_cursor("bad-cursor").is_err());
        assert!(decode_cursor(&"z".repeat(48)).is_err());
    }

    #[tokio::test]
    async fn persistent_readiness_degrades_without_database_but_liveness_does_not() {
        let config = AppConfig {
            persistence_mode: PersistenceMode::Postgres,
            ..AppConfig::default()
        };
        let response = build_router(config.clone())
            .oneshot(
                Request::builder()
                    .uri("/health/ready")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);

        let response = build_router(config)
            .oneshot(
                Request::builder()
                    .uri("/health/live")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::OK);
    }

    #[tokio::test]
    async fn stateless_readiness_remains_ready_and_workflow_api_does_not_fallback() {
        let app = build_router(AppConfig::default());
        let response = app
            .oneshot(
                Request::builder()
                    .uri("/health/ready")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::OK);

        let app = build_router(AppConfig::default());
        let response = app
            .oneshot(
                Request::builder()
                    .method("POST")
                    .uri("/v1/workflows")
                    .header("content-type", "application/json")
                    .body(Body::from(r#"{"name":"test","input":{},"steps":[]}"#))
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    }
}
