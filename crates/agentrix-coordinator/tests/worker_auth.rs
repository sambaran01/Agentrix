use agentrix_coordinator::worker_auth::WorkerCredential;
use axum::http::{HeaderMap, HeaderValue, header::AUTHORIZATION};

#[test]
fn worker_credential_verifies_bearer_token_and_rejects_missing_or_malformed_headers() {
    let credential = WorkerCredential::from_token("a-long-worker-token-for-tests-0123456789");
    let mut headers = HeaderMap::new();
    assert!(!credential.verify_headers(&headers));

    headers.insert(
        AUTHORIZATION,
        HeaderValue::from_static("Bearer a-long-worker-token-for-tests-0123456789"),
    );
    assert!(credential.verify_headers(&headers));

    headers.insert(AUTHORIZATION, HeaderValue::from_static("Basic not-a-token"));
    assert!(!credential.verify_headers(&headers));

    headers.insert(AUTHORIZATION, HeaderValue::from_static("Bearer  spaced"));
    assert!(!credential.verify_headers(&headers));
}

#[test]
fn worker_credential_rejects_duplicate_authorization_headers() {
    let credential = WorkerCredential::from_token("a-long-worker-token-for-tests-0123456789");
    let mut headers = HeaderMap::new();
    headers.append(
        AUTHORIZATION,
        HeaderValue::from_static("Bearer a-long-worker-token-for-tests-0123456789"),
    );
    headers.append(
        AUTHORIZATION,
        HeaderValue::from_static("Bearer another-token"),
    );
    assert!(!credential.verify_headers(&headers));
}

#[test]
fn worker_credential_uses_fixed_length_digest_comparison_and_redacts_debug() {
    let token = "a-long-worker-token-for-tests-0123456789";
    let credential = WorkerCredential::from_token(token);
    let debug = format!("{credential:?}");
    assert!(!debug.contains(token));

    let mut headers = HeaderMap::new();
    headers.insert(
        AUTHORIZATION,
        HeaderValue::from_str(&format!("Bearer {}x", &token[..token.len() - 1])).unwrap(),
    );
    assert!(!credential.verify_headers(&headers));
}

#[test]
fn worker_credential_accepts_the_configured_maximum_token_length() {
    let token = "a".repeat(4096);
    let credential = WorkerCredential::from_token(&token);
    let mut headers = HeaderMap::new();
    headers.insert(
        AUTHORIZATION,
        HeaderValue::from_str(&format!("Bearer {token}")).unwrap(),
    );

    assert!(credential.verify_headers(&headers));
}
