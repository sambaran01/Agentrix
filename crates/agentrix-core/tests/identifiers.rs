use std::str::FromStr;

use agentrix_core::{RunId, StepId, WorkerId, WorkflowId};

#[test]
fn typed_identifiers_round_trip_as_canonical_uuid_strings() {
    let workflow_id = WorkflowId::new();
    let serialized = serde_json::to_string(&workflow_id).expect("identifier serializes");
    let parsed: WorkflowId = serde_json::from_str(&serialized).expect("identifier parses");

    assert_eq!(workflow_id, parsed);
    assert_eq!(serialized, format!("\"{workflow_id}\""));
}

#[test]
fn each_identifier_kind_round_trips_through_json() {
    let run_id = RunId::new();
    let step_id = StepId::new();
    let worker_id = WorkerId::new();

    assert_eq!(
        serde_json::from_str::<RunId>(&serde_json::to_string(&run_id).unwrap()).unwrap(),
        run_id
    );
    assert_eq!(
        serde_json::from_str::<StepId>(&serde_json::to_string(&step_id).unwrap()).unwrap(),
        step_id
    );
    assert_eq!(
        serde_json::from_str::<WorkerId>(&serde_json::to_string(&worker_id).unwrap()).unwrap(),
        worker_id
    );
}

#[test]
fn identifier_types_reject_noncanonical_or_invalid_strings() {
    assert!(WorkflowId::from_str("not-a-uuid").is_err());
    assert!(RunId::from_str("550E8400-E29B-41D4-A716-446655440000").is_err());
    assert!(StepId::from_str("550e840041d441d4a716446655440000").is_err());
    assert!(WorkerId::from_str("550e8400-e29b-41d4-a716-446655440000 ").is_err());
}

#[test]
fn distinct_identifier_types_do_not_compare_as_the_same_type() {
    let workflow_id = WorkflowId::new();
    let run_id = RunId::new();

    assert_ne!(workflow_id.to_string(), run_id.to_string());
}

#[test]
fn deserialization_applies_the_same_strict_validation_as_parsing() {
    let result = serde_json::from_str::<RunId>("\"550E8400-E29B-41D4-A716-446655440000\"");

    assert!(result.is_err());
}
