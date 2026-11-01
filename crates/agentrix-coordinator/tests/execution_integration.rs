mod support;

use std::{
    net::{SocketAddr, TcpListener},
    process::{Child, Command, Stdio},
    str::FromStr,
    sync::Arc,
    time::Duration,
};

use agentrix_coordinator::execution::{
    ExecutionConfig, HandlerError, WorkerPool, WorkerReadiness, reference_handlers,
};
use agentrix_coordinator::persistence::{
    PersistenceError, StepCreate, WorkflowCreate, WorkflowGraphCreate, WorkflowRepository,
};
use agentrix_coordinator::{
    app::{build_router_with_execution, build_router_with_repository},
    config::AppConfig,
};
use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{
        AttemptOutcomeCategory, ExecutionErrorCategory, HandlerRetrySafety, RetryDecision,
        RetryPolicy,
    },
    workflow::{AttemptStatus, StepStatus, WorkflowStatus},
};
use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use serde_json::{Value, json};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpStream,
    sync::Notify,
    time::{sleep, timeout},
};
use tower::ServiceExt;

async fn create_workflow(repository: &WorkflowRepository, count: usize) -> (RunId, Vec<StepId>) {
    let run_id = RunId::new();
    let steps: Vec<_> = (0..count)
        .map(|ordinal| StepCreate {
            id: StepId::new(),
            name: format!("step-{ordinal}"),
            handler_id: Some("json.identity".to_owned()),
            input: Some(json!({"ordinal": ordinal})),
            retry_policy: Default::default(),
        })
        .collect();
    let step_ids = steps.iter().map(|step| step.id).collect();
    repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: format!("execution-{run_id}"),
            input: json!({}),
            steps,
        })
        .await
        .unwrap();
    (run_id, step_ids)
}

async fn create_graph(
    repository: &WorkflowRepository,
    count: usize,
    dependencies: &[(usize, usize)],
) -> (RunId, Vec<StepId>) {
    let run_id = RunId::new();
    let steps: Vec<_> = (0..count)
        .map(|ordinal| StepCreate {
            id: StepId::new(),
            name: format!("node-{ordinal}"),
            handler_id: Some("json.identity".to_owned()),
            input: Some(json!({"ordinal": ordinal})),
            retry_policy: RetryPolicy {
                max_attempts: 2,
                initial_delay_ms: 60_000,
                max_delay_ms: 60_000,
                jitter_percent: 0,
                retryable_error_categories: vec![ExecutionErrorCategory::Unavailable],
                handler_safety: HandlerRetrySafety::Pure,
                ..Default::default()
            },
        })
        .collect();
    let ids: Vec<_> = steps.iter().map(|step| step.id).collect();
    let edges = dependencies
        .iter()
        .map(|(child, prerequisite)| (ids[*child], ids[*prerequisite]))
        .collect();
    repository
        .create_workflow_graph(
            WorkflowGraphCreate::new(
                WorkflowCreate {
                    id: run_id,
                    name: format!("graph-{run_id}"),
                    input: json!({}),
                    steps,
                },
                edges,
            )
            .unwrap(),
        )
        .await
        .unwrap();
    (run_id, ids)
}

#[tokio::test]
async fn dag_two_root_join_waits_for_both_roots_and_uses_ordinal_for_ready_nodes() {
    let database = support::TestDatabase::migrated().await;
    // Presentation order is deliberately not topological: the join is first.
    let (run_id, ids) = create_graph(&database.repository, 3, &[(0, 1), (0, 2)]).await;
    for ordinal in [1, 2, 0] {
        let claim = database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .expect("a ready graph node is dispatched");
        assert_eq!(claim.step_id, ids[ordinal]);
        assert_eq!(claim.input, Some(json!({"ordinal": ordinal})));
        assert!(
            database
                .repository
                .claim_next_step(WorkerId::new(), Duration::from_secs(30))
                .await
                .unwrap()
                .is_none()
        );
        database
            .repository
            .complete_step(&claim, json!({"done": ordinal}))
            .await
            .unwrap();
        if ordinal != 0 {
            assert!(
                database
                    .repository
                    .list_attempts(run_id, ids[0], 10)
                    .await
                    .unwrap()
                    .is_empty()
            );
            assert_eq!(
                database
                    .repository
                    .get_workflow(run_id)
                    .await
                    .unwrap()
                    .status,
                WorkflowStatus::Running
            );
        }
    }
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Completed
    );
    database.cleanup().await;
}

#[tokio::test]
async fn dag_retrying_prerequisite_blocks_child_but_allows_an_independent_root() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, ids) = create_graph(&database.repository, 3, &[(0, 1)]).await;
    let first = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(first.step_id, ids[1]);
    assert_eq!(
        database
            .repository
            .fail_step_with_retry(
                &first,
                AttemptStatus::Failed,
                "upstream_unavailable",
                ExecutionErrorCategory::Unavailable,
                AttemptOutcomeCategory::KnownNoEffect,
                true
            )
            .await
            .unwrap(),
        RetryDecision::Scheduled
    );

    let independent = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .expect("retry backoff does not block unrelated roots");
    assert_eq!(independent.step_id, ids[2]);
    database
        .repository
        .complete_step(&independent, json!({}))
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
    assert!(
        database
            .repository
            .list_attempts(run_id, ids[0], 10)
            .await
            .unwrap()
            .is_empty()
    );

    sqlx::query("UPDATE workflow_steps SET next_eligible_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(ids[1].as_uuid()).execute(database.repository.pool()).await.unwrap();
    let retry = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(retry.step_id, ids[1]);
    assert_eq!(retry.attempt_number, 2);
    assert_eq!(retry.operation_key, first.operation_key);
    assert!(retry.fencing_token > first.fencing_token);
    assert!(matches!(
        database
            .repository
            .complete_step(&first, json!({"stale": true}))
            .await,
        Err(PersistenceError::LeaseLost)
    ));
    database
        .repository
        .complete_step(&retry, json!({}))
        .await
        .unwrap();
    let child = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(child.step_id, ids[0]);
    database
        .repository
        .complete_step(&child, json!({}))
        .await
        .unwrap();
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Completed
    );
    database.cleanup().await;
}

