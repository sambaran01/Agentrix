use std::{
    collections::HashMap,
    future::Future,
    pin::Pin,
    sync::{Arc, RwLock},
};

use serde::{Serialize, de::DeserializeOwned};
use serde_json::Value;
use thiserror::Error;

type HandlerFuture = Pin<Box<dyn Future<Output = Result<Value, HandlerError>> + Send + 'static>>;
type ErasedHandler = dyn Fn(Value) -> HandlerFuture + Send + Sync;

#[derive(Clone, Debug, Error, PartialEq, Eq)]
#[error("step handler failed ({code})")]
pub struct HandlerError {
    code: String,
}

impl HandlerError {
    pub fn new(code: impl AsRef<str>) -> Self {
        let code = match code.as_ref() {
            "invalid_input" => "invalid_input",
            "invalid_output" => "invalid_output",
            "handler_not_found" => "handler_not_found",
            "handler_timeout" => "handler_timeout",
            "handler_panicked" => "handler_panicked",
            _ => "handler_failed",
        };
        Self {
            code: code.to_owned(),
        }
    }

    pub fn code(&self) -> &str {
        &self.code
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
    handlers: Arc<RwLock<HashMap<String, Arc<ErasedHandler>>>>,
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

        let handler = Arc::new(handler);
        let erased: Arc<ErasedHandler> = Arc::new(move |value| {
            let handler = Arc::clone(&handler);
            Box::pin(async move {
                let input = serde_json::from_value::<I>(value)
                    .map_err(|_| HandlerError::new("invalid_input"))?;
                let output = handler(input).await?;
                serde_json::to_value(output).map_err(|_| HandlerError::new("invalid_output"))
            })
        });

        let mut handlers = self
            .handlers
            .write()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        if handlers.contains_key(identifier) {
            return Err(HandlerRegistryError::DuplicateIdentifier);
        }
        handlers.insert(identifier.to_owned(), erased);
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

    pub async fn execute(&self, identifier: &str, input: Value) -> Result<Value, HandlerError> {
        let handler = self
            .handlers
            .read()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .get(identifier)
            .cloned()
            .ok_or_else(|| HandlerError::new("handler_not_found"))?;
        handler(input).await
    }
}

pub fn reference_handlers() -> Result<StepHandlerRegistry, HandlerRegistryError> {
    let mut handlers = StepHandlerRegistry::new();
    handlers.register("json.identity", |input: Value| async move { Ok(input) })?;
    Ok(handlers)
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
