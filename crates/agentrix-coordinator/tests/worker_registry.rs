mod support;

use std::time::Duration;

use agentrix_coordinator::worker_auth::WorkerCredential;
use agentrix_coordinator::worker_registry::{WorkerRegistry, WorkerRegistryError};
use agentrix_core::WorkerId;
use agentrix_protocol::worker::{
    WorkerCapabilities, WorkerFeature, WorkerHeartbeatRequest, WorkerHeartbeatStatus,
    WorkerInstanceId, WorkerProtocolVersion, WorkerRegisterRequest, WorkerRuntime,
};
use serde_json::json;
use sqlx::postgres::PgPoolOptions;
use uuid::Uuid;

fn registry(database: &support::TestDatabase) -> WorkerRegistry {
    WorkerRegistry::new(
        database.repository.pool().clone(),
        Duration::from_secs(1),
        Duration::from_secs(4),
        1024,
        WorkerCredential::from_token("test-only-worker-token-with-at-least-32-bytes").fingerprint(),
    )
}

fn request(worker_id: WorkerId, instance_id: WorkerInstanceId) -> WorkerRegisterRequest {
    WorkerRegisterRequest {
        protocol_version: WorkerProtocolVersion::V1,
        worker_id,
        instance_id,
        runtime_version: "0.1.0".to_owned(),
        capabilities: WorkerCapabilities {
            runtime: WorkerRuntime::Rust,
            handler_ids: vec!["json.identity".to_owned()],
            protocol_features: vec![WorkerFeature::RegistrationV1, WorkerFeature::HeartbeatsV1],
            max_concurrency: 2,
        },
        metadata: Some(json!({"zone": "local", "nested": {"api_token": "never-persist-this"}})),
    }
}

fn heartbeat(
    instance_id: WorkerInstanceId,
    generation: u64,
    sequence: u64,
    status: WorkerHeartbeatStatus,
) -> WorkerHeartbeatRequest {
    WorkerHeartbeatRequest {
        protocol_version: WorkerProtocolVersion::V1,
        instance_id,
        registration_generation: generation,
        sequence,
        status,
        health: Some(json!({"ok": true})),
    }
}

#[tokio::test]
async fn registration_is_durable_redacted_and_same_payload_is_idempotent() {
    let database = support::TestDatabase::migrated().await;
    let registry = registry(&database);
    let worker_id = WorkerId::new();
    let instance_id = WorkerInstanceId::new();
    let request = request(worker_id, instance_id);

    let first = registry.register(request.clone()).await.unwrap();
    let again = registry.register(request).await.unwrap();
    let record = registry.get(worker_id).await.unwrap();
    let events = registry.events(worker_id, 20, 0).await.unwrap();

    assert_eq!(first.registration_generation, 1);
    assert_eq!(again.registration_generation, first.registration_generation);
    assert_eq!(record.status, first.status);
    assert_eq!(
        record.metadata.unwrap()["nested"]["api_token"],
        "[REDACTED]"
    );
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].event_type, "worker.registered");
    let restarted_pool = PgPoolOptions::new()
        .max_connections(2)
        .connect(&database.connection_url())
        .await
        .unwrap();
    let restarted = WorkerRegistry::new(
        restarted_pool.clone(),
        Duration::from_secs(1),
        Duration::from_secs(4),
        1024,
        WorkerCredential::from_token("test-only-worker-token-with-at-least-32-bytes").fingerprint(),
    );
    assert_eq!(
        restarted
            .get(worker_id)
            .await
            .unwrap()
            .registration_generation,
        1
    );
    restarted_pool.close().await;
    database.cleanup().await;
}

