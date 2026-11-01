mod support;

use agentrix_coordinator::{
    app::{build_router, build_router_with_repository},
    config::AppConfig,
    operator_auth::GeneratedOperatorCredential,
};
use axum::{
    body::{Body, to_bytes},
    http::{HeaderValue, Request, StatusCode, header},
};
use serde_json::{Value, json};
use tower::ServiceExt;
use uuid::Uuid;

async fn response_json(app: axum::Router, request: Request<Body>) -> (StatusCode, Value) {
    let response = app.oneshot(request).await.expect("router responds");
    let status = response.status();
    let body = to_bytes(response.into_body(), 16 * 1024)
        .await
        .expect("bounded response body reads");
    (
        status,
        serde_json::from_slice(&body).expect("response uses the JSON error envelope"),
    )
}

fn create_policy_workflow() -> Value {
    json!({
        "name": "m10-approval-boundary",
        "input": {"source": "synthetic"},
        "steps": [{
            "name": "protected-operation",
            "handler_id": "json.identity",
            "input": {"marker": "synthetic-sensitive-value"}
        }],
        "policy": {
            "schema_version": 1,
            "policy_id": "m10-test-policy",
            "version": 1,
            "default_decision": "DENY",
            "rules": [{
                "handler_id": "json.identity",
                "decision": "REQUIRE_APPROVAL"
            }]
        }
    })
}

