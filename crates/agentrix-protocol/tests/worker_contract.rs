use std::str::FromStr;

use agentrix_core::WorkerId;
use agentrix_protocol::worker::{
    DiagnosticSpanBatch, TaskClaimRequest, TaskResultSubmission, WorkerCapabilities, WorkerFeature,
    WorkerInstanceId, WorkerLifecycleStatus, WorkerProtocolVersion, WorkerRegisterRequest,
    WorkerRuntime,
};
use serde_json::json;
use uuid::Uuid;

#[test]
fn protocol_version_is_explicit_and_rejects_unknown_major_versions() {
    assert_eq!(
        WorkerProtocolVersion::from_str("worker-protocol/v1").unwrap(),
        WorkerProtocolVersion::V1
    );
    assert!(WorkerProtocolVersion::from_str("worker-protocol/v2").is_err());
    assert_eq!(
        serde_json::to_string(&WorkerProtocolVersion::V1).unwrap(),
        "\"worker-protocol/v1\""
    );
}

#[test]
fn remote_task_contracts_are_typed_bounded_and_versioned() {
    let claim: TaskClaimRequest = serde_json::from_value(json!({
        "protocol_version": "worker-protocol/v1",
        "registration_generation": 3,
        "max_tasks": 1
    }))
    .unwrap();
    assert!(claim.validate().is_ok());
    assert!(
        serde_json::from_value::<TaskClaimRequest>(json!({
            "protocol_version": "worker-protocol/v1",
            "registration_generation": 0,
            "max_tasks": 1
        }))
        .unwrap()
        .validate()
        .is_err()
    );
    assert!(
        serde_json::from_value::<TaskClaimRequest>(json!({
            "protocol_version": "worker-protocol/v1",
            "registration_generation": 1,
            "max_tasks": 2
        }))
        .unwrap()
        .validate()
        .is_err()
    );

    let result: TaskResultSubmission = serde_json::from_value(json!({
        "protocol_version": "worker-protocol/v1",
        "registration_generation": 3,
        "attempt_id": Uuid::new_v4(),
        "fencing_token": 2,
        "outcome": {"outcome": "succeeded", "output": {"ok": true}}
    }))
    .unwrap();
    assert!(result.validate().is_ok());
    assert!(serde_json::from_value::<TaskResultSubmission>(json!({
        "protocol_version": "worker-protocol/v1",
        "registration_generation": 3,
        "attempt_id": Uuid::new_v4(),
        "fencing_token": 2,
        "outcome": {"outcome": "failed", "error_code": "unsafe message!", "category": "TRANSIENT"}
    }))
    .unwrap()
    .validate()
    .is_err());
}

#[test]
fn execution_feature_is_explicit_and_serialization_is_stable() {
    let feature: WorkerFeature = serde_json::from_str("\"task_execution_v1\"").unwrap();
    assert_eq!(
        serde_json::to_string(&feature).unwrap(),
        "\"task_execution_v1\""
    );
    let mut capabilities = WorkerCapabilities {
        runtime: WorkerRuntime::Rust,
        handler_ids: vec!["json.identity".to_owned()],
        protocol_features: vec![feature],
        max_concurrency: 1,
    };
    capabilities.canonicalize();
    assert!(capabilities.validate().is_ok());
}

#[test]
fn python_runtime_and_execution_feature_are_explicit_protocol_values() {
    let runtime: WorkerRuntime = serde_json::from_str("\"python\"").unwrap();
    let feature: WorkerFeature = serde_json::from_str("\"python_execution_v1\"").unwrap();
    assert_eq!(serde_json::to_string(&runtime).unwrap(), "\"python\"");
    assert_eq!(
        serde_json::to_string(&feature).unwrap(),
        "\"python_execution_v1\""
    );
    assert!(serde_json::from_str::<WorkerRuntime>("\"javascript\"").is_err());
}

#[test]
fn worker_instance_id_requires_canonical_hyphenated_uuid() {
    let uuid = Uuid::new_v4();
    let instance = WorkerInstanceId::from_uuid(uuid);
    assert_eq!(instance.to_string(), uuid.hyphenated().to_string());
    assert!(WorkerInstanceId::from_str(&uuid.simple().to_string()).is_err());
}