#[tokio::test]
async fn heartbeat_duplicates_are_idempotent_and_stale_generations_are_rejected() {
    let database = support::TestDatabase::migrated().await;
    let registry = registry(&database);
    let worker_id = WorkerId::new();
    let old_instance = WorkerInstanceId::new();
    let registration = registry
        .register(request(worker_id, old_instance))
        .await
        .unwrap();
    let pulse = heartbeat(
        old_instance,
        registration.registration_generation,
        1,
        WorkerHeartbeatStatus::Active,
    );
    let first = registry.heartbeat(worker_id, pulse.clone()).await.unwrap();
    let duplicate = registry.heartbeat(worker_id, pulse).await.unwrap();
    assert!(!first.duplicate);
    assert!(duplicate.duplicate);
    assert_eq!(first.lease_expires_at, duplicate.lease_expires_at);

    registry
        .heartbeat(
            worker_id,
            heartbeat(
                old_instance,
                registration.registration_generation,
                2,
                WorkerHeartbeatStatus::Stopped,
            ),
        )
        .await
        .unwrap();
    let new_instance = WorkerInstanceId::new();
    let replacement = registry
        .register(request(worker_id, new_instance))
        .await
        .unwrap();
    assert_eq!(replacement.registration_generation, 2);
    assert_eq!(
        registry
            .heartbeat(
                worker_id,
                heartbeat(
                    old_instance,
                    registration.registration_generation,
                    2,
                    WorkerHeartbeatStatus::Active
                ),
            )
            .await,
        Err(WorkerRegistryError::StaleGeneration)
    );
    let events = registry.events(worker_id, 20, 0).await.unwrap();
    assert_eq!(
        events
            .iter()
            .map(|event| event.event_sequence)
            .collect::<Vec<_>>(),
        [1, 2, 3, 4]
    );
    assert_eq!(events[3].event_type, "worker.registration_replaced");
    database.cleanup().await;
}

