mod support;

use agentrix_coordinator::{
    app::build_router_with_execution,
    config::AppConfig,
    execution::{WorkerReadiness, reference_handlers},
    persistence::{StepCreate, WorkflowCreate, WorkflowRepository},
};
use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{ExecutionErrorCategory, HandlerRetrySafety, RetryPolicy},
};
use agentrix_protocol::worker::{WORKER_PROTOCOL_V1, WorkerInstanceId};
use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use serde_json::{Value, json};
use tower::ServiceExt;

const TOKEN: &str = "test-only-worker-token-with-at-least-32-bytes";
const OPERATOR_TOKEN: &str =
    "agx_op_v1_1111111111111111111111111111111111111111111111111111111111111111";

async fn configured_router(database: &support::TestDatabase) -> axum::Router {
    let provisioned_token = database.provision_test_operator().await;
    assert_eq!(provisioned_token, OPERATOR_TOKEN);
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

async fn send_json(router: &axum::Router, request: Request<Body>) -> (StatusCode, Value) {
    let response = router.clone().oneshot(request).await.unwrap();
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

fn authorized_post(path: String, body: Value) -> Request<Body> {
    let token = if path.starts_with("/v1/workers/") {
        TOKEN
    } else {
        OPERATOR_TOKEN
    };
    Request::post(path)
        .header("authorization", format!("Bearer {token}"))
        .header("content-type", "application/json")
        .body(Body::from(body.to_string()))
        .unwrap()
}

fn operator_get(path: String) -> Request<Body> {
    Request::get(path)
        .header("authorization", format!("Bearer {OPERATOR_TOKEN}"))
        .body(Body::empty())
        .unwrap()
}

async fn submit_identity_workflow(router: &axum::Router) -> String {
    let (status, workflow) = send_json(
        router,
        authorized_post(
            "/v1/workflows".to_owned(),
            json!({
                "name": "remote-identity",
                "input": {},
                "steps": [{"name": "identity", "handler_id": "json.identity", "input": {"value": 42}}]
            }),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::CREATED);
    workflow["id"].as_str().unwrap().to_owned()
}

async fn register_worker(
    router: &axum::Router,
    worker_id: WorkerId,
    handler_ids: Vec<&str>,
) -> (WorkerInstanceId, u64) {
    let instance_id = WorkerInstanceId::new();
    let (status, registration) = send_json(
        router,
        authorized_post(
            "/v1/workers/register".to_owned(),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "worker_id": worker_id,
                "instance_id": instance_id,
                "runtime_version": "test",
                "capabilities": {
                    "runtime": "rust",
                    "handler_ids": handler_ids,
                    "protocol_features": ["registration_v1", "heartbeats_v1", "task_execution_v1"],
                    "max_concurrency": 1
                },
                "metadata": null
            }),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    (
        instance_id,
        registration["registration_generation"].as_u64().unwrap(),
    )
}

async fn activate_worker(
    router: &axum::Router,
    worker_id: WorkerId,
    instance_id: WorkerInstanceId,
    generation: u64,
) {
    let (status, body) = send_json(
        router,
        authorized_post(
            format!("/v1/workers/{worker_id}/heartbeat"),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "instance_id": instance_id,
                "registration_generation": generation,
                "sequence": 1,
                "status": "ACTIVE",
                "health": null
            }),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{body}");
}

fn claim_request(generation: u64) -> Value {
    json!({
        "protocol_version": WORKER_PROTOCOL_V1,
        "registration_generation": generation,
        "max_tasks": 1
    })
}

async fn submit_graph(
    router: &axum::Router,
    dependencies: &[(usize, usize)],
) -> (String, Vec<StepId>) {
    let ids: Vec<_> = (0..3).map(|_| StepId::new()).collect();
    let steps: Vec<_> = (0..3)
        .map(|ordinal| {
            let depends_on: Vec<_> = dependencies
                .iter()
                .filter(|(child, _)| *child == ordinal)
                .map(|(_, prerequisite)| ids[*prerequisite])
                .collect();
            json!({
                "id": ids[ordinal],
                "name": format!("node-{ordinal}"),
                "handler_id": "json.identity",
                "input": {"ordinal": ordinal},
                "depends_on": depends_on,
                "retry_policy": RetryPolicy {
                    max_attempts: 2,
                    initial_delay_ms: 60_000,
                    max_delay_ms: 60_000,
                    jitter_percent: 0,
                    retryable_error_categories: vec![ExecutionErrorCategory::Unavailable],
                    handler_safety: HandlerRetrySafety::Pure,
                    ..Default::default()
                }
            })
        })
        .collect();
    let (status, workflow) = send_json(
        router,
        authorized_post(
            "/v1/workflows".to_owned(),
            json!({"name": "remote-graph", "input": {}, "steps": steps}),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::CREATED, "{workflow}");
    (workflow["id"].as_str().unwrap().to_owned(), ids)
}

async fn claim_graph_node(router: &axum::Router, worker: WorkerId, generation: u64) -> Value {
    let (status, response) = send_json(
        router,
        authorized_post(
            format!("/v1/workers/{worker}/tasks/claim"),
            claim_request(generation),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{response}");
    response
}

async fn submit_graph_result(
    router: &axum::Router,
    worker: WorkerId,
    generation: u64,
    task: &Value,
    outcome: Value,
) -> (StatusCode, Value) {
    send_json(
        router,
        authorized_post(
            format!(
                "/v1/workers/{worker}/tasks/{}/result",
                task["attempt_id"].as_str().unwrap()
            ),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "registration_generation": generation,
                "attempt_id": task["attempt_id"],
                "fencing_token": task["fencing_token"],
                "outcome": outcome
            }),
        ),
    )
    .await
}

#[tokio::test]
async fn dag_remote_join_orders_ready_roots_serially_and_reclaims_with_fencing() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database).await;
    let (workflow_id, ids) = submit_graph(&router, &[(0, 1), (0, 2)]).await;
    let worker_a = WorkerId::new();
    let worker_b = WorkerId::new();
    let (instance_a, generation_a) =
        register_worker(&router, worker_a, vec!["json.identity"]).await;
    let (instance_b, generation_b) =
        register_worker(&router, worker_b, vec!["json.identity"]).await;
    activate_worker(&router, worker_a, instance_a, generation_a).await;
    activate_worker(&router, worker_b, instance_b, generation_b).await;

    let (left, right) = tokio::join!(
        claim_graph_node(&router, worker_a, generation_a),
        claim_graph_node(&router, worker_b, generation_b)
    );
    let mut assigned: Vec<_> = [
        (worker_a, generation_a, left),
        (worker_b, generation_b, right),
    ]
    .into_iter()
    .filter(|(_, _, response)| response["status"] == "assigned")
    .collect();
    assert_eq!(
        assigned.len(),
        1,
        "independent ready roots still allow one active step"
    );
    let (owner, generation, first) = assigned.remove(0);
    let first_task = &first["task"];
    assert_eq!(first_task["step_id"], ids[1].to_string());
    sqlx::query("UPDATE workflow_steps SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(ids[1].as_uuid()).execute(database.repository.pool()).await.unwrap();
    let replacement = claim_graph_node(&router, owner, generation).await;
    assert_eq!(replacement["task"]["step_id"], ids[1].to_string());
    assert_eq!(replacement["task"]["attempt_number"], 2);
    assert!(
        replacement["task"]["fencing_token"].as_i64().unwrap()
            > first_task["fencing_token"].as_i64().unwrap()
    );
    let (stale_status, _) = submit_graph_result(
        &router,
        owner,
        generation,
        first_task,
        json!({"outcome": "succeeded", "output": {"stale": true}}),
    )
    .await;
    assert_eq!(stale_status, StatusCode::CONFLICT);
    let (status, ack) = submit_graph_result(
        &router,
        owner,
        generation,
        &replacement["task"],
        json!({"outcome": "succeeded", "output": {"root": 1}}),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{ack}");
    assert!(
        database
            .repository
            .list_attempts(workflow_id.parse().unwrap(), ids[0], 10)
            .await
            .unwrap()
            .is_empty()
    );
    for ordinal in [2, 0] {
        let claim = claim_graph_node(&router, worker_a, generation_a).await;
        assert_eq!(claim["status"], "assigned");
        assert_eq!(claim["task"]["step_id"], ids[ordinal].to_string());
        assert_eq!(claim["task"]["input"], json!({"ordinal": ordinal}));
        let blocked = claim_graph_node(&router, worker_b, generation_b).await;
        assert_eq!(blocked["status"], "no_work_available");
        let (status, ack) = submit_graph_result(
            &router,
            worker_a,
            generation_a,
            &claim["task"],
            json!({"outcome": "succeeded", "output": {"node": ordinal}}),
        )
        .await;
        assert_eq!(status, StatusCode::OK, "{ack}");
    }
    let (_, workflow) = send_json(
        &router,
        operator_get(format!("/v1/workflows/{workflow_id}")),
    )
    .await;
    assert_eq!(workflow["status"], "COMPLETED");
    database.cleanup().await;
}

#[tokio::test]
async fn dag_remote_retry_keeps_child_blocked_while_an_independent_root_can_run() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database).await;
    let (workflow_id, ids) = submit_graph(&router, &[(0, 1)]).await;
    let worker = WorkerId::new();
    let (instance, generation) = register_worker(&router, worker, vec!["json.identity"]).await;
    activate_worker(&router, worker, instance, generation).await;
    let first = claim_graph_node(&router, worker, generation).await;
    assert_eq!(first["task"]["step_id"], ids[1].to_string());
    let (status, ack) = submit_graph_result(&router, worker, generation, &first["task"], json!({"outcome": "failed", "error_code": "upstream_unavailable", "category": "UNAVAILABLE"})).await;
    assert_eq!(status, StatusCode::OK, "{ack}");
    assert_eq!(ack["retry_decision"], "SCHEDULED");
    let independent = claim_graph_node(&router, worker, generation).await;
    assert_eq!(independent["task"]["step_id"], ids[2].to_string());
    let (status, ack) = submit_graph_result(
        &router,
        worker,
        generation,
        &independent["task"],
        json!({"outcome": "succeeded", "output": {}}),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{ack}");
    let blocked = claim_graph_node(&router, worker, generation).await;
    assert_eq!(blocked["status"], "no_work_available");
    assert!(
        database
            .repository
            .list_attempts(workflow_id.parse().unwrap(), ids[0], 10)
            .await
            .unwrap()
            .is_empty()
    );
    sqlx::query("UPDATE workflow_steps SET next_eligible_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(ids[1].as_uuid()).execute(database.repository.pool()).await.unwrap();
    let retry = claim_graph_node(&router, worker, generation).await;
    assert_eq!(retry["task"]["step_id"], ids[1].to_string());
    assert_eq!(retry["task"]["attempt_number"], 2);
    assert_eq!(retry["task"]["operation_id"], first["task"]["operation_id"]);
    assert!(
        retry["task"]["fencing_token"].as_i64().unwrap()
            > first["task"]["fencing_token"].as_i64().unwrap()
    );
    let (status, ack) = submit_graph_result(
        &router,
        worker,
        generation,
        &retry["task"],
        json!({"outcome": "succeeded", "output": {}}),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{ack}");
    let child = claim_graph_node(&router, worker, generation).await;
    assert_eq!(child["task"]["step_id"], ids[0].to_string());
    let (status, ack) = submit_graph_result(
        &router,
        worker,
        generation,
        &child["task"],
        json!({"outcome": "succeeded", "output": {}}),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{ack}");
    database.cleanup().await;
}

#[tokio::test]
async fn remote_claim_and_result_are_fenced_and_idempotent() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database).await;
    let workflow_id = submit_identity_workflow(&router).await;
    let second_workflow_id = submit_identity_workflow(&router).await;
    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), std::time::Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    let worker_id = WorkerId::new();
    let (instance_id, generation) =
        register_worker(&router, worker_id, vec!["json.identity"]).await;
    activate_worker(&router, worker_id, instance_id, generation).await;

    let (status, claim_response) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            claim_request(generation),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    let task = &claim_response["task"];
    assert_eq!(claim_response["status"], "assigned");
    assert_eq!(task["handler_id"], "json.identity");
    assert_eq!(task["registration_generation"], generation);
    let attempt_id = task["attempt_id"].as_str().unwrap();
    let fencing_token = task["fencing_token"].as_i64().unwrap();
    let trace_id = workflow_id.replace('-', "");
    let attempt_span_id = attempt_id.replace('-', "")[..16].to_owned();
    assert_eq!(task["trace_id"], trace_id);
    assert_eq!(
        task["traceparent"],
        format!("00-{trace_id}-{attempt_span_id}-01")
    );
    let (worker_status, worker_record) = send_json(
        &router,
        Request::get(format!("/v1/workers/{worker_id}"))
            .header("authorization", format!("Bearer {TOKEN}"))
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(worker_status, StatusCode::OK);
    assert_eq!(worker_record["active_attempt_count"], 1);

    let diagnostic_batch = json!({
        "protocol_version": WORKER_PROTOCOL_V1,
        "registration_generation": generation,
        "dropped_count": 0,
        "capture_complete": true,
        "spans": [
            {
                "event_id": "f0e5f34f-444f-4e85-b2b9-d31a433a19a4",
                "workflow_id": workflow_id,
                "step_id": task["step_id"],
                "attempt_id": attempt_id,
                "operation_id": task["operation_id"],
                "registration_generation": generation,
                "fencing_token": fencing_token,
                "trace_id": trace_id,
                "span_id": attempt_span_id,
                "sequence": 1,
                "operation": "attempt",
                "target": "json.identity",
                "status": "ok",
                "duration_ms": 4,
                "fault_injected": false
            },
            {
                "event_id": "f0e5f34f-444f-4e85-b2b9-d31a433a19a5",
                "workflow_id": workflow_id,
                "step_id": task["step_id"],
                "attempt_id": attempt_id,
                "operation_id": task["operation_id"],
                "registration_generation": generation,
                "fencing_token": fencing_token,
                "trace_id": trace_id,
                "span_id": "e0e5f34f444f4e85",
                "sequence": 2,
                "parent_span_id": attempt_span_id,
                "operation": "tool",
                "target": "orders.lookup",
                "status": "ok",
                "duration_ms": 2,
                "fault_injected": false
            },
            {
                "event_id": "f0e5f34f-444f-4e85-b2b9-d31a433a19a7",
                "workflow_id": workflow_id,
                "step_id": task["step_id"],
                "attempt_id": attempt_id,
                "operation_id": task["operation_id"],
                "registration_generation": generation,
                "fencing_token": fencing_token,
                "trace_id": trace_id,
                "span_id": "e0e5f34f444f4e87",
                "parent_span_id": attempt_span_id,
                "sequence": 3,
                "operation": "model",
                "target": "model.fixture",
                "status": "ok",
                "duration_ms": 3,
                "fault_injected": false
            },
            {
                "event_id": "f0e5f34f-444f-4e85-b2b9-d31a433a19a8",
                "workflow_id": workflow_id,
                "step_id": task["step_id"],
                "attempt_id": attempt_id,
                "operation_id": task["operation_id"],
                "registration_generation": generation,
                "fencing_token": fencing_token,
                "trace_id": trace_id,
                "span_id": "e0e5f34f444f4e88",
                "parent_span_id": attempt_span_id,
                "sequence": 4,
                "operation": "retrieval",
                "target": "retriever.fixture",
                "status": "error",
                "duration_ms": 5,
                "fault_injected": false
            }
        ]
    });
    let diagnostic_path = format!("/v1/workers/{worker_id}/diagnostics");
    let mut cross_workflow = diagnostic_batch.clone();
    cross_workflow["spans"][0]["workflow_id"] = json!(second_workflow_id);
    let (cross_workflow_status, _) = send_json(
        &router,
        authorized_post(diagnostic_path.clone(), cross_workflow),
    )
    .await;
    assert_eq!(cross_workflow_status, StatusCode::BAD_REQUEST);
    let mut wrong_operation = diagnostic_batch.clone();
    wrong_operation["spans"][0]["operation_id"] = json!("f0e5f34f-444f-4e85-b2b9-d31a433a19a6");
    let (wrong_operation_status, _) = send_json(
        &router,
        authorized_post(diagnostic_path.clone(), wrong_operation),
    )
    .await;
    assert_eq!(wrong_operation_status, StatusCode::BAD_REQUEST);
    let (diagnostic_status, diagnostic_ack) = send_json(
        &router,
        authorized_post(diagnostic_path.clone(), diagnostic_batch.clone()),
    )
    .await;
    assert_eq!(diagnostic_status, StatusCode::OK);
    assert_eq!(diagnostic_ack["stored"], 4);
    let (duplicate_diagnostic_status, duplicate_diagnostic_ack) = send_json(
        &router,
        authorized_post(diagnostic_path.clone(), diagnostic_batch.clone()),
    )
    .await;
    assert_eq!(duplicate_diagnostic_status, StatusCode::OK);
    assert_eq!(duplicate_diagnostic_ack["stored"], 0);
    let mut conflicting_diagnostics = diagnostic_batch.clone();
    conflicting_diagnostics["spans"][1]["target"] = json!("orders.other");
    let (conflicting_diagnostic_status, conflicting_diagnostic) = send_json(
        &router,
        authorized_post(diagnostic_path, conflicting_diagnostics),
    )
    .await;
    assert_eq!(conflicting_diagnostic_status, StatusCode::CONFLICT);
    assert_eq!(
        conflicting_diagnostic["error"]["code"],
        "diagnostic_conflict"
    );
    let mut duplicate_sequence = diagnostic_batch.clone();
    duplicate_sequence["spans"][1]["event_id"] = json!("f0e5f34f-444f-4e85-b2b9-d31a433a19a6");
    let (duplicate_sequence_status, duplicate_sequence_error) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/diagnostics"),
            duplicate_sequence,
        ),
    )
    .await;
    assert_eq!(duplicate_sequence_status, StatusCode::CONFLICT);
    assert_eq!(
        duplicate_sequence_error["error"]["code"],
        "diagnostic_conflict"
    );

    let (trace_status, trace) = send_json(
        &router,
        operator_get(format!("/v1/workflows/{workflow_id}/trace")),
    )
    .await;
    assert_eq!(trace_status, StatusCode::OK);
    assert_eq!(trace["status"], "complete");
    assert_eq!(trace["reason_codes"], json!([]));
    assert!(
        trace["known_limitations"]
            .as_array()
            .unwrap()
            .contains(&json!("otel_exporter_health_not_persisted"))
    );
    assert_eq!(trace["spans"].as_array().unwrap().len(), 4);
    assert_eq!(
        trace["spans"][0]["operation_ref"].as_str().unwrap().len(),
        64
    );
    assert_ne!(trace["spans"][0]["operation_ref"], task["operation_id"]);

    let (timeline_status, timeline) = send_json(
        &router,
        operator_get(format!("/v1/workflows/{workflow_id}/timeline")),
    )
    .await;
    assert_eq!(timeline_status, StatusCode::OK);
    assert_eq!(timeline["diagnostic_status"], "complete");
    assert_eq!(timeline["diagnostic_reason_codes"], json!([]));
    assert!(timeline["entries"].as_array().unwrap().iter().any(|entry| {
        entry["source"] == "diagnostic_span" && entry["worker_id"] == worker_id.to_string()
    }));
    assert!(
        timeline["entries"].as_array().unwrap().iter().any(|entry| {
            entry["source"] == "diagnostic_span" && entry["occurred_at"].is_null()
        })
    );

    let (at_capacity_status, at_capacity) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            claim_request(generation),
        ),
    )
    .await;
    assert_eq!(at_capacity_status, StatusCode::OK);
    assert_eq!(at_capacity["status"], "no_work_available");

    let start = Request::post(format!("/v1/workers/{worker_id}/tasks/{attempt_id}/start"))
        .header("authorization", format!("Bearer {TOKEN}"))
        .header("content-type", "application/json")
        .body(Body::from(
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "registration_generation": generation,
                "attempt_id": attempt_id,
                "fencing_token": fencing_token
            })
            .to_string(),
        ))
        .unwrap();
    assert_eq!(
        router.clone().oneshot(start).await.unwrap().status(),
        StatusCode::NO_CONTENT
    );

    let result = json!({
        "protocol_version": WORKER_PROTOCOL_V1,
        "registration_generation": generation,
        "attempt_id": attempt_id,
        "fencing_token": fencing_token,
        "outcome": {"outcome": "succeeded", "output": {"value": 42}}
    });
    let result_path = format!("/v1/workers/{worker_id}/tasks/{attempt_id}/result");
    let (first_status, first_ack) = send_json(
        &router,
        authorized_post(result_path.clone(), result.clone()),
    )
    .await;
    assert_eq!(first_status, StatusCode::OK);
    assert_eq!(first_ack["accepted"], true);
    assert_eq!(first_ack["duplicate"], false);

    let (duplicate_status, duplicate_ack) =
        send_json(&router, authorized_post(result_path.clone(), result)).await;
    assert_eq!(duplicate_status, StatusCode::OK);
    assert_eq!(duplicate_ack["duplicate"], true);

    let mut conflicting = json!({
        "protocol_version": WORKER_PROTOCOL_V1,
        "registration_generation": generation,
        "attempt_id": attempt_id,
        "fencing_token": fencing_token,
        "outcome": {"outcome": "succeeded", "output": {"value": 43}}
    });
    let (conflict_status, conflict) =
        send_json(&router, authorized_post(result_path, conflicting.take())).await;
    assert_eq!(conflict_status, StatusCode::CONFLICT);
    assert_eq!(conflict["error"]["code"], "worker_result_conflict");

    let (workflow_status, record) = send_json(
        &router,
        operator_get(format!("/v1/workflows/{workflow_id}")),
    )
    .await;
    assert_eq!(workflow_status, StatusCode::OK);
    assert_eq!(record["status"], "COMPLETED");

    let attempt_uuid = uuid::Uuid::parse_str(attempt_id).unwrap();
    sqlx::query(
        "UPDATE workflow_step_attempts SET started_at = TIMESTAMPTZ '2025-01-01 00:00:00+00', handler_started_at = TIMESTAMPTZ '2025-01-01 00:00:00.400+00', completed_at = TIMESTAMPTZ '2025-01-01 00:00:02.400+00' WHERE id = $1",
    )
    .bind(attempt_uuid)
    .execute(database.repository.pool())
    .await
    .unwrap();

    let (metrics_status, metrics) = send_json(
        &router,
        operator_get(format!("/v1/workflows/{workflow_id}/metrics")),
    )
    .await;
    assert_eq!(metrics_status, StatusCode::OK);
    assert_eq!(metrics["aggregation_scope"], "one_workflow");
    assert_eq!(metrics["metrics"]["attempt_count"], 1);
    assert_eq!(metrics["metrics"]["mean_attempt_duration_ms"], 2400.0);
    assert_eq!(metrics["metrics"]["mean_claim_latency_ms"], 400.0);
    assert_eq!(
        metrics["metrics"]["mean_step_execution_duration_ms"],
        2000.0
    );
    assert_eq!(metrics["metrics"]["tool_count"], 1);
    assert_eq!(metrics["metrics"]["mean_tool_duration_ms"], 2.0);
    assert_eq!(metrics["metrics"]["model_count"], 1);
    assert_eq!(metrics["metrics"]["mean_model_duration_ms"], 3.0);
    assert_eq!(metrics["metrics"]["retrieval_count"], 1);
    assert_eq!(metrics["metrics"]["mean_retrieval_duration_ms"], 5.0);
    assert_eq!(metrics["metrics"]["retrieval_failure_count"], 1);
    assert_eq!(metrics["metrics"]["mean_queue_wait_ms"], Value::Null);
    assert_eq!(
        metrics["metrics"]["mean_result_submission_latency_ms"],
        Value::Null
    );

    let (events_status, events) = send_json(
        &router,
        operator_get(format!("/v1/workflows/{workflow_id}/events")),
    )
    .await;
    assert_eq!(events_status, StatusCode::OK);
    assert_eq!(
        events
            .as_array()
            .unwrap()
            .iter()
            .filter(|event| event["event_type"] == "step.completed")
            .count(),
        1
    );

    let (second_claim_status, second_claim) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            claim_request(generation),
        ),
    )
    .await;
    assert_eq!(second_claim_status, StatusCode::OK);
    assert_eq!(second_claim["status"], "assigned");
    assert_eq!(second_claim["task"]["workflow_id"], second_workflow_id);

    let run_id = RunId::from_uuid(uuid::Uuid::parse_str(&workflow_id).unwrap());
    let event_count_before_retention = database
        .repository
        .list_events(run_id, 100, None)
        .await
        .unwrap()
        .len();
    sqlx::query(
        "UPDATE workflow_diagnostic_spans SET recorded_at = clock_timestamp() - INTERVAL '60 days' WHERE workflow_run_id = $1",
    )
    .bind(run_id.as_uuid())
    .execute(database.repository.pool())
    .await
    .unwrap();
    let cutoff = chrono::Utc::now() - chrono::Duration::days(30);
    assert_eq!(
        database
            .repository
            .delete_diagnostic_spans_before(cutoff, 1)
            .await
            .unwrap(),
        1
    );
    assert_eq!(
        database
            .repository
            .list_diagnostic_spans(run_id, 100, 0)
            .await
            .unwrap()
            .len(),
        3
    );
    assert_eq!(
        database
            .repository
            .delete_diagnostic_spans_before(cutoff, 1)
            .await
            .unwrap(),
        1
    );
    assert_eq!(
        database
            .repository
            .list_diagnostic_spans(run_id, 100, 0)
            .await
            .unwrap()
            .len(),
        2
    );
    assert_eq!(
        database
            .repository
            .list_events(run_id, 100, None)
            .await
            .unwrap()
            .len(),
        event_count_before_retention
    );
    database.cleanup().await;
}

