mod support;

use agentrix_coordinator::persistence::{
    PersistenceError, StepCreate, WorkflowCreate, WorkflowRepository,
};
use agentrix_coordinator::{
    app::build_router_with_repository,
    config::{AppConfig, PersistenceMode},
};
use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{AttemptOutcomeCategory, ExecutionErrorCategory, ExternalOperationStatus, RetryPolicy},
    workflow::{AttemptStatus, StepStatus, WorkflowStatus},
};
use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use serde_json::json;
use std::{
    net::{SocketAddr, TcpListener},
    process::{Child, Command, Stdio},
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpStream,
    time::sleep,
};
use tower::ServiceExt;

#[tokio::test]
async fn migrations_apply_idempotently() {
    let database = support::TestDatabase::new().await;
    assert!(matches!(
        database.repository.verify_migrations().await,
        Err(PersistenceError::Migration)
    ));
    database.repository.apply_migrations().await.unwrap();
    database.repository.apply_migrations().await.unwrap();
    database.repository.verify_migrations().await.unwrap();

    assert!(database.repository.ping().await.is_ok());
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_steps_and_creation_events_commit_together_in_order() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let first_step = StepId::new();
    let second_step = StepId::new();
    let created = database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "refund-check".to_owned(),
            input: json!({"order_id": "o-17"}),
            steps: vec![
                StepCreate {
                    id: first_step,
                    name: "load-order".to_owned(),
                    handler_id: None,
                    input: Some(json!({"source": "fixture"})),
                    retry_policy: Default::default(),
                },
                StepCreate {
                    id: second_step,
                    name: "check-policy".to_owned(),
                    handler_id: None,
                    input: None,
                    retry_policy: Default::default(),
                },
            ],
        })
        .await
        .unwrap();

    assert_eq!(created.id, run_id);
    assert_eq!(created.status, WorkflowStatus::Pending);
    assert_eq!(created.version, 1);
    assert_eq!(created.input, json!({"order_id": "o-17"}));

    let steps = database.repository.list_steps(run_id, 50, 0).await.unwrap();
    assert_eq!(steps.len(), 2);
    assert_eq!(steps[0].id, first_step);
    assert_eq!(steps[1].id, second_step);

    let events = database
        .repository
        .list_events(run_id, 50, None)
        .await
        .unwrap();
    assert_eq!(
        events
            .iter()
            .map(|event| event.sequence)
            .collect::<Vec<_>>(),
        [1, 2, 3]
    );
    assert_eq!(events[0].event_type, "workflow.created");
    assert_eq!(events[1].event_type, "step.created");
    assert_eq!(events[1].step_id, Some(first_step));
    assert_eq!(events[2].step_id, Some(second_step));
    let mutation =
        sqlx::query("UPDATE workflow_events SET metadata = '{\"changed\":true}' WHERE id = $1")
            .bind(events[0].id)
            .execute(database.repository.pool())
            .await;
    assert!(mutation.is_err(), "event history must be append-only");

    database.cleanup().await;
}

#[tokio::test]
async fn duplicate_step_ids_are_rejected_without_creating_a_run() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let duplicate_step_id = StepId::new();
    let error = database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "invalid-duplicate-ids".to_owned(),
            input: json!({}),
            steps: vec![
                StepCreate {
                    id: duplicate_step_id,
                    name: "first".to_owned(),
                    handler_id: None,
                    input: None,
                    retry_policy: Default::default(),
                },
                StepCreate {
                    id: duplicate_step_id,
                    name: "second".to_owned(),
                    handler_id: None,
                    input: None,
                    retry_policy: Default::default(),
                },
            ],
        })
        .await
        .unwrap_err();

    assert!(matches!(error, PersistenceError::DuplicateStepId));
    assert!(matches!(
        database.repository.get_workflow(run_id).await,
        Err(PersistenceError::NotFound)
    ));
    database.cleanup().await;
}

