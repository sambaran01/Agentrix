use agentrix_coordinator::config::{AppConfig, PersistenceMode};

#[test]
fn worker_control_plane_is_disabled_by_default() {
    let config = AppConfig::default();
    assert!(!config.worker_control.enabled);
    assert!(config.worker_control.credential.is_none());
}

#[test]
fn per_worker_tokens_enable_worker_control_without_a_shared_group_token() {
    let worker_a = "2f32046d-29f3-4b2a-bda5-6b75bb1188f1";
    let worker_b = "f4627cca-3dd7-4d04-9e5f-8ff124645678";
    let tokens = format!(
        r#"{{"{worker_a}":"worker-a-token-with-at-least-32-bytes-0123456789","{worker_b}":"worker-b-token-with-at-least-32-bytes-0123456789"}}"#
    );
    let config = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", "postgres://localhost/agentrix"),
        ("AGENTRIX_EXECUTION_MODE", "remote"),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        ("AGENTRIX_WORKER_AUTH_TOKENS_JSON", tokens.as_str()),
    ])
    .unwrap();

    assert!(config.worker_control.credential.is_none());
    assert_eq!(config.worker_control.credentials_by_worker.len(), 2);
}

#[test]
fn per_worker_tokens_reject_duplicate_tokens_and_shared_token_mixing() {
    let worker_a = "2f32046d-29f3-4b2a-bda5-6b75bb1188f1";
    let worker_b = "f4627cca-3dd7-4d04-9e5f-8ff124645678";
    let shared_token = "same-worker-token-with-sufficient-entropy-0123456789";
    let duplicates = format!(r#"{{"{worker_a}":"{shared_token}","{worker_b}":"{shared_token}"}}"#);
    let error = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", "postgres://localhost/agentrix"),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        ("AGENTRIX_WORKER_AUTH_TOKENS_JSON", duplicates.as_str()),
    ])
    .unwrap_err();
    assert!(
        error
            .to_string()
            .contains("AGENTRIX_WORKER_AUTH_TOKENS_JSON")
    );

    let mixed = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", "postgres://localhost/agentrix"),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        ("AGENTRIX_WORKER_AUTH_TOKEN", shared_token),
        (
            "AGENTRIX_WORKER_AUTH_TOKENS_JSON",
            format!(r#"{{"{worker_a}":"another-worker-token-with-32-bytes-0123456789"}}"#).as_str(),
        ),
    ])
    .unwrap_err();
    assert!(
        mixed
            .to_string()
            .contains("AGENTRIX_WORKER_AUTH_TOKENS_JSON")
    );
}

#[test]
fn worker_control_requires_postgres_and_a_high_entropy_token() {
    let missing_persistence = AppConfig::from_pairs([
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        (
            "AGENTRIX_WORKER_AUTH_TOKEN",
            "a-long-worker-token-for-tests-0123456789",
        ),
    ])
    .unwrap_err();
    assert!(
        missing_persistence
            .to_string()
            .contains("AGENTRIX_PERSISTENCE_MODE")
    );

    let missing_token = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", "postgres://localhost/agentrix"),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
    ])
    .unwrap_err();
    assert!(
        missing_token
            .to_string()
            .contains("AGENTRIX_WORKER_AUTH_TOKEN")
    );

    let weak_token = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", "postgres://localhost/agentrix"),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        ("AGENTRIX_WORKER_AUTH_TOKEN", "too-short"),
    ])
    .unwrap_err();
    assert!(
        weak_token
            .to_string()
            .contains("AGENTRIX_WORKER_AUTH_TOKEN")
    );

    let whitespace_token = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", "postgres://localhost/agentrix"),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        (
            "AGENTRIX_WORKER_AUTH_TOKEN",
            "a-long-worker-token with-space-0123456789",
        ),
    ])
    .unwrap_err();
    assert!(
        whitespace_token
            .to_string()
            .contains("AGENTRIX_WORKER_AUTH_TOKEN")
    );

    let non_ascii_token = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", "postgres://localhost/agentrix"),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        (
            "AGENTRIX_WORKER_AUTH_TOKEN",
            "abcdefghijklmnopqrstuvwxyz012345é",
        ),
    ])
    .unwrap_err();
    assert!(
        non_ascii_token
            .to_string()
            .contains("AGENTRIX_WORKER_AUTH_TOKEN")
    );
}

#[test]
fn worker_timing_configuration_is_bounded_and_requires_heartbeat_margin() {
    let valid = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", "postgres://localhost/agentrix"),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        (
            "AGENTRIX_WORKER_AUTH_TOKEN",
            "a-long-worker-token-for-tests-0123456789",
        ),
        ("AGENTRIX_WORKER_HEARTBEAT_SECS", "4"),
        ("AGENTRIX_WORKER_LEASE_SECS", "15"),
    ])
    .unwrap();
    assert_eq!(valid.persistence_mode, PersistenceMode::Postgres);

    let invalid = AppConfig::from_pairs([
        ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
        ("AGENTRIX_DATABASE_URL", "postgres://localhost/agentrix"),
        ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
        (
            "AGENTRIX_WORKER_AUTH_TOKEN",
            "a-long-worker-token-for-tests-0123456789",
        ),
        ("AGENTRIX_WORKER_HEARTBEAT_SECS", "5"),
        ("AGENTRIX_WORKER_LEASE_SECS", "15"),
    ])
    .unwrap_err();
    assert!(
        invalid
            .to_string()
            .contains("AGENTRIX_WORKER_HEARTBEAT_SECS")
    );
}
