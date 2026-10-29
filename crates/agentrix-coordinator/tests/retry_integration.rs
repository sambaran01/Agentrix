mod support;

use std::{
    sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    },
    time::Duration,
};

use agentrix_coordinator::{
    execution::{
        ExecutionConfig, HandlerError, ReconciliationResult, StepHandlerRegistry, WorkerPool,
    },
    persistence::{PersistenceError, StepCreate, WorkflowCreate, WorkflowRepository},
};
use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{
        AttemptOutcomeCategory, ExecutionErrorCategory, ExternalOperationStatus,
        HandlerRetrySafety, RetryDecision, RetryPolicy,
    },
    workflow::{AttemptStatus, StepStatus, WorkflowStatus},
};
use serde_json::{Value, json};
use tokio::time::{sleep, timeout};

fn retry_policy(max_attempts: u16) -> RetryPolicy {
    RetryPolicy {
        max_attempts,
        initial_delay_ms: 50,
        max_delay_ms: 50,
        backoff_multiplier_milli: 1_000,
        jitter_percent: 0,
        retryable_error_categories: vec![ExecutionErrorCategory::Transient],
        handler_safety: HandlerRetrySafety::Pure,
    }
}

async fn create_one_step(
    database: &support::TestDatabase,
    policy: RetryPolicy,
    handler: &str,
) -> (RunId, StepId) {
    let _isolated_connection_url = database.connection_url();
    let run_id = RunId::new();
    let step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: format!("retry-{run_id}"),
            input: json!({}),
            steps: vec![StepCreate {
                id: step_id,
                name: "retry-step".to_owned(),
                handler_id: Some(handler.to_owned()),
                input: Some(json!({"request": "test"})),
                retry_policy: policy,
            }],
        })
        .await
        .unwrap();
    (run_id, step_id)
}

async fn wait_for_status(
    repository: &agentrix_coordinator::persistence::WorkflowRepository,
    run_id: RunId,
    wanted: WorkflowStatus,
) {
    timeout(Duration::from_secs(5), async {
        loop {
            if repository.get_workflow(run_id).await.unwrap().status == wanted {
                break;
            }
            sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("workflow reaches expected status");
}

#[tokio::test]
async fn transient_pure_handler_retries_with_durable_backoff_and_succeeds_on_third_attempt() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_id) = create_one_step(&database, retry_policy(3), "test.transient").await;
    let calls = Arc::new(AtomicUsize::new(0));
    let mut handlers = StepHandlerRegistry::new();
    let handler_calls = Arc::clone(&calls);
    handlers
        .register_with_safety(
            "test.transient",
            HandlerRetrySafety::Pure,
            move |_: Value| {
                let calls = Arc::clone(&handler_calls);
                async move {
                    if calls.fetch_add(1, Ordering::SeqCst) < 2 {
                        Err::<Value, _>(HandlerError::classified(
                            "handler_failed",
                            ExecutionErrorCategory::Transient,
                            AttemptOutcomeCategory::KnownNoEffect,
                        ))
                    } else {
                        Ok(json!({"attempts": 3}))
                    }
                }
            },
        )
        .unwrap();
    let workers = WorkerPool::start(
        database.repository.clone(),
        handlers,
        ExecutionConfig {
            concurrency: 1,
            poll_interval: Duration::from_millis(20),
            lease_duration: Duration::from_secs(6),
            heartbeat_interval: Duration::from_secs(1),
            handler_timeout: Duration::from_secs(2),
            shutdown_timeout: Duration::from_secs(2),
        },
    )
    .unwrap();
    wait_for_status(&database.repository, run_id, WorkflowStatus::Completed).await;
    assert!(workers.shutdown().await);

    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 3);
    assert_eq!(attempts[0].retry_decision, Some(RetryDecision::Scheduled));
    assert!(attempts[0].next_eligible_at.is_some());
    assert_eq!(attempts[1].retry_decision, Some(RetryDecision::Scheduled));
    assert_eq!(attempts[2].status, AttemptStatus::Succeeded);
    assert_eq!(calls.load(Ordering::SeqCst), 3);
    let step = database
        .repository
        .list_steps(run_id, 10, 0)
        .await
        .unwrap()
        .remove(0);
    assert_eq!(step.status, StepStatus::Completed);
    assert_eq!(step.output, Some(json!({"attempts": 3})));
    let events = database
        .repository
        .list_events(run_id, 100, None)
        .await
        .unwrap();
    assert_eq!(
        events
            .iter()
            .filter(|event| event.event_type == "step.retry_scheduled")
            .count(),
        2
    );
    database.cleanup().await;
}

