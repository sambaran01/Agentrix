use std::{
    collections::HashMap,
    future::Future,
    pin::Pin,
    sync::{Arc, RwLock},
};

use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{
        AttemptOutcomeCategory, ExecutionErrorCategory, ExternalOperationStatus, HandlerRetrySafety,
    },
};
use serde::{Serialize, de::DeserializeOwned};
use serde_json::Value;
use thiserror::Error;

use crate::persistence::{
    ClaimedStep, ExternalOperationRecord, PersistenceError, WorkflowRepository,
};

type HandlerFuture = Pin<Box<dyn Future<Output = Result<Value, HandlerError>> + Send + 'static>>;
type ErasedHandler = dyn Fn(Value, Option<ExecutionContext>) -> HandlerFuture + Send + Sync;
type ReconcileFuture =
    Pin<Box<dyn Future<Output = Result<ReconciliationResult, HandlerError>> + Send + 'static>>;
type ErasedReconciler = dyn Fn(ExecutionContext) -> ReconcileFuture + Send + Sync;

#[derive(Clone)]
struct RegisteredHandler {
    handler: Arc<ErasedHandler>,
    safety: HandlerRetrySafety,
    remote_execution_safe: bool,
}

#[derive(Clone, Debug, Error, PartialEq, Eq)]
#[error("step handler failed ({code})")]
pub struct HandlerError {
    code: String,
    category: ExecutionErrorCategory,
    outcome: AttemptOutcomeCategory,
}

impl HandlerError {
    pub fn new(code: impl AsRef<str>) -> Self {
        let code = match code.as_ref() {
            "invalid_input" => "invalid_input",
            "invalid_output" => "invalid_output",
            "handler_not_found" => "handler_not_found",
            "handler_timeout" => "handler_timeout",
            "invalid_context" => "invalid_context",
            "handler_panicked" => "handler_panicked",
            _ => "handler_failed",
        };
        let outcome = match code {
            "invalid_input" | "handler_not_found" | "invalid_context" => {
                AttemptOutcomeCategory::KnownNoEffect
            }
            _ => AttemptOutcomeCategory::Ambiguous,
        };
        Self {
            code: code.to_owned(),
            category: ExecutionErrorCategory::Permanent,
            outcome,
        }
    }

    pub fn classified(
        code: impl AsRef<str>,
        category: ExecutionErrorCategory,
        outcome: AttemptOutcomeCategory,
    ) -> Self {
        let mut error = Self::new(code);
        error.category = category;
        error.outcome = outcome;
        error
    }

    pub fn code(&self) -> &str {
        &self.code
    }

    pub const fn category(&self) -> ExecutionErrorCategory {
        self.category
    }

    pub const fn outcome(&self) -> AttemptOutcomeCategory {
        self.outcome
    }
}

#[derive(Debug, Error, PartialEq, Eq)]
pub enum HandlerRegistryError {
    #[error("handler identifier is invalid")]
    InvalidIdentifier,
    #[error("handler identifier is already registered")]
    DuplicateIdentifier,
}

#[derive(Clone, Default)]
pub struct StepHandlerRegistry {
    handlers: Arc<RwLock<HashMap<String, RegisteredHandler>>>,
    reconcilers: Arc<RwLock<HashMap<String, Arc<ErasedReconciler>>>>,
}

#[derive(Clone, Debug, PartialEq)]
pub enum ReconciliationResult {
    ConfirmedApplied { result: Value, evidence: Value },
    ConfirmedNotApplied { evidence: Value },
    Unknown { evidence: Value },
}

#[derive(Clone)]
pub struct ExecutionContext {
    claim: ClaimedStep,
    repository: WorkflowRepository,
}

impl ExecutionContext {
    pub(crate) fn new(claim: ClaimedStep, repository: WorkflowRepository) -> Self {
        Self { claim, repository }
    }