#[tokio::test]
async fn diagnostic_retention_deletes_only_expired_spans() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database).await;
    let workflow_id = submit_identity_workflow(&router).await;
    let worker_id = WorkerId::new();
    let (instance_id, generation) =
        register_worker(&router, worker_id, vec!["json.identity"]).await;
    activate_worker(&router, worker_id, instance_id, generation).await;
    let (claim_status, claim) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            claim_request(generation),
        ),
    )
    .await;
    assert_eq!(claim_status, StatusCode::OK);
    let task = &claim["task"];
    let run_id = RunId::from_uuid(uuid::Uuid::parse_str(&workflow_id).unwrap());
    let step_id =
        StepId::from_uuid(uuid::Uuid::parse_str(task["step_id"].as_str().unwrap()).unwrap());
    let attempt_id = uuid::Uuid::parse_str(task["attempt_id"].as_str().unwrap()).unwrap();
    let fencing_token = task["fencing_token"].as_i64().unwrap();
    let span_ids = ["f0e5f34f444f4e85", "f0e5f34f444f4e86"];
    let event_ids = [uuid::Uuid::new_v4(), uuid::Uuid::new_v4()];

    for (sequence, (event_id, span_id)) in event_ids.iter().zip(span_ids).enumerate() {
        sqlx::query(
            "INSERT INTO workflow_diagnostic_spans (event_id, workflow_run_id, step_id, attempt_id, operation_fingerprint, worker_id, registration_generation, fencing_token, trace_id, span_id, span_sequence, operation, status, dropped_count, payload_fingerprint, capture_complete) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, 'attempt', 'ok', 0, $12, TRUE)",
        )
        .bind(*event_id)
        .bind(run_id.as_uuid())
        .bind(step_id.as_uuid())
        .bind(attempt_id)
        .bind(vec![0_u8; 32])
        .bind(worker_id.as_uuid())
        .bind(generation as i64)
        .bind(fencing_token)
        .bind(run_id.as_uuid().simple().to_string())
        .bind(span_id)
        .bind((sequence + 1) as i16)
        .bind(vec![1_u8; 32])
        .execute(database.repository.pool())
        .await
        .unwrap();
    }

    sqlx::query(
        "INSERT INTO workflow_external_operations (workflow_run_id, step_id, operation_key, status, declared_attempt_id, last_attempt_id, evidence) VALUES ($1, $2, $3, 'UNKNOWN', $4, $4, '{\"retention_fixture\":true}'::jsonb)",
    )
    .bind(run_id.as_uuid())
    .bind(step_id.as_uuid())
    .bind(uuid::Uuid::new_v4())
    .bind(attempt_id)
    .execute(database.repository.pool())
    .await
    .unwrap();

    let event_count = database
        .repository
        .list_events(run_id, 100, None)
        .await
        .unwrap()
        .len();
    sqlx::query("UPDATE workflow_diagnostic_spans SET recorded_at = clock_timestamp() - INTERVAL '60 days' WHERE event_id = $1")
        .bind(event_ids[0])
        .execute(database.repository.pool())
        .await
        .unwrap();

    let cutoff = chrono::Utc::now() - chrono::Duration::days(30);
    assert_eq!(
        database
            .repository
            .delete_diagnostic_spans_before(cutoff, 10)
            .await
            .unwrap(),
        1
    );
    let retained = database
        .repository
        .list_diagnostic_spans(run_id, 100, 0)
        .await
        .unwrap();
    assert_eq!(retained.len(), 1);
    assert_eq!(retained[0].event_id, event_ids[1]);
    assert_eq!(
        database
            .repository
            .delete_diagnostic_spans_before(cutoff, 10)
            .await
            .unwrap(),
        0
    );
    let external_evidence: (String, Value) = sqlx::query_as(
        "SELECT status, evidence FROM workflow_external_operations WHERE step_id = $1",
    )
    .bind(step_id.as_uuid())
    .fetch_one(database.repository.pool())
    .await
    .unwrap();
    assert_eq!(external_evidence.0, "UNKNOWN");
    assert_eq!(external_evidence.1["retention_fixture"], true);
    assert_eq!(
        database
            .repository
            .list_events(run_id, 100, None)
            .await
            .unwrap()
            .len(),
        event_count
    );
    database.cleanup().await;
}