#[tokio::test]
async fn workflow_json_boundary_rejects_malformed_utf8_duplicate_fields_and_oversize() {
    let database = support::TestDatabase::migrated().await;
    let token = database.provision_test_operator().await;
    let app = build_router_with_repository(AppConfig::default(), Some(database.repository.clone()));
    let cases: [(&str, Vec<u8>); 4] = [
        ("malformed JSON", br#"{"name":"secret""#.to_vec()),
        (
            "invalid UTF-8",
            vec![
                b'{', b'"', b'n', b'a', b'm', b'e', b'"', b':', b'"', 0xff, b'"', b'}',
            ],
        ),
        (
            "duplicate top-level key",
            br#"{"name":"first","name":"second","input":{},"steps":[]}"#.to_vec(),
        ),
        (
            "duplicate policy key",
            br#"{"name":"x","input":{},"steps":[],"policy":null,"policy":null}"#.to_vec(),
        ),
    ];

    for (label, body) in cases {
        let (status, response) = response_json(
            app.clone(),
            Request::post("/v1/workflows")
                .header(header::CONTENT_TYPE, "application/json")
                .header(header::AUTHORIZATION, format!("Bearer {token}"))
                .body(Body::from(body))
                .unwrap(),
        )
        .await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{label}: {response}");
        assert_eq!(response["error"]["code"], "invalid_request", "{label}");
        assert!(!response.to_string().contains("secret"), "{label}");
    }

    let (status, response) = response_json(
        app,
        Request::post("/v1/workflows")
            .header(header::CONTENT_TYPE, "application/json")
            .header(header::AUTHORIZATION, format!("Bearer {token}"))
            .body(Body::from(vec![b'x'; 2 * 1024 * 1024 + 1]))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::PAYLOAD_TOO_LARGE);
    assert_eq!(response["error"]["code"], "payload_too_large");
    database.cleanup().await;
}

#[tokio::test]
async fn authenticated_operator_routes_fail_closed_and_ignore_caller_claimed_identity() {
    let database = support::TestDatabase::migrated().await;
    let _isolated_connection_url = database.connection_url();
    let generated = GeneratedOperatorCredential::generate();
    let credential_id = generated.credential_id();
    let verifier = generated.verifier();
    let token = generated.into_token();
    let generation = database
        .repository
        .provision_operator_authority(credential_id, verifier)
        .await
        .unwrap();
    let app = build_router_with_repository(AppConfig::default(), Some(database.repository.clone()));

    let workflow_body = create_policy_workflow();
    let (status, body) = response_json(
        app.clone(),
        Request::post("/v1/workflows")
            .header(header::CONTENT_TYPE, "application/json")
            .body(Body::from(workflow_body.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED, "{body}");
    assert_eq!(body["error"]["code"], "operator_unauthorized");

    let (status, body) = response_json(
        app.clone(),
        Request::post("/v1/workflows")
            .header(header::CONTENT_TYPE, "application/json")
            .header(header::AUTHORIZATION, format!("Bearer {token}"))
            .body(Body::from(workflow_body.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::CREATED, "{body}");
    // Approval requests are materialized by the scheduler claim boundary.
    assert!(
        database
            .repository
            .claim_next_step(
                agentrix_core::WorkerId::new(),
                std::time::Duration::from_secs(30)
            )
            .await
            .unwrap()
            .is_none()
    );
    let pending = database
        .repository
        .list_pending_approvals(10, 0)
        .await
        .unwrap();
    assert_eq!(pending.len(), 1);
    let approval_id = pending[0].id;

    for request in [
        Request::get("/v1/approvals").body(Body::empty()).unwrap(),
        Request::get(format!("/v1/approvals/{approval_id}"))
            .body(Body::empty())
            .unwrap(),
        Request::post(format!("/v1/approvals/{approval_id}/approve"))
            .header(header::CONTENT_TYPE, "application/json")
            .body(Body::from(
                json!({"decision_id": Uuid::new_v4(), "expected_version": 1}).to_string(),
            ))
            .unwrap(),
    ] {
        let (status, body) = response_json(app.clone(), request).await;
        assert_eq!(status, StatusCode::UNAUTHORIZED, "{body}");
        assert_eq!(body["error"]["code"], "operator_unauthorized");
    }

    let forged = json!({
        "decision_id": Uuid::new_v4(),
        "expected_version": 1,
        "actor": "admin"
    });
    let (status, body) = response_json(
        app.clone(),
        Request::post(format!("/v1/approvals/{approval_id}/approve"))
            .header(header::CONTENT_TYPE, "application/json")
            .header(header::AUTHORIZATION, format!("Bearer {token}"))
            .body(Body::from(forged.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{body}");
    assert_eq!(body["error"]["code"], "invalid_request");
    assert_eq!(
        database
            .repository
            .get_approval(approval_id)
            .await
            .unwrap()
            .approval
            .status,
        "PENDING"
    );

    let mut duplicated_auth = Request::get("/v1/approvals")
        .header(header::AUTHORIZATION, format!("Bearer {token}"))
        .body(Body::empty())
        .unwrap();
    duplicated_auth.headers_mut().append(
        header::AUTHORIZATION,
        HeaderValue::from_static("Bearer agx_op_v1_invalid"),
    );
    let (status, body) = response_json(app, duplicated_auth).await;
    assert_eq!(status, StatusCode::UNAUTHORIZED, "{body}");
    assert_eq!(body["error"]["code"], "operator_unauthorized");

    // Keep this explicit: actor identity is sourced from the provisioned authority,
    // and the pending request is still bound to that authority generation.
    assert_eq!(generation, 1);
    assert_eq!(
        database
            .repository
            .get_approval(approval_id)
            .await
            .unwrap()
            .approval
            .status,
        "PENDING"
    );
    database.cleanup().await;
}

#[tokio::test]
async fn traversal_like_paths_and_unsupported_methods_return_bounded_errors() {
    for path in [
        "/v1/workflows/../../etc/passwd",
        "/v1/workflows/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
        "/v1/workflows/%252e%252e%252fetc%252fpasswd",
    ] {
        let response = build_router(AppConfig::default())
            .oneshot(Request::get(path).body(Body::empty()).unwrap())
            .await
            .unwrap();
        assert_ne!(response.status(), StatusCode::OK, "{path}");
        let body = to_bytes(response.into_body(), 4096).await.unwrap();
        let body = String::from_utf8(body.to_vec()).unwrap();
        assert!(!body.contains("root:"), "{path}");
        assert!(!body.contains("/etc/passwd"), "{path}");
    }

    for method in ["DELETE", "PATCH", "OPTIONS", "TRACE"] {
        let response = build_router(AppConfig::default())
            .oneshot(
                Request::builder()
                    .method(method)
                    .uri("/health/live")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(
            response.status(),
            StatusCode::METHOD_NOT_ALLOWED,
            "{method}"
        );
        let body = to_bytes(response.into_body(), 4096).await.unwrap();
        let body: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(body["error"]["code"], "method_not_allowed");
    }
}