    pub fn workflow_id(&self) -> RunId {
        self.claim.workflow_run_id
    }
    pub fn step_id(&self) -> StepId {
        self.claim.step_id
    }
    pub fn attempt_id(&self) -> uuid::Uuid {
        self.claim.attempt_id
    }
    pub fn attempt_number(&self) -> i64 {
        self.claim.attempt_number
    }
    pub fn worker_id(&self) -> WorkerId {
        self.claim.worker_id
    }
    pub fn fencing_token(&self) -> i64 {
        self.claim.fencing_token
    }
    pub fn operation_key(&self) -> uuid::Uuid {
        self.claim.operation_key
    }

    pub async fn declare_external_operation(
        &self,
    ) -> Result<ExternalOperationRecord, PersistenceError> {
        self.repository
            .declare_external_operation(&self.claim)
            .await
    }

    pub async fn record_external_outcome(
        &self,
        status: ExternalOperationStatus,
        result: Option<Value>,
        evidence: Value,
    ) -> Result<ExternalOperationRecord, PersistenceError> {
        self.repository
            .record_external_outcome(&self.claim, status, result, evidence)
            .await
    }
}

impl StepHandlerRegistry {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn register<I, O, F, Fut>(
        &mut self,
        identifier: &str,
        handler: F,
    ) -> Result<(), HandlerRegistryError>
    where
        I: DeserializeOwned + Send + 'static,
        O: Serialize + Send + 'static,
        F: Fn(I) -> Fut + Send + Sync + 'static,
        Fut: Future<Output = Result<O, HandlerError>> + Send + 'static,
    {
        if !valid_identifier(identifier) {
            return Err(HandlerRegistryError::InvalidIdentifier);
        }

        self.register_with_safety(identifier, HandlerRetrySafety::NonRepeatable, handler)
    }

    pub fn register_with_safety<I, O, F, Fut>(
        &mut self,
        identifier: &str,
        safety: HandlerRetrySafety,
        handler: F,
    ) -> Result<(), HandlerRegistryError>
    where
        I: DeserializeOwned + Send + 'static,
        O: Serialize + Send + 'static,
        F: Fn(I) -> Fut + Send + Sync + 'static,
        Fut: Future<Output = Result<O, HandlerError>> + Send + 'static,
    {
        let handler = Arc::new(handler);
        self.register_inner(identifier, safety, false, move |value, _context| {
            let handler = Arc::clone(&handler);
            Box::pin(async move {
                let input = serde_json::from_value::<I>(value)
                    .map_err(|_| HandlerError::new("invalid_input"))?;
                let output = handler(input).await?;
                serde_json::to_value(output).map_err(|_| HandlerError::new("invalid_output"))
            })
        })
    }

    pub fn register_remote_pure_with_safety<I, O, F, Fut>(
        &mut self,
        identifier: &str,
        safety: HandlerRetrySafety,
        handler: F,
    ) -> Result<(), HandlerRegistryError>
    where
        I: DeserializeOwned + Send + 'static,
        O: Serialize + Send + 'static,
        F: Fn(I) -> Fut + Send + Sync + 'static,
        Fut: Future<Output = Result<O, HandlerError>> + Send + 'static,
    {
        let handler = Arc::new(handler);
        self.register_inner(identifier, safety, true, move |value, _context| {
            let handler = Arc::clone(&handler);
            Box::pin(async move {
                let input = serde_json::from_value::<I>(value)
                    .map_err(|_| HandlerError::new("invalid_input"))?;
                let output = handler(input).await?;
                serde_json::to_value(output).map_err(|_| HandlerError::new("invalid_output"))
            })
        })
    }

    pub fn register_with_context<I, O, F, Fut>(
        &mut self,
        identifier: &str,
        safety: HandlerRetrySafety,
        handler: F,
    ) -> Result<(), HandlerRegistryError>
    where
        I: DeserializeOwned + Send + 'static,
        O: Serialize + Send + 'static,
        F: Fn(I, ExecutionContext) -> Fut + Send + Sync + 'static,
        Fut: Future<Output = Result<O, HandlerError>> + Send + 'static,
    {
        let handler = Arc::new(handler);
        self.register_inner(identifier, safety, false, move |value, context| {
            let handler = Arc::clone(&handler);
            Box::pin(async move {
                let input = serde_json::from_value::<I>(value)
                    .map_err(|_| HandlerError::new("invalid_input"))?;
                let context = context.ok_or_else(|| HandlerError::new("invalid_context"))?;
                let output = handler(input, context).await?;
                serde_json::to_value(output).map_err(|_| HandlerError::new("invalid_output"))
            })
        })
    }