#[tokio::test]
async fn pure_handler_ambiguous_error_does_not_create_external_operation() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_id) =
        create_one_step(&database, retry_policy(2), "test.pure_ambiguous").await;
    let calls = Arc::new(AtomicUsize::new(0));
    let mut handlers = StepHandlerRegistry::new();
    let handler_calls = Arc::clone(&calls);
    handlers
        .register_with_safety(
            "test.pure_ambiguous",
            HandlerRetrySafety::Pure,
            move |_: Value| {
                let calls = Arc::clone(&handler_calls);
                async move {
                    if calls.fetch_add(1, Ordering::SeqCst) == 0 {
                        Err::<Value, _>(HandlerError::classified(
                            "handler_failed",
                            ExecutionErrorCategory::Transient,
                            AttemptOutcomeCategory::Ambiguous,
                        ))
                    } else {
                        Ok(json!({"completed": true}))
                    }
                }
            },
        )
        .unwrap();
    let workers = WorkerPool::start(
        database.repository.clone(),
        handlers,
        ExecutionConfig {
            concurrency: 1,
            poll_interval: Duration::from_millis(20),
            lease_duration: Duration::from_secs(6),
            heartbeat_interval: Duration::from_secs(1),
            handler_timeout: Duration::from_secs(2),
            shutdown_timeout: Duration::from_secs(2),
        },
    )
    .unwrap();

    wait_for_status(&database.repository, run_id, WorkflowStatus::Completed).await;
    assert!(workers.shutdown().await);
    assert_eq!(calls.load(Ordering::SeqCst), 2);
    assert_eq!(
        database
            .repository
            .get_external_operation(run_id, step_id)
            .await
            .unwrap_err(),
        PersistenceError::ExternalOperationNotFound
    );
    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 2);
    assert_eq!(attempts[0].retry_decision, Some(RetryDecision::Scheduled));
    assert_eq!(attempts[1].status, AttemptStatus::Succeeded);
    database.cleanup().await;
}

#[tokio::test]
async fn reconciliation_obeys_handler_deadline_and_keeps_unknown_outcome_visible() {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        handler_safety: HandlerRetrySafety::Reconciliable,
        ..retry_policy(3)
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.slow_reconcile").await;
    let mut handlers = StepHandlerRegistry::new();
    handlers
        .register_reconciliable(
            "test.slow_reconcile",
            |_: Value, _context| async {
                Err::<Value, _>(HandlerError::classified(
                    "provider_timeout",
                    ExecutionErrorCategory::Timeout,
                    AttemptOutcomeCategory::Ambiguous,
                ))
            },
            |_context| async {
                sleep(Duration::from_secs(5)).await;
                Ok(ReconciliationResult::Unknown {
                    evidence: json!({"provider_status": "unavailable"}),
                })
            },
        )
        .unwrap();
    let workers = WorkerPool::start(
        database.repository.clone(),
        handlers,
        ExecutionConfig {
            concurrency: 1,
            poll_interval: Duration::from_millis(20),
            lease_duration: Duration::from_secs(6),
            heartbeat_interval: Duration::from_secs(1),
            handler_timeout: Duration::from_secs(2),
            shutdown_timeout: Duration::from_secs(1),
        },
    )
    .unwrap();

    let reached_attention = timeout(
        Duration::from_secs(3),
        wait_for_status(&database.repository, run_id, WorkflowStatus::NeedsAttention),
    )
    .await
    .is_ok();
    let _ = workers.shutdown().await;
    assert!(
        reached_attention,
        "reconciliation exceeded the worker deadline"
    );
    let operation = database
        .repository
        .get_external_operation(run_id, step_id)
        .await
        .unwrap();
    assert_eq!(operation.status, ExternalOperationStatus::Unknown);
    let workflow = database.repository.get_workflow(run_id).await.unwrap();
    assert_eq!(workflow.status, WorkflowStatus::NeedsAttention);
    database.cleanup().await;
}

#[tokio::test]
async fn generic_transition_cancellation_cannot_strand_active_external_work() {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        handler_safety: HandlerRetrySafety::NonRepeatable,
        ..retry_policy(2)
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.active_effect").await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(10))
        .await
        .unwrap()
        .unwrap();
    database
        .repository
        .mark_handler_invocation_started(&claim)
        .await
        .unwrap();
    database
        .repository
        .declare_external_operation(&claim)
        .await
        .unwrap();

    assert!(matches!(
        database
            .repository
            .transition_workflow(run_id, 2, WorkflowStatus::Cancelled, None, None)
            .await,
        Err(PersistenceError::InvalidTransition)
    ));
    assert!(matches!(
        database
            .repository
            .transition_step(run_id, step_id, 2, StepStatus::Cancelled, None, None)
            .await,
        Err(PersistenceError::InvalidTransition)
    ));
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Running
    );
    assert_eq!(
        database
            .repository
            .get_external_operation(run_id, step_id)
            .await
            .unwrap()
            .status,
        ExternalOperationStatus::Declared
    );

    database.repository.cancel_workflow(run_id).await.unwrap();
    assert_eq!(
        database
            .repository
            .get_external_operation(run_id, step_id)
            .await
            .unwrap()
            .status,
        ExternalOperationStatus::Unknown
    );
    assert_eq!(
        database
            .repository
            .list_attempts(run_id, step_id, 10)
            .await
            .unwrap()[0]
            .status,
        AttemptStatus::Cancelled
    );
    database.cleanup().await;
}

