mod support;

use agentrix_coordinator::{
    app::{build_router_with_execution, build_router_with_repository},
    config::AppConfig,
    execution::{WorkerReadiness, reference_handlers},
    persistence::{StepCreate, WorkflowCreate, WorkflowRepository},
};
use agentrix_core::{RunId, StepId, WorkerId, retry::RetryPolicy};
use agentrix_protocol::worker::{
    DiagnosticOperation, DiagnosticSpan, DiagnosticSpanBatch, DiagnosticStatus, WORKER_PROTOCOL_V1,
    WorkerInstanceId,
};
use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use serde_json::{Value, json};
use tower::ServiceExt;
use uuid::Uuid;

const TOKEN: &str = "test-only-console-worker-token-with-32-bytes";

fn configured_router(database: &support::TestDatabase) -> axum::Router {
    let config = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", database.connection_url().as_str()),
        ("AGENTRIX_EXECUTION_MODE", "remote"),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        ("AGENTRIX_WORKER_AUTH_TOKEN", TOKEN),
    ])
    .unwrap();
    build_router_with_execution(
        config,
        Some(WorkflowRepository::new(database.repository.pool().clone())),
        reference_handlers().unwrap(),
        WorkerReadiness::default(),
    )
}

async fn json_response(response: axum::response::Response) -> (StatusCode, Value) {
    let status = response.status();
    let body = to_bytes(response.into_body(), 2 * 1024 * 1024)
        .await
        .unwrap();
    let value = if body.is_empty() {
        Value::Null
    } else {
        serde_json::from_slice(&body).unwrap()
    };
    (status, value)
}

async fn send_json(router: &axum::Router, request: Request<Body>) -> (StatusCode, Value) {
    json_response(router.clone().oneshot(request).await.unwrap()).await
}

