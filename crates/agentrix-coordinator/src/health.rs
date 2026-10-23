use axum::{Json, extract::State, http::StatusCode, response::IntoResponse};
use serde::Serialize;

use crate::app::AppState;

#[derive(Serialize)]
pub struct HealthResponse {
    status: &'static str,
}

#[derive(Serialize)]
pub struct VersionResponse {
    service: String,
    version: &'static str,
}

pub async fn live() -> Json<HealthResponse> {
    Json(HealthResponse { status: "live" })
}

pub async fn ready(State(state): State<AppState>) -> impl IntoResponse {
    if state.persistence_required {
        let database_ready = if let Some(repository) = &state.repository {
            repository.ping().await.is_ok()
        } else {
            false
        };
        if !database_ready {
            return (
                StatusCode::SERVICE_UNAVAILABLE,
                Json(HealthResponse {
                    status: "not_ready",
                }),
            );
        }
    }
    if state.execution_required
        && !state
            .workers
            .as_ref()
            .is_some_and(crate::execution::WorkerReadiness::is_ready)
    {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(HealthResponse {
                status: "not_ready",
            }),
        );
    }
    (StatusCode::OK, Json(HealthResponse { status: "ready" }))
}

pub async fn version(State(state): State<AppState>) -> Json<VersionResponse> {
    Json(VersionResponse {
        service: state.service_name,
        version: state.version,
    })
}