#[tokio::test]
async fn expired_registration_is_durable_and_replacement_gets_new_generation() {
    let database = support::TestDatabase::migrated().await;
    let registry = registry(&database);
    let worker_id = WorkerId::new();
    let instance_id = WorkerInstanceId::new();
    let first = registry
        .register(request(worker_id, instance_id))
        .await
        .unwrap();
    let active_heartbeat = heartbeat(
        instance_id,
        first.registration_generation,
        1,
        WorkerHeartbeatStatus::Active,
    );
    registry
        .heartbeat(worker_id, active_heartbeat.clone())
        .await
        .unwrap();
    sqlx::query("UPDATE worker_registrations SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE worker_id = $1")
        .bind(worker_id.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();
    let unavailable_by_database_time = registry.get(worker_id).await.unwrap();
    assert_eq!(
        unavailable_by_database_time.status,
        agentrix_protocol::worker::WorkerLifecycleStatus::Active
    );
    assert!(!unavailable_by_database_time.available);
    assert_eq!(registry.expire_due().await.unwrap(), 1);
    assert_eq!(
        registry.get(worker_id).await.unwrap().status,
        agentrix_protocol::worker::WorkerLifecycleStatus::Expired
    );
    assert_eq!(
        registry.heartbeat(worker_id, active_heartbeat).await,
        Err(WorkerRegistryError::StaleGeneration)
    );
    let replacement = registry
        .register(request(worker_id, WorkerInstanceId::new()))
        .await
        .unwrap();
    assert_eq!(
        replacement.registration_generation,
        first.registration_generation + 1
    );
    let events = registry.events(worker_id, 20, 0).await.unwrap();
    assert_eq!(
        events
            .iter()
            .map(|event| event.event_type.as_str())
            .collect::<Vec<_>>(),
        [
            "worker.registered",
            "worker.heartbeat_activated",
            "worker.lease_expired",
            "worker.registration_replaced"
        ]
    );
    database.cleanup().await;
}

#[tokio::test]
async fn concurrent_registration_never_replaces_a_live_instance() {
    let database = support::TestDatabase::migrated().await;
    let registry = registry(&database);
    let worker_id = WorkerId::new();
    let first_request = request(worker_id, WorkerInstanceId::new());
    let second_request = request(worker_id, WorkerInstanceId::new());
    let (first, second) = tokio::join!(
        registry.register(first_request),
        registry.register(second_request)
    );
    assert_ne!(first.is_ok(), second.is_ok());
    let record = registry.get(worker_id).await.unwrap();
    assert_eq!(record.registration_generation, 1);
    assert_eq!(registry.events(worker_id, 10, 0).await.unwrap().len(), 1);
    database.cleanup().await;
}

#[tokio::test]
async fn conflicting_duplicate_heartbeat_and_invalid_transition_are_rejected() {
    let database = support::TestDatabase::migrated().await;
    let registry = registry(&database);
    let worker_id = WorkerId::new();
    let instance_id = WorkerInstanceId::new();
    let registration = registry
        .register(request(worker_id, instance_id))
        .await
        .unwrap();
    let pulse = heartbeat(
        instance_id,
        registration.registration_generation,
        1,
        WorkerHeartbeatStatus::Active,
    );
    registry.heartbeat(worker_id, pulse.clone()).await.unwrap();
    let mut conflicting = pulse;
    conflicting.status = WorkerHeartbeatStatus::Draining;
    assert_eq!(
        registry.heartbeat(worker_id, conflicting).await,
        Err(WorkerRegistryError::StaleSequence)
    );
    registry
        .heartbeat(
            worker_id,
            heartbeat(
                instance_id,
                registration.registration_generation,
                2,
                WorkerHeartbeatStatus::Draining,
            ),
        )
        .await
        .unwrap();
    assert_eq!(
        registry
            .heartbeat(
                worker_id,
                heartbeat(
                    instance_id,
                    registration.registration_generation,
                    3,
                    WorkerHeartbeatStatus::Active
                )
            )
            .await,
        Err(WorkerRegistryError::InvalidTransition)
    );
    database.cleanup().await;
}

#[tokio::test]
async fn metadata_size_and_pagination_are_bounded() {
    let database = support::TestDatabase::migrated().await;
    let registry = registry(&database);
    let worker_id = WorkerId::new();
    let mut oversized = request(worker_id, WorkerInstanceId::new());
    oversized.metadata = Some(json!({"data": "x".repeat(2000)}));
    assert_eq!(
        registry.register(oversized).await,
        Err(WorkerRegistryError::MetadataTooLarge)
    );
    assert_eq!(
        registry.list(101, 0).await,
        Err(WorkerRegistryError::InvalidPagination)
    );
    assert_ne!(worker_id.as_uuid(), Uuid::nil());
    database.cleanup().await;
}

#[tokio::test]
async fn heartbeat_and_expiration_race_preserves_one_terminal_ordered_lifecycle() {
    let database = support::TestDatabase::migrated().await;
    let registry = registry(&database);
    let worker_id = WorkerId::new();
    let instance_id = WorkerInstanceId::new();
    let registration = registry
        .register(request(worker_id, instance_id))
        .await
        .unwrap();
    registry
        .heartbeat(
            worker_id,
            heartbeat(
                instance_id,
                registration.registration_generation,
                1,
                WorkerHeartbeatStatus::Active,
            ),
        )
        .await
        .unwrap();
    sqlx::query("UPDATE worker_registrations SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE worker_id = $1")
        .bind(worker_id.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();

    let (heartbeat_result, expired_count) = tokio::join!(
        registry.heartbeat(
            worker_id,
            heartbeat(
                instance_id,
                registration.registration_generation,
                2,
                WorkerHeartbeatStatus::Active
            )
        ),
        registry.expire_due()
    );
    assert!(heartbeat_result.is_err());
    assert_eq!(expired_count.unwrap(), 1);
    assert_eq!(
        registry.get(worker_id).await.unwrap().status,
        agentrix_protocol::worker::WorkerLifecycleStatus::Expired
    );
    let events = registry.events(worker_id, 10, 0).await.unwrap();
    assert_eq!(events.last().unwrap().event_type, "worker.lease_expired");
    assert!(
        events
            .windows(2)
            .all(|pair| pair[0].event_sequence < pair[1].event_sequence)
    );
    database.cleanup().await;
}