#[tokio::test]
async fn python_remote_claim_requires_server_allowlist_and_python_feature() {
    let database = support::TestDatabase::migrated().await;
    let provisioned_token = database.provision_test_operator().await;
    assert_eq!(provisioned_token, OPERATOR_TOKEN);
    let config = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", database.connection_url().as_str()),
        ("AGENTRIX_EXECUTION_MODE", "remote"),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        ("AGENTRIX_WORKER_AUTH_TOKEN", TOKEN),
        (
            "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST",
            "python.agent.echo",
        ),
    ])
    .unwrap();
    let router = build_router_with_execution(
        config,
        Some(WorkflowRepository::new(database.repository.pool().clone())),
        reference_handlers().unwrap(),
        WorkerReadiness::default(),
    );
    let (create_status, workflow) = send_json(
        &router,
        authorized_post(
            "/v1/workflows".to_owned(),
            json!({
                "name": "python-worker-remote",
                "input": {},
                "steps": [{
                    "name": "python-echo",
                    "handler_id": "python.agent.echo",
                    "input": null
                }]
            }),
        ),
    )
    .await;
    assert_eq!(create_status, StatusCode::CREATED, "{workflow}");

    let worker_id = WorkerId::new();
    let instance_id = WorkerInstanceId::new();
    let (register_status, registration) = send_json(
        &router,
        authorized_post(
            "/v1/workers/register".to_owned(),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "worker_id": worker_id,
                "instance_id": instance_id,
                "runtime_version": "python-test",
                "capabilities": {
                    "runtime": "python",
                    "handler_ids": ["python.agent.echo"],
                    "protocol_features": [
                        "registration_v1",
                        "heartbeats_v1",
                        "graceful_stop_v1",
                        "task_execution_v1",
                        "python_execution_v1"
                    ],
                    "max_concurrency": 1
                }
            }),
        ),
    )
    .await;
    assert_eq!(register_status, StatusCode::OK, "{registration}");
    let generation = registration["registration_generation"].as_u64().unwrap();
    let (heartbeat_status, heartbeat) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/heartbeat"),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "instance_id": instance_id,
                "registration_generation": generation,
                "sequence": 1,
                "status": "ACTIVE"
            }),
        ),
    )
    .await;
    assert_eq!(heartbeat_status, StatusCode::OK, "{heartbeat}");

    let (claim_status, claim) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            claim_request(generation),
        ),
    )
    .await;
    assert_eq!(claim_status, StatusCode::OK, "{claim}");
    assert_eq!(claim["status"], "assigned");
    assert_eq!(claim["task"]["handler_id"], "python.agent.echo");
    assert!(claim["task"].get("input").is_some());
    assert!(claim["task"]["input"].is_null());
}

