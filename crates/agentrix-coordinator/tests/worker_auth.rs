use agentrix_coordinator::worker_auth::{WorkerAuthentication, WorkerCredential};
use axum::http::{HeaderMap, HeaderValue, header::AUTHORIZATION};
use std::collections::HashMap;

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

#[test]
fn dedicated_worker_tokens_do_not_authenticate_as_other_workers() {
    let worker_a = uuid::Uuid::new_v4();
    let worker_b = uuid::Uuid::new_v4();
    let token_a = "worker-a-token-with-sufficient-entropy-0123456789";
    let token_b = "worker-b-token-with-sufficient-entropy-0123456789";
    let authentication = WorkerAuthentication::new(
        None,
        HashMap::from([
            (worker_a, WorkerCredential::from_token(token_a)),
            (worker_b, WorkerCredential::from_token(token_b)),
        ]),
    );

    let identity_a = authentication
        .authenticate(&authorization(token_a))
        .unwrap();
    let identity_b = authentication
        .authenticate(&authorization(token_b))
        .unwrap();
    assert_eq!(identity_a.worker_id(), Some(worker_a));
    assert_eq!(identity_b.worker_id(), Some(worker_b));
    assert!(identity_a.authorizes(worker_a));
    assert!(!identity_a.authorizes(worker_b));
    assert!(!identity_b.authorizes(worker_a));
    assert_ne!(identity_a.fingerprint(), identity_b.fingerprint());
}

#[test]
fn shared_group_token_is_not_accepted_as_a_dedicated_secret_identity() {
    let token = "legacy-group-token-with-sufficient-entropy-0123456789";
    let authentication =
        WorkerAuthentication::new(Some(WorkerCredential::from_token(token)), HashMap::new());
    let identity = authentication.authenticate(&authorization(token)).unwrap();

    assert_eq!(identity.worker_id(), None);
    assert!(!identity.has_dedicated_identity(uuid::Uuid::new_v4()));
}

fn authorization(token: &str) -> axum::http::HeaderMap {
    use axum::http::{HeaderMap, HeaderValue, header::AUTHORIZATION};
    let mut headers = HeaderMap::new();
    headers.insert(
        AUTHORIZATION,
        HeaderValue::from_str(&format!("Bearer {token}")).unwrap(),
    );
    headers
}
