use axum::{
    Json,
    http::{HeaderValue, StatusCode, header},
    response::IntoResponse,
};
use serde::Serialize;
use thiserror::Error;
use tracing::error;

use crate::persistence::PersistenceError;
use crate::worker_registry::WorkerRegistryError;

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
    #[error("browser origin is not permitted")]
    LocalOriginNotAllowed,
    #[error("persistence error")]
    Persistence(PersistenceError),
    #[error("worker registry operation failed")]
    WorkerRegistry(WorkerRegistryError),
    #[error("worker control plane is disabled")]
    WorkerControlDisabled,
    #[error("remote execution is disabled")]
    WorkerExecutionDisabled,
    #[error("operator credential is invalid")]
    OperatorUnauthorized,
    #[error("local operator authority is not configured")]
    OperatorAuthorityUnconfigured,
    #[error("provider credential storage is unavailable")]
    CredentialStoreUnavailable,
    #[error("credential access is not authorized for this worker attempt")]
    CredentialAccessDenied,
    #[error("local provider session could not be created")]
    ProviderSessionUnavailable,
    #[error("provider session CSRF validation failed")]
    SessionCsrfRequired,
}

impl ApiError {
    pub const fn internal() -> Self {
        Self::Internal
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> axum::response::Response {
        let unauthorized = matches!(&self, Self::OperatorUnauthorized);
        let (status, code, message) = match self {
            Self::LocalOriginNotAllowed => (
                StatusCode::FORBIDDEN,
                "origin_not_allowed",
                "A permitted local browser origin is required.",
            ),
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
            Self::WorkerRegistry(error) => worker_registry_response(error),
            Self::WorkerControlDisabled => (
                StatusCode::NOT_FOUND,
                "not_found",
                "The requested resource was not found.",
            ),
            Self::WorkerExecutionDisabled => (
                StatusCode::NOT_FOUND,
                "not_found",
                "The requested resource was not found.",
            ),
            Self::OperatorUnauthorized => (
                StatusCode::UNAUTHORIZED,
                "operator_unauthorized",
                "A valid local operator credential is required.",
            ),
            Self::OperatorAuthorityUnconfigured => (
                StatusCode::SERVICE_UNAVAILABLE,
                "operator_authority_unavailable",
                "Local operator authority is not configured.",
            ),
            Self::CredentialStoreUnavailable => (
                StatusCode::SERVICE_UNAVAILABLE,
                "credential_store_unavailable",
                "Encrypted provider credential storage is unavailable or not configured.",
            ),
            Self::CredentialAccessDenied => (
                StatusCode::FORBIDDEN,
                "credential_access_denied",
                "Credential access is not authorized for this worker attempt.",
            ),
            Self::ProviderSessionUnavailable => (
                StatusCode::SERVICE_UNAVAILABLE,
                "provider_session_unavailable",
                "A local provider session could not be created.",
            ),
            Self::SessionCsrfRequired => (
                StatusCode::FORBIDDEN,
                "csrf_required",
                "A valid local session CSRF token is required.",
            ),
        };

        let mut response = (
            status,
            Json(ErrorEnvelope {
                error: ErrorDetail { code, message },
            }),
        )
            .into_response();
        response
            .headers_mut()
            .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
        if unauthorized {
            response
                .headers_mut()
                .insert(header::WWW_AUTHENTICATE, HeaderValue::from_static("Bearer"));
        }
        response
    }
}

fn worker_registry_response(
    error: WorkerRegistryError,
) -> (StatusCode, &'static str, &'static str) {
    match error {
        WorkerRegistryError::NotFound => (
            StatusCode::NOT_FOUND,
            "worker_not_found",
            "The requested worker was not found.",
        ),
        WorkerRegistryError::RegistrationConflict => (
            StatusCode::CONFLICT,
            "worker_registration_conflict",
            "The worker identity is already held by another live registration.",
        ),
        WorkerRegistryError::RegistrationPayloadConflict => (
            StatusCode::CONFLICT,
            "worker_registration_payload_conflict",
            "A process generation cannot change its registration payload.",
        ),
        WorkerRegistryError::StaleGeneration => (
            StatusCode::CONFLICT,
            "worker_generation_stale",
            "The worker registration generation is stale or expired.",
        ),
        WorkerRegistryError::StaleSequence => (
            StatusCode::CONFLICT,
            "heartbeat_sequence_stale",
            "The heartbeat sequence is stale or conflicts with an earlier request.",
        ),
        WorkerRegistryError::InvalidRequest
        | WorkerRegistryError::InvalidPagination
        | WorkerRegistryError::InvalidTransition => (
            StatusCode::BAD_REQUEST,
            "invalid_worker_request",
            "The worker request is invalid.",
        ),
        WorkerRegistryError::MetadataTooLarge => (
            StatusCode::PAYLOAD_TOO_LARGE,
            "worker_metadata_too_large",
            "Worker metadata exceeds the configured limit.",
        ),
        WorkerRegistryError::GenerationExhausted | WorkerRegistryError::CorruptState => {
            error!(
                error_code = "worker_registry_state_error",
                "worker registry state is invalid"
            );
            (
                StatusCode::INTERNAL_SERVER_ERROR,
                "internal_error",
                "An internal coordinator error occurred.",
            )
        }
        WorkerRegistryError::Database => {
            error!(
                error_code = "worker_registry_unavailable",
                "worker registry database operation failed"
            );
            (
                StatusCode::SERVICE_UNAVAILABLE,
                "persistence_unavailable",
                "Persistent storage is unavailable.",
            )
        }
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
        | PersistenceError::InvalidDiagnostic
        | PersistenceError::InvalidHandler
        | PersistenceError::EmptyExecutableWorkflow
        | PersistenceError::InvalidPagination
        | PersistenceError::InvalidLeaseDuration
        | PersistenceError::InvalidErrorCode
        | PersistenceError::InvalidRetryPolicy
        | PersistenceError::InvalidPolicy
        | PersistenceError::InvalidDataflow
        | PersistenceError::JsonTooDeep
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
        PersistenceError::WorkerRegistrationLost => (
            StatusCode::CONFLICT,
            "worker_generation_stale",
            "The worker registration is stale or expired.",
        ),
        PersistenceError::RemoteResultConflict => (
            StatusCode::CONFLICT,
            "worker_result_conflict",
            "A different result has already been accepted for this attempt.",
        ),
        PersistenceError::DiagnosticConflict => (
            StatusCode::CONFLICT,
            "diagnostic_conflict",
            "Diagnostic evidence conflicts with an earlier event.",
        ),
        PersistenceError::RemoteExecutionNotAllowed => (
            StatusCode::CONFLICT,
            "worker_execution_not_negotiated",
            "The worker or handler is not permitted to execute this task.",
        ),
        PersistenceError::VersionConflict | PersistenceError::LeaseLost => (
            StatusCode::CONFLICT,
            "version_conflict",
            "The workflow state changed; reload it and retry with the current version.",
        ),
        PersistenceError::ReplayNotEligible => (
            StatusCode::CONFLICT,
            "replay_not_eligible",
            "The completed workflow does not contain a complete, valid recording for strict replay.",
        ),
        PersistenceError::ExternalOperationNotFound => (
            StatusCode::NOT_FOUND,
            "not_found",
            "The requested external operation was not found.",
        ),
        PersistenceError::ApprovalNotFound => (
            StatusCode::NOT_FOUND,
            "approval_not_found",
            "The requested approval was not found.",
        ),
        PersistenceError::ApprovalConflict
        | PersistenceError::OperatorAuthorityExists
        | PersistenceError::OperatorAuthorityMissing => (
            StatusCode::CONFLICT,
            "approval_conflict",
            "The approval or authority state changed; reload and try again.",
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