#[tokio::test]
async fn remote_dispatch_requires_advertised_server_safe_capability() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database).await;
    submit_identity_workflow(&router).await;
    let worker_id = WorkerId::new();
    let (instance_id, generation) =
        register_worker(&router, worker_id, vec!["test.unsupported"]).await;
    activate_worker(&router, worker_id, instance_id, generation).await;
    let (status, response) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            claim_request(generation),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(response["status"], "no_work_available");
    database.cleanup().await;
}

#[tokio::test]
async fn remote_workers_do_not_claim_local_workflows() {
    let database = support::TestDatabase::migrated().await;
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: RunId::new(),
            name: "local-only".to_owned(),
            input: json!({}),
            steps: vec![StepCreate {
                id: StepId::new(),
                name: "identity".to_owned(),
                handler_id: Some("json.identity".to_owned()),
                input: Some(json!({"value": 1})),
                retry_policy: Default::default(),
            }],
        })
        .await
        .unwrap();
    let router = configured_router(&database).await;
    let worker_id = WorkerId::new();
    let (instance_id, generation) =
        register_worker(&router, worker_id, vec!["json.identity"]).await;
    activate_worker(&router, worker_id, instance_id, generation).await;
    let (status, response) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            claim_request(generation),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(response["status"], "no_work_available");
    database.cleanup().await;
}

