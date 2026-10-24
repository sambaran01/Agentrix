mod support;

use agentrix_coordinator::{
    app::build_router_with_repository, config::AppConfig, persistence::WorkflowRepository,
};
use agentrix_core::WorkerId;
use agentrix_protocol::worker::{
    WORKER_PROTOCOL_V1, WorkerCapabilities, WorkerFeature, WorkerInstanceId, WorkerRuntime,
};
use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use serde_json::{Value, json};
use tower::ServiceExt;

const TOKEN: &str = "test-only-worker-token-with-at-least-32-bytes";

fn configured_router(database: &support::TestDatabase) -> axum::Router {
    let config = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", database.connection_url().as_str()),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        ("AGENTRIX_WORKER_AUTH_TOKEN", TOKEN),
    ])
    .unwrap();
    build_router_with_repository(
        config,
        Some(WorkflowRepository::new(database.repository.pool().clone())),
    )
}

async fn json_response(response: axum::response::Response) -> (StatusCode, Value) {
    let status = response.status();
    let body = to_bytes(response.into_body(), 32 * 1024).await.unwrap();
    (status, serde_json::from_slice(&body).unwrap())
}

#[tokio::test]
async fn worker_routes_require_auth_and_registration_is_inspectable() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database);
    let worker_id = WorkerId::new();
    let instance_id = WorkerInstanceId::new();
    let body = json!({
        "protocol_version": WORKER_PROTOCOL_V1,
        "worker_id": worker_id,
        "instance_id": instance_id,
        "runtime_version": "0.1.0",
        "capabilities": WorkerCapabilities {
            runtime: WorkerRuntime::Rust,
            handler_ids: vec!["json.identity".to_owned()],
            protocol_features: vec![WorkerFeature::RegistrationV1, WorkerFeature::HeartbeatsV1],
            max_concurrency: 2,
        },
        "metadata": {"zone": "local"}
    });

    let unauthorized = router
        .clone()
        .oneshot(
            Request::post("/v1/workers/register")
                .header("content-type", "application/json")
                .body(Body::from(body.to_string()))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(unauthorized.status(), StatusCode::UNAUTHORIZED);
    assert_eq!(unauthorized.headers()["www-authenticate"], "Bearer");

    let (status, registration) = json_response(
        router
            .clone()
            .oneshot(
                Request::post("/v1/workers/register")
                    .header("authorization", format!("Bearer {TOKEN}"))
                    .header("content-type", "application/json")
                    .body(Body::from(body.to_string()))
                    .unwrap(),
            )
            .await
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(registration["registration_generation"], 1);

    let (status, listing) = json_response(
        router
            .clone()
            .oneshot(
                Request::get("/v1/workers?limit=20&offset=0")
                    .header("authorization", format!("Bearer {TOKEN}"))
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(listing["items"].as_array().unwrap().len(), 1);
    assert_eq!(listing["items"][0]["worker_id"], worker_id.to_string());

    let invalid_auth = router
        .oneshot(
            Request::get(format!("/v1/workers/{worker_id}"))
                .header("authorization", "Bearer wrong")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(invalid_auth.status(), StatusCode::UNAUTHORIZED);
    database.cleanup().await;
}

#[tokio::test]
async fn malformed_payload_and_invalid_worker_id_are_rejected_without_internal_details() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database);
    let malformed = json_response(
        router
            .clone()
            .oneshot(
                Request::post("/v1/workers/register")
                    .header("authorization", format!("Bearer {TOKEN}"))
                    .header("content-type", "application/json")
                    .body(Body::from("{bad"))
                    .unwrap(),
            )
            .await
            .unwrap(),
    )
    .await;
    assert_eq!(malformed.0, StatusCode::BAD_REQUEST);

    let invalid_id = json_response(
        router
            .oneshot(
                Request::get("/v1/workers/not-a-worker-id")
                    .header("authorization", format!("Bearer {TOKEN}"))
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap(),
    )
    .await;
    assert_eq!(invalid_id.0, StatusCode::BAD_REQUEST);
    assert!(!invalid_id.1.to_string().contains("postgres"));
    database.cleanup().await;
}

#[tokio::test]
async fn worker_payload_limit_rejects_oversized_request_bodies() {
    let database = support::TestDatabase::migrated().await;
    let router = configured_router(&database);
    let oversized_body = vec![b'x'; 2 * 1024 * 1024 + 1];
    let response = router
        .oneshot(
            Request::post("/v1/workers/register")
                .header("authorization", format!("Bearer {TOKEN}"))
                .header("content-type", "application/json")
                .body(Body::from(oversized_body))
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::PAYLOAD_TOO_LARGE);
    database.cleanup().await;
}