    pub fn register_reconciliable<I, O, F, Fut, R, ReconcileFut>(
        &mut self,
        identifier: &str,
        handler: F,
        reconciler: R,
    ) -> Result<(), HandlerRegistryError>
    where
        I: DeserializeOwned + Send + 'static,
        O: Serialize + Send + 'static,
        F: Fn(I, ExecutionContext) -> Fut + Send + Sync + 'static,
        Fut: Future<Output = Result<O, HandlerError>> + Send + 'static,
        R: Fn(ExecutionContext) -> ReconcileFut + Send + Sync + 'static,
        ReconcileFut: Future<Output = Result<ReconciliationResult, HandlerError>> + Send + 'static,
    {
        self.register_with_context(identifier, HandlerRetrySafety::Reconciliable, handler)?;
        let reconciler = Arc::new(reconciler);
        let erased: Arc<ErasedReconciler> = Arc::new(move |context| {
            let reconciler = Arc::clone(&reconciler);
            Box::pin(async move { reconciler(context).await })
        });
        self.reconcilers
            .write()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .insert(identifier.to_owned(), erased);
        Ok(())
    }

    fn register_inner<F>(
        &mut self,
        identifier: &str,
        safety: HandlerRetrySafety,
        remote_execution_safe: bool,
        erased: F,
    ) -> Result<(), HandlerRegistryError>
    where
        F: Fn(Value, Option<ExecutionContext>) -> HandlerFuture + Send + Sync + 'static,
    {
        if !valid_identifier(identifier) {
            return Err(HandlerRegistryError::InvalidIdentifier);
        }
        let erased: Arc<ErasedHandler> = Arc::new(erased);

        let mut handlers = self
            .handlers
            .write()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        if handlers.contains_key(identifier) {
            return Err(HandlerRegistryError::DuplicateIdentifier);
        }
        handlers.insert(
            identifier.to_owned(),
            RegisteredHandler {
                handler: erased,
                safety,
                remote_execution_safe,
            },
        );
        Ok(())
    }

    pub fn contains(&self, identifier: &str) -> bool {
        self.handlers
            .read()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .contains_key(identifier)
    }

    pub fn identifiers(&self) -> Vec<String> {
        let mut identifiers: Vec<_> = self
            .handlers
            .read()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .keys()
            .cloned()
            .collect();
        identifiers.sort();
        identifiers
    }

    pub fn remote_pure_identifiers(&self) -> Vec<String> {
        let mut identifiers: Vec<_> = self
            .handlers
            .read()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .iter()
            .filter_map(|(identifier, registered)| {
                registered
                    .remote_execution_safe
                    .then_some(identifier.clone())
            })
            .collect();
        identifiers.sort();
        identifiers
    }

    pub fn retry_safety(&self, identifier: &str) -> Option<HandlerRetrySafety> {
        self.handlers
            .read()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .get(identifier)
            .map(|registered| registered.safety)
    }

    pub async fn execute(&self, identifier: &str, input: Value) -> Result<Value, HandlerError> {
        self.execute_inner(identifier, input, None).await
    }

    pub async fn execute_with_context(
        &self,
        identifier: &str,
        input: Value,
        context: ExecutionContext,
    ) -> Result<Value, HandlerError> {
        self.execute_inner(identifier, input, Some(context)).await
    }

    pub async fn reconcile(
        &self,
        identifier: &str,
        context: ExecutionContext,
    ) -> Result<Option<ReconciliationResult>, HandlerError> {
        let reconciler = self
            .reconcilers
            .read()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .get(identifier)
            .cloned();
        match reconciler {
            Some(reconciler) => reconciler(context).await.map(Some),
            None => Ok(None),
        }
    }