#[tokio::test]
async fn concurrent_remote_claims_cannot_own_the_same_step() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database).await;
    let workflow_id = submit_identity_workflow(&router).await;
    let worker_a = WorkerId::new();
    let worker_b = WorkerId::new();
    let (instance_a, generation_a) =
        register_worker(&router, worker_a, vec!["json.identity"]).await;
    let (instance_b, generation_b) =
        register_worker(&router, worker_b, vec!["json.identity"]).await;
    activate_worker(&router, worker_a, instance_a, generation_a).await;
    activate_worker(&router, worker_b, instance_b, generation_b).await;

    let (first, second) = tokio::join!(
        send_json(
            &router,
            authorized_post(
                format!("/v1/workers/{worker_a}/tasks/claim"),
                claim_request(generation_a),
            ),
        ),
        send_json(
            &router,
            authorized_post(
                format!("/v1/workers/{worker_b}/tasks/claim"),
                claim_request(generation_b),
            ),
        ),
    );
    assert_eq!(first.0, StatusCode::OK);
    assert_eq!(second.0, StatusCode::OK);
    let assigned = [&first.1, &second.1]
        .into_iter()
        .filter(|response| response["status"] == "assigned")
        .collect::<Vec<_>>();
    assert_eq!(assigned.len(), 1);
    assert_eq!(
        [first.1["status"].as_str(), second.1["status"].as_str()]
            .into_iter()
            .filter(|status| *status == Some("no_work_available"))
            .count(),
        1
    );
    let (attempt_status, attempts) = send_json(
        &router,
        operator_get(format!(
            "/v1/workflows/{workflow_id}/steps/{}/attempts?limit=10",
            assigned[0]["task"]["step_id"].as_str().unwrap()
        )),
    )
    .await;
    assert_eq!(attempt_status, StatusCode::OK);
    assert_eq!(attempts.as_array().unwrap().len(), 1);
    database.cleanup().await;
}