#[tokio::test]
async fn retry_exhaustion_is_terminal_and_does_not_create_an_extra_attempt() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_id) = create_one_step(&database, retry_policy(2), "test.always_fails").await;
    let mut handlers = StepHandlerRegistry::new();
    handlers
        .register_with_safety(
            "test.always_fails",
            HandlerRetrySafety::Pure,
            |_: Value| async {
                Err::<Value, _>(HandlerError::classified(
                    "handler_failed",
                    ExecutionErrorCategory::Transient,
                    AttemptOutcomeCategory::KnownNoEffect,
                ))
            },
        )
        .unwrap();
    let workers = WorkerPool::start(
        database.repository.clone(),
        handlers,
        ExecutionConfig {
            concurrency: 1,
            poll_interval: Duration::from_millis(20),
            lease_duration: Duration::from_secs(6),
            heartbeat_interval: Duration::from_secs(1),
            handler_timeout: Duration::from_secs(2),
            shutdown_timeout: Duration::from_secs(2),
        },
    )
    .unwrap();
    wait_for_status(&database.repository, run_id, WorkflowStatus::Failed).await;
    assert!(workers.shutdown().await);
    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 2);
    assert_eq!(attempts[0].retry_decision, Some(RetryDecision::Scheduled));
    assert_eq!(attempts[1].retry_decision, Some(RetryDecision::Exhausted));
    database.cleanup().await;
}

#[tokio::test]
async fn nonrepeatable_ambiguous_outcome_requires_versioned_resolution_and_keeps_operation_key_stable()
 {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        handler_safety: HandlerRetrySafety::NonRepeatable,
        ..RetryPolicy::default()
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.refund").await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    let operation = database
        .repository
        .declare_external_operation(&claim)
        .await
        .unwrap();
    database
        .repository
        .mark_handler_invocation_started(&claim)
        .await
        .unwrap();
    assert_eq!(operation.operation_key, claim.operation_key);
    database
        .repository
        .record_external_outcome(
            &claim,
            ExternalOperationStatus::Unknown,
            None,
            json!({"provider_status": "no response", "api_key": "test-secret", "session_token": "session-secret", "nested": {"access_token": "nested-secret", "note": "retained"}}),
        )
        .await
        .unwrap();
    assert_eq!(
        database
            .repository
            .fail_step_with_retry(
                &claim,
                AttemptStatus::TimedOut,
                "handler_timeout",
                ExecutionErrorCategory::Timeout,
                AttemptOutcomeCategory::Ambiguous,
                false,
            )
            .await
            .unwrap(),
        RetryDecision::BlockedAmbiguous
    );
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::NeedsAttention
    );
    let ambiguous = database
        .repository
        .get_external_operation(run_id, step_id)
        .await
        .unwrap();
    assert_eq!(ambiguous.status, ExternalOperationStatus::Unknown);
    assert_eq!(ambiguous.evidence["api_key"], "[REDACTED]");
    assert_eq!(ambiguous.evidence["session_token"], "[REDACTED]");
    assert_eq!(ambiguous.evidence["nested"]["access_token"], "[REDACTED]");
    assert_eq!(ambiguous.evidence["nested"]["note"], "retained");
    assert!(
        serde_json::to_value(&ambiguous)
            .unwrap()
            .get("operation_key")
            .is_none()
    );
    assert!(!format!("{ambiguous:?}").contains(&claim.operation_key.to_string()));
    assert!(
        WorkflowRepository::new(database.repository.pool().clone())
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );

    let resolved = database
        .repository
        .resolve_external_operation(
            run_id,
            step_id,
            ambiguous.version,
            ExternalOperationStatus::ConfirmedNotApplied,
            None,
            json!({"review": "provider confirmed no refund"}),
        )
        .await
        .unwrap();
    assert_eq!(resolved.status, StepStatus::RetryWait);
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Running
    );
    let retry = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(retry.operation_key, claim.operation_key);
    assert_ne!(retry.attempt_id, claim.attempt_id);
    database.cleanup().await;
}

#[tokio::test]
async fn manual_applied_resolution_completes_a_single_step_workflow_from_evidence() {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        handler_safety: HandlerRetrySafety::NonRepeatable,
        ..RetryPolicy::default()
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.refund").await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    let declared = database
        .repository
        .declare_external_operation(&claim)
        .await
        .unwrap();
    let repeated_declaration = database
        .repository
        .declare_external_operation(&claim)
        .await
        .unwrap();
    assert_eq!(declared.version, repeated_declaration.version);
    assert_eq!(
        database
            .repository
            .list_events(run_id, 100, None)
            .await
            .unwrap()
            .iter()
            .filter(|event| event.event_type == "external_operation.declared")
            .count(),
        1
    );
    database
        .repository
        .mark_handler_invocation_started(&claim)
        .await
        .unwrap();
    database
        .repository
        .record_external_outcome(
            &claim,
            ExternalOperationStatus::Unknown,
            None,
            json!({"provider_status": "request timed out"}),
        )
        .await
        .unwrap();
    database
        .repository
        .fail_step_with_retry(
            &claim,
            AttemptStatus::TimedOut,
            "handler_timeout",
            ExecutionErrorCategory::Timeout,
            AttemptOutcomeCategory::Ambiguous,
            false,
        )
        .await
        .unwrap();
    let unknown = database
        .repository
        .get_external_operation(run_id, step_id)
        .await
        .unwrap();

    let resolved = database
        .repository
        .resolve_external_operation(
            run_id,
            step_id,
            unknown.version,
            ExternalOperationStatus::ConfirmedApplied,
            Some(json!({"refund_id": "confirmed-1", "access_token": "test-secret"})),
            json!({"operator_review": "provider lookup confirmed refund"}),
        )
        .await
        .unwrap();

    assert_eq!(resolved.status, StepStatus::Completed);
    assert_eq!(
        resolved.output,
        Some(json!({"refund_id": "confirmed-1", "access_token": "[REDACTED]"}))
    );
    assert_eq!(
        database
            .repository
            .get_external_operation(run_id, step_id)
            .await
            .unwrap()
            .result,
        Some(json!({"refund_id": "confirmed-1", "access_token": "[REDACTED]"}))
    );
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Completed
    );
    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    database.cleanup().await;
}