#[tokio::test]
async fn dag_concurrent_claims_keep_one_active_step_across_independent_roots_and_reclaim() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, ids) = create_graph(&database.repository, 3, &[]).await;
    let (left, right) = tokio::join!(
        database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30)),
        database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30)),
    );
    let claims = [left.unwrap(), right.unwrap()];
    assert_eq!(claims.iter().flatten().count(), 1);
    let first = claims.into_iter().flatten().next().unwrap();
    assert_eq!(first.step_id, ids[0]);
    sqlx::query("UPDATE workflow_steps SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(first.step_id.as_uuid()).execute(database.repository.pool()).await.unwrap();
    let reclaimed = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(reclaimed.step_id, first.step_id);
    assert_eq!(reclaimed.attempt_number, 2);
    assert!(reclaimed.fencing_token > first.fencing_token);
    assert!(matches!(
        database.repository.complete_step(&first, json!({})).await,
        Err(PersistenceError::LeaseLost)
    ));
    database
        .repository
        .complete_step(&reclaimed, json!({}))
        .await
        .unwrap();
    for ordinal in [1, 2] {
        let claim = database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(claim.step_id, ids[ordinal]);
        let running: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM workflow_steps WHERE workflow_run_id = $1 AND status = 'RUNNING'",
        )
        .bind(run_id.as_uuid())
        .fetch_one(database.repository.pool())
        .await
        .unwrap();
        assert_eq!(running, 1);
        database
            .repository
            .complete_step(&claim, json!({}))
            .await
            .unwrap();
    }
    database.cleanup().await;
}

#[tokio::test]
async fn dag_terminal_failure_cancels_retry_wait_sibling_and_records_its_previous_status() {
    for use_retry_failure in [false, true] {
        let database = support::TestDatabase::migrated().await;
        let (run_id, ids) = create_graph(&database.repository, 3, &[(0, 1)]).await;
        let retrying = database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(retrying.step_id, ids[1]);
        assert_eq!(
            database
                .repository
                .fail_step_with_retry(
                    &retrying,
                    AttemptStatus::Failed,
                    "upstream_unavailable",
                    ExecutionErrorCategory::Unavailable,
                    AttemptOutcomeCategory::KnownNoEffect,
                    true,
                )
                .await
                .unwrap(),
            RetryDecision::Scheduled
        );
        let scheduled = database.repository.list_steps(run_id, 10, 0).await.unwrap();
        assert_eq!(scheduled[1].status, StepStatus::RetryWait);
        assert!(scheduled[1].next_eligible_at.is_some());

        let independent = database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(independent.step_id, ids[2]);
        if use_retry_failure {
            assert_eq!(
                database
                    .repository
                    .fail_step_with_retry(
                        &independent,
                        AttemptStatus::Failed,
                        "handler_failed",
                        ExecutionErrorCategory::Permanent,
                        AttemptOutcomeCategory::KnownNoEffect,
                        true,
                    )
                    .await
                    .unwrap(),
                RetryDecision::NotRetryable
            );
        } else {
            database
                .repository
                .fail_step(&independent, AttemptStatus::Failed, "handler_failed")
                .await
                .unwrap();
        }

        let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
        let workflow = database.repository.get_workflow(run_id).await.unwrap();
        let events = database
            .repository
            .list_events(run_id, 100, None)
            .await
            .unwrap();
        let attempts = database
            .repository
            .list_attempts(run_id, ids[1], 10)
            .await
            .unwrap();
        let next = database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap();
        database.cleanup().await;

        assert_eq!(workflow.status, WorkflowStatus::Failed);
        assert_eq!(steps[0].status, StepStatus::Cancelled);
        assert_eq!(steps[1].status, StepStatus::Cancelled);
        assert!(steps[1].next_eligible_at.is_none());
        assert_eq!(steps[2].status, StepStatus::Failed);
        let cancellations: Vec<_> = events
            .iter()
            .filter(|event| event.event_type == "step.cancelled" && event.step_id == Some(ids[1]))
            .collect();
        assert_eq!(cancellations.len(), 1);
        assert_eq!(
            cancellations[0].previous_status.as_deref(),
            Some("RETRY_WAIT")
        );
        assert_eq!(cancellations[0].new_status.as_deref(), Some("CANCELLED"));
        assert_eq!(attempts.len(), 1);
        assert_eq!(attempts[0].status, AttemptStatus::Failed);
        assert_eq!(attempts[0].retry_decision, Some(RetryDecision::Scheduled));
        assert!(next.is_none());
    }
}

#[tokio::test]
async fn dag_failure_and_cancellation_stop_unstarted_roots_and_children() {
    for cancel in [false, true] {
        let database = support::TestDatabase::migrated().await;
        let (run_id, ids) = create_graph(&database.repository, 3, &[(0, 1)]).await;
        let claim = database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(claim.step_id, ids[1]);
        let expected = if cancel {
            database.repository.cancel_workflow(run_id).await.unwrap();
            WorkflowStatus::Cancelled
        } else {
            database
                .repository
                .fail_step(&claim, AttemptStatus::Failed, "handler_failed")
                .await
                .unwrap();
            WorkflowStatus::Failed
        };
        let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
        assert_eq!(steps[0].status, StepStatus::Cancelled);
        assert_eq!(steps[2].status, StepStatus::Cancelled);
        assert_eq!(
            database
                .repository
                .get_workflow(run_id)
                .await
                .unwrap()
                .status,
            expected
        );
        assert!(
            database
                .repository
                .claim_next_step(WorkerId::new(), Duration::from_secs(30))
                .await
                .unwrap()
                .is_none()
        );
        assert!(matches!(
            database.repository.complete_step(&claim, json!({})).await,
            Err(PersistenceError::LeaseLost)
        ));
        database.cleanup().await;
    }
}

#[tokio::test]
async fn sequential_claims_persist_results_and_complete_workflow_in_order() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_ids) = create_workflow(&database.repository, 3).await;
    let first_worker = WorkerId::new();
    let second_worker = WorkerId::new();
    let lease_duration = Duration::from_secs(30);

    let first = database
        .repository
        .claim_next_step(first_worker, lease_duration)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(first.step_id, step_ids[0]);
    assert_eq!(first.input, Some(json!({"ordinal": 0})));
    assert!(
        database
            .repository
            .claim_next_step(second_worker, lease_duration)
            .await
            .unwrap()
            .is_none()
    );

    database
        .repository
        .complete_step(&first, json!({"result": 0}))
        .await
        .unwrap();
    let second = database
        .repository
        .claim_next_step(second_worker, lease_duration)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(second.step_id, step_ids[1]);
    database
        .repository
        .complete_step(&second, json!({"result": 1}))
        .await
        .unwrap();
    let third = database
        .repository
        .claim_next_step(first_worker, lease_duration)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(third.step_id, step_ids[2]);
    database
        .repository
        .complete_step(&third, json!({"result": 2}))
        .await
        .unwrap();

    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Completed
    );
    let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    assert_eq!(
        steps.iter().map(|step| step.status).collect::<Vec<_>>(),
        [
            StepStatus::Completed,
            StepStatus::Completed,
            StepStatus::Completed,
        ]
    );
    assert_eq!(steps[0].output, Some(json!({"result": 0})));
    assert_eq!(steps[1].output, Some(json!({"result": 1})));
    let events = database
        .repository
        .list_events(run_id, 100, None)
        .await
        .unwrap();
    assert!(
        events
            .windows(2)
            .all(|pair| pair[0].sequence < pair[1].sequence)
    );
    assert_eq!(events.last().unwrap().event_type, "workflow.completed");
    assert_eq!(
        database
            .repository
            .list_attempts(run_id, step_ids[0], 10)
            .await
            .unwrap()[0]
            .status,
        AttemptStatus::Succeeded
    );
    database.cleanup().await;
}