#[tokio::test]
async fn a_reclaimed_step_rejects_the_previous_remote_fencing_token() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database).await;
    let workflow_id = submit_identity_workflow(&router).await;
    let worker_id = WorkerId::new();
    let (instance_id, generation) =
        register_worker(&router, worker_id, vec!["json.identity"]).await;
    activate_worker(&router, worker_id, instance_id, generation).await;
    let (first_status, first_claim) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            claim_request(generation),
        ),
    )
    .await;
    assert_eq!(first_status, StatusCode::OK);
    let first_task = &first_claim["task"];
    let step_id = first_task["step_id"].as_str().unwrap();
    let first_attempt = first_task["attempt_id"].as_str().unwrap();
    let first_fence = first_task["fencing_token"].as_i64().unwrap();
    sqlx::query("UPDATE workflow_steps SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE id = $1")
        .bind(uuid::Uuid::parse_str(step_id).unwrap())
        .execute(database.repository.pool())
        .await
        .unwrap();

    let (second_status, second_claim) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            claim_request(generation),
        ),
    )
    .await;
    assert_eq!(second_status, StatusCode::OK);
    let second_task = &second_claim["task"];
    assert_ne!(second_task["attempt_id"], first_attempt);
    assert!(second_task["fencing_token"].as_i64().unwrap() > first_fence);

    let (stale_status, stale_error) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/{first_attempt}/result"),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "registration_generation": generation,
                "attempt_id": first_attempt,
                "fencing_token": first_fence,
                "outcome": {"outcome": "succeeded", "output": {"stale": true}}
            }),
        ),
    )
    .await;
    assert_eq!(stale_status, StatusCode::CONFLICT);
    assert_eq!(stale_error["error"]["code"], "version_conflict");

    let (commit_status, _) = send_json(
        &router,
        authorized_post(
            format!(
                "/v1/workers/{worker_id}/tasks/{}/result",
                second_task["attempt_id"].as_str().unwrap()
            ),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "registration_generation": generation,
                "attempt_id": second_task["attempt_id"],
                "fencing_token": second_task["fencing_token"],
                "outcome": {"outcome": "succeeded", "output": {"value": 42}}
            }),
        ),
    )
    .await;
    assert_eq!(commit_status, StatusCode::OK);
    let (workflow_status, workflow) = send_json(
        &router,
        operator_get(format!("/v1/workflows/{workflow_id}")),
    )
    .await;
    assert_eq!(workflow_status, StatusCode::OK);
    assert_eq!(workflow["status"], "COMPLETED");
    database.cleanup().await;
}

