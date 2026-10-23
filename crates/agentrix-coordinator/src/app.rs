use std::time::Duration;

use axum::{
    Json, Router,
    body::Body,
    extract::{
        DefaultBodyLimit, Path, Query, State,
        rejection::{JsonRejection, PathRejection, QueryRejection},
    },
    http::{Request, Response, StatusCode},
    response::IntoResponse,
    routing::{get, post},
};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tower_http::trace::TraceLayer;
use tracing::{Level, Span, field};

use agentrix_core::{
    RunId, StepId,
    retry::{ExternalOperationStatus, RetryPolicy},
};

use crate::{
    config::{AppConfig, PersistenceMode, WorkflowExecutionMode},
    errors::{self, ApiError},
    execution::{StepHandlerRegistry, WorkerReadiness},
    health,
    persistence::{
        ExternalOperationRecord, PersistenceError, StepCreate, StepRecord, WorkflowCreate,
        WorkflowEvent, WorkflowRecord, WorkflowRepository,
    },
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

fn build_router_internal(
    config: AppConfig,
    repository: Option<WorkflowRepository>,
    handlers: Option<StepHandlerRegistry>,
    workers: Option<WorkerReadiness>,
) -> Router {
    let state = AppState {
        service_name: config.service_name,
        version: env!("CARGO_PKG_VERSION"),
        persistence_required: config.persistence_mode == PersistenceMode::Postgres,
        execution_required: config.execution_mode == WorkflowExecutionMode::Enabled,
        repository,
        handlers,
        workers,
    };

    Router::new()
        .route("/health/live", get(health::live))
        .route("/health/ready", get(health::ready))
        .route("/version", get(health::version))
        .route("/v1/workflows", post(create_workflow))
        .route("/v1/workflows/{id}", get(get_workflow))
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
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CreateStepRequest {
    id: Option<StepId>,
    name: String,
    #[serde(default)]
    handler_id: Option<String>,
    #[serde(default)]
    input: Option<Value>,
    #[serde(default)]
    retry_policy: RetryPolicy,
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

async fn create_workflow(
    State(state): State<AppState>,
    payload: Result<Json<CreateWorkflowRequest>, JsonRejection>,
) -> Result<impl IntoResponse, ApiError> {
    let Json(request) = payload.map_err(|rejection| {
        if rejection.status() == StatusCode::PAYLOAD_TOO_LARGE {
            ApiError::Persistence(PersistenceError::PayloadTooLarge)
        } else {
            ApiError::BadRequest
        }
    })?;
    let repository = required_repository(&state)?;
    if state.execution_required {
        if request.steps.is_empty() {
            return Err(ApiError::Persistence(
                PersistenceError::EmptyExecutableWorkflow,
            ));
        }
        let handlers = state.handlers.as_ref().ok_or(ApiError::Persistence(
            PersistenceError::ExecutionUnavailable,
        ))?;
        if request.steps.iter().any(|step| {
            step.handler_id
                .as_deref()
                .is_none_or(|identifier| !handlers.contains(identifier))
        }) {
            return Err(ApiError::Persistence(PersistenceError::InvalidHandler));
        }
    }
    let steps = request
        .steps
        .into_iter()
        .map(|step| StepCreate {
            id: step.id.unwrap_or_default(),
            name: step.name,
            handler_id: step.handler_id,
            input: step.input,
            retry_policy: step.retry_policy,
        })
        .collect();
    let record = repository
        .create_workflow(WorkflowCreate {
            id: RunId::new(),
            name: request.name,
            input: request.input,
            steps,
        })
        .await
        .map_err(ApiError::Persistence)?;
    #[cfg(feature = "test-support")]
    if std::env::var("AGENTRIX_TEST_HOLD_AFTER_CREATE_COMMIT").is_ok_and(|value| value == "1") {
        std::future::pending::<()>().await;
    }
    Ok((StatusCode::CREATED, Json(WorkflowSummary::from(record))))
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
    path: Result<Path<(String, String)>, PathRejection>,
    payload: Result<Json<ResolveExternalOperationRequest>, JsonRejection>,
) -> Result<Json<StepSummary>, ApiError> {
    let Path((raw_run_id, raw_step_id)) = path.map_err(|_| ApiError::BadRequest)?;
    let Json(request) = payload.map_err(|rejection| {
        if rejection.status() == StatusCode::PAYLOAD_TOO_LARGE {
            ApiError::Persistence(PersistenceError::PayloadTooLarge)
        } else {
            ApiError::BadRequest
        }
    })?;
    let run_id = parse_run_id(&raw_run_id)?;
    let step_id = raw_step_id.parse().map_err(|_| ApiError::BadRequest)?;
    let record = required_repository(&state)?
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
    Ok(Json(record.into()))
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
    use super::{build_router, route_label};
    use crate::config::{AppConfig, PersistenceMode};
    use axum::{
        body::Body,
        http::{Request, StatusCode},
    };
    use tower::ServiceExt;

    #[test]
    fn unknown_paths_are_not_reflected_in_trace_labels() {
        assert_eq!(route_label("/token/secret-value"), "/unmatched");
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
