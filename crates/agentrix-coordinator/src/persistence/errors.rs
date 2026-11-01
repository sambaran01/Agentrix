use thiserror::Error;

#[derive(Debug, Error, PartialEq, Eq)]
pub enum PersistenceError {
    #[error("database operation failed")]
    Database,
    #[error("database migration failed")]
    Migration,
    #[error("workflow run was not found")]
    NotFound,
    #[error("step identifier is duplicated")]
    DuplicateStepId,
    #[error("step name is duplicated within this workflow")]
    DuplicateStepName,
    #[error("workflow or step name is invalid")]
    InvalidName,
    #[error("step handler identifier is invalid or unavailable")]
    InvalidHandler,
    #[error("current step lease is no longer valid")]
    LeaseLost,
    #[error("worker registration is no longer valid for remote execution")]
    WorkerRegistrationLost,
    #[error("worker result submission conflicts with an accepted result")]
    RemoteResultConflict,
    #[error("diagnostic event conflicts with previously accepted evidence")]
    DiagnosticConflict,
    #[error("diagnostic event is invalid or does not match the registered attempt")]
    InvalidDiagnostic,
    #[error("remote execution is not enabled for this handler")]
    RemoteExecutionNotAllowed,
    #[error("executable workflows require at least one step")]
    EmptyExecutableWorkflow,
    #[error("workflow execution is not available")]
    ExecutionUnavailable,
    #[error("lease duration is outside the supported range")]
    InvalidLeaseDuration,
    #[error("workflow payload exceeds the configured limit")]
    PayloadTooLarge,
    #[error("workflow JSON exceeds the maximum nesting depth")]
    JsonTooDeep,
    #[error("workflow has too many steps")]
    TooManySteps,
    #[error("requested state transition is invalid")]
    InvalidTransition,
    #[error("state version conflict")]
    VersionConflict,
    #[error("pagination parameters are invalid")]
    InvalidPagination,
    #[error("error code must be a safe lowercase identifier")]
    InvalidErrorCode,
    #[error("retry policy is invalid or exceeds supported bounds")]
    InvalidRetryPolicy,
    #[error("external operation was not found")]
    ExternalOperationNotFound,
    #[error("external operation state conflicts with the requested update")]
    ExternalOperationConflict,
    #[error("approval request was not found")]
    ApprovalNotFound,
    #[error("approval request conflicts with the current state or binding")]
    ApprovalConflict,
    #[error("local operator authority is already configured")]
    OperatorAuthorityExists,
    #[error("local operator authority is not configured")]
    OperatorAuthorityMissing,
    #[error("policy data is invalid or unsupported")]
    InvalidPolicy,
    #[error("typed workflow data bindings are invalid or unavailable")]
    InvalidDataflow,
    #[error("workflow recording is incomplete or not eligible for strict replay")]
    ReplayNotEligible,
    #[error("persisted state contains an unsupported status")]
    CorruptState,
}

impl From<sqlx::Error> for PersistenceError {
    fn from(error: sqlx::Error) -> Self {
        if let sqlx::Error::Database(database_error) = &error
            && database_error.code().as_deref() == Some("23505")
        {
            return match database_error.constraint() {
                Some("workflow_steps_pkey") => Self::DuplicateStepId,
                Some("workflow_steps_unique_name") => Self::DuplicateStepName,
                Some("workflow_diagnostic_span_attempt_sequence_unique") => {
                    Self::DiagnosticConflict
                }
                Some("workflow_approvals_decision_id_unique")
                | Some("workflow_approvals_active_binding_unique") => Self::ApprovalConflict,
                _ => Self::Database,
            };
        }
        Self::Database
    }
}