#[tokio::test]
async fn an_old_registration_generation_cannot_submit_a_claimed_result() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database).await;
    submit_identity_workflow(&router).await;
    let worker_id = WorkerId::new();
    let (old_instance, old_generation) =
        register_worker(&router, worker_id, vec!["json.identity"]).await;
    activate_worker(&router, worker_id, old_instance, old_generation).await;
    let (claim_status, claim) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            claim_request(old_generation),
        ),
    )
    .await;
    assert_eq!(claim_status, StatusCode::OK);
    let task = &claim["task"];
    let attempt_id = task["attempt_id"].as_str().unwrap();
    let fencing_token = task["fencing_token"].as_i64().unwrap();

    let (stopped_status, _) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/heartbeat"),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "instance_id": old_instance,
                "registration_generation": old_generation,
                "sequence": 2,
                "status": "STOPPED",
                "health": null
            }),
        ),
    )
    .await;
    assert_eq!(stopped_status, StatusCode::OK);
    let (new_instance, new_generation) =
        register_worker(&router, worker_id, vec!["json.identity"]).await;
    assert_ne!(new_instance, old_instance);
    assert_eq!(new_generation, old_generation + 1);

    let (result_status, error) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/{attempt_id}/result"),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "registration_generation": old_generation,
                "attempt_id": attempt_id,
                "fencing_token": fencing_token,
                "outcome": {"outcome": "succeeded", "output": {"value": 42}}
            }),
        ),
    )
    .await;
    assert_eq!(result_status, StatusCode::CONFLICT);
    assert_eq!(error["error"]["code"], "worker_generation_stale");
    database.cleanup().await;
}