    async fn execute_inner(
        &self,
        identifier: &str,
        input: Value,
        context: Option<ExecutionContext>,
    ) -> Result<Value, HandlerError> {
        let handler = self
            .handlers
            .read()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .get(identifier)
            .cloned()
            .ok_or_else(|| HandlerError::new("handler_not_found"))?;
        (handler.handler)(input, context).await
    }
}

pub fn reference_handlers() -> Result<StepHandlerRegistry, HandlerRegistryError> {
    let mut handlers = StepHandlerRegistry::new();
    handlers.register_remote_pure_with_safety(
        "json.identity",
        HandlerRetrySafety::NonRepeatable,
        |input: Value| async move { Ok(input) },
    )?;
    #[cfg(feature = "test-support")]
    register_test_support_handlers(&mut handlers)?;
    Ok(handlers)
}

#[cfg(feature = "test-support")]
fn register_test_support_handlers(
    handlers: &mut StepHandlerRegistry,
) -> Result<(), HandlerRegistryError> {
    use agentrix_core::retry::{AttemptOutcomeCategory, ExecutionErrorCategory};
    use serde::Deserialize;
    use std::time::Duration;

    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct DelayInput {
        duration_ms: u64,
    }

    handlers.register_remote_pure_with_safety(
        "test.delay",
        HandlerRetrySafety::Pure,
        |input: DelayInput| async move {
            if input.duration_ms > 30_000 {
                return Err(HandlerError::new("invalid_input"));
            }
            tokio::time::sleep(Duration::from_millis(input.duration_ms)).await;
            Ok(serde_json::json!({"waited_ms": input.duration_ms}))
        },
    )?;
    handlers.register_with_context::<DelayInput, Value, _, _>(
        "test.confirmed_then_wait",
        HandlerRetrySafety::Reconciliable,
        |input: DelayInput, context: ExecutionContext| async move {
            if input.duration_ms > 30_000 {
                return Err(HandlerError::new("invalid_input"));
            }
            context
                .declare_external_operation()
                .await
                .map_err(|_| HandlerError::new("external_operation_failed"))?;
            context
                .record_external_outcome(
                    ExternalOperationStatus::ConfirmedApplied,
                    Some(serde_json::json!({"confirmed_effect": true})),
                    serde_json::json!({"source": "test_fixture"}),
                )
                .await
                .map_err(|_| HandlerError::new("external_operation_failed"))?;
            tokio::time::sleep(Duration::from_millis(input.duration_ms)).await;
            Ok(serde_json::json!({"handler_returned": true}))
        },
    )?;
    handlers.register_with_context::<Value, Value, _, _>(
        "test.ambiguous",
        HandlerRetrySafety::NonRepeatable,
        |_: Value, context: ExecutionContext| async move {
            context
                .declare_external_operation()
                .await
                .map_err(|_| HandlerError::new("external_operation_failed"))?;
            Err(HandlerError::classified(
                "external_outcome_unknown",
                ExecutionErrorCategory::Unavailable,
                AttemptOutcomeCategory::Ambiguous,
            ))
        },
    )?;
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct ProviderEffectInput {
        delay_after_commit_ms: u64,
        #[serde(default)]
        drop_ack_once: bool,
    }

    handlers.register_with_context::<ProviderEffectInput, Value, _, _>(
        "test.provider_effect_idempotent",
        HandlerRetrySafety::ProviderIdempotent,
        |input: ProviderEffectInput, context: ExecutionContext| async move {
            if input.delay_after_commit_ms > 30_000 {
                return Err(HandlerError::new("invalid_input"));
            }
            let endpoint = test_provider_endpoint()?;
            let client = reqwest::Client::builder()
                .timeout(Duration::from_secs(3))
                .build()
                .map_err(|_| HandlerError::new("invalid_context"))?;
            context
                .declare_external_operation()
                .await
                .map_err(|_| HandlerError::new("external_operation_failed"))?;
            let operation_id = context.operation_key().to_string();
            let response = client
                .post(endpoint)
                .json(&serde_json::json!({
                    "operation_id": operation_id,
                    "idempotency_key": operation_id,
                    "drop_ack_once": input.drop_ack_once,
                }))
                .send()
                .await;
            let response = match response {
                Ok(response) if response.status().is_success() => response,
                _ => {
                    let _ = context
                        .record_external_outcome(
                            ExternalOperationStatus::Unknown,
                            None,
                            serde_json::json!({"source": "benchmark_provider"}),
                        )
                        .await;
                    return Err(HandlerError::classified(
                        "external_outcome_unknown",
                        ExecutionErrorCategory::Unavailable,
                        AttemptOutcomeCategory::Ambiguous,
                    ));
                }
            };
            let provider_result: Value = response.json().await.unwrap_or(Value::Null);
            if !provider_result
                .get("effect_id")
                .is_some_and(Value::is_string)
                || !provider_result
                    .get("committed")
                    .is_some_and(Value::is_boolean)
            {
                let _ = context
                    .record_external_outcome(
                        ExternalOperationStatus::Unknown,
                        None,
                        serde_json::json!({"source": "benchmark_provider"}),
                    )
                    .await;
                return Err(HandlerError::classified(
                    "external_outcome_unknown",
                    ExecutionErrorCategory::Unavailable,
                    AttemptOutcomeCategory::Ambiguous,
                ));
            }
            context
                .record_external_outcome(
                    ExternalOperationStatus::ConfirmedApplied,
                    Some(provider_result.clone()),
                    serde_json::json!({"source": "benchmark_provider"}),
                )
                .await
                .map_err(|_| HandlerError::new("external_operation_failed"))?;
            tokio::time::sleep(Duration::from_millis(input.delay_after_commit_ms)).await;
            Ok(provider_result)
        },
    )?;
    Ok(())
}