#[tokio::test]
async fn committed_external_evidence_completes_after_worker_loss_without_reexecution() {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        handler_safety: HandlerRetrySafety::NonRepeatable,
        ..RetryPolicy::default()
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.refund").await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    database
        .repository
        .declare_external_operation(&claim)
        .await
        .unwrap();
    database
        .repository
        .record_external_outcome(
            &claim,
            ExternalOperationStatus::ConfirmedApplied,
            Some(json!({"refund_id": "r-123"})),
            json!({"provider_status": "applied"}),
        )
        .await
        .unwrap();
    sqlx::query("UPDATE workflow_steps SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(step_id.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();

    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Completed
    );
    let step = database
        .repository
        .list_steps(run_id, 10, 0)
        .await
        .unwrap()
        .remove(0);
    assert_eq!(step.status, StepStatus::Completed);
    assert_eq!(step.output, Some(json!({"refund_id": "r-123"})));
    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 1);
    assert_eq!(attempts[0].status, AttemptStatus::Succeeded);
    assert_eq!(
        attempts[0].retry_decision,
        Some(RetryDecision::CompletedFromEvidence)
    );
    database.cleanup().await;
}

#[tokio::test]
async fn confirmed_applied_ledger_evidence_cannot_be_overridden_by_handler_failure() {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        max_attempts: 2,
        initial_delay_ms: 50,
        max_delay_ms: 50,
        backoff_multiplier_milli: 1_000,
        retryable_error_categories: vec![ExecutionErrorCategory::Transient],
        handler_safety: HandlerRetrySafety::NonRepeatable,
        ..RetryPolicy::default()
    };
    let (run_id, _step_id) = create_one_step(&database, policy, "test.refund").await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    database
        .repository
        .mark_handler_invocation_started(&claim)
        .await
        .unwrap();
    database
        .repository
        .declare_external_operation(&claim)
        .await
        .unwrap();
    database
        .repository
        .record_external_outcome(
            &claim,
            ExternalOperationStatus::ConfirmedApplied,
            Some(json!({"refund_id": "refund-1"})),
            json!({"provider_status": "committed"}),
        )
        .await
        .unwrap();

    let decision = database
        .repository
        .fail_step_with_retry(
            &claim,
            AttemptStatus::Failed,
            "handler_failed",
            ExecutionErrorCategory::Transient,
            AttemptOutcomeCategory::KnownNoEffect,
            true,
        )
        .await
        .unwrap();

    assert_eq!(decision, RetryDecision::CompletedFromEvidence);
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Completed
    );
    assert_eq!(
        database.repository.list_steps(run_id, 10, 0).await.unwrap()[0].status,
        StepStatus::Completed
    );
    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    database.cleanup().await;
}

#[tokio::test]
async fn external_operation_results_cannot_be_recorded_without_declaration_or_as_effect_free_success()
 {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        handler_safety: HandlerRetrySafety::NonRepeatable,
        ..RetryPolicy::default()
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.refund").await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert!(matches!(
        database
            .repository
            .record_external_outcome(
                &claim,
                ExternalOperationStatus::ConfirmedApplied,
                Some(json!({"ok":true})),
                json!({})
            )
            .await,
        Err(PersistenceError::ExternalOperationNotFound)
    ));
    database
        .repository
        .declare_external_operation(&claim)
        .await
        .unwrap();
    assert!(matches!(
        database
            .repository
            .complete_step(&claim, json!({"ok":true}))
            .await,
        Err(PersistenceError::ExternalOperationConflict)
    ));
    let operation = database
        .repository
        .get_external_operation(run_id, step_id)
        .await
        .unwrap();
    assert_eq!(operation.status, ExternalOperationStatus::Declared);
    database.cleanup().await;
}