#[tokio::test]
async fn duplicate_step_names_are_rejected() {
    let database = support::TestDatabase::migrated().await;
    let error = database
        .repository
        .create_workflow(WorkflowCreate {
            id: RunId::new(),
            name: "duplicate-step-names".to_owned(),
            input: json!({}),
            steps: vec![
                StepCreate {
                    id: StepId::new(),
                    name: "same-name".to_owned(),
                    handler_id: None,
                    input: None,
                    retry_policy: Default::default(),
                },
                StepCreate {
                    id: StepId::new(),
                    name: "same-name".to_owned(),
                    handler_id: None,
                    input: None,
                    retry_policy: Default::default(),
                },
            ],
        })
        .await
        .unwrap_err();

    assert!(matches!(error, PersistenceError::DuplicateStepName));
    database.cleanup().await;
}

#[tokio::test]
async fn database_step_id_conflict_rolls_back_entire_workflow_creation() {
    let database = support::TestDatabase::migrated().await;
    let first_run_id = RunId::new();
    let shared_step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: first_run_id,
            name: "first-run".to_owned(),
            input: json!({}),
            steps: vec![StepCreate {
                id: shared_step_id,
                name: "first-step".to_owned(),
                handler_id: None,
                input: None,
                retry_policy: Default::default(),
            }],
        })
        .await
        .unwrap();

    let second_run_id = RunId::new();
    let result = database
        .repository
        .create_workflow(WorkflowCreate {
            id: second_run_id,
            name: "must-roll-back".to_owned(),
            input: json!({}),
            steps: vec![StepCreate {
                id: shared_step_id,
                name: "duplicate-across-runs".to_owned(),
                handler_id: None,
                input: None,
                retry_policy: Default::default(),
            }],
        })
        .await;
    assert!(matches!(result, Err(PersistenceError::DuplicateStepId)));
    assert!(matches!(
        database.repository.get_workflow(second_run_id).await,
        Err(PersistenceError::NotFound)
    ));
    assert_eq!(
        database
            .repository
            .list_events(first_run_id, 50, None)
            .await
            .unwrap()
            .len(),
        2
    );
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_transitions_update_state_and_append_events_atomically() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "transition-run".to_owned(),
            input: json!({}),
            steps: vec![],
        })
        .await
        .unwrap();

    let running = database
        .repository
        .transition_workflow(run_id, 1, WorkflowStatus::Running, None, None)
        .await
        .unwrap();
    assert_eq!(running.status, WorkflowStatus::Running);
    assert_eq!(running.version, 2);

    let repeated = database
        .repository
        .transition_workflow(run_id, 2, WorkflowStatus::Running, None, None)
        .await
        .unwrap();
    assert_eq!(repeated.version, 2);

    let completed = database
        .repository
        .transition_workflow(
            run_id,
            2,
            WorkflowStatus::Completed,
            Some(json!({"ok": true})),
            None,
        )
        .await
        .unwrap();
    assert_eq!(completed.status, WorkflowStatus::Completed);
    assert_eq!(completed.version, 3);
    assert_eq!(completed.output, Some(json!({"ok": true})));

    let conflict = database
        .repository
        .transition_workflow(run_id, 2, WorkflowStatus::Failed, None, None)
        .await
        .unwrap_err();
    assert!(matches!(conflict, PersistenceError::VersionConflict));

    let illegal = database
        .repository
        .transition_workflow(run_id, 3, WorkflowStatus::Failed, None, None)
        .await
        .unwrap_err();
    assert!(matches!(illegal, PersistenceError::InvalidTransition));

    let events = database
        .repository
        .list_events(run_id, 50, None)
        .await
        .unwrap();
    assert_eq!(events.len(), 3);
    assert_eq!(
        events
            .iter()
            .map(|event| event.sequence)
            .collect::<Vec<_>>(),
        [1, 2, 3]
    );
    assert_eq!(events[1].new_status.as_deref(), Some("RUNNING"));
    assert_eq!(events[2].new_status.as_deref(), Some("COMPLETED"));
    database.cleanup().await;
}