#[tokio::test]
async fn results_route_distinguishes_missing_output_from_json_null() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let first_step = StepId::new();
    let second_step = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "result-contract".to_owned(),
            input: json!({}),
            steps: vec![
                StepCreate {
                    id: first_step,
                    name: "null-output".to_owned(),
                    handler_id: Some("json.identity".to_owned()),
                    input: Some(json!({})),
                    retry_policy: Default::default(),
                },
                StepCreate {
                    id: second_step,
                    name: "pending-output".to_owned(),
                    handler_id: Some("json.identity".to_owned()),
                    input: Some(json!({})),
                    retry_policy: Default::default(),
                },
            ],
        })
        .await
        .unwrap();
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(claim.step_id, first_step);
    database
        .repository
        .complete_step(&claim, Value::Null)
        .await
        .unwrap();

    let config = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres".to_owned()),
        ("AGENTRIX_DATABASE_URL", database.connection_url()),
    ])
    .unwrap();
    let response = build_router_with_repository(config, Some(database.repository.clone()))
        .oneshot(
            Request::get(format!("/v1/workflows/{run_id}/results"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let body = to_bytes(response.into_body(), 4096).await.unwrap();
    let results: Value = serde_json::from_slice(&body).unwrap();
    assert_eq!(results[0]["step_id"], first_step.to_string());
    assert_eq!(results[0]["has_output"], true);
    assert!(results[0]["output"].is_null());
    assert_eq!(results[1]["step_id"], second_step.to_string());
    assert_eq!(results[1]["has_output"], false);
    assert!(results[1]["output"].is_null());
    database.cleanup().await;
}

#[tokio::test]
async fn execution_readiness_requires_database_and_live_worker_pool() {
    let database = support::TestDatabase::migrated().await;
    let config = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres".to_owned()),
        ("AGENTRIX_DATABASE_URL", database.connection_url()),
        ("AGENTRIX_EXECUTION_MODE", "enabled".to_owned()),
    ])
    .unwrap();
    let handlers = reference_handlers().unwrap();
    let unavailable = build_router_with_execution(
        config.clone(),
        Some(database.repository.clone()),
        handlers.clone(),
        WorkerReadiness::default(),
    );
    let response = unavailable
        .oneshot(
            Request::builder()
                .uri("/health/ready")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);

    let workers = WorkerPool::start(
        database.repository.clone(),
        handlers.clone(),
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
    let readiness = workers.readiness();
    let available = build_router_with_execution(
        config,
        Some(database.repository.clone()),
        handlers,
        readiness.clone(),
    );
    let response = available
        .clone()
        .oneshot(
            Request::builder()
                .uri("/health/ready")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert!(workers.shutdown().await);
    assert!(!readiness.is_ready());
    let response = available
        .oneshot(
            Request::builder()
                .uri("/health/ready")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    database.cleanup().await;
}

#[tokio::test]
async fn expired_lease_reclaim_fences_stale_worker_and_preserves_attempt_history() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_ids) = create_workflow(&database.repository, 1).await;
    let step_id = step_ids[0];
    let old_claim = database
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

    let new_claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(new_claim.attempt_number, 2);
    assert!(new_claim.fencing_token > old_claim.fencing_token);
    assert!(matches!(
        database
            .repository
            .complete_step(&old_claim, json!({"stale": true}))
            .await,
        Err(PersistenceError::LeaseLost)
    ));
    database
        .repository
        .complete_step(&new_claim, json!({"fresh": true}))
        .await
        .unwrap();
    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 2);
    assert_eq!(attempts[0].status, AttemptStatus::Abandoned);
    assert_eq!(attempts[1].status, AttemptStatus::Succeeded);
    database.cleanup().await;
}

#[tokio::test]
async fn database_disconnect_leaves_work_durable_for_reconnected_worker() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_ids) = create_workflow(&database.repository, 1).await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    database.repository.pool().close().await;
    assert!(matches!(
        database
            .repository
            .renew_lease(&claim, Duration::from_secs(30))
            .await,
        Err(PersistenceError::Database)
    ));

    let options = PgConnectOptions::from_str(&database.connection_url()).unwrap();
    let pool = PgPoolOptions::new()
        .max_connections(2)
        .connect_with(options)
        .await
        .unwrap();
    let reconnected = WorkflowRepository::new(pool);
    sqlx::query("UPDATE workflow_steps SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(step_ids[0].as_uuid())
        .execute(reconnected.pool())
        .await
        .unwrap();
    let recovered = reconnected
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(recovered.attempt_number, 2);
    reconnected
        .complete_step(&recovered, json!({"reconnected": true}))
        .await
        .unwrap();
    assert_eq!(
        reconnected.get_workflow(run_id).await.unwrap().status,
        WorkflowStatus::Completed
    );
    reconnected.close().await;
    database.cleanup().await;
}

#[tokio::test]
async fn failed_completion_event_rolls_back_attempt_and_step_result() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_ids) = create_workflow(&database.repository, 1).await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    sqlx::query(
        "CREATE FUNCTION reject_step_completion_event() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.event_type = 'step.completed' THEN RAISE EXCEPTION 'injected event failure'; END IF; RETURN NEW; END $$",
    )
    .execute(database.repository.pool())
    .await
    .unwrap();
    sqlx::query(
        "CREATE TRIGGER reject_step_completion_event BEFORE INSERT ON workflow_events FOR EACH ROW EXECUTE FUNCTION reject_step_completion_event()",
    )
    .execute(database.repository.pool())
    .await
    .unwrap();

    assert!(
        database
            .repository
            .complete_step(&claim, json!({"must_rollback": true}))
            .await
            .is_err()
    );
    let step = database.repository.list_steps(run_id, 10, 0).await.unwrap()[0].clone();
    assert_eq!(step.status, StepStatus::Running);
    assert_eq!(step.output, None);
    let attempts = database
        .repository
        .list_attempts(run_id, step_ids[0], 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 1);
    assert_eq!(attempts[0].status, AttemptStatus::Running);
    assert!(
        !database
            .repository
            .list_events(run_id, 100, None)
            .await
            .unwrap()
            .iter()
            .any(|event| event.event_type == "step.completed")
    );

    sqlx::query("DROP TRIGGER reject_step_completion_event ON workflow_events")
        .execute(database.repository.pool())
        .await
        .unwrap();
    sqlx::query("DROP FUNCTION reject_step_completion_event()")
        .execute(database.repository.pool())
        .await
        .unwrap();
    database
        .repository
        .complete_step(&claim, json!({"committed": true}))
        .await
        .unwrap();
    assert_eq!(
        database.repository.list_steps(run_id, 10, 0).await.unwrap()[0].output,
        Some(json!({"committed": true}))
    );
    database.cleanup().await;
}