#[tokio::test]
async fn remote_retry_submission_is_durable_and_duplicate_ack_is_idempotent() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database).await;
    let workflow_id = RunId::new();
    let step_id = StepId::new();
    database
        .repository
        .create_remote_workflow(WorkflowCreate {
            id: workflow_id,
            name: "remote-retry".to_owned(),
            input: json!({}),
            steps: vec![StepCreate {
                id: step_id,
                name: "retryable".to_owned(),
                handler_id: Some("json.identity".to_owned()),
                input: Some(json!({"value": 42})),
                retry_policy: RetryPolicy {
                    max_attempts: 2,
                    initial_delay_ms: 50,
                    max_delay_ms: 50,
                    backoff_multiplier_milli: 1_000,
                    jitter_percent: 0,
                    retryable_error_categories: vec![ExecutionErrorCategory::Unavailable],
                    handler_safety: HandlerRetrySafety::Pure,
                },
            }],
        })
        .await
        .unwrap();

    let worker_id = WorkerId::new();
    let (instance_id, generation) =
        register_worker(&router, worker_id, vec!["json.identity"]).await;
    activate_worker(&router, worker_id, instance_id, generation).await;
    let (claim_status, claim) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/claim"),
            claim_request(generation),
        ),
    )
    .await;
    assert_eq!(claim_status, StatusCode::OK);
    let task = &claim["task"];
    let attempt_id = task["attempt_id"].as_str().unwrap();
    let fencing_token = task["fencing_token"].as_i64().unwrap();
    let request = json!({
        "protocol_version": WORKER_PROTOCOL_V1,
        "registration_generation": generation,
        "attempt_id": attempt_id,
        "fencing_token": fencing_token,
        "outcome": {"outcome": "failed", "error_code": "upstream_unavailable", "category": "UNAVAILABLE"}
    });
    let result_path = format!("/v1/workers/{worker_id}/tasks/{attempt_id}/result");
    let (failure_status, first_ack) = send_json(
        &router,
        authorized_post(result_path.clone(), request.clone()),
    )
    .await;
    assert_eq!(failure_status, StatusCode::OK);
    assert_eq!(first_ack["retry_decision"], "SCHEDULED");
    let (duplicate_status, duplicate_ack) =
        send_json(&router, authorized_post(result_path, request)).await;
    assert_eq!(duplicate_status, StatusCode::OK);
    assert_eq!(duplicate_ack["duplicate"], true);

    let second_claim = tokio::time::timeout(std::time::Duration::from_secs(5), async {
        loop {
            let (status, response) = send_json(
                &router,
                authorized_post(
                    format!("/v1/workers/{worker_id}/tasks/claim"),
                    claim_request(generation),
                ),
            )
            .await;
            assert_eq!(status, StatusCode::OK);
            if response["status"] == "assigned" {
                break response;
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("the durable retry becomes eligible");
    let second_task = &second_claim["task"];
    assert_eq!(second_task["attempt_number"], 2);
    assert_eq!(second_task["operation_id"], task["operation_id"]);
    assert!(second_task["fencing_token"].as_i64().unwrap() > fencing_token);
    let second_attempt = second_task["attempt_id"].as_str().unwrap();
    let (success_status, success_ack) = send_json(
        &router,
        authorized_post(
            format!("/v1/workers/{worker_id}/tasks/{second_attempt}/result"),
            json!({
                "protocol_version": WORKER_PROTOCOL_V1,
                "registration_generation": generation,
                "attempt_id": second_attempt,
                "fencing_token": second_task["fencing_token"],
                "outcome": {"outcome": "succeeded", "output": {"value": 42}}
            }),
        ),
    )
    .await;
    assert_eq!(success_status, StatusCode::OK);
    assert_eq!(success_ack["accepted"], true);

    let (attempt_status, attempts) = send_json(
        &router,
        operator_get(format!(
            "/v1/workflows/{workflow_id}/steps/{step_id}/attempts?limit=10"
        )),
    )
    .await;
    assert_eq!(attempt_status, StatusCode::OK);
    assert_eq!(attempts.as_array().unwrap().len(), 2);
    let (event_status, events) = send_json(
        &router,
        operator_get(format!("/v1/workflows/{workflow_id}/events?limit=100")),
    )
    .await;
    assert_eq!(event_status, StatusCode::OK);
    assert_eq!(
        events
            .as_array()
            .unwrap()
            .iter()
            .filter(|event| event["event_type"] == "step.retry_scheduled")
            .count(),
        1
    );
    let (workflow_status, workflow) = send_json(
        &router,
        operator_get(format!("/v1/workflows/{workflow_id}")),
    )
    .await;
    assert_eq!(workflow_status, StatusCode::OK);
    assert_eq!(workflow["status"], "COMPLETED");
    database.cleanup().await;
}
