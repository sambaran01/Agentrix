use agentrix_core::{
    StepId,
    retry::{ExecutionErrorCategory, RetryPolicy},
};
use serde_json::json;

#[test]
fn default_policy_is_bounded_and_conservative_for_effect_safety() {
    let policy = RetryPolicy::default();
    assert_eq!(policy.max_attempts, 3);
    assert!(policy.retryable_error_categories.is_empty());
    assert_eq!(
        policy.handler_safety,
        agentrix_core::retry::HandlerRetrySafety::NonRepeatable
    );
    assert_eq!(policy.delay_after_attempt(1, StepId::new()), Some(1_000));

    let legacy_policy = json!({
        "max_attempts": 3,
        "initial_delay_ms": 1000,
        "max_delay_ms": 60000,
        "backoff_multiplier_milli": 2000,
        "jitter_percent": 0,
        "retryable_error_categories": []
    });
    assert_eq!(
        serde_json::from_value::<RetryPolicy>(legacy_policy)
            .unwrap()
            .handler_safety,
        agentrix_core::retry::HandlerRetrySafety::NonRepeatable
    );
}

#[test]
fn policy_rejects_unsafe_bounds_and_unknown_fields() {
    for value in [
        json!({
            "max_attempts": 0,
            "initial_delay_ms": 1000,
            "max_delay_ms": 1000,
            "backoff_multiplier_milli": 2000,
            "jitter_percent": 0,
            "retryable_error_categories": []
        }),
        json!({
            "max_attempts": 1000,
            "initial_delay_ms": 1000,
            "max_delay_ms": 1000,
            "backoff_multiplier_milli": 2000,
            "jitter_percent": 0,
            "retryable_error_categories": []
        }),
        json!({
            "max_attempts": 3,
            "initial_delay_ms": 1000,
            "max_delay_ms": 500,
            "backoff_multiplier_milli": 2000,
            "jitter_percent": 0,
            "retryable_error_categories": []
        }),
        json!({
            "max_attempts": 3,
            "initial_delay_ms": 1000,
            "max_delay_ms": 1000,
            "backoff_multiplier_milli": 2000,
            "jitter_percent": 0,
            "retryable_error_categories": ["unknown"]
        }),
        json!({
            "max_attempts": 3,
            "initial_delay_ms": 1000,
            "max_delay_ms": 1000,
            "backoff_multiplier_milli": 2000,
            "jitter_percent": 0,
            "retryable_error_categories": [],
            "unexpected": true
        }),
    ] {
        assert!(serde_json::from_value::<RetryPolicy>(value).is_err());
    }
}

#[test]
fn retry_delay_is_bounded_and_repeatable_for_step_and_attempt() {
    let policy = RetryPolicy {
        max_attempts: 5,
        initial_delay_ms: 100,
        max_delay_ms: 500,
        backoff_multiplier_milli: 2_000,
        jitter_percent: 25,
        retryable_error_categories: vec![ExecutionErrorCategory::Transient],
        handler_safety: agentrix_core::retry::HandlerRetrySafety::Pure,
    };
    let step_id = StepId::new();
    let first = policy.delay_after_attempt(1, step_id).unwrap();
    assert_eq!(first, policy.delay_after_attempt(1, step_id).unwrap());
    let later = policy.delay_after_attempt(4, step_id).unwrap();
    assert!((75..=125).contains(&first));
    assert!(later <= 500);
    assert_eq!(policy.delay_after_attempt(5, step_id), None);
    assert!(policy.delay_after_attempt(0, step_id).is_none());
}

#[test]
fn error_categories_have_stable_json_names() {
    assert_eq!(
        serde_json::to_string(&ExecutionErrorCategory::RateLimited).unwrap(),
        "\"RATE_LIMITED\""
    );
    assert_eq!(
        serde_json::from_str::<ExecutionErrorCategory>("\"TRANSIENT\"").unwrap(),
        ExecutionErrorCategory::Transient
    );
    assert!(serde_json::from_str::<ExecutionErrorCategory>("\"OTHER\"").is_err());
}
