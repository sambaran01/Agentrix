use agentrix_coordinator::config::{AppConfig, PersistenceMode};

#[test]
fn worker_control_plane_is_disabled_by_default() {
    let config = AppConfig::default();
    assert!(!config.worker_control.enabled);
    assert!(config.worker_control.credential.is_none());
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
