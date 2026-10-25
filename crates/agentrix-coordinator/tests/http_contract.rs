use agentrix_coordinator::{
    app::{build_router, build_router_with_execution},
    config::{AppConfig, WorkflowExecutionMode},
    errors::ApiError,
    execution::{WorkerReadiness, reference_handlers},
};
use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
    response::IntoResponse,
};
use serde_json::{Value, json};
use tower::ServiceExt;

async fn router_json(app: axum::Router, request: Request<Body>) -> (StatusCode, Value) {
    let response = app.oneshot(request).await.unwrap();
    let status = response.status();
    let body = to_bytes(response.into_body(), 65536).await.unwrap();
    (status, serde_json::from_slice(&body).unwrap())
}

#[tokio::test]
async fn workflow_graph_api_routes_validate_ids_queries_and_methods_with_safe_errors() {
    let (status, body) = get_json("/v1/workflows/untrusted-secret/graph").await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "invalid_request");
    assert!(!body.to_string().contains("untrusted-secret"));
    for query in [
        "limit=0",
        "limit=101",
        "offset=-1",
        "offset=1000001",
        "limit=secret",
        "token=secret",
    ] {
        let (status, body) = get_json(&format!("/v1/workflow-handlers?{query}")).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{query}: {body}");
        assert!(!body.to_string().contains("secret"));
    }
    let (status, body) = router_json(
        build_router(AppConfig::default()),
        Request::post("/v1/workflow-handlers")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::METHOD_NOT_ALLOWED);
    assert_eq!(body["error"]["code"], "method_not_allowed");
}

#[tokio::test]
async fn workflow_graph_api_handler_pages_only_expose_current_mode_allowlisted_ids() {
    let mut handlers = reference_handlers().unwrap();
    for index in 0..130 {
        handlers
            .register(
                &format!("local.handler_{index:03}"),
                |input: Value| async move { Ok(input) },
            )
            .unwrap();
    }
    for mode in [
        WorkflowExecutionMode::Disabled,
        WorkflowExecutionMode::Enabled,
        WorkflowExecutionMode::Remote,
    ] {
        let mut config = AppConfig {
            execution_mode: mode,
            ..AppConfig::default()
        };
        config.worker_control.python_handler_allowlist = vec!["python.safe".to_owned()];
        let app =
            build_router_with_execution(config, None, handlers.clone(), WorkerReadiness::default());
        let mut expected = match mode {
            WorkflowExecutionMode::Disabled => vec![],
            WorkflowExecutionMode::Enabled => handlers.identifiers(),
            WorkflowExecutionMode::Remote => {
                let mut ids = handlers.remote_pure_identifiers();
                ids.push("python.safe".to_owned());
                ids.sort();
                ids
            }
        };
        let (status, body) = router_json(
            app.clone(),
            Request::get("/v1/workflow-handlers?limit=100&offset=0")
                .body(Body::empty())
                .unwrap(),
        )
        .await;
        assert_eq!(status, StatusCode::OK);
        assert_eq!(
            body,
            json!({"items": expected.iter().take(100).collect::<Vec<_>>(), "limit": 100, "offset": 0})
        );
        let (status, body) = router_json(
            app.clone(),
            Request::get("/v1/workflow-handlers?limit=100&offset=100")
                .body(Body::empty())
                .unwrap(),
        )
        .await;
        assert_eq!(status, StatusCode::OK);
        assert_eq!(
            body["items"],
            json!(expected.iter().skip(100).collect::<Vec<_>>())
        );
        expected.truncate(50);
        let (status, body) = router_json(
            app,
            Request::get("/v1/workflow-handlers")
                .body(Body::empty())
                .unwrap(),
        )
        .await;
        assert_eq!(status, StatusCode::OK);
        assert_eq!(body, json!({"items": expected, "limit": 50, "offset": 0}));
    }
}

#[tokio::test]
async fn workflow_graph_api_retains_the_existing_request_body_limit() {
    let payload = json!({"name":"oversized", "input":"x".repeat(2 * 1024 * 1024), "steps":[]});
    let (status, body) = router_json(
        build_router(AppConfig::default()),
        Request::post("/v1/workflows")
            .header("content-type", "application/json")
            .body(Body::from(payload.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::PAYLOAD_TOO_LARGE);
    assert_eq!(body["error"]["code"], "payload_too_large");
}

async fn get_json(uri: &str) -> (StatusCode, Value) {
    let response = build_router(AppConfig::default())
        .oneshot(
            Request::get(uri)
                .body(Body::empty())
                .expect("valid request"),
        )
        .await
        .expect("router responds");
    let status = response.status();
    let body = to_bytes(response.into_body(), 4096)
        .await
        .expect("response body reads");

    (
        status,
        serde_json::from_slice(&body).expect("response is JSON"),
    )
}

#[tokio::test]
async fn liveness_returns_a_stable_json_contract() {
    let (status, body) = get_json("/health/live").await;

    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, json!({"status": "live"}));
}

#[tokio::test]
async fn readiness_reports_only_process_readiness() {
    let (status, body) = get_json("/health/ready").await;

    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, json!({"status": "ready"}));
    assert!(body.get("database").is_none());
    assert!(body.get("workers").is_none());
}

#[tokio::test]
async fn version_reports_service_and_package_metadata_without_runtime_config() {
    let (status, body) = get_json("/version").await;

    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["service"], "agentrix-coordinator");
    assert_eq!(body["version"], env!("CARGO_PKG_VERSION"));
    assert!(body.get("environment").is_none());
}