#[test]
fn worker_capabilities_are_typed_and_reject_unknown_features() {
    let capabilities: WorkerCapabilities = serde_json::from_value(json!({
        "runtime": "rust",
        "handler_ids": ["json.identity"],
        "protocol_features": ["heartbeats_v1"],
        "max_concurrency": 4,
        "future_hint": true
    }))
    .unwrap();
    assert_eq!(capabilities.runtime, WorkerRuntime::Rust);
    assert_eq!(
        capabilities.protocol_features,
        vec![WorkerFeature::HeartbeatsV1]
    );
    assert!(
        serde_json::from_value::<WorkerCapabilities>(json!({
            "runtime": "rust",
            "handler_ids": [],
            "protocol_features": ["admin_override"],
            "max_concurrency": 1
        }))
        .is_err()
    );
}

#[test]
fn registration_contract_round_trips_and_ignores_additive_fields() {
    let request: WorkerRegisterRequest = serde_json::from_value(json!({
        "protocol_version": "worker-protocol/v1",
        "worker_id": "bcb53f55-496a-4ac5-a38d-65c4b4a88cb8",
        "instance_id": "a4c21af7-e0dd-4639-a7fd-d9a27da934a6",
        "runtime_version": "0.1.0",
        "capabilities": {
            "runtime": "rust",
            "handler_ids": [],
            "protocol_features": ["registration_v1", "heartbeats_v1"],
            "max_concurrency": 1
        },
        "metadata": {"zone": "local"},
        "future_field": "ignored"
    }))
    .unwrap();
    assert_eq!(
        request.worker_id.to_string(),
        "bcb53f55-496a-4ac5-a38d-65c4b4a88cb8"
    );
    assert_eq!(
        serde_json::from_str::<WorkerLifecycleStatus>("\"ACTIVE\"").unwrap(),
        WorkerLifecycleStatus::Active
    );
    assert!(serde_json::from_str::<WorkerLifecycleStatus>("\"UNKNOWN\"").is_err());
}

#[test]
fn registration_requires_a_typed_worker_id() {
    let invalid = json!({
        "protocol_version": "worker-protocol/v1",
        "worker_id": "not-a-uuid",
        "instance_id": Uuid::new_v4().hyphenated().to_string(),
        "runtime_version": "0.1.0",
        "capabilities": {
            "runtime": "rust",
            "handler_ids": [],
            "protocol_features": [],
            "max_concurrency": 1
        }
    });
    assert!(serde_json::from_value::<WorkerRegisterRequest>(invalid).is_err());
    let _ = WorkerId::new();
}

#[test]
fn diagnostic_span_contract_is_bounded_and_attempt_correlated() {
    let workflow_id = "c0e5f34f-444f-4e85-b2b9-d31a433a19a5";
    let batch: DiagnosticSpanBatch = serde_json::from_value(json!({
        "protocol_version": "worker-protocol/v1",
        "registration_generation": 2,
        "dropped_count": 1,
        "spans": [{
            "event_id": "f0e5f34f-444f-4e85-b2b9-d31a433a19a4",
            "workflow_id": workflow_id,
            "step_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a6",
            "attempt_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a7",
            "operation_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a8",
            "registration_generation": 2,
            "fencing_token": 3,
            "trace_id": "c0e5f34f444f4e85b2b9d31a433a19a5",
            "span_id": "c0e5f34f444f4e85",
            "sequence": 1,
            "operation": "attempt",
            "target": "python.agent.echo",
            "status": "ok",
            "fault_injected": false
        }]
    }))
    .unwrap();
    assert!(batch.validate().is_ok());
    let encoded = serde_json::to_value(&batch).unwrap();
    assert_eq!(encoded["spans"][0]["operation"], "attempt");
    assert_eq!(encoded["dropped_count"], 1);

    let mut invalid = encoded;
    invalid["spans"][0]["trace_id"] = json!("00000000000000000000000000000000");
    let invalid: DiagnosticSpanBatch = serde_json::from_value(invalid).unwrap();
    assert!(invalid.validate().is_err());
}