#[tokio::test]
async fn reconciliable_handler_queries_external_state_without_repeating_the_action() {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        handler_safety: HandlerRetrySafety::Reconciliable,
        ..RetryPolicy::default()
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.reconciliable").await;
    let first = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    database
        .repository
        .declare_external_operation(&first)
        .await
        .unwrap();
    database
        .repository
        .mark_handler_invocation_started(&first)
        .await
        .unwrap();
    let operation_state = Arc::new(std::sync::Mutex::new(Some(json!({"payment_id": "p-1"}))));
    let observed_state = Arc::clone(&operation_state);
    let handler_calls = Arc::new(AtomicUsize::new(0));
    let reconciler_calls = Arc::new(AtomicUsize::new(0));
    let mut handlers = StepHandlerRegistry::new();
    let executed = Arc::clone(&handler_calls);
    let reconciled = Arc::clone(&reconciler_calls);
    handlers
        .register_reconciliable(
            "test.reconciliable",
            move |_: Value, _context| {
                let executed = Arc::clone(&executed);
                async move {
                    executed.fetch_add(1, Ordering::SeqCst);
                    Ok(json!({"executed_again": true}))
                }
            },
            move |_context| {
                let state = Arc::clone(&observed_state);
                let reconciled = Arc::clone(&reconciled);
                async move {
                    reconciled.fetch_add(1, Ordering::SeqCst);
                    match state.lock().unwrap().clone() {
                        Some(result) => Ok(ReconciliationResult::ConfirmedApplied {
                            result,
                            evidence: json!({"lookup": "provider operation key"}),
                        }),
                        None => Ok(ReconciliationResult::Unknown {
                            evidence: json!({"lookup": "no provider record"}),
                        }),
                    }
                }
            },
        )
        .unwrap();
    sqlx::query("UPDATE workflow_steps SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(step_id.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();

    let workers = WorkerPool::start(
        database.repository.clone(),
        handlers,
        ExecutionConfig {
            concurrency: 1,
            poll_interval: Duration::from_millis(20),
            lease_duration: Duration::from_secs(6),
            heartbeat_interval: Duration::from_secs(1),
            handler_timeout: Duration::from_secs(2),
            shutdown_timeout: Duration::from_secs(2),
        },
    )
    .unwrap();
    wait_for_status(&database.repository, run_id, WorkflowStatus::Completed).await;
    assert!(workers.shutdown().await);
    assert_eq!(handler_calls.load(Ordering::SeqCst), 0);
    assert_eq!(reconciler_calls.load(Ordering::SeqCst), 1);
    let step = database
        .repository
        .list_steps(run_id, 10, 0)
        .await
        .unwrap()
        .remove(0);
    assert_eq!(step.output, Some(json!({"payment_id": "p-1"})));
    assert_eq!(
        database
            .repository
            .get_external_operation(run_id, step_id)
            .await
            .unwrap()
            .status,
        ExternalOperationStatus::ConfirmedApplied
    );
    database.cleanup().await;
}

#[tokio::test]
async fn reconciliation_error_keeps_unknown_effect_blocked_for_attention() {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        handler_safety: HandlerRetrySafety::Reconciliable,
        ..retry_policy(3)
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.reconcile_unknown").await;
    let handler_calls = Arc::new(AtomicUsize::new(0));
    let reconciliation_calls = Arc::new(AtomicUsize::new(0));
    let mut handlers = StepHandlerRegistry::new();
    let executed = Arc::clone(&handler_calls);
    let reconciled = Arc::clone(&reconciliation_calls);
    handlers
        .register_reconciliable(
            "test.reconcile_unknown",
            move |_: Value, context| {
                let executed = Arc::clone(&executed);
                async move {
                    executed.fetch_add(1, Ordering::SeqCst);
                    context.declare_external_operation().await.unwrap();
                    Err::<Value, _>(HandlerError::classified(
                        "provider_timeout",
                        ExecutionErrorCategory::Transient,
                        AttemptOutcomeCategory::Ambiguous,
                    ))
                }
            },
            move |_context| {
                let reconciled = Arc::clone(&reconciled);
                async move {
                    reconciled.fetch_add(1, Ordering::SeqCst);
                    Err(HandlerError::classified(
                        "provider_unavailable",
                        ExecutionErrorCategory::Unavailable,
                        AttemptOutcomeCategory::Ambiguous,
                    ))
                }
            },
        )
        .unwrap();
    let workers = WorkerPool::start(
        database.repository.clone(),
        handlers,
        ExecutionConfig {
            concurrency: 1,
            poll_interval: Duration::from_millis(20),
            lease_duration: Duration::from_secs(6),
            heartbeat_interval: Duration::from_secs(1),
            handler_timeout: Duration::from_secs(2),
            shutdown_timeout: Duration::from_secs(2),
        },
    )
    .unwrap();

    wait_for_status(&database.repository, run_id, WorkflowStatus::NeedsAttention).await;
    assert!(workers.shutdown().await);
    assert_eq!(handler_calls.load(Ordering::SeqCst), 1);
    assert_eq!(reconciliation_calls.load(Ordering::SeqCst), 1);
    assert_eq!(
        database
            .repository
            .get_external_operation(run_id, step_id)
            .await
            .unwrap()
            .status,
        ExternalOperationStatus::Unknown
    );
    assert_eq!(
        database
            .repository
            .list_attempts(run_id, step_id, 10)
            .await
            .unwrap()[0]
            .retry_decision,
        Some(RetryDecision::BlockedAmbiguous)
    );
    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    database.cleanup().await;
}

#[tokio::test]
async fn confirmed_not_applied_reconciliation_allows_only_the_configured_retry() {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        handler_safety: HandlerRetrySafety::Reconciliable,
        ..retry_policy(2)
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.reconcile_not_applied").await;
    let operation_key =
        database.repository.list_steps(run_id, 10, 0).await.unwrap()[0].operation_key;
    let handler_calls = Arc::new(AtomicUsize::new(0));
    let reconciliation_calls = Arc::new(AtomicUsize::new(0));
    let mut handlers = StepHandlerRegistry::new();
    let executed = Arc::clone(&handler_calls);
    let reconciled = Arc::clone(&reconciliation_calls);
    handlers
        .register_reconciliable(
            "test.reconcile_not_applied",
            move |_: Value, context| {
                let executed = Arc::clone(&executed);
                async move {
                    let call = executed.fetch_add(1, Ordering::SeqCst);
                    let operation = context.declare_external_operation().await.unwrap();
                    assert_eq!(operation.operation_key, operation_key);
                    if call == 0 {
                        Err(HandlerError::classified(
                            "provider_timeout",
                            ExecutionErrorCategory::Transient,
                            AttemptOutcomeCategory::Ambiguous,
                        ))
                    } else {
                        context
                            .record_external_outcome(
                                ExternalOperationStatus::ConfirmedApplied,
                                Some(json!({"refund_id": "refund-2"})),
                                json!({"provider_status": "committed"}),
                            )
                            .await
                            .unwrap();
                        Ok(json!({"refund_id": "refund-2"}))
                    }
                }
            },
            move |_context| {
                let reconciled = Arc::clone(&reconciled);
                async move {
                    reconciled.fetch_add(1, Ordering::SeqCst);
                    Ok(ReconciliationResult::ConfirmedNotApplied {
                        evidence: json!({"provider_status": "not_found"}),
                    })
                }
            },
        )
        .unwrap();
    let workers = WorkerPool::start(
        database.repository.clone(),
        handlers,
        ExecutionConfig {
            concurrency: 1,
            poll_interval: Duration::from_millis(20),
            lease_duration: Duration::from_secs(6),
            heartbeat_interval: Duration::from_secs(1),
            handler_timeout: Duration::from_secs(2),
            shutdown_timeout: Duration::from_secs(2),
        },
    )
    .unwrap();

    wait_for_status(&database.repository, run_id, WorkflowStatus::Completed).await;
    assert!(workers.shutdown().await);
    assert_eq!(handler_calls.load(Ordering::SeqCst), 2);
    assert_eq!(reconciliation_calls.load(Ordering::SeqCst), 1);
    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 2);
    assert_eq!(
        attempts[0].outcome_category,
        Some(AttemptOutcomeCategory::ConfirmedNotApplied)
    );
    assert_eq!(
        database
            .repository
            .get_external_operation(run_id, step_id)
            .await
            .unwrap()
            .status,
        ExternalOperationStatus::ConfirmedApplied
    );
    assert_eq!(
        database.repository.list_steps(run_id, 10, 0).await.unwrap()[0].operation_key,
        operation_key
    );
    database.cleanup().await;
}

