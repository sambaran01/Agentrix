use agentrix_coordinator::execution::handlers::{HandlerError, StepHandlerRegistry};
use agentrix_core::retry::{AttemptOutcomeCategory, HandlerRetrySafety};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct AddInput {
    left: i64,
    right: i64,
}

#[derive(Debug, Serialize, PartialEq)]
struct AddOutput {
    sum: i64,
}

#[tokio::test]
async fn registry_runs_registered_typed_handler() {
    let mut registry = StepHandlerRegistry::new();
    registry
        .register("math.add", |input: AddInput| async move {
            Ok::<_, HandlerError>(AddOutput {
                sum: input.left + input.right,
            })
        })
        .unwrap();

    let output = registry
        .execute("math.add", json!({"left": 2, "right": 3}))
        .await
        .unwrap();
    assert_eq!(output, json!({"sum": 5}));
}

#[test]
fn registry_rejects_duplicate_and_invalid_handler_identifiers() {
    let mut registry = StepHandlerRegistry::new();
    registry
        .register("math.add", |_: Value| async {
            Ok::<_, HandlerError>(json!({}))
        })
        .unwrap();

    assert!(
        registry
            .register("math.add", |_: Value| async {
                Ok::<_, HandlerError>(json!({}))
            })
            .is_err()
    );
    assert!(
        registry
            .register("../unsafe", |_: Value| async {
                Ok::<_, HandlerError>(json!({}))
            })
            .is_err()
    );
}

#[test]
fn legacy_registration_defaults_to_nonrepeatable_safety() {
    let mut registry = StepHandlerRegistry::new();
    registry
        .register("math.add", |_: Value| async {
            Ok::<_, HandlerError>(json!({}))
        })
        .unwrap();
    assert_eq!(
        registry.retry_safety("math.add"),
        Some(HandlerRetrySafety::NonRepeatable)
    );
    assert!(registry.remote_pure_identifiers().is_empty());
}

#[test]
fn remote_execution_requires_explicit_handler_declaration() {
    let mut registry = StepHandlerRegistry::new();
    registry
        .register_remote_pure_with_safety(
            "json.identity",
            HandlerRetrySafety::NonRepeatable,
            |value: Value| async move { Ok::<_, HandlerError>(value) },
        )
        .unwrap();
    assert_eq!(registry.remote_pure_identifiers(), vec!["json.identity"]);
}

#[test]
fn generic_handler_errors_are_ambiguous_but_pre_handler_validation_is_known_safe() {
    assert_eq!(
        HandlerError::new("handler_failed").outcome(),
        AttemptOutcomeCategory::Ambiguous
    );
    assert_eq!(
        HandlerError::new("invalid_input").outcome(),
        AttemptOutcomeCategory::KnownNoEffect
    );
    assert_eq!(
        HandlerError::new("invalid_output").outcome(),
        AttemptOutcomeCategory::Ambiguous
    );
}

#[tokio::test]
async fn registry_rejects_missing_handler_and_invalid_typed_input_without_echoing_values() {
    let mut registry = StepHandlerRegistry::new();
    registry
        .register("math.add", |input: AddInput| async move {
            Ok::<_, HandlerError>(AddOutput {
                sum: input.left + input.right,
            })
        })
        .unwrap();

    assert_eq!(
        registry
            .execute("missing", json!({}))
            .await
            .unwrap_err()
            .code(),
        "handler_not_found"
    );
    let invalid = registry
        .execute("math.add", json!({"left": "secret", "right": 3}))
        .await
        .unwrap_err();
    assert_eq!(invalid.code(), "invalid_input");
    assert!(!invalid.to_string().contains("secret"));
}