#[tokio::test]
async fn unknown_routes_use_a_sanitized_error_envelope() {
    let (status, body) = get_json("/private/path?token=not-logged").await;

    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(
        body,
        json!({
            "error": {
                "code": "not_found",
                "message": "The requested resource was not found."
            }
        })
    );
    assert!(!body.to_string().contains("not-logged"));
}

#[tokio::test]
async fn unsupported_methods_use_a_stable_error_envelope() {
    let response = build_router(AppConfig::default())
        .oneshot(
            Request::post("/health/live?credential=not-logged")
                .body(Body::empty())
                .expect("valid request"),
        )
        .await
        .expect("router responds");
    let status = response.status();
    let body = to_bytes(response.into_body(), 4096).await.unwrap();
    let body: Value = serde_json::from_slice(&body).unwrap();

    assert_eq!(status, StatusCode::METHOD_NOT_ALLOWED);
    assert_eq!(body["error"]["code"], "method_not_allowed");
    assert!(!body.to_string().contains("not-logged"));
}

#[tokio::test]
async fn concurrent_health_requests_are_independent() {
    let router = build_router(AppConfig::default());
    let live = router
        .clone()
        .oneshot(Request::get("/health/live").body(Body::empty()).unwrap());
    let ready = router.oneshot(Request::get("/health/ready").body(Body::empty()).unwrap());

    let (live, ready) = tokio::join!(live, ready);

    assert_eq!(live.unwrap().status(), StatusCode::OK);
    assert_eq!(ready.unwrap().status(), StatusCode::OK);
}

#[tokio::test]
async fn internal_error_details_are_not_returned_to_clients() {
    let response = ApiError::internal().into_response();
    let status = response.status();
    let body = to_bytes(response.into_body(), 4096).await.unwrap();
    let body = String::from_utf8(body.to_vec()).unwrap();

    assert_eq!(status, StatusCode::INTERNAL_SERVER_ERROR);
    assert!(!body.contains("credentials.env"));
    assert!(body.contains("internal_error"));
}

#[test]
fn configuration_has_safe_local_defaults() {
    let config = AppConfig::default();

    assert_eq!(config.http_bind_address.to_string(), "127.0.0.1:8080");
    assert_eq!(config.service_name, "agentrix-coordinator");
    assert_eq!(config.log_level.to_string(), "info");
    assert_eq!(config.runtime_environment.to_string(), "local");
    assert_eq!(config.shutdown_timeout.as_secs(), 30);
}

#[test]
fn configuration_parses_prefixed_environment_values() {
    let config = AppConfig::from_pairs([
        ("AGENTRIX_HTTP_ADDR", "127.0.0.1:9090"),
        ("AGENTRIX_SERVICE_NAME", "coordinator-test"),
        ("AGENTRIX_LOG_LEVEL", "debug"),
        ("AGENTRIX_ENVIRONMENT", "test"),
        ("AGENTRIX_SHUTDOWN_TIMEOUT_SECS", "12"),
        ("AGENTRIX_LOG_FORMAT", "json"),
    ])
    .expect("valid config parses");

    assert_eq!(config.http_bind_address.to_string(), "127.0.0.1:9090");
    assert_eq!(config.service_name, "coordinator-test");
    assert_eq!(config.log_level.to_string(), "debug");
    assert_eq!(config.runtime_environment.to_string(), "test");
    assert_eq!(config.shutdown_timeout.as_secs(), 12);
    assert_eq!(config.log_format.to_string(), "json");
}

#[test]
fn malformed_or_unsafe_configuration_fails_without_echoing_values() {
    for (name, value) in [
        ("AGENTRIX_HTTP_ADDR", "not-an-address"),
        ("AGENTRIX_SERVICE_NAME", "  "),
        ("AGENTRIX_LOG_LEVEL", "traceback"),
        ("AGENTRIX_ENVIRONMENT", "staging-secret"),
        ("AGENTRIX_SHUTDOWN_TIMEOUT_SECS", "not-a-number-secret"),
        ("AGENTRIX_SHUTDOWN_TIMEOUT_SECS", "999999"),
        ("AGENTRIX_LOG_FORMAT", "yaml"),
    ] {
        let error = AppConfig::from_pairs([(name, value)]).unwrap_err();
        let diagnostic = error.to_string();

        assert!(diagnostic.contains(name));
        assert!(!diagnostic.contains(value));
    }
}

#[test]
fn configuration_rejects_remote_unauthenticated_bind_addresses() {
    let error = AppConfig::from_pairs([("AGENTRIX_HTTP_ADDR", "0.0.0.0:8080")])
        .expect_err("remote bind must remain disabled without authentication");

    assert!(error.to_string().contains("AGENTRIX_HTTP_ADDR"));
    assert!(!error.to_string().contains("0.0.0.0"));
}

#[test]
fn service_name_limit_counts_characters() {
    let valid_name = "界".repeat(128);
    let config = AppConfig::from_pairs([("AGENTRIX_SERVICE_NAME", valid_name)])
        .expect("128 Unicode characters are accepted");
    assert_eq!(config.service_name.chars().count(), 128);

    let invalid_name = "界".repeat(129);
    let error = AppConfig::from_pairs([("AGENTRIX_SERVICE_NAME", invalid_name)])
        .expect_err("129 Unicode characters exceed the configured limit");
    assert!(error.to_string().contains("AGENTRIX_SERVICE_NAME"));
}
