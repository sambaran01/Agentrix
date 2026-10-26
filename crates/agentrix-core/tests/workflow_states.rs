use std::str::FromStr;

use agentrix_core::workflow::{AttemptStatus, StepStatus, TransitionOutcome, WorkflowStatus};
use serde_json::json;

#[test]
fn workflow_status_serializes_and_parses_strictly() {
    assert_eq!(
        serde_json::to_value(WorkflowStatus::Pending).unwrap(),
        json!("PENDING")
    );
    assert_eq!(
        WorkflowStatus::from_str("CANCELLED").unwrap(),
        WorkflowStatus::Cancelled
    );
    assert!(WorkflowStatus::from_str("cancelled").is_err());
}

#[test]
fn step_status_serializes_and_parses_strictly() {
    assert_eq!(
        serde_json::to_value(StepStatus::Running).unwrap(),
        json!("RUNNING")
    );
    assert_eq!(StepStatus::from_str("FAILED").unwrap(), StepStatus::Failed);
    assert_eq!(
        StepStatus::from_str("WAITING_APPROVAL").unwrap(),
        StepStatus::WaitingApproval
    );
    assert_eq!(
        serde_json::to_value(StepStatus::WaitingApproval).unwrap(),
        json!("WAITING_APPROVAL")
    );
    assert!(StepStatus::from_str("failed").is_err());
}

#[test]
fn attempt_statuses_allow_only_terminal_completion_from_running() {
    assert_eq!(
        AttemptStatus::Running
            .transition_to(AttemptStatus::Abandoned)
            .unwrap(),
        TransitionOutcome::Changed
    );
    assert_eq!(
        AttemptStatus::Succeeded
            .transition_to(AttemptStatus::Succeeded)
            .unwrap(),
        TransitionOutcome::Unchanged
    );
    assert!(
        AttemptStatus::Abandoned
            .transition_to(AttemptStatus::Running)
            .is_err()
    );
    assert_eq!(
        serde_json::to_string(&AttemptStatus::TimedOut).unwrap(),
        "\"TIMED_OUT\""
    );
    assert!(serde_json::from_str::<AttemptStatus>("\"unknown\"").is_err());
}

#[test]
fn retry_and_attention_states_have_explicit_nonterminal_transitions() {
    assert!(
        StepStatus::Pending
            .transition_to(StepStatus::WaitingApproval)
            .is_ok()
    );
    assert!(
        StepStatus::WaitingApproval
            .transition_to(StepStatus::Pending)
            .is_ok()
    );
    assert!(
        StepStatus::WaitingApproval
            .transition_to(StepStatus::Cancelled)
            .is_ok()
    );
    assert!(
        StepStatus::WaitingApproval
            .transition_to(StepStatus::Running)
            .is_err()
    );
    assert!(
        StepStatus::Running
            .transition_to(StepStatus::RetryWait)
            .is_ok()
    );
    assert!(
        StepStatus::RetryWait
            .transition_to(StepStatus::Running)
            .is_ok()
    );
    assert!(
        StepStatus::Running
            .transition_to(StepStatus::NeedsAttention)
            .is_ok()
    );
    assert!(
        StepStatus::NeedsAttention
            .transition_to(StepStatus::RetryWait)
            .is_ok()
    );
    assert!(
        WorkflowStatus::Running
            .transition_to(WorkflowStatus::NeedsAttention)
            .is_ok()
    );
    assert!(
        WorkflowStatus::NeedsAttention
            .transition_to(WorkflowStatus::Running)
            .is_ok()
    );
    assert!(
        WorkflowStatus::NeedsAttention
            .transition_to(WorkflowStatus::Completed)
            .is_ok()
    );
    assert!(!WorkflowStatus::NeedsAttention.is_terminal());
    assert!(!StepStatus::RetryWait.is_terminal());
    assert!(!StepStatus::NeedsAttention.is_terminal());
    assert!(!StepStatus::WaitingApproval.is_terminal());
}

#[test]
fn workflow_lifecycle_accepts_only_documented_transitions() {
    let transitions = [
        (WorkflowStatus::Pending, WorkflowStatus::Running),
        (WorkflowStatus::Pending, WorkflowStatus::Cancelled),
        (WorkflowStatus::Running, WorkflowStatus::Completed),
        (WorkflowStatus::Running, WorkflowStatus::Failed),
        (WorkflowStatus::Running, WorkflowStatus::Cancelled),
    ];

    for (current, requested) in transitions {
        assert_eq!(
            current.transition_to(requested).unwrap(),
            TransitionOutcome::Changed
        );
    }

    assert!(
        WorkflowStatus::Pending
            .transition_to(WorkflowStatus::Completed)
            .is_err()
    );
    assert!(
        WorkflowStatus::Running
            .transition_to(WorkflowStatus::Pending)
            .is_err()
    );
    assert!(
        WorkflowStatus::Completed
            .transition_to(WorkflowStatus::Failed)
            .is_err()
    );
}

#[test]
fn step_lifecycle_accepts_only_documented_transitions() {
    let transitions = [
        (StepStatus::Pending, StepStatus::Running),
        (StepStatus::Pending, StepStatus::Cancelled),
        (StepStatus::Running, StepStatus::Completed),
        (StepStatus::Running, StepStatus::Failed),
        (StepStatus::Running, StepStatus::Cancelled),
    ];

    for (current, requested) in transitions {
        assert_eq!(
            current.transition_to(requested).unwrap(),
            TransitionOutcome::Changed
        );
    }

    assert!(
        StepStatus::Pending
            .transition_to(StepStatus::Completed)
            .is_err()
    );
    assert!(
        StepStatus::Running
            .transition_to(StepStatus::Pending)
            .is_err()
    );
    assert!(
        StepStatus::Cancelled
            .transition_to(StepStatus::Running)
            .is_err()
    );
}

#[test]
fn repeated_status_is_explicitly_unchanged_including_terminal_statuses() {
    assert_eq!(
        WorkflowStatus::Pending
            .transition_to(WorkflowStatus::Pending)
            .unwrap(),
        TransitionOutcome::Unchanged
    );
    assert_eq!(
        WorkflowStatus::Completed
            .transition_to(WorkflowStatus::Completed)
            .unwrap(),
        TransitionOutcome::Unchanged
    );
    assert_eq!(
        StepStatus::Running
            .transition_to(StepStatus::Running)
            .unwrap(),
        TransitionOutcome::Unchanged
    );
}