#[tokio::test]
async fn provider_session_exposes_only_its_authenticated_owner_id() {
    let database = support::TestDatabase::migrated().await;
    let token = database.provision_test_operator().await;
    let (owner_id, _, _) = database
        .repository
        .operator_authority()
        .await
        .unwrap()
        .unwrap();
    let config = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", database.connection_url().as_str()),
        ("AGENTRIX_EXECUTION_MODE", "disabled"),
    ])
    .unwrap();
    let router = build_router_with_repository(
        config,
        Some(WorkflowRepository::new(database.repository.pool().clone())),
    );
    let start = router
        .clone()
        .oneshot(
            Request::post("/v1/provider-sessions")
                .header("authorization", format!("Bearer {token}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(start.status(), StatusCode::CREATED);
    let cookie = start
        .headers()
        .get("set-cookie")
        .unwrap()
        .to_str()
        .unwrap()
        .split(';')
        .next()
        .unwrap()
        .to_owned();
    let (_, started) = json_response(start).await;
    assert_eq!(started["owner_id"], owner_id.to_string());

    let current = router
        .oneshot(
            Request::get("/v1/provider-sessions")
                .header("cookie", cookie)
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    let (status, current) = json_response(current).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(current["owner_id"], owner_id.to_string());
    database.cleanup().await;
}

fn authorized_post(path: String, body: Value) -> Request<Body> {
    Request::post(path)
        .header("authorization", format!("Bearer {TOKEN}"))
        .header("content-type", "application/json")
        .body(Body::from(body.to_string()))
        .unwrap()
}

async fn create_identity_workflow(
    router: &axum::Router,
    database: &support::TestDatabase,
) -> (RunId, StepId) {
    let run_id = RunId::new();
    let step_id = StepId::new();
    database
        .repository
        .create_remote_workflow(WorkflowCreate {
            id: run_id,
            name: "console-inspection".to_owned(),
            input: json!({"prompt": "do not send this prompt to the console list"}),
            steps: vec![StepCreate {
                id: step_id,
                name: "identity".to_owned(),
                handler_id: Some("json.identity".to_owned()),
                input: Some(json!({"value": 42})),
                retry_policy: RetryPolicy::default(),
            }],
        })
        .await
        .unwrap();
    let (status, _) = send_json(
        router,
        Request::get(format!("/v1/workflows/{run_id}"))
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    (run_id, step_id)
}

async fn register_and_claim(
    router: &axum::Router,
    workflow_id: RunId,
    worker_id: WorkerId,
) -> (WorkerInstanceId, u64, Value) {
    let instance_id = WorkerInstanceId::new();
    let (status, registration) = send_json(
        router,
        authorized_post(
            "/v1/workers/register".to_owned(),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "worker_id": worker_id,
                "instance_id": instance_id,
                "runtime_version": "test-runtime",
                "capabilities": {
                    "runtime": "rust",
                    "handler_ids": ["json.identity"],
                    "protocol_features": [
                        "registration_v1", "heartbeats_v1", "task_execution_v1"
                    ],
                    "max_concurrency": 1
                },
                "metadata": {"custom_value": "must-not-appear-in-console"}
            }),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{registration}");
    let generation = registration["registration_generation"].as_u64().unwrap();
    let (status, heartbeat) = send_json(
        router,
        authorized_post(
            format!("/v1/workers/{worker_id}/heartbeat"),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "instance_id": instance_id,
                "registration_generation": generation,
                "sequence": 1,
                "status": "ACTIVE",
                "health": {"password": "also-omitted"}
            }),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{heartbeat}");
    let (status, claim) = send_json(
        router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "registration_generation": generation,
                "max_tasks": 1
            }),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{claim}");
    assert_eq!(claim["status"], "assigned");
    assert_eq!(claim["task"]["workflow_id"], workflow_id.to_string());
    (instance_id, generation, claim["task"].clone())
}

#[tokio::test]
async fn workflow_listing_uses_stable_keyset_pages_and_rejects_invalid_filters() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database);
    let mut ids = Vec::new();
    for index in 0..3 {
        let id = RunId::new();
        ids.push(id);
        database
            .repository
            .create_workflow(WorkflowCreate {
                id,
                name: format!("console-list-{index}"),
                input: json!({"prompt": "private"}),
                steps: vec![],
            })
            .await
            .unwrap();
    }
    let fixed_created_at = chrono::DateTime::parse_from_rfc3339("2026-10-25T04:00:00Z")
        .unwrap()
        .with_timezone(&chrono::Utc);
    sqlx::query("UPDATE workflow_runs SET created_at = $1 WHERE id = ANY($2)")
        .bind(fixed_created_at)
        .bind(ids.iter().map(|id| id.as_uuid()).collect::<Vec<_>>())
        .execute(database.repository.pool())
        .await
        .unwrap();

    let (status, first_page) = send_json(
        &router,
        Request::get("/v1/workflows?limit=2&status=PENDING")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{first_page}");
    assert_eq!(first_page["items"].as_array().unwrap().len(), 2);
    assert_eq!(first_page["limit"], 2);
    let cursor = first_page["next_cursor"].as_str().unwrap();
    assert_eq!(cursor.len(), 48, "cursor should be opaque fixed-size hex");
    assert!(first_page["items"][0]["prompt"].is_null());
    assert!(first_page["items"][0]["input"].is_null());
    assert_eq!(first_page["items"][0]["step_count"], 0);
    assert_eq!(first_page["items"][0]["attempt_count"], 0);

    let (status, second_page) = send_json(
        &router,
        Request::get(format!(
            "/v1/workflows?limit=2&cursor={cursor}&status=PENDING"
        ))
        .body(Body::empty())
        .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{second_page}");
    assert_eq!(second_page["items"].as_array().unwrap().len(), 1);
    assert!(second_page["next_cursor"].is_null());

    let first_ids = first_page["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|item| item["id"].as_str().unwrap())
        .collect::<Vec<_>>();
    let second_id = second_page["items"][0]["id"].as_str().unwrap();
    assert!(!first_ids.contains(&second_id));
    let all_ids = first_ids
        .into_iter()
        .chain(std::iter::once(second_id))
        .collect::<Vec<_>>();
    let mut expected = ids.iter().map(ToString::to_string).collect::<Vec<_>>();
    expected.sort_by(|left, right| right.cmp(left));
    assert_eq!(all_ids, expected);

    for path in [
        "/v1/workflows?limit=101",
        "/v1/workflows?status=not-a-status",
        "/v1/workflows?cursor=malformed",
        "/v1/workflows?created_after=2026-10-26T00%3A00%3A00Z&created_before=2026-10-25T00%3A00%3A00Z",
        "/v1/workflows?id=not-a-uuid",
    ] {
        let (status, _) = send_json(&router, Request::get(path).body(Body::empty()).unwrap()).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{path}");
    }

    let (status, exact_id) = send_json(
        &router,
        Request::get(format!("/v1/workflows?id={}", ids[0]))
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{exact_id}");
    assert_eq!(exact_id["items"].as_array().unwrap().len(), 1);
    assert_eq!(exact_id["items"][0]["id"], ids[0].to_string());
    database.cleanup().await;
}

#[tokio::test]
async fn overview_is_bounded_and_worker_console_projection_omits_metadata_and_health() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database);
    let (workflow_id, _step_id) = create_identity_workflow(&router, &database).await;
    let worker_id = WorkerId::new();
    let (_instance_id, _generation, _task) =
        register_and_claim(&router, workflow_id, worker_id).await;

    let (status, overview) = send_json(
        &router,
        Request::get("/v1/console/overview?window_seconds=3600")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{overview}");
    assert_eq!(overview["window_seconds"], 3600);
    assert_eq!(overview["workflow_counts"]["running"], 1);
    assert_eq!(overview["workflow_counts"]["pending"], 0);
    assert_eq!(
        overview["recent_workflows"][0]["id"],
        workflow_id.to_string()
    );
    assert_eq!(overview["worker_counts"]["total"], 1);
    assert_eq!(overview["worker_counts"]["active"], 1);
    assert_eq!(overview["diagnostics"]["span_count"], 0);
    let as_of = chrono::DateTime::parse_from_rfc3339(overview["as_of"].as_str().unwrap()).unwrap();
    let window_start =
        chrono::DateTime::parse_from_rfc3339(overview["window_start"].as_str().unwrap()).unwrap();
    assert_eq!((as_of - window_start).num_seconds(), 3600);

    let (status, page) = send_json(
        &router,
        Request::get("/v1/console/workers?limit=10&offset=0")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{page}");
    assert_eq!(page["items"].as_array().unwrap().len(), 1);
    assert_eq!(page["limit"], 10);
    assert_eq!(page["offset"], 0);
    assert_eq!(page["items"][0]["worker_id"], worker_id.to_string());
    assert_eq!(page["items"][0]["capabilities"]["runtime"], "rust");
    assert_eq!(page["items"][0]["status"], "ACTIVE");
    assert_eq!(page["items"][0]["available"], true);
    assert!(page["items"][0].get("metadata").is_none());
    assert!(page["items"][0].get("health").is_none());
    assert!(page["items"][0].get("instance_id").is_none());
    assert!(!page.to_string().contains("must-not-appear-in-console"));
    assert!(!page.to_string().contains("also-omitted"));

    let (status, detail) = send_json(
        &router,
        Request::get(format!("/v1/console/workers/{worker_id}"))
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{detail}");
    assert_eq!(detail["worker_id"], worker_id.to_string());
    assert!(detail.get("metadata").is_none());

    let (status, invalid_window) = send_json(
        &router,
        Request::get("/v1/console/overview?window_seconds=0")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{invalid_window}");
    let (status, invalid_window) = send_json(
        &router,
        Request::get("/v1/console/overview?window_seconds=604801")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{invalid_window}");

    let (status, worker_auth) = send_json(
        &router,
        Request::get("/v1/workers?limit=10&offset=0")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED, "{worker_auth}");
    database.cleanup().await;
}

#[tokio::test]
async fn metrics_health_and_sorted_workflow_console_are_real_bounded_projections() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database);
    let (workflow_id, _step_id) = create_identity_workflow(&router, &database).await;

    let (status, metrics) = send_json(
        &router,
        Request::get("/v1/console/metrics?window_seconds=3600&bucket_seconds=300")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{metrics}");
    assert_eq!(metrics["window_seconds"], 3600);
    assert_eq!(metrics["bucket_seconds"], 300);
    assert_eq!(metrics["total_runs"], 1);
    assert_eq!(metrics["terminal_sample_count"], 0);
    assert!(metrics["success_rate"].is_null());
    assert_eq!(
        metrics["metric_metadata"]["total_runs"]["data_state"],
        "measured"
    );
    assert_eq!(
        metrics["metric_metadata"]["total_runs"]["availability"],
        "available"
    );
    assert_eq!(
        metrics["metric_metadata"]["success_rate"]["data_state"],
        "unavailable"
    );
    assert_eq!(
        metrics["metric_metadata"]["success_rate"]["reason"],
        "no_terminal_observations"
    );
    assert_eq!(
        metrics["metric_metadata"]["worker_utilization_history"]["availability"],
        "unavailable"
    );
    assert!(!metrics.to_string().contains("do not send this prompt"));
    assert!(metrics["activity"].is_array());
    assert!(metrics["latency_series"].is_array());

    let as_of = metrics["as_of"].as_str().unwrap();
    let encoded_as_of = as_of.replace(':', "%3A").replace('+', "%2B");
    let (status, page) = send_json(
        &router,
        Request::get(format!(
            "/v1/console/workflows?window_seconds=3600&as_of={encoded_as_of}&limit=10&offset=0&status=PENDING&sort=created_at_desc"
        ))
        .body(Body::empty())
        .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{page}");
    assert_eq!(page["window_seconds"], 3600);
    assert_eq!(page["total"], 1);
    assert_eq!(page["items"].as_array().unwrap().len(), 1);
    assert_eq!(page["items"][0]["id"], workflow_id.to_string());
    assert_eq!(page["time_basis"], "created_at");
    assert!(page["items"][0]["started_at"].is_null());
    assert!(page["items"][0]["duration_ms"].is_null());
    assert!(page["items"][0]["worker_id"].is_null());
    assert!(!page.to_string().contains("do not send this prompt"));

    for path in [
        "/v1/console/metrics?window_seconds=3600&bucket_seconds=4000",
        "/v1/console/metrics?window_seconds=2592001",
        "/v1/console/metrics?window_seconds=3600&bucket_seconds=1&extra=true",
        "/v1/console/workflows?status=not-a-status",
        "/v1/console/workflows?sort=created_at_desc%3Bdrop_table",
        "/v1/console/workflows?time_basis=updated_at",
        "/v1/console/workflows?limit=101",
        "/v1/console/workflows?offset=100001",
    ] {
        let (status, _) = send_json(&router, Request::get(path).body(Body::empty()).unwrap()).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{path}");
    }

    let (status, health) = send_json(
        &router,
        Request::get("/v1/console/health")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{health}");
    assert!(health["components"]["coordinator"]["status"].is_string());
    assert_eq!(health["components"]["postgres"]["status"], "healthy");
    assert!(health["components"]["pgvector"]["status"].is_string());
    assert_eq!(health["components"]["redis"]["status"], "not_configured");
    assert_eq!(
        health["components"]["redis"]["polling_fallback_active"],
        true
    );
    assert!(!health.to_string().contains("password"));

    let (status, attention) = send_json(
        &router,
        Request::get("/v1/console/attention?limit=20&window_seconds=3600")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{attention}");
    assert_eq!(attention["window_seconds"], 3600);
    assert!(attention["items"].is_array());
    assert_eq!(attention["has_more"], false);
    assert!(!attention.to_string().contains("do not send this prompt"));

    for path in [
        "/v1/console/attention?limit=21",
        "/v1/console/attention?window_seconds=2592001",
        "/v1/console/attention?unexpected=true",
    ] {
        let (status, _) = send_json(&router, Request::get(path).body(Body::empty()).unwrap()).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{path}");
    }

    database.cleanup().await;
}

#[tokio::test]
async fn console_workflow_time_basis_matches_terminal_metric_window() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database);
    let (workflow_id, _) = create_identity_workflow(&router, &database).await;
    let as_of = chrono::Utc::now();
    let created_at = as_of - chrono::Duration::hours(2);
    let completed_at = as_of - chrono::Duration::minutes(15);
    sqlx::query(
        "UPDATE workflow_runs SET status = 'FAILED', created_at = $2, updated_at = $3, completed_at = $3 WHERE id = $1",
    )
    .bind(workflow_id.as_uuid())
    .bind(created_at)
    .bind(completed_at)
    .execute(database.repository.pool())
    .await
    .unwrap();
    let as_of_query = as_of.to_rfc3339().replace(':', "%3A").replace('+', "%2B");

    let (status, terminal_window_page) = send_json(
        &router,
        Request::get(format!(
            "/v1/console/workflows?window_seconds=3600&as_of={as_of_query}&status=FAILED&sort=completed_at_desc&time_basis=completed_at&limit=10&offset=0"
        ))
        .body(Body::empty())
        .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{terminal_window_page}");
    assert_eq!(terminal_window_page["total"], 1);
    assert_eq!(terminal_window_page["time_basis"], "completed_at");
    assert_eq!(
        terminal_window_page["items"][0]["id"],
        workflow_id.to_string()
    );

    let (status, creation_window_page) = send_json(
        &router,
        Request::get(format!(
            "/v1/console/workflows?window_seconds=3600&as_of={as_of_query}&status=FAILED&sort=completed_at_desc&time_basis=created_at&limit=10&offset=0"
        ))
        .body(Body::empty())
        .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{creation_window_page}");
    assert_eq!(creation_window_page["total"], 0);
    database.cleanup().await;
}

#[tokio::test]
async fn evaluation_activity_feed_returns_safe_correlated_retrieval_and_evaluation_evidence() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database);
    let (workflow_id, step_id) = create_identity_workflow(&router, &database).await;
    let worker_id = WorkerId::new();
    let (_instance_id, generation, task) =
        register_and_claim(&router, workflow_id, worker_id).await;
    let attempt_id = Uuid::parse_str(task["attempt_id"].as_str().unwrap()).unwrap();
    let operation_id = Uuid::parse_str(task["operation_id"].as_str().unwrap()).unwrap();
    let trace_id = workflow_id.as_uuid().simple().to_string();
    let attempt_span = attempt_id.simple().to_string()[..16].to_owned();
    let retrieval_span = "a1b2c3d4e5f60123".to_owned();
    let evaluation_span = "b1c2d3e4f5a60123".to_owned();
    let secret_span_event_id = Uuid::new_v4();
    let secret_label = "sk_live_abcd1234";
    let batch = DiagnosticSpanBatch {
        protocol_version: WORKER_PROTOCOL_V1.parse().unwrap(),
        registration_generation: generation,
        dropped_count: 0,
        capture_complete: true,
        spans: vec![
            DiagnosticSpan {
                event_id: Uuid::new_v4(),
                workflow_id,
                step_id,
                attempt_id,
                operation_id,
                registration_generation: generation,
                fencing_token: task["fencing_token"].as_i64().unwrap(),
                trace_id: trace_id.clone(),
                span_id: attempt_span.clone(),
                parent_span_id: None,
                sequence: 1,
                operation: DiagnosticOperation::Attempt,
                target: Some("json.identity".to_owned()),
                status: DiagnosticStatus::Ok,
                duration_ms: Some(10),
                error_category: None,
                fault_injected: false,
                result_count: None,
                top_k: None,
            },
            DiagnosticSpan {
                event_id: Uuid::new_v4(),
                workflow_id,
                step_id,
                attempt_id,
                operation_id,
                registration_generation: generation,
                fencing_token: task["fencing_token"].as_i64().unwrap(),
                trace_id: trace_id.clone(),
                span_id: retrieval_span.clone(),
                parent_span_id: Some(attempt_span.clone()),
                sequence: 2,
                operation: DiagnosticOperation::Retrieval,
                target: Some("fixture_retriever".to_owned()),
                status: DiagnosticStatus::Ok,
                duration_ms: Some(5),
                error_category: None,
                fault_injected: true,
                result_count: Some(3),
                top_k: Some(5),
            },
            DiagnosticSpan {
                event_id: Uuid::new_v4(),
                workflow_id,
                step_id,
                attempt_id,
                operation_id,
                registration_generation: generation,
                fencing_token: task["fencing_token"].as_i64().unwrap(),
                trace_id: trace_id.clone(),
                span_id: evaluation_span,
                parent_span_id: Some(attempt_span.clone()),
                sequence: 3,
                operation: DiagnosticOperation::Evaluation,
                target: Some("citation_check".to_owned()),
                status: DiagnosticStatus::Error,
                duration_ms: Some(1),
                error_category: Some("citation_validation_failed".to_owned()),
                fault_injected: false,
                result_count: None,
                top_k: None,
            },
            DiagnosticSpan {
                event_id: secret_span_event_id,
                workflow_id,
                step_id,
                attempt_id,
                operation_id,
                registration_generation: generation,
                fencing_token: task["fencing_token"].as_i64().unwrap(),
                trace_id: trace_id.clone(),
                span_id: "c1d2e3f4a5b60123".to_owned(),
                parent_span_id: Some(attempt_span.clone()),
                sequence: 4,
                operation: DiagnosticOperation::Tool,
                target: Some(secret_label.to_owned()),
                status: DiagnosticStatus::Error,
                duration_ms: Some(1),
                error_category: Some(secret_label.to_owned()),
                fault_injected: false,
                result_count: None,
                top_k: None,
            },
        ],
    };
    let (status, diagnostic_ack) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/diagnostics"),
            serde_json::to_value(batch).unwrap(),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{diagnostic_ack}");

    let (status, trace) = send_json(
        &router,
        Request::get(format!(
            "/v1/workflows/{workflow_id}/trace?limit=10&offset=0"
        ))
        .body(Body::empty())
        .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{trace}");
    let persisted_secret_span = trace["spans"]
        .as_array()
        .unwrap()
        .iter()
        .find(|span| span["event_id"] == secret_span_event_id.to_string())
        .expect("the key-shaped diagnostic span should remain correlated");
    assert!(persisted_secret_span["target"].is_null());
    assert!(persisted_secret_span["error_category"].is_null());
    assert!(!trace.to_string().contains(secret_label));

    let (status, page) = send_json(
        &router,
        Request::get("/v1/console/evaluations?limit=1&operation=evaluation&status=error")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{page}");
    assert_eq!(page["items"].as_array().unwrap().len(), 1);
    let evaluation = &page["items"][0];
    assert_eq!(evaluation["workflow_id"], workflow_id.to_string());
    assert_eq!(evaluation["step_id"], step_id.to_string());
    assert_eq!(evaluation["attempt_id"], attempt_id.to_string());
    assert_eq!(evaluation["worker_id"], worker_id.to_string());
    assert_eq!(evaluation["operation"], "evaluation");
    assert_eq!(evaluation["status"], "error");
    assert_eq!(evaluation["error_category"], "citation_validation_failed");
    assert_eq!(evaluation["capture_complete"], true);
    assert_eq!(evaluation["fencing_token"], task["fencing_token"]);
    assert!(evaluation.get("prompt").is_none());
    assert!(evaluation.get("document_body").is_none());
    assert!(page["next_cursor"].is_null());

    let (status, retrieval_page) = send_json(
        &router,
        Request::get("/v1/console/evaluations?limit=1&operation=retrieval&fault_injected=true")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{retrieval_page}");
    assert_eq!(retrieval_page["items"].as_array().unwrap().len(), 1);
    assert_eq!(retrieval_page["items"][0]["status"], "ok");
    assert_eq!(retrieval_page["items"][0]["fault_injected"], true);
    assert_eq!(retrieval_page["items"][0]["result_count"], 3);
    assert_eq!(retrieval_page["items"][0]["top_k"], 5);

    for path in [
        "/v1/console/evaluations?limit=101",
        "/v1/console/evaluations?operation=model",
        "/v1/console/evaluations?status=unknown",
        "/v1/console/evaluations?cursor=bad",
    ] {
        let (status, _) = send_json(&router, Request::get(path).body(Body::empty()).unwrap()).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{path}");
    }
    database.cleanup().await;
}