#[tokio::test]
async fn retry_due_time_is_durable_and_only_one_concurrent_worker_claims_it() {
    let database = support::TestDatabase::migrated().await;
    // Keep the retry in the future across the pre-due database calls, then
    // explicitly advance its persisted timestamp below instead of racing 50 ms.
    let policy = RetryPolicy {
        initial_delay_ms: 300_000,
        max_delay_ms: 300_000,
        ..retry_policy(3)
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.transient").await;
    let first = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(
        database
            .repository
            .fail_step_with_retry(
                &first,
                AttemptStatus::Failed,
                "handler_failed",
                ExecutionErrorCategory::Transient,
                AttemptOutcomeCategory::KnownNoEffect,
                true,
            )
            .await
            .unwrap(),
        RetryDecision::Scheduled
    );
    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    let wait = database
        .repository
        .list_steps(run_id, 10, 0)
        .await
        .unwrap()
        .remove(0);
    assert_eq!(wait.status, StepStatus::RetryWait);
    assert!(wait.next_eligible_at.is_some());
    let restarted_repository = WorkflowRepository::new(database.repository.pool().clone());
    assert!(matches!(
        restarted_repository
            .clone()
            .complete_step(&first, json!({"stale":true}))
            .await,
        Err(PersistenceError::LeaseLost)
    ));
    assert!(
        restarted_repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    sqlx::query("UPDATE workflow_steps SET next_eligible_at = clock_timestamp() - INTERVAL '1 millisecond' WHERE id = $1")
        .bind(step_id.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();
    let worker_a = WorkerId::new();
    let worker_b = WorkerId::new();
    let restarted_worker_repository = restarted_repository.clone();
    let (claim_a, claim_b) = tokio::join!(
        restarted_worker_repository.claim_next_step(worker_a, Duration::from_secs(30)),
        database
            .repository
            .claim_next_step(worker_b, Duration::from_secs(30)),
    );
    let claim_a = claim_a.unwrap();
    let claim_b = claim_b.unwrap();
    assert_ne!(claim_a.is_some(), claim_b.is_some());
    let second = claim_a.or(claim_b).unwrap();
    assert_eq!(second.attempt_number, 2);
    assert_eq!(second.operation_key, first.operation_key);
    assert_ne!(second.attempt_id, first.attempt_id);
    database.cleanup().await;
}

#[tokio::test]
async fn restarted_worker_respects_persisted_backoff_then_completes_retry() {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        initial_delay_ms: 250,
        max_delay_ms: 250,
        ..retry_policy(2)
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.after_restart").await;
    let first = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(
        database
            .repository
            .fail_step_with_retry(
                &first,
                AttemptStatus::Failed,
                "handler_failed",
                ExecutionErrorCategory::Transient,
                AttemptOutcomeCategory::KnownNoEffect,
                true,
            )
            .await
            .unwrap(),
        RetryDecision::Scheduled
    );
    let due_at = database.repository.list_steps(run_id, 10, 0).await.unwrap()[0]
        .next_eligible_at
        .unwrap();
    let database_pool = database.repository.pool().clone();
    let early_calls = Arc::new(AtomicUsize::new(0));
    let calls = Arc::new(AtomicUsize::new(0));
    let mut handlers = StepHandlerRegistry::new();
    let observed_early = Arc::clone(&early_calls);
    let completed_calls = Arc::clone(&calls);
    handlers
        .register_with_safety(
            "test.after_restart",
            HandlerRetrySafety::Pure,
            move |_: Value| {
                let database_pool = database_pool.clone();
                let observed_early = Arc::clone(&observed_early);
                let completed_calls = Arc::clone(&completed_calls);
                async move {
                    let due = sqlx::query_scalar::<_, bool>("SELECT clock_timestamp() >= $1")
                        .bind(due_at)
                        .fetch_one(&database_pool)
                        .await
                        .unwrap();
                    if !due {
                        observed_early.fetch_add(1, Ordering::SeqCst);
                    }
                    completed_calls.fetch_add(1, Ordering::SeqCst);
                    Ok(json!({"retried": true}))
                }
            },
        )
        .unwrap();

    let restarted_repository = WorkflowRepository::new(database.repository.pool().clone());
    let workers = WorkerPool::start(
        restarted_repository,
        handlers,
        ExecutionConfig {
            concurrency: 1,
            poll_interval: Duration::from_millis(20),
            lease_duration: Duration::from_secs(6),
            heartbeat_interval: Duration::from_secs(1),
            handler_timeout: Duration::from_secs(2),
            shutdown_timeout: Duration::from_secs(2),
        },
    )
    .unwrap();
    wait_for_status(&database.repository, run_id, WorkflowStatus::Completed).await;
    assert!(workers.shutdown().await);
    assert_eq!(early_calls.load(Ordering::SeqCst), 0);
    assert_eq!(calls.load(Ordering::SeqCst), 1);
    assert_eq!(
        database
            .repository
            .list_attempts(run_id, step_id, 10)
            .await
            .unwrap()
            .len(),
        2
    );
    database.cleanup().await;
}

#[tokio::test]
async fn lease_expiry_before_handler_invocation_is_a_bounded_safe_reclaim() {
    let database = support::TestDatabase::migrated().await;
    let mut policy = retry_policy(3);
    policy.handler_safety = HandlerRetrySafety::NonRepeatable;
    let (run_id, step_id) = create_one_step(&database, policy, "test.non_repeatable").await;
    let first = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();

    sqlx::query("UPDATE workflow_steps SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(step_id.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();
    let second = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();

    assert!(second.reclaimed);
    assert_eq!(second.attempt_number, 2);
    assert_eq!(second.operation_key, first.operation_key);
    assert_ne!(second.attempt_id, first.attempt_id);
    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(
        attempts[0].outcome_category,
        Some(AttemptOutcomeCategory::NotInvoked)
    );
    assert_eq!(attempts[0].retry_decision, Some(RetryDecision::Scheduled));
    assert!(attempts[0].handler_started_at.is_none());

    database
        .repository
        .mark_handler_invocation_started(&second)
        .await
        .unwrap();
    database
        .repository
        .complete_step(&second, json!({"safe": true}))
        .await
        .unwrap();
    database.cleanup().await;
}

#[tokio::test]
async fn lease_recovery_consumes_the_attempt_budget_without_invoking_unstarted_work() {
    let database = support::TestDatabase::migrated().await;
    let mut policy = retry_policy(1);
    policy.handler_safety = HandlerRetrySafety::NonRepeatable;
    let (run_id, step_id) = create_one_step(&database, policy, "test.never_started").await;
    let first = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    sqlx::query("UPDATE workflow_steps SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(step_id.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();

    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Failed
    );
    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 1);
    assert_eq!(attempts[0].id, first.attempt_id);
    assert_eq!(
        attempts[0].outcome_category,
        Some(AttemptOutcomeCategory::NotInvoked)
    );
    assert_eq!(attempts[0].retry_decision, Some(RetryDecision::Exhausted));
    database.cleanup().await;
}

#[tokio::test]
async fn timeout_after_external_commit_is_reconciled_without_repeating_the_action() {
    let database = support::TestDatabase::migrated().await;
    let mut policy = retry_policy(3);
    policy.handler_safety = HandlerRetrySafety::Reconciliable;
    let (run_id, step_id) = create_one_step(&database, policy, "test.ambiguous_reconcile").await;
    let handler_calls = Arc::new(AtomicUsize::new(0));
    let reconciliation_calls = Arc::new(AtomicUsize::new(0));
    let provider_result = Arc::new(std::sync::Mutex::new(None));
    let mut handlers = StepHandlerRegistry::new();
    let executed = Arc::clone(&handler_calls);
    let reconciled = Arc::clone(&reconciliation_calls);
    let committed_result = Arc::clone(&provider_result);
    let provider_state = Arc::clone(&provider_result);
    handlers
        .register_reconciliable(
            "test.ambiguous_reconcile",
            move |_: Value, context| {
                let executed = Arc::clone(&executed);
                let committed_result = Arc::clone(&committed_result);
                async move {
                    executed.fetch_add(1, Ordering::SeqCst);
                    context.declare_external_operation().await.unwrap();
                    let result = json!({"provider_refund_id": "refund-123"});
                    *committed_result.lock().unwrap() = Some(result);
                    std::future::pending::<Result<Value, HandlerError>>().await
                }
            },
            move |_context| {
                let reconciled = Arc::clone(&reconciled);
                let provider_state = Arc::clone(&provider_state);
                async move {
                    reconciled.fetch_add(1, Ordering::SeqCst);
                    match provider_state.lock().unwrap().clone() {
                        Some(result) => Ok(ReconciliationResult::ConfirmedApplied {
                            result,
                            evidence: json!({"provider_lookup": "confirmed"}),
                        }),
                        None => Ok(ReconciliationResult::Unknown {
                            evidence: json!({"provider_lookup": "not_found"}),
                        }),
                    }
                }
            },
        )
        .unwrap();
    let workers = WorkerPool::start(
        database.repository.clone(),
        handlers,
        ExecutionConfig {
            concurrency: 1,
            poll_interval: Duration::from_millis(20),
            lease_duration: Duration::from_secs(6),
            heartbeat_interval: Duration::from_secs(1),
            handler_timeout: Duration::from_secs(1),
            shutdown_timeout: Duration::from_secs(2),
        },
    )
    .unwrap();

    wait_for_status(&database.repository, run_id, WorkflowStatus::Completed).await;
    assert!(workers.shutdown().await);
    assert_eq!(handler_calls.load(Ordering::SeqCst), 1);
    assert_eq!(reconciliation_calls.load(Ordering::SeqCst), 1);
    assert_eq!(
        database
            .repository
            .list_attempts(run_id, step_id, 10)
            .await
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        database.repository.list_steps(run_id, 10, 0).await.unwrap()[0].output,
        Some(json!({"provider_refund_id": "refund-123"}))
    );
    assert_eq!(
        database
            .repository
            .get_external_operation(run_id, step_id)
            .await
            .unwrap()
            .status,
        ExternalOperationStatus::ConfirmedApplied
    );
    database.cleanup().await;
}

#[tokio::test]
async fn cancellation_during_retry_wait_prevents_a_later_claim() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_id) = create_one_step(&database, retry_policy(3), "test.transient").await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    database
        .repository
        .fail_step_with_retry(
            &claim,
            AttemptStatus::Failed,
            "handler_failed",
            ExecutionErrorCategory::Transient,
            AttemptOutcomeCategory::KnownNoEffect,
            true,
        )
        .await
        .unwrap();
    database.repository.cancel_workflow(run_id).await.unwrap();
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Cancelled
    );
    assert_eq!(
        database.repository.list_steps(run_id, 10, 0).await.unwrap()[0].status,
        StepStatus::Cancelled
    );
    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 1);
    assert_eq!(attempts[0].retry_decision, Some(RetryDecision::Scheduled));
    database.cleanup().await;
}

#[tokio::test]
async fn cancellation_after_handler_invocation_preserves_unknown_external_outcome() {
    let database = support::TestDatabase::migrated().await;
    let policy = RetryPolicy {
        handler_safety: HandlerRetrySafety::NonRepeatable,
        ..RetryPolicy::default()
    };
    let (run_id, step_id) = create_one_step(&database, policy, "test.refund").await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    database
        .repository
        .mark_handler_invocation_started(&claim)
        .await
        .unwrap();
    database
        .repository
        .declare_external_operation(&claim)
        .await
        .unwrap();

    database.repository.cancel_workflow(run_id).await.unwrap();

    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(attempts[0].status, AttemptStatus::Cancelled);
    assert_eq!(
        attempts[0].outcome_category,
        Some(AttemptOutcomeCategory::Cancelled)
    );
    assert_eq!(
        database
            .repository
            .get_external_operation(run_id, step_id)
            .await
            .unwrap()
            .status,
        ExternalOperationStatus::Unknown
    );
    database.cleanup().await;
}