#[tokio::test]
async fn step_transitions_are_ordered_with_workflow_events() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "step-transition-run".to_owned(),
            input: json!({}),
            steps: vec![StepCreate {
                id: step_id,
                name: "step-one".to_owned(),
                handler_id: None,
                input: None,
                retry_policy: Default::default(),
            }],
        })
        .await
        .unwrap();
    let pending_workflow_step_change = database
        .repository
        .transition_step(run_id, step_id, 1, StepStatus::Running, None, None)
        .await
        .unwrap_err();
    assert!(matches!(
        pending_workflow_step_change,
        PersistenceError::InvalidTransition
    ));
    database
        .repository
        .transition_workflow(run_id, 1, WorkflowStatus::Running, None, None)
        .await
        .unwrap();

    let running = database
        .repository
        .transition_step(run_id, step_id, 1, StepStatus::Running, None, None)
        .await
        .unwrap();
    assert_eq!(running.status, StepStatus::Running);
    assert_eq!(running.version, 2);
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    let completed = database
        .repository
        .complete_step(&claim, json!({"ok": true}))
        .await
        .unwrap();
    assert_eq!(completed.status, StepStatus::Completed);
    assert_eq!(completed.output, Some(json!({"ok": true})));

    let events = database
        .repository
        .list_events(run_id, 50, None)
        .await
        .unwrap();
    assert!(
        events
            .windows(2)
            .all(|pair| pair[0].sequence < pair[1].sequence)
    );
    assert_eq!(events[2].event_type, "workflow.transitioned");
    assert_eq!(events[3].step_id, Some(step_id));
    assert!(
        events
            .iter()
            .any(|event| event.event_type == "step.completed")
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
    let terminal_transition = database
        .repository
        .transition_step(run_id, step_id, 3, StepStatus::Failed, None, None)
        .await
        .unwrap_err();
    assert!(matches!(
        terminal_transition,
        PersistenceError::InvalidTransition
    ));
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_transition_rolls_back_when_event_append_fails() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "rollback-transition".to_owned(),
            input: json!({}),
            steps: vec![],
        })
        .await
        .unwrap();
    sqlx::query(
        "CREATE FUNCTION fail_workflow_transition_event() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.event_type = 'workflow.transitioned' THEN RAISE EXCEPTION 'forced rollback'; END IF; RETURN NEW; END; $$",
    )
    .execute(database.repository.pool())
    .await
    .unwrap();
    sqlx::query(
        "CREATE TRIGGER fail_workflow_transition BEFORE INSERT ON workflow_events FOR EACH ROW EXECUTE FUNCTION fail_workflow_transition_event()",
    )
    .execute(database.repository.pool())
    .await
    .unwrap();

    let error = database
        .repository
        .transition_workflow(run_id, 1, WorkflowStatus::Running, None, None)
        .await
        .unwrap_err();
    assert!(matches!(error, PersistenceError::Database));
    let workflow = database.repository.get_workflow(run_id).await.unwrap();
    assert_eq!(workflow.status, WorkflowStatus::Pending);
    assert_eq!(workflow.version, 1);
    assert_eq!(
        database
            .repository
            .list_events(run_id, 50, None)
            .await
            .unwrap()
            .len(),
        1
    );
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_http_routes_create_and_query_without_echoing_input() {
    let database = support::TestDatabase::migrated().await;
    let config = AppConfig {
        persistence_mode: PersistenceMode::Postgres,
        ..AppConfig::default()
    };
    let app = build_router_with_repository(config, Some(database.repository.clone()));

    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/v1/workflows")
                .header("content-type", "application/json")
                .body(Body::from(
                    r#"{"name":"http-run","input":{"api_token":"do-not-echo"},"steps":[{"name":"fetch"}]}"#,
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::CREATED);
    let response_body = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
    let response_json: serde_json::Value = serde_json::from_slice(&response_body).unwrap();
    assert!(!response_json.to_string().contains("do-not-echo"));
    let run_id = response_json["id"].as_str().unwrap();
    let step_id = database
        .repository
        .list_steps(run_id.parse().unwrap(), 10, 0)
        .await
        .unwrap()[0]
        .id;

    let workflow_response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!("/v1/workflows/{run_id}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(workflow_response.status(), StatusCode::OK);
    let steps_response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!("/v1/workflows/{run_id}/steps?limit=1&offset=0"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(steps_response.status(), StatusCode::OK);
    let steps_body = to_bytes(steps_response.into_body(), 1024 * 1024)
        .await
        .unwrap();
    let steps_json: serde_json::Value = serde_json::from_slice(&steps_body).unwrap();
    assert_eq!(steps_json[0]["id"], step_id.to_string());
    assert!(steps_json[0].get("input").is_none());

    let events_response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!("/v1/workflows/{run_id}/events?limit=1"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(events_response.status(), StatusCode::OK);
    let first_event_body = to_bytes(events_response.into_body(), 1024 * 1024)
        .await
        .unwrap();
    let first_event: serde_json::Value = serde_json::from_slice(&first_event_body).unwrap();
    assert_eq!(first_event[0]["sequence"], 1);
    let next_event = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!(
                    "/v1/workflows/{run_id}/events?limit=1&after_sequence=1"
                ))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    let next_event_body = to_bytes(next_event.into_body(), 1024 * 1024).await.unwrap();
    let next_event_json: serde_json::Value = serde_json::from_slice(&next_event_body).unwrap();
    assert_eq!(next_event_json[0]["sequence"], 2);
    let malformed_id = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/v1/workflows/not-a-uuid")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(malformed_id.status(), StatusCode::BAD_REQUEST);

    let invalid_page = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!("/v1/workflows/{run_id}/events?offset=0"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(invalid_page.status(), StatusCode::BAD_REQUEST);

    let unknown_field = app
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/v1/workflows")
                .header("content-type", "application/json")
                .body(Body::from(
                    r#"{"name":"invalid","input":{},"untrusted":"never echo this"}"#,
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(unknown_field.status(), StatusCode::BAD_REQUEST);
    let unknown_body = to_bytes(unknown_field.into_body(), 1024).await.unwrap();
    assert!(!String::from_utf8_lossy(&unknown_body).contains("never echo this"));
    database.cleanup().await;
}

#[tokio::test]
async fn persistent_readiness_degrades_when_database_pool_is_closed() {
    let database = support::TestDatabase::migrated().await;
    let config = AppConfig {
        persistence_mode: PersistenceMode::Postgres,
        ..AppConfig::default()
    };
    let app = build_router_with_repository(config, Some(database.repository.clone()));
    database.repository.close().await;
    let response = app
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
async fn workflow_creation_rejects_oversized_aggregate_payloads() {
    let database = support::TestDatabase::migrated().await;
    let too_large = "s".repeat(1_048_000);
    let result = database
        .repository
        .create_workflow(WorkflowCreate {
            id: RunId::new(),
            name: "oversized-payload".to_owned(),
            input: json!({"payload": too_large}),
            steps: vec![StepCreate {
                id: StepId::new(),
                name: "large-step-input".to_owned(),
                handler_id: None,
                input: Some(json!({"padding": "x".repeat(100_000)})),
                retry_policy: Default::default(),
            }],
        })
        .await;
    assert!(matches!(result, Err(PersistenceError::PayloadTooLarge)));
    database.cleanup().await;
}

#[tokio::test]
async fn concurrent_workflow_transitions_have_one_winner_for_a_version() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "concurrent-run".to_owned(),
            input: json!({}),
            steps: vec![],
        })
        .await
        .unwrap();

    let first_repository = database.repository.clone();
    let second_repository = database.repository.clone();
    let (first, second) = tokio::join!(
        first_repository.transition_workflow(run_id, 1, WorkflowStatus::Running, None, None),
        second_repository.transition_workflow(run_id, 1, WorkflowStatus::Running, None, None),
    );
    assert_eq!(usize::from(first.is_ok()) + usize::from(second.is_ok()), 1);
    assert!(matches!(
        if first.is_err() {
            first.unwrap_err()
        } else {
            second.unwrap_err()
        },
        PersistenceError::VersionConflict | PersistenceError::InvalidTransition
    ));
    let events = database
        .repository
        .list_events(run_id, 50, None)
        .await
        .unwrap();
    assert_eq!(events.len(), 2);
    assert_eq!(events[1].sequence, 2);
    database.cleanup().await;
}

#[tokio::test]
async fn generic_transition_apis_reject_cancellation_without_execution_cleanup() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let first_step_id = StepId::new();
    let second_step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "guarded-cancellation".to_owned(),
            input: json!({}),
            steps: vec![
                StepCreate {
                    id: first_step_id,
                    name: "first".to_owned(),
                    handler_id: Some("json.identity".to_owned()),
                    input: Some(json!({})),
                    retry_policy: RetryPolicy::default(),
                },
                StepCreate {
                    id: second_step_id,
                    name: "second".to_owned(),
                    handler_id: Some("json.identity".to_owned()),
                    input: Some(json!({})),
                    retry_policy: RetryPolicy::default(),
                },
            ],
        })
        .await
        .unwrap();
    database
        .repository
        .transition_workflow(run_id, 1, WorkflowStatus::Running, None, None)
        .await
        .unwrap();

    assert!(matches!(
        database
            .repository
            .transition_step(run_id, second_step_id, 1, StepStatus::Cancelled, None, None,)
            .await,
        Err(PersistenceError::InvalidTransition)
    ));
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
            .transition_workflow(run_id, 2, WorkflowStatus::Completed, None, None)
            .await,
        Err(PersistenceError::InvalidTransition)
    ));
    assert!(matches!(
        database
            .repository
            .transition_step(run_id, first_step_id, 1, StepStatus::Completed, None, None)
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
    let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    assert_eq!(steps[0].status, StepStatus::Pending);
    assert_eq!(steps[1].status, StepStatus::Pending);

    let cancelled = database.repository.cancel_workflow(run_id).await.unwrap();
    assert_eq!(cancelled.status, WorkflowStatus::Cancelled);
    let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    assert!(
        steps
            .iter()
            .all(|step| step.status == StepStatus::Cancelled)
    );
    let events = database
        .repository
        .list_events(run_id, 50, None)
        .await
        .unwrap();
    assert!(
        events
            .windows(2)
            .all(|pair| pair[0].sequence < pair[1].sequence)
    );
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_metadata_survives_repository_recreation() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "durable-run".to_owned(),
            input: json!({"stable": true}),
            steps: vec![],
        })
        .await
        .unwrap();

    let pool = database.repository.pool().clone();
    let reopened = WorkflowRepository::new(pool);
    let recovered = reopened.get_workflow(run_id).await.unwrap();
    assert_eq!(recovered.input, json!({"stable": true}));
    assert_eq!(
        reopened.list_events(run_id, 50, None).await.unwrap().len(),
        1
    );
    database.cleanup().await;
}

