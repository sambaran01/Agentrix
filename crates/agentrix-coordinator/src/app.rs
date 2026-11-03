use std::{collections::BTreeMap, time::Duration};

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
    routing::{get, post, put},
};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::Digest;
use tokio::time::timeout;
use tower_http::trace::TraceLayer;
use tracing::{Level, Span, field};
use uuid::Uuid;
use zeroize::Zeroizing;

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
        AmbiguousInferenceAttempt, ApprovalAction, ApprovalEventRecord, ApprovalRecord,
        ConsoleAttentionItem, ConsoleCountBucket, ConsoleEvaluationActivity,
        ConsoleMetricsSnapshot, ConsoleRetryBucket, DiagnosticActivitySummary,
        DiagnosticSpanRecord, ExternalOperationRecord, PersistenceError, RemoteTaskContext,
        StepCreate, StepRecord, StrictReplayRecord, TimelineRecord, WorkflowCreate, WorkflowEvent,
        WorkflowGraphCreate, WorkflowListItem, WorkflowListOptions, WorkflowListSort,
        WorkflowListTimeBasis, WorkflowMetricsRecord, WorkflowRecord, WorkflowRepository,
        WorkflowStateCounts,
    },
    policy::{PolicyDecision, WorkflowPolicy},
    provider_credentials::{self, CredentialCipher, CredentialMetadata},
    redis_wake::RedisWakePublisher,
    worker_auth::{AuthenticatedWorker, WorkerAuthentication},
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
    pub(crate) worker_auth: Option<WorkerAuthentication>,
    pub(crate) worker_page_size: i64,
    pub(crate) remote_execution_enabled: bool,
    pub(crate) python_remote_handler_ids: Vec<String>,
    pub(crate) execution: ExecutionConfig,
    pub(crate) redis_wake: Option<RedisWakePublisher>,
    pub(crate) provider_sessions: crate::provider_session::ProviderSessionStore,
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
    let worker_auth = config.worker_control.enabled.then(|| {
        WorkerAuthentication::new(
            config.worker_control.credential.clone(),
            config.worker_control.credentials_by_worker.clone(),
        )
    });
    let worker_registry = if config.worker_control.enabled {
        repository.as_ref().map(|repository| {
            WorkerRegistry::new(
                repository.pool().clone(),
                config.worker_control.heartbeat_interval,
                config.worker_control.lease_duration,
                config.worker_control.max_metadata_bytes,
                worker_auth
                    .as_ref()
                    .and_then(WorkerAuthentication::primary_fingerprint)
                    .expect("worker-control configuration requires authentication"),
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
        worker_auth,
        worker_page_size: 100,
        remote_execution_enabled: config.execution_mode == WorkflowExecutionMode::Remote,
        python_remote_handler_ids: config.worker_control.python_handler_allowlist.clone(),
        execution: config.execution.clone(),
        redis_wake,
        provider_sessions: crate::provider_session::ProviderSessionStore::new(),
    };

    let mut router = Router::new()
        .route("/health/live", get(health::live))
        .route("/health/ready", get(health::ready))
        .route("/version", get(health::version))
        .route("/v1/workflows", get(list_workflows))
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
        .route("/v1/console/metrics", get(console_metrics))
        .route("/v1/console/health", get(console_health))
        .route("/v1/console/workflows", get(console_workflows))
        .route("/v1/console/attention", get(console_attention))
        .route("/v1/console/workers", get(list_console_workers))
        .route("/v1/console/workers/{id}", get(get_console_worker))
        .route("/v1/console/evaluations", get(list_console_evaluations));

    router = router.route("/v1/provider-sessions", post(start_provider_session));

    let operator_routes = Router::new()
        .route("/v1/workflows", post(create_workflow))
        .route(
            "/v1/inference-attempts/ambiguous",
            get(list_ambiguous_inference_attempts),
        )
        .route(
            "/v1/inference-attempts/{id}/recovery",
            get(get_inference_recovery).post(recover_inference_attempt),
        )
        .route(
            "/v1/workflows/{id}/replay",
            post(create_strict_replay).get(get_strict_replay),
        )
        .route("/v1/approvals", get(list_pending_approvals))
        .route("/v1/approvals/{id}", get(get_approval))
        .route("/v1/approvals/{id}/history", get(list_approval_history))
        .route("/v1/approvals/{id}/approve", post(approve_request))
        .route("/v1/approvals/{id}/reject", post(reject_request))
        .route("/v1/workflows/{id}/policy", get(get_workflow_policy))
        .route(
            "/v1/provider-credentials",
            get(list_provider_credentials).post(create_provider_credential),
        )
        .route(
            "/v1/provider-credentials/rotate-key",
            post(rotate_provider_credentials),
        )
        .route(
            "/v1/provider-credentials/{id}",
            put(update_provider_credential).delete(delete_provider_credential),
        )
        .route(
            "/v1/provider-credentials/{id}/verify",
            post(verify_provider_credential),
        )
        .route(
            "/v1/provider-sessions",
            get(read_provider_session).delete(delete_provider_session),
        )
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
                "/v1/workers/{id}/tasks/{attempt_id}/credential",
                post(resolve_remote_credential),
            )
            .route(
                "/v1/workers/{id}/tasks/{attempt_id}/inference/reserve",
                post(reserve_remote_inference),
            )
            .route(
                "/v1/workers/{id}/tasks/{attempt_id}/inference/dispatched",
                post(mark_remote_inference_dispatched),
            )
            .route(
                "/v1/workers/{id}/tasks/{attempt_id}/inference/complete",
                post(complete_remote_inference),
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
        .layer(middleware::from_fn(
            crate::local_host::require_local_authority,
        ))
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

#[derive(Serialize)]
struct ProviderCredentialPage {
    credentials: Vec<CredentialMetadata>,
}

#[derive(Serialize)]
struct ProviderCredentialRotationResponse {
    rotated_credentials: usize,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CreateProviderCredentialRequest {
    provider_id: String,
    display_name: String,
    model_id: String,
    api_key: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct UpdateProviderCredentialRequest {
    display_name: String,
    model_id: String,
    api_key: Option<String>,
}

async fn list_provider_credentials(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
) -> Result<Json<ProviderCredentialPage>, ApiError> {
    let repository = credential_repository(&state)?;
    let credentials =
        provider_credentials::list_metadata(repository.pool(), operator.credential_id)
            .await
            .map_err(|_| ApiError::CredentialStoreUnavailable)?;
    Ok(Json(ProviderCredentialPage { credentials }))
}

async fn create_provider_credential(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
    payload: Result<Json<CreateProviderCredentialRequest>, JsonRejection>,
) -> Result<(StatusCode, Json<CredentialMetadata>), ApiError> {
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    let api_key = Zeroizing::new(request.api_key);
    validate_provider_credential(
        &request.provider_id,
        &request.display_name,
        &request.model_id,
        Some(api_key.as_str()),
    )?;
    let cipher =
        CredentialCipher::from_environment().map_err(|_| ApiError::CredentialStoreUnavailable)?;
    let repository = credential_repository(&state)?;
    let metadata = CredentialMetadata {
        id: uuid::Uuid::new_v4(),
        provider_id: request.provider_id,
        display_name: request.display_name,
        model_id: request.model_id,
        status: "configured".to_owned(),
        verification_level: "configured".to_owned(),
        last_error_code: None,
        created_at: chrono::Utc::now(),
        updated_at: chrono::Utc::now(),
        last_verified_at: None,
        has_credential: true,
    };
    let encrypted = cipher
        .encrypt(
            metadata.id,
            operator.credential_id,
            &metadata.provider_id,
            api_key.as_bytes(),
        )
        .map_err(|_| ApiError::BadRequest)?;
    let created = provider_credentials::create_credential(
        repository.pool(),
        operator.credential_id,
        &metadata,
        &encrypted,
    )
    .await
    .map_err(|_| ApiError::CredentialStoreUnavailable)?;
    Ok((StatusCode::CREATED, Json(created)))
}

async fn update_provider_credential(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
    path: Result<Path<uuid::Uuid>, PathRejection>,
    payload: Result<Json<UpdateProviderCredentialRequest>, JsonRejection>,
) -> Result<Json<CredentialMetadata>, ApiError> {
    let Path(id) = path.map_err(|_| ApiError::BadRequest)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    let api_key = request.api_key.map(Zeroizing::new);
    validate_provider_credential(
        "openai",
        &request.display_name,
        &request.model_id,
        api_key.as_ref().map(|value| value.as_str()),
    )?;
    let repository = credential_repository(&state)?;
    let encrypted = if let Some(api_key) = api_key {
        let cipher = CredentialCipher::from_environment()
            .map_err(|_| ApiError::CredentialStoreUnavailable)?;
        // Provider identity is fetched only through the owner-scoped row below.
        let provider_id: Option<String> = sqlx::query_scalar(
            "SELECT provider_id FROM provider_credentials WHERE id = $1 AND owner_credential_id = $2",
        )
        .bind(id)
        .bind(operator.credential_id)
        .fetch_optional(repository.pool())
        .await
        .map_err(|_| ApiError::CredentialStoreUnavailable)?;
        let Some(provider_id) = provider_id else {
            return Err(ApiError::NotFound);
        };
        Some(
            cipher
                .encrypt(id, operator.credential_id, &provider_id, api_key.as_bytes())
                .map_err(|_| ApiError::BadRequest)?,
        )
    } else {
        None
    };
    let updated = provider_credentials::update_credential(
        repository.pool(),
        operator.credential_id,
        id,
        &request.display_name,
        &request.model_id,
        encrypted.as_ref(),
    )
    .await
    .map_err(|_| ApiError::CredentialStoreUnavailable)?
    .ok_or(ApiError::NotFound)?;
    Ok(Json(updated))
}

async fn delete_provider_credential(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
    path: Result<Path<uuid::Uuid>, PathRejection>,
) -> Result<StatusCode, ApiError> {
    let Path(id) = path.map_err(|_| ApiError::BadRequest)?;
    let repository = credential_repository(&state)?;
    let deleted =
        provider_credentials::delete_credential(repository.pool(), operator.credential_id, id)
            .await
            .map_err(|_| ApiError::CredentialStoreUnavailable)?;
    if !deleted {
        return Err(ApiError::NotFound);
    }
    Ok(StatusCode::NO_CONTENT)
}

async fn verify_provider_credential(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
    path: Result<Path<uuid::Uuid>, PathRejection>,
) -> Result<Json<provider_credentials::CredentialVerification>, ApiError> {
    let Path(id) = path.map_err(|_| ApiError::BadRequest)?;
    let cipher =
        CredentialCipher::from_environment().map_err(|_| ApiError::CredentialStoreUnavailable)?;
    let repository = credential_repository(&state)?;
    let result = provider_credentials::verify_credential(
        repository.pool(),
        operator.credential_id,
        id,
        &cipher,
    )
    .await
    .map_err(|_| ApiError::CredentialStoreUnavailable)?
    .ok_or(ApiError::NotFound)?;
    Ok(Json(result))
}

async fn rotate_provider_credentials(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
) -> Result<Json<ProviderCredentialRotationResponse>, ApiError> {
    let cipher =
        CredentialCipher::from_environment().map_err(|_| ApiError::CredentialStoreUnavailable)?;
    let repository = credential_repository(&state)?;
    let rotated = provider_credentials::rotate_owner_credentials(
        repository.pool(),
        operator.credential_id,
        &cipher,
    )
    .await
    .map_err(|_| ApiError::CredentialStoreUnavailable)?;
    Ok(Json(ProviderCredentialRotationResponse {
        rotated_credentials: rotated,
    }))
}

fn credential_repository(state: &AppState) -> Result<&WorkflowRepository, ApiError> {
    state
        .repository
        .as_ref()
        .ok_or(ApiError::CredentialStoreUnavailable)
}

fn validate_provider_credential(
    provider_id: &str,
    display_name: &str,
    model_id: &str,
    api_key: Option<&str>,
) -> Result<(), ApiError> {
    if !matches!(
        provider_id,
        "openai" | "groq" | "anthropic" | "gemini" | "openrouter"
    ) || !valid_credential_text(display_name, 100)
        || !valid_model_id(model_id)
        || api_key.is_some_and(|value| !valid_credential_text(value, 4096))
    {
        return Err(ApiError::BadRequest);
    }
    Ok(())
}

fn valid_model_id(value: &str) -> bool {
    valid_credential_text(value, 200)
        && !value
            .split('/')
            .any(|segment| matches!(segment, "." | ".."))
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b"._:/-".contains(&byte))
}

fn valid_credential_text(value: &str, maximum: usize) -> bool {
    !value.is_empty()
        && value.len() <= maximum
        && value.trim() == value
        && !value.chars().any(char::is_control)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CreateWorkflowRequest {
    name: String,
    input: Value,
    #[serde(default)]
    steps: Vec<CreateStepRequest>,
    #[serde(default)]
    dataflow_version: Option<u8>,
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
struct ConsoleMetricsQuery {
    window_seconds: Option<i64>,
    bucket_seconds: Option<i64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ConsoleWorkflowsQuery {
    limit: Option<i64>,
    offset: Option<i64>,
    status: Option<String>,
    sort: Option<String>,
    time_basis: Option<String>,
    window_seconds: Option<i64>,
    /// The metrics snapshot timestamp keeps table filtering on the same
    /// coordinator clock boundary as the Overview charts.
    as_of: Option<DateTime<Utc>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ConsoleAttentionQuery {
    limit: Option<i64>,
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
struct ConsoleMetricsResponse {
    #[serde(flatten)]
    snapshot: ConsoleMetricsSnapshot,
    metric_metadata: BTreeMap<&'static str, ConsoleMetricMetadata>,
}

#[derive(Serialize)]
struct ConsoleMetricMetadata {
    data_state: &'static str,
    availability: &'static str,
    source: &'static str,
    unit: &'static str,
    sample_count: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    reason: Option<&'static str>,
}

#[derive(Serialize)]
struct ConsoleWorkflowPage {
    as_of: DateTime<Utc>,
    window_start: DateTime<Utc>,
    window_seconds: i64,
    items: Vec<WorkflowListItem>,
    limit: i64,
    offset: i64,
    total: i64,
    sort: WorkflowListSort,
    time_basis: WorkflowListTimeBasis,
}

#[derive(Serialize)]
struct ConsoleAttentionPage {
    as_of: DateTime<Utc>,
    window_start: DateTime<Utc>,
    window_seconds: i64,
    items: Vec<ConsoleAttentionItem>,
    limit: i64,
    has_more: bool,
}

#[derive(Serialize)]
struct ConsoleHealthResponse {
    as_of: DateTime<Utc>,
    status: &'static str,
    components: ConsoleHealthComponents,
}

#[derive(Serialize)]
struct ConsoleHealthComponents {
    coordinator: ConsoleHealthComponent,
    postgres: ConsoleHealthComponent,
    pgvector: ConsoleHealthComponent,
    redis: ConsoleHealthComponent,
    rust_workers: ConsoleHealthComponent,
    python_workers: ConsoleHealthComponent,
}

#[derive(Serialize)]
struct ConsoleHealthComponent {
    status: &'static str,
    detail: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    healthy_count: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    registered_count: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    active_slots: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    capacity_slots: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    polling_fallback_active: Option<bool>,
}

impl ConsoleHealthComponent {
    fn new(status: &'static str, detail: impl Into<String>) -> Self {
        Self {
            status,
            detail: detail.into(),
            healthy_count: None,
            registered_count: None,
            active_slots: None,
            capacity_slots: None,
            polling_fallback_active: None,
        }
    }

    fn worker(
        status: &'static str,
        healthy_count: i64,
        registered_count: i64,
        active_slots: i64,
        capacity_slots: Option<i64>,
    ) -> Self {
        Self {
            status,
            detail: format!("{healthy_count} healthy of {registered_count} registered"),
            healthy_count: Some(healthy_count),
            registered_count: Some(registered_count),
            active_slots: Some(active_slots),
            capacity_slots,
            polling_fallback_active: None,
        }
    }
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
const MAX_CONSOLE_METRICS_WINDOW_SECONDS: i64 = 2_592_000;
const MAX_CONSOLE_METRIC_BUCKETS: i64 = 256;
const DEFAULT_CONSOLE_METRIC_BUCKET_COUNT: i64 = 48;
const DEFAULT_CONSOLE_WORKFLOW_WINDOW_SECONDS: i64 = 86_400;
const HEALTH_PROBE_TIMEOUT: Duration = Duration::from_secs(2);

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
    State(authentication): State<WorkerAuthentication>,
    mut request: Request<Body>,
    next: Next,
) -> Response<Body> {
    if let Some(identity) = authentication.authenticate(request.headers()) {
        request.extensions_mut().insert(identity);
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

fn worker_auth_fingerprint(
    identity: &AuthenticatedWorker,
    worker_id: WorkerId,
) -> Result<[u8; 32], ApiError> {
    if identity.authorizes(worker_id.as_uuid()) {
        Ok(identity.fingerprint())
    } else {
        Err(ApiError::CredentialAccessDenied)
    }
}

fn require_dedicated_worker_identity(
    identity: &AuthenticatedWorker,
    worker_id: WorkerId,
) -> Result<[u8; 32], ApiError> {
    if identity.has_dedicated_identity(worker_id.as_uuid()) {
        Ok(identity.fingerprint())
    } else {
        Err(ApiError::CredentialAccessDenied)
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
    let direct_operator = authority.authenticate(request.headers());
    let session = state.provider_sessions.authenticate(request.headers());
    let operator = match (direct_operator, session) {
        (Some(operator), _) => operator,
        (None, Some(session))
            if session.operator.credential_id == authority.credential_id()
                && session.operator.generation == authority.generation() =>
        {
            if is_mutating(request.method())
                && !crate::provider_session::ProviderSessionStore::validate_csrf(
                    request.headers(),
                    &session,
                )
            {
                return ApiError::SessionCsrfRequired.into_response();
            }
            let operator = session.operator;
            request.extensions_mut().insert(session);
            operator
        }
        _ => return ApiError::OperatorUnauthorized.into_response(),
    };
    request.extensions_mut().insert(operator);
    let mut response = next.run(request).await;
    response.headers_mut().insert(
        header::CACHE_CONTROL,
        axum::http::HeaderValue::from_static("no-store"),
    );
    response
}

fn is_mutating(method: &axum::http::Method) -> bool {
    matches!(
        *method,
        axum::http::Method::POST
            | axum::http::Method::PUT
            | axum::http::Method::PATCH
            | axum::http::Method::DELETE
    )
}

#[derive(Serialize)]
struct ProviderSessionResponse {
    owner_id: Uuid,
    csrf_token: String,
    expires_at: DateTime<Utc>,
}

async fn start_provider_session(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Response<Body>, ApiError> {
    let repository = state
        .repository
        .as_ref()
        .ok_or(ApiError::OperatorAuthorityUnconfigured)?;
    let operator = authenticate_operator(&headers, repository).await?;
    let (token, csrf_token, expires_at) = state
        .provider_sessions
        .issue(operator)
        .ok_or(ApiError::ProviderSessionUnavailable)?;
    let cookie = format!(
        "{}={}; HttpOnly; SameSite=Strict; Path=/api/v1; Max-Age={}",
        crate::provider_session::COOKIE_NAME,
        token,
        crate::provider_session::SESSION_TTL.as_secs()
    );
    let mut response = (
        StatusCode::CREATED,
        Json(ProviderSessionResponse {
            owner_id: operator.credential_id,
            csrf_token,
            expires_at,
        }),
    )
        .into_response();
    response.headers_mut().insert(
        header::SET_COOKIE,
        axum::http::HeaderValue::from_str(&cookie).map_err(|_| ApiError::Internal)?,
    );
    response.headers_mut().insert(
        header::CACHE_CONTROL,
        axum::http::HeaderValue::from_static("no-store"),
    );
    Ok(response)
}

async fn read_provider_session(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Json<ProviderSessionResponse>, ApiError> {
    let identity = state
        .provider_sessions
        .authenticate(&headers)
        .ok_or(ApiError::OperatorUnauthorized)?;
    let csrf_token = state
        .provider_sessions
        .csrf_for(&identity)
        .ok_or(ApiError::OperatorUnauthorized)?;
    Ok(Json(ProviderSessionResponse {
        owner_id: identity.operator.credential_id,
        csrf_token,
        expires_at: identity.expires_at_utc,
    }))
}

async fn delete_provider_session(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Response<Body>, ApiError> {
    let identity = state
        .provider_sessions
        .authenticate(&headers)
        .ok_or(ApiError::OperatorUnauthorized)?;
    if !state.provider_sessions.revoke(&identity) {
        return Err(ApiError::OperatorUnauthorized);
    }
    let mut response = StatusCode::NO_CONTENT.into_response();
    response.headers_mut().insert(
        header::SET_COOKIE,
        axum::http::HeaderValue::from_static(
            "agentrix_provider_session=; HttpOnly; SameSite=Strict; Path=/api/v1; Max-Age=0",
        ),
    );
    response.headers_mut().insert(
        header::CACHE_CONTROL,
        axum::http::HeaderValue::from_static("no-store"),
    );
    Ok(response)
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
    Extension(identity): Extension<AuthenticatedWorker>,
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
    let fingerprint = if identity.authorizes(request.worker_id.as_uuid()) {
        identity.fingerprint()
    } else {
        return Err(ApiError::CredentialAccessDenied);
    };
    let response = match registry.register_authenticated(request, fingerprint).await {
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
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<WorkerId>, PathRejection>,
    payload: Result<Json<WorkerHeartbeatRequest>, JsonRejection>,
) -> Result<Json<WorkerHeartbeatResponse>, ApiError> {
    let Path(worker_id) = path.map_err(|_| ApiError::BadRequest)?;
    worker_auth_fingerprint(&identity, worker_id)?;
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
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<WorkerId>, PathRejection>,
    payload: Result<Json<TaskClaimRequest>, JsonRejection>,
) -> Result<Json<TaskClaimResponse>, ApiError> {
    ensure_remote_execution(&state)?;
    let Path(worker_id) = path.map_err(|_| ApiError::BadRequest)?;
    let authentication_fingerprint = worker_auth_fingerprint(&identity, worker_id)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    request.validate().map_err(|_| ApiError::BadRequest)?;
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
            authentication_fingerprint,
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
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<(WorkerId, uuid::Uuid)>, PathRejection>,
    payload: Result<Json<StepLeaseHeartbeatRequest>, JsonRejection>,
) -> Result<StatusCode, ApiError> {
    ensure_remote_execution(&state)?;
    let Path((worker_id, attempt_id)) = path.map_err(|_| ApiError::BadRequest)?;
    let authentication_fingerprint = worker_auth_fingerprint(&identity, worker_id)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    validate_remote_heartbeat(&request)?;
    if request.attempt_id != attempt_id {
        return Err(ApiError::BadRequest);
    }
    state
        .repository
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?
        .mark_remote_handler_invocation_started_by_attempt(
            worker_id,
            request.registration_generation,
            attempt_id,
            request.fencing_token,
            authentication_fingerprint,
        )
        .await
        .map_err(ApiError::Persistence)?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ResolveCredentialRequest {
    registration_generation: u64,
    workflow_id: uuid::Uuid,
    step_id: uuid::Uuid,
    attempt_id: uuid::Uuid,
    fencing_token: i64,
    credential_id: uuid::Uuid,
    provider_id: String,
    model_id: String,
}

async fn resolve_remote_credential(
    State(state): State<AppState>,
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<(WorkerId, uuid::Uuid)>, PathRejection>,
    payload: Result<Json<ResolveCredentialRequest>, JsonRejection>,
) -> Result<Json<crate::worker_secret::CredentialEnvelope>, ApiError> {
    ensure_remote_execution(&state)?;
    let Path((worker_id, attempt_id)) = path.map_err(|_| ApiError::BadRequest)?;
    require_dedicated_worker_identity(&identity, worker_id)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    if request.attempt_id != attempt_id
        || request.registration_generation == 0
        || request.fencing_token <= 0
        || request.model_id.is_empty()
        || request.model_id.len() > 200
        || !matches!(
            request.provider_id.as_str(),
            "openai" | "groq" | "anthropic" | "gemini" | "openrouter"
        )
    {
        return Err(ApiError::BadRequest);
    }
    let binding = provider_credentials::AttemptCredential {
        credential_id: request.credential_id,
        workflow_id: request.workflow_id,
        step_id: request.step_id,
        attempt_id,
        worker_id: worker_id.as_uuid().to_owned(),
        registration_generation: i64::try_from(request.registration_generation)
            .map_err(|_| ApiError::BadRequest)?,
        fencing_token: request.fencing_token,
        provider_id: request.provider_id.clone(),
        model_id: request.model_id.clone(),
    };
    let repository = state
        .repository
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
    let cipher =
        CredentialCipher::from_environment().map_err(|_| ApiError::CredentialStoreUnavailable)?;
    let resolved =
        provider_credentials::resolve_attempt_credential(repository.pool(), &cipher, &binding)
            .await
            .map_err(|_| ApiError::CredentialStoreUnavailable)?
            .ok_or(ApiError::CredentialAccessDenied)?;
    let envelope = crate::worker_secret::CredentialEnvelope::seal(
        identity.envelope_key(),
        crate::worker_secret::EnvelopeBinding {
            worker_id: worker_id.as_uuid().to_owned(),
            worker_generation: request.registration_generation as i64,
            workflow_id: request.workflow_id,
            step_id: request.step_id,
            attempt_id,
            fencing_token: request.fencing_token,
            credential_id: request.credential_id,
            provider_id: request.provider_id,
            model_id: request.model_id,
            inference_attempt_id: resolved.inference_attempt_id,
        },
        resolved.secret,
    )
    .map_err(|_| ApiError::Internal)?;
    Ok(Json(envelope))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct InferenceAttemptRequest {
    registration_generation: u64,
    workflow_id: uuid::Uuid,
    step_id: uuid::Uuid,
    attempt_id: uuid::Uuid,
    fencing_token: i64,
    inference_attempt_id: uuid::Uuid,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CompleteInferenceRequest {
    registration_generation: u64,
    workflow_id: uuid::Uuid,
    step_id: uuid::Uuid,
    attempt_id: uuid::Uuid,
    fencing_token: i64,
    inference_attempt_id: uuid::Uuid,
    request_id: Option<String>,
    input_tokens: Option<i64>,
    output_tokens: Option<i64>,
    reasoning_tokens: Option<i64>,
    latency_ms: i64,
    finish_reason: Option<String>,
    result: Value,
}

fn inference_binding(
    worker_id: WorkerId,
    request: &InferenceAttemptRequest,
    path_attempt_id: uuid::Uuid,
) -> Result<provider_credentials::InferenceTransitionBinding, ApiError> {
    if request.attempt_id != path_attempt_id
        || request.registration_generation == 0
        || request.fencing_token <= 0
    {
        return Err(ApiError::BadRequest);
    }
    Ok(provider_credentials::InferenceTransitionBinding {
        inference_attempt_id: request.inference_attempt_id,
        workflow_id: request.workflow_id,
        step_id: request.step_id,
        attempt_id: path_attempt_id,
        worker_id: worker_id.as_uuid().to_owned(),
        registration_generation: i64::try_from(request.registration_generation)
            .map_err(|_| ApiError::BadRequest)?,
        fencing_token: request.fencing_token,
    })
}

async fn reserve_remote_inference(
    State(state): State<AppState>,
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<(WorkerId, uuid::Uuid)>, PathRejection>,
    payload: Result<Json<InferenceAttemptRequest>, JsonRejection>,
) -> Result<StatusCode, ApiError> {
    ensure_remote_execution(&state)?;
    let Path((worker_id, attempt_id)) = path.map_err(|_| ApiError::BadRequest)?;
    require_dedicated_worker_identity(&identity, worker_id)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    let binding = inference_binding(worker_id, &request, attempt_id)?;
    let pool = state
        .repository
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?
        .pool();
    if !provider_credentials::transition_inference_attempt(
        pool,
        &binding,
        "PREPARED",
        "DISPATCH_RESERVED",
    )
    .await
    .map_err(|_| ApiError::CredentialStoreUnavailable)?
    {
        return Err(ApiError::CredentialAccessDenied);
    }
    Ok(StatusCode::NO_CONTENT)
}

async fn mark_remote_inference_dispatched(
    State(state): State<AppState>,
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<(WorkerId, uuid::Uuid)>, PathRejection>,
    payload: Result<Json<InferenceAttemptRequest>, JsonRejection>,
) -> Result<StatusCode, ApiError> {
    ensure_remote_execution(&state)?;
    let Path((worker_id, attempt_id)) = path.map_err(|_| ApiError::BadRequest)?;
    require_dedicated_worker_identity(&identity, worker_id)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    let binding = inference_binding(worker_id, &request, attempt_id)?;
    let pool = state
        .repository
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?
        .pool();
    if !provider_credentials::transition_inference_attempt(
        pool,
        &binding,
        "DISPATCH_RESERVED",
        "DISPATCHED",
    )
    .await
    .map_err(|_| ApiError::CredentialStoreUnavailable)?
    {
        return Err(ApiError::CredentialAccessDenied);
    }
    Ok(StatusCode::NO_CONTENT)
}

async fn complete_remote_inference(
    State(state): State<AppState>,
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<(WorkerId, uuid::Uuid)>, PathRejection>,
    payload: Result<Json<CompleteInferenceRequest>, JsonRejection>,
) -> Result<StatusCode, ApiError> {
    ensure_remote_execution(&state)?;
    let Path((worker_id, attempt_id)) = path.map_err(|_| ApiError::BadRequest)?;
    require_dedicated_worker_identity(&identity, worker_id)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    let binding = provider_credentials::InferenceTransitionBinding {
        inference_attempt_id: request.inference_attempt_id,
        workflow_id: request.workflow_id,
        step_id: request.step_id,
        attempt_id,
        worker_id: worker_id.as_uuid().to_owned(),
        registration_generation: i64::try_from(request.registration_generation)
            .map_err(|_| ApiError::BadRequest)?,
        fencing_token: request.fencing_token,
    };
    if request.attempt_id != attempt_id
        || binding.registration_generation <= 0
        || binding.fencing_token <= 0
    {
        return Err(ApiError::BadRequest);
    }
    let completion = provider_credentials::InferenceCompletion {
        request_id: request.request_id,
        input_tokens: request.input_tokens,
        output_tokens: request.output_tokens,
        reasoning_tokens: request.reasoning_tokens,
        latency_ms: request.latency_ms,
        finish_reason: request.finish_reason,
        result: request.result,
    };
    let pool = state
        .repository
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?
        .pool();
    if !provider_credentials::complete_inference_attempt(pool, &binding, &completion)
        .await
        .map_err(|_| ApiError::CredentialStoreUnavailable)?
    {
        return Err(ApiError::CredentialAccessDenied);
    }
    Ok(StatusCode::NO_CONTENT)
}

async fn heartbeat_remote_task(
    State(state): State<AppState>,
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<(WorkerId, uuid::Uuid)>, PathRejection>,
    payload: Result<Json<StepLeaseHeartbeatRequest>, JsonRejection>,
) -> Result<Json<StepLeaseHeartbeatResponse>, ApiError> {
    ensure_remote_execution(&state)?;
    let Path((worker_id, attempt_id)) = path.map_err(|_| ApiError::BadRequest)?;
    let fingerprint = worker_auth_fingerprint(&identity, worker_id)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    validate_remote_heartbeat(&request)?;
    if request.attempt_id != attempt_id {
        return Err(ApiError::BadRequest);
    }
    let repository = state
        .repository
        .as_ref()
        .ok_or(ApiError::WorkerControlDisabled)?;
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
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<(WorkerId, uuid::Uuid)>, PathRejection>,
    payload: Result<Json<TaskResultSubmission>, JsonRejection>,
) -> Result<Json<TaskResultAcknowledgement>, ApiError> {
    ensure_remote_execution(&state)?;
    let Path((worker_id, attempt_id)) = path.map_err(|_| ApiError::BadRequest)?;
    let authentication_fingerprint = worker_auth_fingerprint(&identity, worker_id)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    request.validate().map_err(|_| ApiError::BadRequest)?;
    if request.attempt_id != attempt_id {
        return Err(ApiError::BadRequest);
    }
    let bytes = serde_json::to_vec(&request).map_err(|_| ApiError::BadRequest)?;
    let outcome_fingerprint: [u8; 32] = sha2::Sha256::digest(bytes).into();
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
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<WorkerId>, PathRejection>,
    payload: Result<Json<DiagnosticSpanBatch>, JsonRejection>,
) -> Result<Json<DiagnosticAcknowledgement>, ApiError> {
    let Path(worker_id) = path.map_err(|_| ApiError::BadRequest)?;
    let authentication_fingerprint = worker_auth_fingerprint(&identity, worker_id)?;
    let Json(batch) = payload.map_err(|_| ApiError::BadRequest)?;
    batch.validate().map_err(|_| ApiError::BadRequest)?;
    let stored = required_repository(&state)?
        .record_diagnostic_spans(worker_id, authentication_fingerprint, batch)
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
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<WorkerId>, PathRejection>,
) -> Result<Json<WorkerRecord>, ApiError> {
    let Path(worker_id) = path.map_err(|_| ApiError::BadRequest)?;
    worker_auth_fingerprint(&identity, worker_id)?;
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

async fn console_metrics(
    State(state): State<AppState>,
    query: Result<Query<ConsoleMetricsQuery>, QueryRejection>,
) -> Result<Json<ConsoleMetricsResponse>, ApiError> {
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let window_seconds = query
        .window_seconds
        .unwrap_or(DEFAULT_CONSOLE_WORKFLOW_WINDOW_SECONDS);
    if !(1..=MAX_CONSOLE_METRICS_WINDOW_SECONDS).contains(&window_seconds) {
        return Err(ApiError::BadRequest);
    }
    let default_bucket_seconds = ((window_seconds + DEFAULT_CONSOLE_METRIC_BUCKET_COUNT - 1)
        / DEFAULT_CONSOLE_METRIC_BUCKET_COUNT)
        .max(1);
    let bucket_seconds = query.bucket_seconds.unwrap_or(default_bucket_seconds);
    if !(1..=window_seconds).contains(&bucket_seconds)
        || (window_seconds + bucket_seconds - 1) / bucket_seconds > MAX_CONSOLE_METRIC_BUCKETS
    {
        return Err(ApiError::BadRequest);
    }

    let snapshot = required_repository(&state)?
        .console_metrics(window_seconds, bucket_seconds)
        .await
        .map_err(ApiError::Persistence)?;
    let metric_metadata = console_metric_metadata(&snapshot);
    Ok(Json(ConsoleMetricsResponse {
        snapshot,
        metric_metadata,
    }))
}

fn console_metric_metadata(
    snapshot: &ConsoleMetricsSnapshot,
) -> BTreeMap<&'static str, ConsoleMetricMetadata> {
    fn entry(
        data_state: &'static str,
        source: &'static str,
        unit: &'static str,
        sample_count: Option<i64>,
        reason: Option<&'static str>,
    ) -> ConsoleMetricMetadata {
        let availability = match data_state {
            "measured" | "derived" => "available",
            "partial" => "partial",
            _ => "unavailable",
        };
        ConsoleMetricMetadata {
            data_state,
            availability,
            source,
            unit,
            sample_count,
            reason,
        }
    }

    fn percentile_state(
        value: Option<f64>,
        samples: i64,
        minimum: i64,
    ) -> (&'static str, Option<&'static str>) {
        if value.is_some() && samples >= minimum {
            ("derived", None)
        } else if samples < minimum {
            ("unavailable", Some("insufficient_samples"))
        } else {
            ("unavailable", Some("source_observation_unavailable"))
        }
    }

    fn series_state(values: &[Option<f64>]) -> (&'static str, Option<&'static str>) {
        let present = values.iter().filter(|value| value.is_some()).count();
        if present == 0 {
            ("unavailable", Some("insufficient_samples"))
        } else if present < values.len() {
            ("partial", Some("some_buckets_have_insufficient_samples"))
        } else {
            ("derived", None)
        }
    }

    let mut metadata = BTreeMap::new();
    metadata.insert(
        "total_runs",
        entry(
            "measured",
            "workflow_runs.created_at",
            "workflows",
            Some(snapshot.total_runs),
            None,
        ),
    );
    metadata.insert(
        "terminal_completed",
        entry(
            "measured",
            "workflow_runs.completed_at",
            "workflows",
            Some(snapshot.terminal_completed),
            None,
        ),
    );
    metadata.insert(
        "terminal_failed",
        entry(
            "measured",
            "workflow_runs.completed_at",
            "workflows",
            Some(snapshot.terminal_failed),
            None,
        ),
    );
    metadata.insert(
        "terminal_cancelled",
        entry(
            "measured",
            "workflow_runs.completed_at",
            "workflows",
            Some(snapshot.terminal_cancelled),
            None,
        ),
    );
    metadata.insert(
        "success_rate",
        entry(
            if snapshot.success_rate.is_some() {
                "derived"
            } else {
                "unavailable"
            },
            "workflow_runs.status + completed_at",
            "percent",
            Some(snapshot.terminal_sample_count),
            (snapshot.terminal_sample_count == 0).then_some("no_terminal_observations"),
        ),
    );

    for (key, value, samples, minimum) in [
        (
            "p50_latency_ms",
            snapshot.p50_latency_ms,
            snapshot.latency_sample_count,
            1,
        ),
        (
            "p95_latency_ms",
            snapshot.p95_latency_ms,
            snapshot.p95_latency_sample_count,
            20,
        ),
        (
            "p99_latency_ms",
            snapshot.p99_latency_ms,
            snapshot.p99_latency_sample_count,
            100,
        ),
    ] {
        let (data_state, reason) = percentile_state(value, samples, minimum);
        metadata.insert(
            key,
            entry(
                data_state,
                "workflow.started + workflow_runs.completed_at",
                "milliseconds",
                Some(samples),
                reason,
            ),
        );
    }
    metadata.insert(
        "retry_rate",
        entry(
            if snapshot.retry_rate.is_some() {
                "derived"
            } else {
                "unavailable"
            },
            "workflow_step_attempts.attempt_number + started_at",
            "percent",
            Some(snapshot.started_attempt_count),
            (snapshot.started_attempt_count == 0).then_some("no_started_attempts"),
        ),
    );
    metadata.insert(
        "scheduled_retry_count",
        entry(
            "measured",
            "persisted retry decisions and step.retry_scheduled events",
            "retries",
            Some(snapshot.scheduled_retry_count),
            None,
        ),
    );
    for (key, source, unit, value) in [
        (
            "registered_workers",
            "worker_registrations",
            "workers",
            snapshot.registered_workers,
        ),
        (
            "healthy_workers",
            "worker_registrations lifecycle and leases",
            "workers",
            snapshot.healthy_workers,
        ),
        (
            "active_slots",
            "unexpired workflow_steps leases",
            "slots",
            snapshot.active_slots,
        ),
        (
            "pending_approvals",
            "workflow_approvals.status + expires_at",
            "approvals",
            snapshot.pending_approvals,
        ),
    ] {
        metadata.insert(key, entry("measured", source, unit, Some(value), None));
    }
    metadata.insert(
        "active_workers",
        entry(
            "measured",
            "worker_registrations.lifecycle_status + lease_expires_at",
            "workers",
            Some(snapshot.registered_workers),
            None,
        ),
    );
    metadata.insert(
        "queue_depth",
        entry(
            if snapshot.queue_depth.is_some() {
                "measured"
            } else {
                "unavailable"
            },
            "database-ready workflow_steps, dependencies, leases, and policy state; worker compatibility is excluded",
            "steps",
            snapshot.queue_depth,
            snapshot
                .queue_depth
                .is_none()
                .then_some("protected_candidate_requires_authoritative_binding"),
        ),
    );
    metadata.insert(
        "capacity_slots",
        entry(
            if snapshot.capacity_slots.is_some() {
                "measured"
            } else {
                "unavailable"
            },
            "worker_registrations.capabilities.max_concurrency",
            "slots",
            snapshot.capacity_slots,
            snapshot
                .capacity_slots
                .is_none()
                .then_some("capacity_not_recorded"),
        ),
    );
    metadata.insert(
        "activity",
        entry(
            "measured",
            "workflow_runs terminal status grouped by completed_at",
            "workflows per bucket",
            Some(snapshot.terminal_sample_count),
            None,
        ),
    );
    let terminal_bucket_samples = snapshot
        .activity
        .iter()
        .fold(0_i64, |sum, point| sum.saturating_add(point.sample_count));
    let rate_values = snapshot
        .activity
        .iter()
        .map(|point| {
            (point.sample_count > 0)
                .then(|| 100.0 * point.completed as f64 / point.sample_count as f64)
        })
        .collect::<Vec<_>>();
    let (rate_state, rate_reason) = series_state(&rate_values);
    metadata.insert(
        "success_rate_series",
        entry(
            rate_state,
            "workflow_runs terminal status grouped by completed_at",
            "percent per bucket",
            Some(terminal_bucket_samples),
            rate_reason,
        ),
    );
    metadata.insert(
        "failed_series",
        entry(
            "measured",
            "workflow_runs.status = FAILED grouped by completed_at",
            "workflows per bucket",
            Some(
                snapshot
                    .activity
                    .iter()
                    .fold(0_i64, |sum, point| sum.saturating_add(point.failed)),
            ),
            None,
        ),
    );
    let run_creation_samples = snapshot
        .run_creation_series
        .iter()
        .fold(0_i64, |sum, point: &ConsoleCountBucket| {
            sum.saturating_add(point.sample_count)
        });
    metadata.insert(
        "run_creation_series",
        entry(
            "measured",
            "workflow_runs.created_at",
            "workflows per bucket",
            Some(run_creation_samples),
            None,
        ),
    );
    let retry_series_samples = snapshot
        .retry_series
        .iter()
        .fold(0_i64, |sum, point: &ConsoleRetryBucket| {
            sum.saturating_add(point.started_attempt_count)
        });
    let retry_values = snapshot
        .retry_series
        .iter()
        .map(|point| point.retry_rate)
        .collect::<Vec<_>>();
    let (retry_series_state, retry_series_reason) = series_state(&retry_values);
    metadata.insert(
        "retry_series",
        entry(
            retry_series_state,
            "workflow_step_attempts.attempt_number + started_at",
            "percent per bucket",
            Some(retry_series_samples),
            retry_series_reason,
        ),
    );
    metadata.insert(
        "pending_approval_series",
        entry(
            "measured",
            "workflow_approvals and append-only workflow_approval_events",
            "pending approvals per bucket",
            Some(
                snapshot
                    .pending_approval_series
                    .iter()
                    .fold(0_i64, |sum, point| sum.saturating_add(point.sample_count)),
            ),
            None,
        ),
    );
    let latency_samples = snapshot
        .latency_series
        .iter()
        .fold(0_i64, |sum, point| sum.saturating_add(point.sample_count));
    for (key, values, minimum) in [
        (
            "latency_p50_series",
            snapshot
                .latency_series
                .iter()
                .map(|point| point.p50_latency_ms)
                .collect::<Vec<_>>(),
            1,
        ),
        (
            "latency_p95_series",
            snapshot
                .latency_series
                .iter()
                .map(|point| point.p95_latency_ms)
                .collect::<Vec<_>>(),
            20,
        ),
        (
            "latency_p99_series",
            snapshot
                .latency_series
                .iter()
                .map(|point| point.p99_latency_ms)
                .collect::<Vec<_>>(),
            100,
        ),
    ] {
        let (data_state, reason) = series_state(&values);
        metadata.insert(
            key,
            entry(
                data_state,
                "workflow.started + workflow_runs.completed_at",
                "milliseconds per bucket",
                Some(latency_samples),
                if reason.is_some() && minimum > 1 {
                    Some("some_buckets_below_percentile_sample_minimum")
                } else {
                    reason
                },
            ),
        );
    }
    metadata.insert(
        "latency_series",
        entry(
            if snapshot.latency_series.is_empty() {
                "unavailable"
            } else {
                "partial"
            },
            "workflow.started + workflow_runs.completed_at",
            "milliseconds per bucket",
            Some(latency_samples),
            Some("percentiles_are_null_below_their_sample_minimum"),
        ),
    );
    metadata.insert(
        "failure_categories",
        entry(
            "partial",
            "allowlisted attempt error codes, retry evidence, and diagnostic spans",
            "failed workflows",
            Some(snapshot.terminal_failed),
            Some("unclassified_failures_remain_unknown"),
        ),
    );
    metadata.insert(
        "worker_utilization_history",
        entry(
            "unavailable",
            "no durable historical worker capacity samples are recorded",
            "percent and slots",
            Some(0),
            Some("historical_samples_not_recorded"),
        ),
    );
    metadata.insert(
        "queue_depth_history",
        entry(
            "unavailable",
            "no durable historical queue-depth samples are recorded",
            "runnable steps per bucket",
            Some(0),
            Some("historical_samples_not_recorded"),
        ),
    );
    metadata
}

async fn console_workflows(
    State(state): State<AppState>,
    query: Result<Query<ConsoleWorkflowsQuery>, QueryRejection>,
) -> Result<Json<ConsoleWorkflowPage>, ApiError> {
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let limit = query.limit.unwrap_or(25);
    let offset = query.offset.unwrap_or(0);
    if !(1..=MAX_CONSOLE_PAGE_SIZE).contains(&limit) || !(0..=100_000).contains(&offset) {
        return Err(ApiError::BadRequest);
    }
    let window_seconds = query
        .window_seconds
        .unwrap_or(DEFAULT_CONSOLE_WORKFLOW_WINDOW_SECONDS);
    if !(1..=MAX_CONSOLE_METRICS_WINDOW_SECONDS).contains(&window_seconds) {
        return Err(ApiError::BadRequest);
    }
    let status = query
        .status
        .as_deref()
        .map(str::parse::<WorkflowStatus>)
        .transpose()
        .map_err(|_| ApiError::BadRequest)?;
    let sort = match query.sort.as_deref().unwrap_or("created_at_desc") {
        "created_at_desc" => WorkflowListSort::CreatedAtDesc,
        "created_at_asc" => WorkflowListSort::CreatedAtAsc,
        "completed_at_desc" => WorkflowListSort::CompletedAtDesc,
        "completed_at_asc" => WorkflowListSort::CompletedAtAsc,
        _ => return Err(ApiError::BadRequest),
    };
    let time_basis = match query.time_basis.as_deref().unwrap_or("created_at") {
        "created_at" => WorkflowListTimeBasis::CreatedAt,
        "completed_at" => WorkflowListTimeBasis::CompletedAt,
        _ => return Err(ApiError::BadRequest),
    };
    let as_of = query.as_of.unwrap_or_else(Utc::now);
    if as_of > Utc::now() + chrono::Duration::seconds(5) {
        return Err(ApiError::BadRequest);
    }
    let window_start = as_of - chrono::Duration::seconds(window_seconds);
    let page = required_repository(&state)?
        .list_workflows_sorted(WorkflowListOptions {
            limit,
            offset,
            status,
            window_start: Some(window_start),
            window_end: Some(as_of),
            time_basis,
            sort,
        })
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(ConsoleWorkflowPage {
        as_of,
        window_start,
        window_seconds,
        items: page.items,
        limit: page.limit,
        offset: page.offset,
        total: page.total,
        sort: page.sort,
        time_basis,
    }))
}

async fn console_attention(
    State(state): State<AppState>,
    query: Result<Query<ConsoleAttentionQuery>, QueryRejection>,
) -> Result<Json<ConsoleAttentionPage>, ApiError> {
    let Query(query) = query.map_err(|_| ApiError::BadRequest)?;
    let limit = query.limit.unwrap_or(10);
    let window_seconds = query
        .window_seconds
        .unwrap_or(DEFAULT_CONSOLE_WORKFLOW_WINDOW_SECONDS);
    if !(1..=20).contains(&limit)
        || !(1..=MAX_CONSOLE_METRICS_WINDOW_SECONDS).contains(&window_seconds)
    {
        return Err(ApiError::BadRequest);
    }
    let snapshot = required_repository(&state)?
        .console_attention(limit, window_seconds)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(ConsoleAttentionPage {
        as_of: snapshot.as_of,
        window_start: snapshot.window_start,
        window_seconds: snapshot.window_seconds,
        items: snapshot.items,
        limit,
        has_more: snapshot.has_more,
    }))
}

async fn console_health(State(state): State<AppState>) -> Json<ConsoleHealthResponse> {
    let as_of = Utc::now();
    let postgres_ready = if let Some(repository) = state.repository.as_ref() {
        matches!(
            timeout(HEALTH_PROBE_TIMEOUT, repository.ping()).await,
            Ok(Ok(()))
        )
    } else {
        false
    };
    let postgres = if postgres_ready {
        ConsoleHealthComponent::new("healthy", "PostgreSQL connection is available.")
    } else if state.persistence_required {
        ConsoleHealthComponent::new("unavailable", "PostgreSQL persistence is unavailable.")
    } else {
        ConsoleHealthComponent::new(
            "not_configured",
            "PostgreSQL persistence is not configured.",
        )
    };

    let pgvector = if postgres_ready {
        let repository = state
            .repository
            .as_ref()
            .expect("ready PostgreSQL has a repository");
        match timeout(
            HEALTH_PROBE_TIMEOUT,
            sqlx::query_scalar::<_, bool>(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')",
            )
            .fetch_one(repository.pool()),
        )
        .await
        {
            Ok(Ok(true)) => {
                ConsoleHealthComponent::new("healthy", "pgvector extension is installed.")
            }
            Ok(Ok(false)) => {
                ConsoleHealthComponent::new("unavailable", "pgvector extension is not installed.")
            }
            Ok(Err(_)) | Err(_) => {
                ConsoleHealthComponent::new("unknown", "pgvector capability could not be verified.")
            }
        }
    } else {
        ConsoleHealthComponent::new(
            "unknown",
            "pgvector cannot be checked while PostgreSQL is unavailable.",
        )
    };

    let redis = match state.redis_wake.as_ref() {
        Some(publisher) => match publisher.ping().await {
            Ok(()) => ConsoleHealthComponent::new("healthy", "Redis wake hints are available."),
            Err(_) if postgres_ready => {
                let mut component = ConsoleHealthComponent::new(
                    "degraded",
                    "Redis unavailable — polling fallback active",
                );
                component.polling_fallback_active = Some(true);
                component
            }
            Err(_) => {
                let mut component = ConsoleHealthComponent::new(
                    "unavailable",
                    "Redis and PostgreSQL polling are unavailable.",
                );
                component.polling_fallback_active = Some(false);
                component
            }
        },
        None => {
            let mut component = ConsoleHealthComponent::new(
                "not_configured",
                if postgres_ready {
                    "Redis is not configured; PostgreSQL polling remains active."
                } else {
                    "Redis is not configured and PostgreSQL polling is unavailable."
                },
            );
            component.polling_fallback_active = Some(postgres_ready);
            component
        }
    };

    let (rust_workers, python_workers) = if postgres_ready && state.worker_registry.is_some() {
        match timeout(HEALTH_PROBE_TIMEOUT, console_worker_runtime_counts(&state)).await {
            Ok(Ok(rows)) => (
                worker_component(&rows, "rust", "Rust"),
                worker_component(&rows, "python", "Python"),
            ),
            Ok(Err(_)) | Err(_) => (
                ConsoleHealthComponent::new("unknown", "Rust worker health could not be read."),
                ConsoleHealthComponent::new("unknown", "Python worker health could not be read."),
            ),
        }
    } else {
        (
            ConsoleHealthComponent::new("unknown", "Rust worker control is unavailable."),
            ConsoleHealthComponent::new("unknown", "Python worker control is unavailable."),
        )
    };
    let coordinator_ready = !state.execution_required
        || state
            .workers
            .as_ref()
            .is_some_and(WorkerReadiness::is_ready);
    let coordinator = if !postgres_ready && state.persistence_required {
        ConsoleHealthComponent::new("unavailable", "Coordinator cannot access PostgreSQL.")
    } else if !coordinator_ready {
        ConsoleHealthComponent::new(
            "degraded",
            "Coordinator is running without ready local execution workers.",
        )
    } else {
        ConsoleHealthComponent::new("healthy", "Coordinator is responding.")
    };
    let required_storage_unavailable = !postgres_ready && state.persistence_required;
    let degraded = !required_storage_unavailable
        && (pgvector.status == "unavailable"
            || redis.status == "degraded"
            || !coordinator_ready
            || matches!(rust_workers.status, "degraded" | "unavailable")
            || matches!(python_workers.status, "degraded" | "unavailable"));
    let overall_status = if required_storage_unavailable {
        "unavailable"
    } else if degraded {
        "degraded"
    } else {
        "healthy"
    };

    Json(ConsoleHealthResponse {
        as_of,
        status: overall_status,
        components: ConsoleHealthComponents {
            coordinator,
            postgres,
            pgvector,
            redis,
            rust_workers,
            python_workers,
        },
    })
}

async fn console_worker_runtime_counts(
    state: &AppState,
) -> Result<Vec<(String, i64, i64, i64, Option<i64>)>, sqlx::Error> {
    let repository = state.repository.as_ref().ok_or(sqlx::Error::PoolTimedOut)?;
    sqlx::query_as(
        "WITH clock AS MATERIALIZED (SELECT clock_timestamp() AS now), registered AS (SELECT capabilities->>'runtime' AS runtime, count(*) FILTER (WHERE lifecycle_status IN ('REGISTERED', 'ACTIVE', 'DRAINING') AND lease_expires_at > clock.now)::BIGINT AS registered_count, count(*) FILTER (WHERE lifecycle_status = 'ACTIVE' AND lease_expires_at > clock.now)::BIGINT AS healthy_count, COALESCE(sum((capabilities->>'max_concurrency')::BIGINT) FILTER (WHERE lifecycle_status = 'ACTIVE' AND lease_expires_at > clock.now), 0)::BIGINT AS capacity_slots FROM worker_registrations CROSS JOIN clock GROUP BY capabilities->>'runtime'), active AS (SELECT workers.capabilities->>'runtime' AS runtime, count(*)::BIGINT AS active_slots FROM workflow_steps AS steps JOIN worker_registrations AS workers ON workers.worker_id = steps.lease_owner CROSS JOIN clock WHERE steps.status = 'RUNNING' AND steps.lease_expires_at > clock.now AND workers.lifecycle_status = 'ACTIVE' AND workers.lease_expires_at > clock.now GROUP BY workers.capabilities->>'runtime') SELECT registered.runtime, registered.registered_count, registered.healthy_count, COALESCE(active.active_slots, 0)::BIGINT AS active_slots, registered.capacity_slots FROM registered LEFT JOIN active USING (runtime)",
    )
    .fetch_all(repository.pool())
    .await
}

fn worker_component(
    rows: &[(String, i64, i64, i64, Option<i64>)],
    runtime: &str,
    label: &str,
) -> ConsoleHealthComponent {
    let Some((_, registered, healthy, active_slots, capacity_slots)) =
        rows.iter().find(|(name, ..)| name == runtime)
    else {
        return ConsoleHealthComponent::new(
            "unknown",
            format!("No {label} worker registrations are recorded."),
        );
    };
    let status = if *registered == 0 {
        "unknown"
    } else if *healthy == 0 {
        "unavailable"
    } else if healthy < registered {
        "degraded"
    } else {
        "healthy"
    };
    ConsoleHealthComponent::worker(
        status,
        *healthy,
        *registered,
        *active_slots,
        *capacity_slots,
    )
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
    Extension(identity): Extension<AuthenticatedWorker>,
    path: Result<Path<WorkerId>, PathRejection>,
    query: Result<Query<WorkerPageQuery>, QueryRejection>,
) -> Result<Json<WorkerPage<WorkerLifecycleEvent>>, ApiError> {
    let Path(worker_id) = path.map_err(|_| ApiError::BadRequest)?;
    worker_auth_fingerprint(&identity, worker_id)?;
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
struct StrictReplayResponse {
    replay: StrictReplayRecord,
    workflow: WorkflowSummary,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct InferenceRecoveryRequest {
    expected_version: i64,
    action: String,
    reason: String,
    evidence_reference: Option<String>,
}

#[derive(Serialize)]
struct InferenceRecoveryPage {
    items: Vec<AmbiguousInferenceAttempt>,
}

#[derive(Serialize, sqlx::FromRow)]
struct InferenceRecoveryAuditEvent {
    event_type: String,
    actor: String,
    metadata: Value,
    occurred_at: DateTime<Utc>,
}

#[derive(Serialize)]
struct InferenceRecoveryDetail {
    attempt: AmbiguousInferenceAttempt,
    audit: Vec<InferenceRecoveryAuditEvent>,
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
    Extension(operator): Extension<AuthenticatedOperator>,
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
    }
    let graph_mode = request.steps.iter().any(|step| step.depends_on.is_some());
    let dataflow_version = request.dataflow_version.unwrap_or(0);
    if dataflow_version > 1 || (dataflow_version == 1 && !graph_mode) {
        return Err(ApiError::BadRequest);
    }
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
        let mut graph = WorkflowGraphCreate::new(workflow, dependencies)
            .map_err(|_| ApiError::BadRequest)?
            .with_dataflow_version(dataflow_version)
            .with_owner(operator.credential_id);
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
            .with_owner(operator.credential_id)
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
        let dependencies = workflow
            .steps
            .windows(2)
            .map(|pair| (pair[1].id, pair[0].id))
            .collect();
        let graph = WorkflowGraphCreate::new(workflow, dependencies)
            .map_err(|_| ApiError::BadRequest)?
            .with_owner(operator.credential_id);
        if state.remote_execution_enabled {
            repository.create_remote_workflow_graph(graph).await
        } else {
            repository.create_workflow_graph(graph).await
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

async fn create_strict_replay(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
    path: Result<Path<String>, PathRejection>,
) -> Result<(StatusCode, Json<StrictReplayResponse>), ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let original_id = parse_run_id(&raw_id)?;
    let repository = required_repository(&state)?;
    let replay = repository
        .create_strict_replay(original_id, operator.credential_id)
        .await
        .map_err(ApiError::Persistence)?;
    let workflow = repository
        .get_workflow(replay.replay_workflow_id)
        .await
        .map_err(ApiError::Persistence)?;
    Ok((
        StatusCode::CREATED,
        Json(StrictReplayResponse {
            replay,
            workflow: WorkflowSummary::from(workflow),
        }),
    ))
}

async fn get_strict_replay(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
    path: Result<Path<String>, PathRejection>,
) -> Result<Json<StrictReplayResponse>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let replay_id = parse_run_id(&raw_id)?;
    let repository = required_repository(&state)?;
    let replay = repository
        .get_strict_replay(replay_id, operator.credential_id)
        .await
        .map_err(ApiError::Persistence)?;
    let workflow = repository
        .get_workflow(replay_id)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(StrictReplayResponse {
        replay,
        workflow: WorkflowSummary::from(workflow),
    }))
}

async fn list_ambiguous_inference_attempts(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
) -> Result<Json<InferenceRecoveryPage>, ApiError> {
    let items = required_repository(&state)?
        .list_ambiguous_inference_attempts(operator.credential_id)
        .await
        .map_err(ApiError::Persistence)?;
    Ok(Json(InferenceRecoveryPage { items }))
}

async fn get_inference_recovery(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
    path: Result<Path<String>, PathRejection>,
) -> Result<Json<InferenceRecoveryDetail>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let inference_id = uuid::Uuid::parse_str(&raw_id).map_err(|_| ApiError::BadRequest)?;
    let repository = required_repository(&state)?;
    let attempt = repository
        .get_ambiguous_inference_attempt(inference_id, operator.credential_id)
        .await
        .map_err(ApiError::Persistence)?;
    let audit = sqlx::query_as::<_, InferenceRecoveryAuditEvent>(
        "SELECT event_type, actor, metadata, occurred_at FROM workflow_inference_events WHERE inference_attempt_id = $1 ORDER BY id LIMIT 200",
    )
    .bind(inference_id)
    .fetch_all(repository.pool())
    .await
    .map_err(|_| ApiError::CredentialStoreUnavailable)?;
    Ok(Json(InferenceRecoveryDetail { attempt, audit }))
}

async fn recover_inference_attempt(
    State(state): State<AppState>,
    Extension(operator): Extension<AuthenticatedOperator>,
    path: Result<Path<String>, PathRejection>,
    payload: Result<Json<InferenceRecoveryRequest>, JsonRejection>,
) -> Result<Json<InferenceRecoveryDetail>, ApiError> {
    let Path(raw_id) = path.map_err(|_| ApiError::BadRequest)?;
    let inference_id = uuid::Uuid::parse_str(&raw_id).map_err(|_| ApiError::BadRequest)?;
    let Json(request) = payload.map_err(|_| ApiError::BadRequest)?;
    if request.reason.trim() != request.reason
        || request.reason.len() < 8
        || request.reason.len() > 500
        || request.reason.chars().any(char::is_control)
        || ["sk-", "gsk_", "Bearer ", "://"]
            .iter()
            .any(|marker| request.reason.contains(marker))
    {
        return Err(ApiError::BadRequest);
    }
    let repository = required_repository(&state)?;
    repository
        .recover_ambiguous_inference(
            inference_id,
            operator.credential_id,
            request.expected_version,
            &request.action,
            &request.reason,
            request.evidence_reference.as_deref(),
        )
        .await
        .map_err(ApiError::Persistence)?;
    if request.action == "authorize_retry"
        && let Some(publisher) = &state.redis_wake
    {
        publisher.notify();
    }
    get_inference_recovery(
        State(state),
        Extension(operator),
        Ok(Path(inference_id.to_string())),
    )
    .await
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
        "/v1/console/metrics" => "/v1/console/metrics",
        "/v1/console/health" => "/v1/console/health",
        "/v1/console/workflows" => "/v1/console/workflows",
        "/v1/console/attention" => "/v1/console/attention",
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
    use super::{
        build_router, decode_cursor, encode_cursor, route_label, validate_provider_credential,
    };
    use crate::config::{AppConfig, PersistenceMode};
    use axum::{
        body::Body,
        http::{Request, StatusCode},
    };
    use chrono::Utc;
    use tower::ServiceExt;
    use uuid::Uuid;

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

    #[tokio::test]
    async fn provider_credential_routes_fail_closed_without_operator_authority() {
        for (method, uri) in [
            ("GET", "/v1/provider-credentials"),
            ("POST", "/v1/provider-credentials"),
            (
                "PUT",
                "/v1/provider-credentials/8e04c6ea-3c56-442b-88f0-a451a906af93",
            ),
            (
                "DELETE",
                "/v1/provider-credentials/8e04c6ea-3c56-442b-88f0-a451a906af93",
            ),
        ] {
            let response = build_router(AppConfig::default())
                .oneshot(
                    Request::builder()
                        .method(method)
                        .uri(uri)
                        .header("content-type", "application/json")
                        .body(Body::from("{}"))
                        .unwrap(),
                )
                .await
                .unwrap();
            assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
            assert_eq!(response.headers()["cache-control"], "no-store");
        }
    }

    #[tokio::test]
    async fn dedicated_worker_token_cannot_request_another_workers_credential() {
        let worker_a = Uuid::new_v4();
        let worker_b = Uuid::new_v4();
        let tokens = serde_json::json!({
            worker_a.to_string(): "worker-a-test-token-with-sufficient-entropy-0123456789",
            worker_b.to_string(): "worker-b-test-token-with-sufficient-entropy-0123456789"
        })
        .to_string();
        let config = AppConfig::from_pairs([
            ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
            (
                "AGENTRIX_DATABASE_URL",
                "postgres://agentrix_test_admin@127.0.0.1:55432/agentrix_test_app",
            ),
            ("AGENTRIX_EXECUTION_MODE", "remote"),
            ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
            ("AGENTRIX_WORKER_AUTH_TOKENS_JSON", tokens.as_str()),
        ])
        .unwrap();
        let attempt_id = Uuid::new_v4();
        let body = serde_json::json!({
            "registration_generation": 1,
            "workflow_id": Uuid::new_v4(),
            "step_id": Uuid::new_v4(),
            "attempt_id": attempt_id,
            "fencing_token": 1,
            "credential_id": Uuid::new_v4(),
            "provider_id": "groq",
            "model_id": "test-model"
        });
        let response = build_router(config)
            .oneshot(
                Request::builder()
                    .method("POST")
                    .uri(format!(
                        "/v1/workers/{worker_b}/tasks/{attempt_id}/credential"
                    ))
                    .header(
                        "authorization",
                        "Bearer worker-a-test-token-with-sufficient-entropy-0123456789",
                    )
                    .header("content-type", "application/json")
                    .body(Body::from(body.to_string()))
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::FORBIDDEN);
        let response_body = axum::body::to_bytes(response.into_body(), usize::MAX)
            .await
            .unwrap();
        assert!(String::from_utf8_lossy(&response_body).contains("credential_access_denied"));
    }

    #[tokio::test]
    async fn legacy_shared_worker_token_cannot_resolve_credentials() {
        let config = AppConfig::from_pairs([
            ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
            (
                "AGENTRIX_DATABASE_URL",
                "postgres://agentrix_test_admin@127.0.0.1:55432/agentrix_test_app",
            ),
            ("AGENTRIX_EXECUTION_MODE", "remote"),
            ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
            (
                "AGENTRIX_WORKER_AUTH_TOKEN",
                "legacy-test-group-token-with-sufficient-entropy-0123456789",
            ),
        ])
        .unwrap();
        let worker_id = Uuid::new_v4();
        let attempt_id = Uuid::new_v4();
        let body = serde_json::json!({
            "registration_generation": 1,
            "workflow_id": Uuid::new_v4(),
            "step_id": Uuid::new_v4(),
            "attempt_id": attempt_id,
            "fencing_token": 1,
            "credential_id": Uuid::new_v4(),
            "provider_id": "groq",
            "model_id": "test-model"
        });
        let response = build_router(config)
            .oneshot(
                Request::builder()
                    .method("POST")
                    .uri(format!(
                        "/v1/workers/{worker_id}/tasks/{attempt_id}/credential"
                    ))
                    .header(
                        "authorization",
                        "Bearer legacy-test-group-token-with-sufficient-entropy-0123456789",
                    )
                    .header("content-type", "application/json")
                    .body(Body::from(body.to_string()))
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::FORBIDDEN);
    }

    #[test]
    fn provider_credentials_reject_unknown_providers_and_unsafe_model_ids() {
        assert!(
            validate_provider_credential(
                "openrouter",
                "Team account",
                "openai/gpt-oss-120b",
                Some("synthetic-key")
            )
            .is_ok()
        );
        assert!(
            validate_provider_credential(
                "custom-url-provider",
                "Team account",
                "model-name",
                Some("synthetic-key")
            )
            .is_err()
        );
        assert!(
            validate_provider_credential(
                "openai",
                "Team account",
                "../external",
                Some("synthetic-key")
            )
            .is_err()
        );
        assert!(
            validate_provider_credential(
                "openai",
                "Team account",
                "model-name",
                Some("synthetic-key\n")
            )
            .is_err()
        );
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
        assert_eq!(route_label("/v1/console/metrics"), "/v1/console/metrics");
        assert_eq!(route_label("/v1/console/health"), "/v1/console/health");
        assert_eq!(
            route_label("/v1/console/workflows"),
            "/v1/console/workflows"
        );
        assert_eq!(
            route_label("/v1/console/attention"),
            "/v1/console/attention"
        );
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