#[cfg(feature = "test-support")]
fn test_provider_endpoint() -> Result<reqwest::Url, HandlerError> {
    let raw = std::env::var("AGENTRIX_TEST_EFFECT_PROVIDER_URL")
        .map_err(|_| HandlerError::new("invalid_context"))?;
    parse_test_provider_endpoint(&raw)
}

#[cfg(feature = "test-support")]
fn parse_test_provider_endpoint(raw: &str) -> Result<reqwest::Url, HandlerError> {
    let mut url = reqwest::Url::parse(raw).map_err(|_| HandlerError::new("invalid_context"))?;
    if url.scheme() != "http"
        || !matches!(url.host_str(), Some("localhost" | "127.0.0.1" | "::1"))
        || url.port().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || url.path() != "/"
    {
        return Err(HandlerError::new("invalid_context"));
    }
    url.set_path("/effect");
    Ok(url)
}

fn valid_identifier(identifier: &str) -> bool {
    let bytes = identifier.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= 64
        && (bytes[0].is_ascii_lowercase() || bytes[0].is_ascii_digit())
        && bytes
            .iter()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || b"._-".contains(byte))
}

#[cfg(all(test, feature = "test-support"))]
mod test_support_tests {
    use super::{parse_test_provider_endpoint, reference_handlers};

    #[test]
    fn reference_registry_includes_only_expected_test_support_handlers() {
        let handlers = reference_handlers().unwrap();
        assert!(handlers.contains("json.identity"));
        assert!(handlers.contains("test.delay"));
        assert!(handlers.contains("test.confirmed_then_wait"));
        assert!(handlers.contains("test.ambiguous"));
        assert!(handlers.contains("test.provider_effect_idempotent"));
    }

    #[test]
    fn test_provider_is_fixed_to_loopback_http_without_embedded_credentials() {
        assert_eq!(
            parse_test_provider_endpoint("http://127.0.0.1:8912/")
                .unwrap()
                .as_str(),
            "http://127.0.0.1:8912/effect"
        );
        for url in [
            "http://example.com:8912/",
            "https://127.0.0.1:8912/",
            "http://127.0.0.1/",
            "http://user:secret@127.0.0.1:8912/",
            "http://127.0.0.1:8912/other",
            "http://127.0.0.1:8912/?target=other",
        ] {
            assert!(parse_test_provider_endpoint(url).is_err(), "{url}");
        }
    }
}