#[tokio::test]
async fn concurrent_workers_cannot_claim_one_step_twice() {
    let database = support::TestDatabase::migrated().await;
    let (_run_id, step_ids) = create_workflow(&database.repository, 1).await;
    let (left, right) = tokio::join!(
        database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30)),
        database
            .repository
            .claim_next_step(WorkerId::new(), Duration::from_secs(30)),
    );
    let claims = [left.unwrap(), right.unwrap()];
    assert_eq!(claims.iter().filter(|claim| claim.is_some()).count(), 1);
    let claim = claims.into_iter().flatten().next().unwrap();
    assert_eq!(claim.step_id, step_ids[0]);
    database.cleanup().await;
}

#[tokio::test]
async fn heartbeat_is_fenced_and_cancellation_invalidates_active_claim() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_ids) = create_workflow(&database.repository, 2).await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    database
        .repository
        .renew_lease(&claim, Duration::from_secs(30))
        .await
        .unwrap();
    database.repository.cancel_workflow(run_id).await.unwrap();
    let attempts = database
        .repository
        .list_attempts(run_id, step_ids[0], 10)
        .await
        .unwrap();
    assert_eq!(
        attempts[0].outcome_category,
        Some(AttemptOutcomeCategory::NotInvoked)
    );
    assert!(matches!(
        database
            .repository
            .renew_lease(&claim, Duration::from_secs(30))
            .await,
        Err(PersistenceError::LeaseLost)
    ));
    assert!(matches!(
        database
            .repository
            .complete_step(&claim, json!({"late": true}))
            .await,
        Err(PersistenceError::LeaseLost)
    ));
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
        database.repository.list_steps(run_id, 10, 0).await.unwrap()[1].status,
        StepStatus::Cancelled
    );
    assert_eq!(step_ids.len(), 2);
    assert_eq!(
        database
            .repository
            .list_attempts(run_id, step_ids[0], 10)
            .await
            .unwrap()[0]
            .status,
        AttemptStatus::Cancelled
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
async fn handler_failure_fails_workflow_and_cancels_unstarted_steps() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_ids) = create_workflow(&database.repository, 2).await;
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    database
        .repository
        .fail_step(&claim, AttemptStatus::Failed, "handler_failed")
        .await
        .unwrap();
    let workflow = database.repository.get_workflow(run_id).await.unwrap();
    assert_eq!(workflow.status, WorkflowStatus::Failed);
    let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    assert_eq!(steps[0].status, StepStatus::Failed);
    assert_eq!(steps[1].status, StepStatus::Cancelled);
    let events = database
        .repository
        .list_events(run_id, 100, None)
        .await
        .unwrap();
    assert_eq!(events.last().unwrap().event_type, "workflow.failed");
    assert_eq!(
        database
            .repository
            .list_attempts(run_id, step_ids[0], 10)
            .await
            .unwrap()[0]
            .error_code
            .as_deref(),
        Some("handler_failed")
    );
    database.cleanup().await;
}

#[tokio::test]
async fn running_step_without_lease_is_reclaimable_after_migration() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_ids) = create_workflow(&database.repository, 1).await;
    database
        .repository
        .transition_workflow(run_id, 1, WorkflowStatus::Running, None, None)
        .await
        .unwrap();
    database
        .repository
        .transition_step(run_id, step_ids[0], 1, StepStatus::Running, None, None)
        .await
        .unwrap();
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(claim.attempt_number, 1);
    assert!(claim.fencing_token > 0);
    database.cleanup().await;
}

