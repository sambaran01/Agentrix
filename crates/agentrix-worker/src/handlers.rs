use std::{collections::HashMap, future::Future, pin::Pin, sync::Arc, time::Duration};

use agentrix_core::retry::ExecutionErrorCategory;
use serde::Deserialize;
use serde_json::Value;

type HandlerFuture = Pin<Box<dyn Future<Output = Result<Value, RemoteHandlerError>> + Send>>;
type Handler = dyn Fn(Value) -> HandlerFuture + Send + Sync;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct DelayInput {
    duration_ms: u64,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RemoteHandlerError {
    pub code: &'static str,
    pub category: ExecutionErrorCategory,
}

#[derive(Clone, Default)]
pub struct WorkerHandlerRegistry {
    handlers: HashMap<String, Arc<Handler>>,
}

impl WorkerHandlerRegistry {
    pub fn reference() -> Self {
        let mut registry = Self::default();
        registry
            .register("json.identity", |input| async move { Ok(input) })
            .expect("reference handler identifier is valid");
        registry
            .register("test.delay", |value| async move {
                let input = serde_json::from_value::<DelayInput>(value).map_err(|_| {
                    RemoteHandlerError {
                        code: "invalid_input",
                        category: ExecutionErrorCategory::Validation,
                    }
                })?;
                if input.duration_ms > 30_000 {
                    return Err(RemoteHandlerError {
                        code: "invalid_input",
                        category: ExecutionErrorCategory::Validation,
                    });
                }
                tokio::time::sleep(Duration::from_millis(input.duration_ms)).await;
                Ok(serde_json::json!({"waited_ms": input.duration_ms}))
            })
            .expect("test handler identifier is valid");
        registry
    }

    pub fn register<F, Fut>(&mut self, identifier: &str, handler: F) -> Result<(), &'static str>
    where
        F: Fn(Value) -> Fut + Send + Sync + 'static,
        Fut: Future<Output = Result<Value, RemoteHandlerError>> + Send + 'static,
    {
        if identifier.is_empty()
            || identifier.len() > 64
            || !identifier.bytes().all(|byte| {
                byte.is_ascii_lowercase() || byte.is_ascii_digit() || b"._-".contains(&byte)
            })
        {
            return Err("invalid handler identifier");
        }
        if self.handlers.contains_key(identifier) {
            return Err("duplicate handler identifier");
        }
        self.handlers.insert(
            identifier.to_owned(),
            Arc::new(move |input| Box::pin(handler(input))),
        );
        Ok(())
    }

    pub fn identifiers(&self) -> Vec<String> {
        let mut identifiers = self.handlers.keys().cloned().collect::<Vec<_>>();
        identifiers.sort_unstable();
        identifiers
    }

    pub async fn execute(
        &self,
        identifier: &str,
        input: Value,
    ) -> Result<Value, RemoteHandlerError> {
        let handler = self.handlers.get(identifier).ok_or(RemoteHandlerError {
            code: "handler_not_found",
            category: ExecutionErrorCategory::Permanent,
        })?;
        handler(input).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[tokio::test]
    async fn reference_registry_executes_identity_and_rejects_unknown_handlers() {
        let registry = WorkerHandlerRegistry::reference();
        assert_eq!(registry.identifiers(), ["json.identity", "test.delay"]);
        assert_eq!(
            registry
                .execute("json.identity", json!({"n": 4}))
                .await
                .unwrap(),
            json!({"n": 4})
        );
        assert_eq!(
            registry
                .execute("test.unknown", Value::Null)
                .await
                .unwrap_err()
                .code,
            "handler_not_found"
        );
        assert_eq!(
            registry
                .execute("test.delay", json!({"duration_ms": 30_001}))
                .await
                .unwrap_err()
                .code,
            "invalid_input"
        );
    }

    #[test]
    fn handler_registration_validates_and_rejects_duplicates() {
        let mut registry = WorkerHandlerRegistry::default();
        assert!(
            registry
                .register("../unsafe", |_| async { Ok(Value::Null) })
                .is_err()
        );
        registry
            .register("test.identity", |value| async move { Ok(value) })
            .unwrap();
        assert!(
            registry
                .register("test.identity", |value| async move { Ok(value) })
                .is_err()
        );
    }
}
