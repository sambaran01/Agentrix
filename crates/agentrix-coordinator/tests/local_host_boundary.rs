use agentrix_coordinator::{app::build_router, config::AppConfig};
use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use tower::ServiceExt;

#[tokio::test]
async fn untrusted_hosts_fail_before_all_route_handlers_without_reflection() {
    for host in [
        "untrusted-rebinding.invalid",
        "127.0.0.1.untrusted.invalid",
        "192.168.1.2",
        "0.0.0.0",
        "user@localhost",
        "localhost:65536",
    ] {
        for path in ["/version", "/v1/workflows", "/v1/approvals", "/not-found"] {
            let response = build_router(AppConfig::default())
                .oneshot(
                    Request::get(path)
                        .header("host", host)
                        .body(Body::empty())
                        .unwrap(),
                )
                .await
                .unwrap();
            assert_eq!(response.status(), StatusCode::BAD_REQUEST, "{host} {path}");
            let body = to_bytes(response.into_body(), 4096).await.unwrap();
            assert!(!String::from_utf8_lossy(&body).contains(host));
        }
    }
}

#[tokio::test]
async fn loopback_authorities_and_existing_in_process_requests_remain_supported() {
    for host in [
        None,
        Some("localhost"),
        Some("LOCALHOST:5173"),
        Some("127.0.0.1:8080"),
        Some("127.4.3.2"),
        Some("[::1]:8080"),
    ] {
        let mut request = Request::get("/version");
        if let Some(host) = host {
            request = request.header("host", host);
        }
        let response = build_router(AppConfig::default())
            .oneshot(request.body(Body::empty()).unwrap())
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::OK, "{host:?}");
    }
}

#[tokio::test]
async fn duplicate_host_and_remote_absolute_uri_authority_fail_closed() {
    for request in [
        Request::get("/version")
            .header("host", "localhost")
            .header("host", "untrusted-rebinding.invalid")
            .body(Body::empty())
            .unwrap(),
        Request::get("http://untrusted-rebinding.invalid/version")
            .header("host", "localhost")
            .body(Body::empty())
            .unwrap(),
        Request::get("http://untrusted-rebinding.invalid/version")
            .body(Body::empty())
            .unwrap(),
    ] {
        let response = build_router(AppConfig::default())
            .oneshot(request)
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    }
}

#[tokio::test]
async fn cross_site_browser_mutations_fail_before_even_body_free_cancel() {
    for origin in [
        "https://untrusted-rebinding.invalid",
        "null",
        "http://localhost.untrusted.invalid:5173",
        "http://user@localhost:5173",
        "http://localhost:5173/private",
        "http://localhost:5173?token=private",
        "http://localhost:5173#private",
        "http://localhost:65536",
    ] {
        for path in [
            "/version",
            "/v1/workflows/00000000-0000-0000-0000-000000000001/cancel",
        ] {
            let response = build_router(AppConfig::default())
                .oneshot(
                    Request::post(path)
                        .header("host", "127.0.0.1:8080")
                        .header("origin", origin)
                        .body(Body::empty())
                        .unwrap(),
                )
                .await
                .unwrap();
            assert_eq!(response.status(), StatusCode::FORBIDDEN, "{origin} {path}");
        }
    }
    let response = build_router(AppConfig::default())
        .oneshot(
            Request::post("/version")
                .header("origin", "http://localhost:5173")
                .header("origin", "https://untrusted.invalid")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::FORBIDDEN);
}

#[tokio::test]
async fn local_browser_mutations_and_nonbrowser_clients_keep_existing_route_semantics() {
    for origin in [
        None,
        Some("http://127.0.0.1:5173"),
        Some("http://localhost:4173"),
        Some("https://[::1]:8443"),
    ] {
        let mut request = Request::post("/version");
        if let Some(origin) = origin {
            request = request.header("origin", origin);
        }
        let response = build_router(AppConfig::default())
            .oneshot(request.body(Body::empty()).unwrap())
            .await
            .unwrap();
        assert_eq!(
            response.status(),
            StatusCode::METHOD_NOT_ALLOWED,
            "{origin:?}"
        );
    }
}