#[tokio::test]
async fn coordinator_restart_keeps_workflow_queryable() {
    let database = support::TestDatabase::migrated().await;
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    drop(listener);

    let mut coordinator = start_coordinator(address, &database.connection_url());
    wait_until_ready(address, &mut coordinator).await;
    assert!(
        http_request(address, "GET", "/health/live", None)
            .await
            .unwrap()
            .starts_with("HTTP/1.1 200")
    );
    assert!(
        http_request(address, "GET", "/version", None)
            .await
            .unwrap()
            .contains(r#""version":"0.1.0""#)
    );
    let created = http_request(
        address,
        "POST",
        "/v1/workflows",
        Some(
            r#"{"name":"restart-proof","input":{"persisted":true},"steps":[{"name":"step-survives-restart","input":{"checkpoint":"untouched"}}]}"#,
        ),
    )
    .await
    .unwrap();
    assert!(created.starts_with("HTTP/1.1 201"), "{created}");
    let body = created.split("\r\n\r\n").nth(1).unwrap();
    let response: serde_json::Value = serde_json::from_str(body).unwrap();
    let run_id = response["id"].as_str().unwrap();

    stop_coordinator(&mut coordinator);
    coordinator = start_coordinator(address, &database.connection_url());
    wait_until_ready(address, &mut coordinator).await;
    let recovered = http_request(address, "GET", &format!("/v1/workflows/{run_id}"), None)
        .await
        .unwrap();
    assert!(recovered.starts_with("HTTP/1.1 200"), "{recovered}");
    assert!(recovered.contains(r#""name":"restart-proof""#));
    assert!(recovered.contains(r#""status":"PENDING""#));
    let steps = http_request(
        address,
        "GET",
        &format!("/v1/workflows/{run_id}/steps"),
        None,
    )
    .await
    .unwrap();
    assert!(steps.starts_with("HTTP/1.1 200"));
    assert!(steps.contains(r#""name":"step-survives-restart""#));
    let history = http_request(
        address,
        "GET",
        &format!("/v1/workflows/{run_id}/events"),
        None,
    )
    .await
    .unwrap();
    assert!(history.starts_with("HTTP/1.1 200"));
    assert!(history.contains(r#""event_type":"workflow.created""#));

    stop_coordinator(&mut coordinator);
    database.cleanup().await;
}

struct CoordinatorProcess(Child);

impl Drop for CoordinatorProcess {
    fn drop(&mut self) {
        if self.0.try_wait().ok().flatten().is_none() {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
}

fn start_coordinator(address: SocketAddr, database_url: &str) -> CoordinatorProcess {
    CoordinatorProcess(
        Command::new(env!("CARGO_BIN_EXE_agentrix-coordinator"))
            .env("AGENTRIX_HTTP_ADDR", address.to_string())
            .env("AGENTRIX_PERSISTENCE_MODE", "postgres")
            .env("AGENTRIX_DATABASE_URL", database_url)
            .env("AGENTRIX_LOG_FORMAT", "json")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("start coordinator against isolated test schema"),
    )
}

async fn wait_until_ready(address: SocketAddr, child: &mut CoordinatorProcess) {
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        if let Ok(response) = http_request(address, "GET", "/health/ready", None).await
            && response.starts_with("HTTP/1.1 200")
        {
            return;
        }
        assert!(
            child.0.try_wait().unwrap().is_none(),
            "coordinator exited before becoming ready"
        );
        assert!(
            Instant::now() < deadline,
            "coordinator did not become ready"
        );
        sleep(Duration::from_millis(50)).await;
    }
}

fn stop_coordinator(child: &mut CoordinatorProcess) {
    let _ = child.0.kill();
    let _ = child.0.wait();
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

#[tokio::test]
async fn external_operation_http_resolution_is_versioned_and_hides_operation_key() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: format!("resolution-{run_id}"),
            input: json!({}),
            steps: vec![StepCreate {
                id: step_id,
                name: "refund".to_owned(),
                handler_id: Some("test.refund".to_owned()),
                input: Some(json!({})),
                retry_policy: RetryPolicy::default(),
            }],
        })
        .await
        .unwrap();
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
        .fail_step_with_retry(
            &claim,
            AttemptStatus::Failed,
            "provider_timeout",
            ExecutionErrorCategory::Timeout,
            AttemptOutcomeCategory::Ambiguous,
            false,
        )
        .await
        .unwrap();
    let operation = database
        .repository
        .get_external_operation(run_id, step_id)
        .await
        .unwrap();
    assert_eq!(operation.status, ExternalOperationStatus::Unknown);

    let app = build_router_with_repository(
        AppConfig {
            persistence_mode: PersistenceMode::Postgres,
            ..AppConfig::default()
        },
        Some(database.repository.clone()),
    );
    let operation_path = format!("/v1/workflows/{run_id}/steps/{step_id}/external-operation");
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(&operation_path)
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let response_body = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
    let response_json: serde_json::Value = serde_json::from_slice(&response_body).unwrap();
    assert_eq!(response_json["status"], "UNKNOWN");
    assert!(response_json.get("operation_key").is_none());

    let resolution_request = json!({
        "expected_version": operation.version,
        "status": "CONFIRMED_APPLIED",
        "result": {"refund_id": "refund-1"},
        "evidence": {"operator_ticket": "CASE-1"}
    });
    let resolve_path = format!("/v1/workflows/{run_id}/steps/{step_id}/resolve");
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method("POST")
                .uri(&resolve_path)
                .header("content-type", "application/json")
                .body(Body::from(resolution_request.to_string()))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Completed
    );

    let response = app
        .oneshot(
            Request::builder()
                .method("POST")
                .uri(&resolve_path)
                .header("content-type", "application/json")
                .body(Body::from(resolution_request.to_string()))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::CONFLICT);
    database.cleanup().await;
}