#[tokio::test]
async fn worker_pool_executes_steps_and_process_restart_resumes_expired_work() {
    let database = support::TestDatabase::migrated().await;
    let operator_token = database.provision_test_operator().await;
    let expected_verifier =
        agentrix_coordinator::operator_auth::verifier_for_token(&operator_token)
            .expect("test operator token format");
    let process_options = PgConnectOptions::from_str(&database.connection_url())
        .unwrap()
        .options([("statement_timeout", "30000")]);
    let process_pool = PgPoolOptions::new()
        .max_connections(1)
        .connect_with(process_options)
        .await
        .unwrap();
    let process_repository = WorkflowRepository::new(process_pool);
    let (_, persisted_verifier, _) = process_repository
        .operator_authority()
        .await
        .unwrap()
        .expect("process connection sees test operator authority");
    assert_eq!(persisted_verifier, expected_verifier);
    process_repository.close().await;
    let (run_id, step_ids) = create_workflow(&database.repository, 2).await;
    let first_claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    database
        .repository
        .complete_step(&first_claim, json!({"result": "persisted"}))
        .await
        .unwrap();

    let abandoned_claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(abandoned_claim.step_id, step_ids[1]);
    sqlx::query("UPDATE workflow_steps SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(step_ids[1].as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();

    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    drop(listener);
    let mut coordinator = start_executing_coordinator(address, &database.connection_url());
    wait_until_ready(address, &mut coordinator).await;
    wait_until_workflow_readable(address, &mut coordinator, run_id, &operator_token).await;
    let http_client = reqwest::Client::builder().no_proxy().build().unwrap();
    let empty = http_client
        .post(format!("http://{address}/v1/workflows"))
        .bearer_auth(&operator_token)
        .json(&json!({"name": "empty", "input": {}, "steps": []}))
        .send()
        .await
        .unwrap();
    assert_eq!(empty.status(), StatusCode::BAD_REQUEST);
    let missing_handler = http_client
        .post(format!("http://{address}/v1/workflows"))
        .bearer_auth(&operator_token)
        .json(&json!({
            "name": "missing-handler",
            "input": {},
            "steps": [{"name": "step", "input": {}}]
        }))
        .send()
        .await
        .unwrap();
    assert_eq!(missing_handler.status(), StatusCode::BAD_REQUEST);
    let auth_probe = http_client
        .get(format!("http://{address}/v1/approvals"))
        .bearer_auth(&operator_token)
        .send()
        .await
        .unwrap();
    assert_eq!(auth_probe.status(), StatusCode::OK);
    let submitted = http_client
        .post(format!("http://{address}/v1/workflows"))
        .bearer_auth(&operator_token)
        .json(&json!({
            "name": "http-execution",
            "input": {},
            "steps": [{"name": "copy", "handler_id": "json.identity", "input": {"submitted": true}}]
        }))
        .send()
        .await
        .unwrap();
    let status = submitted.status();
    let response_body = submitted.text().await.unwrap();
    assert_eq!(status, StatusCode::CREATED, "{response_body}");
    let submitted_id: serde_json::Value = serde_json::from_str(&response_body).unwrap();
    let submitted_run_id: RunId = submitted_id["id"].as_str().unwrap().parse().unwrap();
    timeout(Duration::from_secs(10), async {
        loop {
            let recovered = database
                .repository
                .get_workflow(run_id)
                .await
                .is_ok_and(|workflow| workflow.status == WorkflowStatus::Completed);
            let submitted_complete = database
                .repository
                .get_workflow(submitted_run_id)
                .await
                .is_ok_and(|workflow| workflow.status == WorkflowStatus::Completed);
            if recovered && submitted_complete {
                break;
            }
            assert!(
                coordinator.try_wait().unwrap().is_none(),
                "coordinator exited before resuming persisted work"
            );
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("coordinator resumes expired work within the deadline");

    let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    assert_eq!(steps[0].status, StepStatus::Completed);
    assert_eq!(steps[0].output, Some(json!({"result": "persisted"})));
    assert_eq!(steps[1].status, StepStatus::Completed);
    assert_eq!(steps[1].output, Some(json!({"ordinal": 1})));
    let attempts = database
        .repository
        .list_attempts(run_id, step_ids[1], 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 2);
    assert_eq!(attempts[0].status, AttemptStatus::Abandoned);
    assert_eq!(attempts[1].status, AttemptStatus::Succeeded);
    assert!(attempts[1].fencing_token > attempts[0].fencing_token);
    let events = database
        .repository
        .list_events(run_id, 100, None)
        .await
        .unwrap();
    assert!(
        events
            .windows(2)
            .all(|pair| pair[0].sequence < pair[1].sequence)
    );
    assert_eq!(events.last().unwrap().event_type, "workflow.completed");
    let submitted_steps = database
        .repository
        .list_steps(submitted_run_id, 10, 0)
        .await
        .unwrap();
    assert_eq!(submitted_steps[0].output, Some(json!({"submitted": true})));
    assert_eq!(
        database
            .repository
            .list_attempts(submitted_run_id, submitted_steps[0].id, 10)
            .await
            .unwrap()
            .len(),
        1
    );

    stop_coordinator(&mut coordinator);
    database.cleanup().await;
}

#[cfg(feature = "test-support")]
#[tokio::test]
async fn process_kill_during_handler_recovers_expired_step_after_restart() {
    use agentrix_core::retry::{HandlerRetrySafety, RetryPolicy};

    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "process-kill-recovery".to_owned(),
            input: json!({}),
            steps: vec![StepCreate {
                id: step_id,
                name: "delayed".to_owned(),
                handler_id: Some("test.delay".to_owned()),
                input: Some(json!({"duration_ms": 10_000})),
                retry_policy: RetryPolicy {
                    handler_safety: HandlerRetrySafety::Pure,
                    ..RetryPolicy::default()
                },
            }],
        })
        .await
        .unwrap();

    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    drop(listener);
    let mut coordinator = start_executing_coordinator(address, &database.connection_url());
    wait_until_ready(address, &mut coordinator).await;
    timeout(Duration::from_secs(10), async {
        loop {
            let events = database
                .repository
                .list_events(run_id, 100, None)
                .await
                .unwrap();
            if events
                .iter()
                .any(|event| event.event_type == "step.handler_invocation_started")
            {
                break;
            }
            assert!(
                coordinator.try_wait().unwrap().is_none(),
                "coordinator exited before invoking the test handler"
            );
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("first worker begins the delayed handler");

    stop_coordinator(&mut coordinator);
    timeout(Duration::from_secs(8), async {
        loop {
            let expired: bool = sqlx::query_scalar(
                "SELECT lease_expires_at <= clock_timestamp() FROM workflow_steps WHERE id = $1",
            )
            .bind(step_id.as_uuid())
            .fetch_one(database.repository.pool())
            .await
            .unwrap();
            if expired {
                break;
            }
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("killed worker lease expires in PostgreSQL");

    let mut restarted = start_executing_coordinator(address, &database.connection_url());
    wait_until_ready(address, &mut restarted).await;
    timeout(Duration::from_secs(20), async {
        loop {
            let workflow = database.repository.get_workflow(run_id).await.unwrap();
            if workflow.status == WorkflowStatus::Completed {
                break;
            }
            assert!(
                restarted.try_wait().unwrap().is_none(),
                "restarted coordinator exited before completing recovered work"
            );
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("restarted coordinator completes recovered work");

    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 2);
    assert_eq!(attempts[0].status, AttemptStatus::Abandoned);
    assert_eq!(attempts[1].status, AttemptStatus::Succeeded);
    assert!(attempts[1].fencing_token > attempts[0].fencing_token);
    assert_eq!(
        database.repository.list_steps(run_id, 10, 0).await.unwrap()[0].output,
        Some(json!({"waited_ms": 10_000}))
    );

    stop_coordinator(&mut restarted);
    database.cleanup().await;
}

#[cfg(feature = "test-support")]
#[tokio::test]
async fn process_kill_after_confirmed_effect_uses_evidence_without_reexecution() {
    use agentrix_core::retry::{ExternalOperationStatus, HandlerRetrySafety, RetryPolicy};

    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "confirmed-effect-recovery".to_owned(),
            input: json!({}),
            steps: vec![StepCreate {
                id: step_id,
                name: "effect".to_owned(),
                handler_id: Some("test.confirmed_then_wait".to_owned()),
                input: Some(json!({"duration_ms": 10_000})),
                retry_policy: RetryPolicy {
                    handler_safety: HandlerRetrySafety::Reconciliable,
                    ..RetryPolicy::default()
                },
            }],
        })
        .await
        .unwrap();

    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    drop(listener);
    let mut coordinator = start_executing_coordinator(address, &database.connection_url());
    wait_until_ready(address, &mut coordinator).await;
    timeout(Duration::from_secs(10), async {
        loop {
            let events = database
                .repository
                .list_events(run_id, 100, None)
                .await
                .unwrap();
            if events.iter().any(|event| {
                event.event_type == "external_operation.outcome_observed"
                    && event.new_status.as_deref() == Some("CONFIRMED_APPLIED")
            }) {
                break;
            }
            assert!(
                coordinator.try_wait().unwrap().is_none(),
                "coordinator exited before confirming the test effect"
            );
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("effect evidence commits before handler return");

    stop_coordinator(&mut coordinator);
    timeout(Duration::from_secs(8), async {
        loop {
            let expired: bool = sqlx::query_scalar(
                "SELECT lease_expires_at <= clock_timestamp() FROM workflow_steps WHERE id = $1",
            )
            .bind(step_id.as_uuid())
            .fetch_one(database.repository.pool())
            .await
            .unwrap();
            if expired {
                break;
            }
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("killed worker lease expires after the effect evidence commit");

    let mut restarted = start_executing_coordinator(address, &database.connection_url());
    wait_until_ready(address, &mut restarted).await;
    timeout(Duration::from_secs(10), async {
        loop {
            let workflow = database.repository.get_workflow(run_id).await.unwrap();
            if workflow.status == WorkflowStatus::Completed {
                break;
            }
            assert!(
                restarted.try_wait().unwrap().is_none(),
                "restarted coordinator exited before evidence recovery"
            );
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("restarted coordinator completes from confirmed effect evidence");

    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(attempts.len(), 1);
    assert_eq!(attempts[0].status, AttemptStatus::Succeeded);
    let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    assert_eq!(steps[0].status, StepStatus::Completed);
    assert_eq!(steps[0].output, Some(json!({"confirmed_effect": true})));
    assert_eq!(
        database
            .repository
            .get_external_operation(run_id, step_id)
            .await
            .unwrap()
            .status,
        ExternalOperationStatus::ConfirmedApplied
    );
    let events = database
        .repository
        .list_events(run_id, 100, None)
        .await
        .unwrap();
    assert_eq!(
        events
            .iter()
            .filter(|event| event.event_type == "step.handler_invocation_started")
            .count(),
        1
    );
    assert!(
        events
            .iter()
            .any(|event| event.event_type == "step.completed_from_external_evidence")
    );

    stop_coordinator(&mut restarted);
    database.cleanup().await;
}

#[cfg(feature = "test-support")]
#[tokio::test]
async fn process_kill_after_workflow_commit_leaves_submission_ambiguous_and_durable() {
    let database = support::TestDatabase::migrated().await;
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    drop(listener);
    let mut coordinator = start_persistent_coordinator(address, &database.connection_url(), true);
    wait_until_ready(address, &mut coordinator).await;

    let body = r#"{"name":"commit-before-response","input":{},"steps":[]}"#;
    let request = tokio::spawn(http_request(address, "POST", "/v1/workflows", Some(body)));
    let workflow_id = timeout(Duration::from_secs(10), async {
        loop {
            if let Some(id) = sqlx::query_scalar::<_, uuid::Uuid>(
                "SELECT id FROM workflow_runs WHERE name = 'commit-before-response'",
            )
            .fetch_optional(database.repository.pool())
            .await
            .unwrap()
            {
                break id;
            }
            assert!(
                coordinator.try_wait().unwrap().is_none(),
                "coordinator exited before committing workflow creation"
            );
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("workflow creation commits before the response pause");

    assert!(
        !request.is_finished(),
        "the response must remain unacknowledged"
    );
    stop_coordinator(&mut coordinator);
    let response = timeout(Duration::from_secs(5), request)
        .await
        .expect("terminated coordinator closes the pending request")
        .unwrap();
    assert!(
        response.is_err() || !response.unwrap().starts_with("HTTP/1.1 201"),
        "the client must not observe a successful create response"
    );

    let mut restarted = start_persistent_coordinator(address, &database.connection_url(), false);
    wait_until_ready(address, &mut restarted).await;
    let workflow = database
        .repository
        .get_workflow(RunId::from_uuid(workflow_id))
        .await
        .unwrap();
    assert_eq!(workflow.status, WorkflowStatus::Pending);
    let response = http_request(
        address,
        "GET",
        &format!("/v1/workflows/{workflow_id}"),
        None,
    )
    .await
    .unwrap();
    assert!(response.starts_with("HTTP/1.1 200"));

    stop_coordinator(&mut restarted);
    database.cleanup().await;
}

#[tokio::test]
async fn worker_pool_persists_handler_panics_and_enforces_handler_deadlines() {
    let database = support::TestDatabase::migrated().await;
    let (panic_run_id, _) = create_workflow(&database.repository, 1).await;
    let (timeout_run_id, _) = create_workflow(&database.repository, 1).await;
    let (missing_run_id, _) = create_workflow(&database.repository, 1).await;
    let (invalid_input_run_id, _) = create_workflow(&database.repository, 1).await;
    let panic_step = database
        .repository
        .list_steps(panic_run_id, 10, 0)
        .await
        .unwrap()[0]
        .id;
    let timeout_step = database
        .repository
        .list_steps(timeout_run_id, 10, 0)
        .await
        .unwrap()[0]
        .id;
    let missing_step = database
        .repository
        .list_steps(missing_run_id, 10, 0)
        .await
        .unwrap()[0]
        .id;
    let invalid_input_step = database
        .repository
        .list_steps(invalid_input_run_id, 10, 0)
        .await
        .unwrap()[0]
        .id;
    sqlx::query("UPDATE workflow_steps SET handler_id = 'test.panic', retry_policy = jsonb_set(retry_policy, '{handler_safety}', '\"PURE\"'::jsonb) WHERE id = $1")
        .bind(panic_step.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();
    sqlx::query("UPDATE workflow_steps SET handler_id = 'test.wait', retry_policy = jsonb_set(retry_policy, '{handler_safety}', '\"PURE\"'::jsonb) WHERE id = $1")
        .bind(timeout_step.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();
    sqlx::query("UPDATE workflow_steps SET handler_id = 'test.missing' WHERE id = $1")
        .bind(missing_step.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();
    sqlx::query("UPDATE workflow_steps SET handler_id = 'test.typed' WHERE id = $1")
        .bind(invalid_input_step.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();

    let mut handlers = reference_handlers().unwrap();
    handlers
        .register_with_safety("test.panic", HandlerRetrySafety::Pure, panic_handler)
        .unwrap();
    handlers
        .register_with_safety("test.wait", HandlerRetrySafety::Pure, wait_forever)
        .unwrap();
    handlers
        .register("test.typed", typed_string_handler)
        .unwrap();
    let config = ExecutionConfig {
        concurrency: 4,
        poll_interval: Duration::from_millis(20),
        lease_duration: Duration::from_secs(6),
        heartbeat_interval: Duration::from_secs(1),
        handler_timeout: Duration::from_secs(1),
        shutdown_timeout: Duration::from_secs(2),
    };
    let workers = WorkerPool::start(database.repository.clone(), handlers, config).unwrap();

    timeout(Duration::from_secs(5), async {
        loop {
            let panic_workflow = database
                .repository
                .get_workflow(panic_run_id)
                .await
                .unwrap();
            let timeout_workflow = database
                .repository
                .get_workflow(timeout_run_id)
                .await
                .unwrap();
            let missing_workflow = database
                .repository
                .get_workflow(missing_run_id)
                .await
                .unwrap();
            let invalid_input_workflow = database
                .repository
                .get_workflow(invalid_input_run_id)
                .await
                .unwrap();
            if panic_workflow.status == WorkflowStatus::Failed
                && timeout_workflow.status == WorkflowStatus::Failed
                && missing_workflow.status == WorkflowStatus::Failed
                && invalid_input_workflow.status == WorkflowStatus::Failed
            {
                break;
            }
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("handler failure outcomes are durably persisted");
    assert_eq!(
        database
            .repository
            .list_steps(panic_run_id, 10, 0)
            .await
            .unwrap()[0]
            .error_code
            .as_deref(),
        Some("handler_panicked")
    );
    assert_eq!(
        database
            .repository
            .list_steps(timeout_run_id, 10, 0)
            .await
            .unwrap()[0]
            .error_code
            .as_deref(),
        Some("handler_timeout")
    );
    assert_eq!(
        database
            .repository
            .list_steps(missing_run_id, 10, 0)
            .await
            .unwrap()[0]
            .error_code
            .as_deref(),
        Some("handler_not_found")
    );
    assert_eq!(
        database
            .repository
            .list_steps(invalid_input_run_id, 10, 0)
            .await
            .unwrap()[0]
            .error_code
            .as_deref(),
        Some("invalid_input")
    );
    assert!(workers.shutdown().await);
    database.cleanup().await;
}

#[tokio::test]
async fn bounded_worker_pool_executes_multiple_workflows_without_losing_order() {
    let database = support::TestDatabase::migrated().await;
    let mut created = Vec::with_capacity(4);
    for count in 0..4 {
        created.push(create_workflow(&database.repository, count + 1).await);
    }
    let config = ExecutionConfig {
        concurrency: 3,
        poll_interval: Duration::from_millis(20),
        lease_duration: Duration::from_secs(6),
        heartbeat_interval: Duration::from_secs(1),
        handler_timeout: Duration::from_secs(2),
        shutdown_timeout: Duration::from_secs(2),
    };
    let workers = WorkerPool::start(
        database.repository.clone(),
        reference_handlers().unwrap(),
        config,
    )
    .unwrap();
    timeout(Duration::from_secs(10), async {
        loop {
            let mut all_completed = true;
            for (run_id, _) in &created {
                all_completed &= database
                    .repository
                    .get_workflow(*run_id)
                    .await
                    .is_ok_and(|workflow| workflow.status == WorkflowStatus::Completed);
            }
            if all_completed {
                break;
            }
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("bounded workers complete every submitted workflow");
    for (run_id, step_ids) in &created {
        let steps = database
            .repository
            .list_steps(*run_id, 10, 0)
            .await
            .unwrap();
        assert_eq!(steps.len(), step_ids.len());
        assert!(
            steps
                .iter()
                .all(|step| step.status == StepStatus::Completed)
        );
        assert!(
            steps
                .windows(2)
                .all(|pair| pair[0].ordinal < pair[1].ordinal)
        );
        assert_eq!(
            steps
                .iter()
                .map(|step| step.output.clone())
                .collect::<Vec<_>>(),
            steps
                .iter()
                .map(|step| step.input.clone())
                .collect::<Vec<_>>()
        );
        let events = database
            .repository
            .list_events(*run_id, 100, None)
            .await
            .unwrap();
        let claim_order: Vec<_> = events
            .iter()
            .filter(|event| event.event_type == "step.lease_claimed")
            .map(|event| event.step_id.unwrap())
            .collect();
        let completion_order: Vec<_> = events
            .iter()
            .filter(|event| event.event_type == "step.completed")
            .map(|event| event.step_id.unwrap())
            .collect();
        assert_eq!(claim_order, *step_ids);
        assert_eq!(completion_order, *step_ids);
    }
    assert!(workers.shutdown().await);
    database.cleanup().await;
}

#[tokio::test]
async fn cancellation_aborts_active_handler_and_prevents_following_claims() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_ids) = create_workflow(&database.repository, 2).await;
    let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    sqlx::query("UPDATE workflow_steps SET handler_id = 'test.blocked' WHERE id = $1")
        .bind(steps[0].id.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();

    let started = Arc::new(Notify::new());
    let handler_dropped = Arc::new(Notify::new());
    let mut handlers = reference_handlers().unwrap();
    let handler_started = Arc::clone(&started);
    let handler_dropped_signal = Arc::clone(&handler_dropped);
    handlers
        .register("test.blocked", move |_input: Value| {
            let handler_started = Arc::clone(&handler_started);
            let handler_dropped_signal = Arc::clone(&handler_dropped_signal);
            async move {
                let _drop_signal = NotifyOnDrop(handler_dropped_signal);
                handler_started.notify_one();
                std::future::pending::<Result<Value, HandlerError>>().await
            }
        })
        .unwrap();
    let config = ExecutionConfig {
        concurrency: 1,
        poll_interval: Duration::from_millis(20),
        lease_duration: Duration::from_secs(6),
        heartbeat_interval: Duration::from_secs(1),
        handler_timeout: Duration::from_secs(30),
        shutdown_timeout: Duration::from_secs(2),
    };
    let workers = WorkerPool::start(database.repository.clone(), handlers, config).unwrap();
    started.notified().await;
    database.repository.cancel_workflow(run_id).await.unwrap();
    timeout(Duration::from_secs(3), handler_dropped.notified())
        .await
        .expect("worker aborts handler after the cancellation invalidates its lease");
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
            .list_steps(run_id, 10, 0)
            .await
            .unwrap()
            .iter()
            .map(|step| step.status)
            .collect::<Vec<_>>(),
        [StepStatus::Cancelled, StepStatus::Cancelled]
    );
    assert!(workers.shutdown().await);
    assert_eq!(step_ids.len(), 2);
    database.cleanup().await;
}

#[tokio::test]
async fn shutdown_deadline_aborts_active_handler_and_leaves_step_reclaimable() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_ids) = create_workflow(&database.repository, 2).await;
    let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    sqlx::query("UPDATE workflow_steps SET handler_id = 'test.blocked', retry_policy = jsonb_set(retry_policy, '{handler_safety}', '\"PURE\"'::jsonb) WHERE id = $1")
        .bind(steps[0].id.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();

    let started = Arc::new(Notify::new());
    let handler_dropped = Arc::new(Notify::new());
    let mut handlers = reference_handlers().unwrap();
    let handler_started = Arc::clone(&started);
    let handler_dropped_signal = Arc::clone(&handler_dropped);
    handlers
        .register_with_safety(
            "test.blocked",
            HandlerRetrySafety::Pure,
            move |_input: Value| {
                let handler_started = Arc::clone(&handler_started);
                let handler_dropped_signal = Arc::clone(&handler_dropped_signal);
                async move {
                    let _drop_signal = NotifyOnDrop(handler_dropped_signal);
                    handler_started.notify_one();
                    std::future::pending::<Result<Value, HandlerError>>().await
                }
            },
        )
        .unwrap();
    let config = ExecutionConfig {
        concurrency: 1,
        poll_interval: Duration::from_millis(20),
        lease_duration: Duration::from_secs(6),
        heartbeat_interval: Duration::from_secs(1),
        handler_timeout: Duration::from_secs(30),
        shutdown_timeout: Duration::from_secs(1),
    };
    let workers = WorkerPool::start(database.repository.clone(), handlers, config).unwrap();
    started.notified().await;
    assert!(!workers.shutdown().await);
    timeout(Duration::from_secs(2), handler_dropped.notified())
        .await
        .expect("shutdown deadline drops the active handler task");

    let steps_after_shutdown = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    assert_eq!(steps_after_shutdown[0].status, StepStatus::Running);
    assert_eq!(steps_after_shutdown[1].status, StepStatus::Pending);
    assert_eq!(
        database
            .repository
            .list_attempts(run_id, step_ids[0], 10)
            .await
            .unwrap()[0]
            .status,
        AttemptStatus::Running
    );

    sqlx::query("UPDATE workflow_steps SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(step_ids[0].as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();
    let recovered = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(recovered.step_id, step_ids[0]);
    assert_eq!(recovered.attempt_number, 2);
    database
        .repository
        .complete_step(&recovered, json!({"recovered": true}))
        .await
        .unwrap();
    let next = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(next.step_id, step_ids[1]);
    database
        .repository
        .complete_step(&next, json!({"next": true}))
        .await
        .unwrap();
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Completed
    );
    database.cleanup().await;
}

fn start_executing_coordinator(address: SocketAddr, database_url: &str) -> CoordinatorProcess {
    start_coordinator(address, database_url, true, false)
}

#[cfg(feature = "test-support")]
fn start_persistent_coordinator(
    address: SocketAddr,
    database_url: &str,
    hold_after_create_commit: bool,
) -> CoordinatorProcess {
    start_coordinator(address, database_url, false, hold_after_create_commit)
}

fn start_coordinator(
    address: SocketAddr,
    database_url: &str,
    execution_enabled: bool,
    hold_after_create_commit: bool,
) -> CoordinatorProcess {
    let capture_diagnostics = std::env::var_os("AGENTRIX_TEST_CAPTURE_COORDINATOR_STDIO").is_some();
    let mut command = Command::new(env!("CARGO_BIN_EXE_agentrix-coordinator"));
    command
        .env("AGENTRIX_HTTP_ADDR", address.to_string())
        .env("AGENTRIX_PERSISTENCE_MODE", "postgres")
        .env("AGENTRIX_DATABASE_URL", database_url)
        // Test coordinator children must be independent of a developer's Redis configuration.
        .env_remove("AGENTRIX_REDIS_URL")
        .env("AGENTRIX_DATABASE_MIGRATION_MODE", "verify")
        .env(
            "AGENTRIX_EXECUTION_MODE",
            if execution_enabled {
                "enabled"
            } else {
                "disabled"
            },
        )
        .env(
            "AGENTRIX_TEST_HOLD_AFTER_CREATE_COMMIT",
            if hold_after_create_commit { "1" } else { "" },
        )
        .env("AGENTRIX_WORKER_CONCURRENCY", "2")
        .env("AGENTRIX_WORKFLOW_LEASE_SECS", "6")
        .env("AGENTRIX_WORKFLOW_HEARTBEAT_SECS", "1")
        .env("AGENTRIX_STEP_HANDLER_TIMEOUT_SECS", "30")
        .env("AGENTRIX_LOG_FORMAT", "json")
        .stdout(Stdio::null());

    if capture_diagnostics {
        command.stderr(Stdio::piped());
    } else {
        command.stderr(Stdio::null());
    }

    let mut child = command
        .spawn()
        .expect("start execution-enabled coordinator against isolated schema");
    let diagnostics = Arc::new(std::sync::Mutex::new(String::new()));
    if let Some(mut stderr) = child.stderr.take() {
        let diagnostics = Arc::clone(&diagnostics);
        std::thread::spawn(move || {
            use std::io::Read;
            let mut buffer = [0_u8; 4096];
            loop {
                match stderr.read(&mut buffer) {
                    Ok(0) | Err(_) => break,
                    Ok(read) => {
                        let mut captured = diagnostics.lock().expect("diagnostic lock");
                        let remaining = 16 * 1024_usize.saturating_sub(captured.len());
                        if remaining > 0 {
                            captured
                                .push_str(&String::from_utf8_lossy(&buffer[..read.min(remaining)]));
                        }
                    }
                }
            }
        });
    }
    CoordinatorProcess {
        child,
        diagnostics,
        database_url: database_url.to_owned(),
    }
}

struct CoordinatorProcess {
    child: Child,
    diagnostics: Arc<std::sync::Mutex<String>>,
    database_url: String,
}

impl CoordinatorProcess {
    fn try_wait(&mut self) -> std::io::Result<Option<std::process::ExitStatus>> {
        self.child.try_wait()
    }

    fn failure_diagnostics(&self) -> String {
        let captured = self.diagnostics.lock().expect("diagnostic lock").clone();
        captured.replace(&self.database_url, "[REDACTED_DATABASE_URL]")
    }
}

impl Drop for CoordinatorProcess {
    fn drop(&mut self) {
        if self.child.try_wait().ok().flatten().is_none() {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }
}

fn stop_coordinator(coordinator: &mut CoordinatorProcess) {
    let _ = coordinator.child.kill();
    let _ = coordinator.child.wait();
}

async fn http_request(
    address: SocketAddr,
    method: &str,
    path: &str,
    body: Option<&str>,
) -> Result<String, std::io::Error> {
    let mut stream = TcpStream::connect(address).await?;
    let body = body.unwrap_or("");
    let request = format!(
        "{method} {path} HTTP/1.1\r\nHost: {address}\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{body}",
        body.len()
    );
    stream.write_all(request.as_bytes()).await?;
    let mut response = String::new();
    stream.read_to_string(&mut response).await?;
    Ok(response)
}

async fn wait_until_ready(address: SocketAddr, coordinator: &mut CoordinatorProcess) {
    timeout(Duration::from_secs(10), async {
        loop {
            if let Ok(response) = http_request(address, "GET", "/health/ready", None).await
                && response.starts_with("HTTP/1.1 200")
            {
                break;
            }
            assert!(
                coordinator.try_wait().unwrap().is_none(),
                "execution-enabled coordinator exited before becoming ready. stderr: {}",
                coordinator.failure_diagnostics()
            );
            sleep(Duration::from_millis(50)).await;
        }
    })
    .await
    .expect("execution-enabled coordinator becomes ready");
}

async fn wait_until_workflow_readable(
    address: SocketAddr,
    coordinator: &mut CoordinatorProcess,
    run_id: RunId,
    operator_token: &str,
) {
    let client = reqwest::Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(1))
        .build()
        .expect("HTTP client");
    timeout(Duration::from_secs(10), async {
        loop {
            if let Ok(response) = client
                .get(format!("http://{address}/v1/workflows/{run_id}"))
                .bearer_auth(operator_token)
                .send()
                .await
                && response.status().is_success()
            {
                break;
            }
            assert!(
                coordinator.try_wait().unwrap().is_none(),
                "execution-enabled coordinator exited before the test workflow became readable. stderr: {}",
                coordinator.failure_diagnostics()
            );
            sleep(Duration::from_millis(50)).await;
        }
    })
    .await
    .expect("coordinator serves the test's persisted workflow and operator authority");
}

async fn panic_handler(_: Value) -> Result<Value, HandlerError> {
    panic!("test handler panic")
}

async fn wait_forever(_: Value) -> Result<Value, HandlerError> {
    std::future::pending::<Result<Value, HandlerError>>().await
}

async fn typed_string_handler(input: String) -> Result<String, HandlerError> {
    Ok(input)
}

struct NotifyOnDrop(Arc<Notify>);

impl Drop for NotifyOnDrop {
    fn drop(&mut self) {
        self.0.notify_one();
    }
}
