use axum::{Json, http::StatusCode, response::IntoResponse};
use serde::Serialize;
use thiserror::Error;
use tracing::error;

use crate::persistence::PersistenceError;

#[derive(Debug, Error)]
pub enum ApiError {
    #[error("route not found")]
    NotFound,
    #[error("HTTP method not allowed")]
    MethodNotAllowed,
    #[error("internal coordinator error")]
    Internal,
    #[error("invalid request")]
    BadRequest,
    #[error("persistence error")]
    Persistence(PersistenceError),
}

impl ApiError {
    pub const fn internal() -> Self {
        Self::Internal
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> axum::response::Response {
        let (status, code, message) = match self {
            Self::NotFound => (
                StatusCode::NOT_FOUND,
                "not_found",
                "The requested resource was not found.",
            ),
            Self::MethodNotAllowed => (
                StatusCode::METHOD_NOT_ALLOWED,
                "method_not_allowed",
                "The HTTP method is not allowed for this resource.",
            ),
            Self::Internal => {
                error!(error_code = "internal_error", "internal coordinator error");
                (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    "internal_error",
                    "An internal coordinator error occurred.",
                )
            }
            Self::BadRequest => (
                StatusCode::BAD_REQUEST,
                "invalid_request",
                "The request is invalid.",
            ),
            Self::Persistence(error) => persistence_response(error),
        };

        (
            status,
            Json(ErrorEnvelope {
                error: ErrorDetail { code, message },
            }),
        )
            .into_response()
    }
}

fn persistence_response(error: PersistenceError) -> (StatusCode, &'static str, &'static str) {
    match error {
        PersistenceError::NotFound => (
            StatusCode::NOT_FOUND,
            "not_found",
            "The requested resource was not found.",
        ),
        PersistenceError::DuplicateStepId | PersistenceError::DuplicateStepName => (
            StatusCode::BAD_REQUEST,
            "invalid_workflow",
            "The workflow definition contains duplicate step identifiers or names.",
        ),
        PersistenceError::InvalidName
        | PersistenceError::InvalidHandler
        | PersistenceError::EmptyExecutableWorkflow
        | PersistenceError::InvalidPagination
        | PersistenceError::InvalidLeaseDuration
        | PersistenceError::InvalidErrorCode
        | PersistenceError::InvalidRetryPolicy
        | PersistenceError::InvalidTransition => (
            StatusCode::BAD_REQUEST,
            "invalid_workflow",
            "The requested workflow data or transition is invalid.",
        ),
        PersistenceError::PayloadTooLarge => (
            StatusCode::PAYLOAD_TOO_LARGE,
            "payload_too_large",
            "The request payload exceeds the supported size.",
        ),
        PersistenceError::TooManySteps => (
            StatusCode::BAD_REQUEST,
            "too_many_steps",
            "The workflow contains more steps than supported.",
        ),
        PersistenceError::VersionConflict | PersistenceError::LeaseLost => (
            StatusCode::CONFLICT,
            "version_conflict",
            "The workflow state changed; reload it and retry with the current version.",
        ),
        PersistenceError::ExternalOperationNotFound => (
            StatusCode::NOT_FOUND,
            "not_found",
            "The requested external operation was not found.",
        ),
        PersistenceError::ExternalOperationConflict => (
            StatusCode::CONFLICT,
            "external_operation_conflict",
            "The external operation has changed; reload it before resolving it.",
        ),
        PersistenceError::Database
        | PersistenceError::Migration
        | PersistenceError::ExecutionUnavailable => {
            error!(
                error_code = "persistence_unavailable",
                "persistence operation failed"
            );
            (
                StatusCode::SERVICE_UNAVAILABLE,
                "persistence_unavailable",
                "Persistent storage is unavailable.",
            )
        }
        PersistenceError::CorruptState => {
            error!(
                error_code = "corrupt_persisted_state",
                "persisted state is invalid"
            );
            (
                StatusCode::INTERNAL_SERVER_ERROR,
                "internal_error",
                "An internal coordinator error occurred.",
            )
        }
    }
}

#[derive(Serialize)]
struct ErrorEnvelope {
    error: ErrorDetail,
}

#[derive(Serialize)]
struct ErrorDetail {
    code: &'static str,
    message: &'static str,
}

pub async fn not_found() -> ApiError {
    ApiError::NotFound
}

pub async fn method_not_allowed() -> ApiError {
    ApiError::MethodNotAllowed
}
