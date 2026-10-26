mod support;

use agentrix_coordinator::{
    persistence::{
        ApprovalAction, PersistenceError, StepCreate, WorkflowCreate, WorkflowGraphCreate,
    },
    policy::{PolicyDecision, PolicyRule, WorkflowPolicy},
};
use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{
        AttemptOutcomeCategory, ExecutionErrorCategory, HandlerRetrySafety, RetryDecision,
        RetryPolicy,
    },
    workflow::StepStatus,
};
use serde_json::json;
use uuid::Uuid;

fn approval_policy(handler_id: &str) -> WorkflowPolicy {
    WorkflowPolicy {
        schema_version: 1,
        policy_id: "approval-test".to_owned(),
        version: 1,
        default_decision: PolicyDecision::Deny,
        rules: vec![PolicyRule {
            handler_id: handler_id.to_owned(),
            decision: PolicyDecision::RequireApproval,
        }],
    }
}

fn workflow_graph(run_id: RunId, step_id: StepId) -> WorkflowGraphCreate {
    WorkflowGraphCreate::new(
        WorkflowCreate {
            id: run_id,
            name: "approval-test-workflow".to_owned(),
            input: json!({"source":"test"}),
            steps: vec![StepCreate {
                id: step_id,
                name: "protected-operation".to_owned(),
                handler_id: Some("json.identity".to_owned()),
                input: Some(json!({"value":"bound-input"})),
                retry_policy: RetryPolicy::default(),
            }],
        },
        vec![],
    )
    .unwrap()
    .with_policy(approval_policy("json.identity"))
    .unwrap()
}

async fn create_pending(database: &support::TestDatabase) -> (RunId, StepId, Uuid, Uuid, i64) {
    let _isolated_connection_url = database.connection_url();
    let actor_id = Uuid::new_v4();
    let actor_generation = database
        .repository
        .provision_operator_authority(actor_id, [11_u8; 32])
        .await
        .unwrap();
    let run_id = RunId::new();
    let step_id = StepId::new();
    database
        .repository
        .create_workflow_graph(workflow_graph(run_id, step_id))
        .await
        .unwrap();
    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), std::time::Duration::from_secs(30))
            .await
            .unwrap()
            .is_none(),
        "a protected operation must not be dispatched before approval"
    );
    let requests = database
        .repository
        .list_pending_approvals(10, 0)
        .await
        .unwrap();
    assert_eq!(requests.len(), 1);
    (run_id, step_id, requests[0].id, actor_id, actor_generation)
}

#[tokio::test]
async fn protected_claim_waits_without_spending_attempts_then_approval_is_durable() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_id, approval_id, actor_id, actor_generation) =
        create_pending(&database).await;
    let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    assert_eq!(steps[0].status, StepStatus::WaitingApproval);
    assert!(
        database
            .repository
            .list_attempts(run_id, step_id, 10)
            .await
            .unwrap()
            .is_empty(),
        "waiting for human approval must allocate no attempt"
    );
    let detail = database.repository.get_approval(approval_id).await.unwrap();
    assert_eq!(detail.approval.status, "PENDING");
    assert_eq!(detail.policy.policy_id, "approval-test");
    assert!(!detail.handler_dispatched);
    let history = database
        .repository
        .list_approval_history(approval_id, 10, 0)
        .await
        .unwrap();
    assert_eq!(history.len(), 1);
    assert_eq!(history[0].event_type, "REQUESTED");
    assert_eq!(
        database
            .repository
            .list_approval_history(Uuid::new_v4(), 10, 0)
            .await
            .unwrap_err(),
        PersistenceError::ApprovalNotFound
    );

    let decision_id = Uuid::new_v4();
    let receipt = database
        .repository
        .decide_approval(
            approval_id,
            decision_id,
            1,
            ApprovalAction::Approve,
            actor_id,
            actor_generation,
        )
        .await
        .unwrap();
    assert_eq!(receipt.approval.status, "APPROVED");
    assert!(!receipt.duplicate);
    let duplicate = database
        .repository
        .decide_approval(
            approval_id,
            decision_id,
            1,
            ApprovalAction::Approve,
            actor_id,
            actor_generation,
        )
        .await
        .unwrap();
    assert!(duplicate.duplicate);

    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), std::time::Duration::from_secs(30))
        .await
        .unwrap()
        .expect("approved binding becomes claimable");
    database
        .repository
        .mark_handler_invocation_started(&claim)
        .await
        .unwrap();
    database
        .repository
        .complete_step(&claim, json!({"value":"bound-input"}))
        .await
        .unwrap();
    let detail = database.repository.get_approval(approval_id).await.unwrap();
    assert_eq!(detail.approval.status, "APPROVED");
    assert_eq!(detail.step_status, "COMPLETED");
    assert!(detail.handler_dispatched);
    assert!(detail.handler_ever_dispatched);

    database.cleanup().await;
}

#[tokio::test]
async fn retry_projection_preserves_prior_handler_dispatch_evidence() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_id, approval_id, actor_id, actor_generation) =
        create_pending(&database).await;
    let retry_policy = RetryPolicy {
        max_attempts: 2,
        initial_delay_ms: 50,
        max_delay_ms: 50,
        backoff_multiplier_milli: 1_000,
        jitter_percent: 0,
        retryable_error_categories: vec![ExecutionErrorCategory::Transient],
        handler_safety: HandlerRetrySafety::Pure,
    };
    sqlx::query(
        "UPDATE workflow_steps SET retry_policy = $3 WHERE workflow_run_id = $1 AND id = $2",
    )
    .bind(run_id.as_uuid())
    .bind(step_id.as_uuid())
    .bind(serde_json::to_value(retry_policy).unwrap())
    .execute(database.repository.pool())
    .await
    .unwrap();
    database
        .repository
        .decide_approval(
            approval_id,
            Uuid::new_v4(),
            1,
            ApprovalAction::Approve,
            actor_id,
            actor_generation,
        )
        .await
        .unwrap();
    let first_attempt = database
        .repository
        .claim_next_step(WorkerId::new(), std::time::Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    database
        .repository
        .mark_handler_invocation_started(&first_attempt)
        .await
        .unwrap();
    assert_eq!(
        database
            .repository
            .fail_step_with_retry(
                &first_attempt,
                agentrix_core::workflow::AttemptStatus::Failed,
                "retryable_test_failure",
                ExecutionErrorCategory::Transient,
                AttemptOutcomeCategory::KnownNoEffect,
                true,
            )
            .await
            .unwrap(),
        RetryDecision::Scheduled
    );
    tokio::time::sleep(std::time::Duration::from_millis(75)).await;
    let second_attempt = database
        .repository
        .claim_next_step(WorkerId::new(), std::time::Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    let detail = database.repository.get_approval(approval_id).await.unwrap();
    assert_eq!(second_attempt.attempt_number, 2);
    assert!(
        !detail.handler_dispatched,
        "the current retry has not started"
    );
    assert!(
        detail.handler_ever_dispatched,
        "the first attempt has started"
    );

    database.cleanup().await;
}

#[tokio::test]
async fn expired_approval_is_never_reported_as_pending_or_dispatched() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_id, prior_approval_id, _, _) = create_pending(&database).await;
    let approval_id = Uuid::new_v4();
    sqlx::query("UPDATE workflow_approvals SET status = 'SUPERSEDED', version = version + 1, updated_at = clock_timestamp() WHERE id = $1")
        .bind(prior_approval_id)
        .execute(database.repository.pool())
        .await
        .unwrap();
    sqlx::query("INSERT INTO workflow_approval_events (approval_id, event_type, from_status, to_status, metadata) VALUES ($1, 'SUPERSEDED', 'PENDING', 'SUPERSEDED', '{\"reason\":\"test_replacement\"}'::jsonb)")
        .bind(prior_approval_id)
        .execute(database.repository.pool())
        .await
        .unwrap();
    sqlx::query("INSERT INTO workflow_approvals (id, workflow_run_id, step_id, operation_key, policy_id, policy_version, policy_fingerprint, request_fingerprint, status, expires_at) SELECT $1, workflow_run_id, step_id, operation_key, policy_id, policy_version, policy_fingerprint, request_fingerprint, 'PENDING', clock_timestamp() - INTERVAL '1 second' FROM workflow_approvals WHERE id = $2")
        .bind(approval_id)
        .bind(prior_approval_id)
        .execute(database.repository.pool())
        .await
        .unwrap();
    sqlx::query("INSERT INTO workflow_approval_events (approval_id, event_type, to_status, metadata) VALUES ($1, 'REQUESTED', 'PENDING', '{\"reason\":\"test_expired_request\"}'::jsonb)")
        .bind(approval_id)
        .execute(database.repository.pool())
        .await
        .unwrap();

    let detail = database.repository.get_approval(approval_id).await.unwrap();
    assert_eq!(detail.approval.status, "EXPIRED");
    assert!(!detail.handler_dispatched);
    assert!(!detail.handler_ever_dispatched);
    assert_eq!(
        database
            .repository
            .list_approvals("EXPIRED", 10, 0)
            .await
            .unwrap()
            .iter()
            .map(|row| row.id)
            .collect::<Vec<_>>(),
        vec![approval_id]
    );
    let events = database
        .repository
        .list_approval_history(approval_id, 10, 0)
        .await
        .unwrap();
    assert!(events.iter().any(|event| event.event_type == "EXPIRED"));
    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), std::time::Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    let requests = database
        .repository
        .list_pending_approvals(10, 0)
        .await
        .unwrap();
    assert_eq!(requests.len(), 1);
    assert_ne!(requests[0].id, approval_id);
    assert_eq!(
        database.repository.list_steps(run_id, 10, 0).await.unwrap()[0].status,
        StepStatus::WaitingApproval
    );
    assert_eq!(
        database
            .repository
            .list_attempts(run_id, step_id, 10)
            .await
            .unwrap()
            .len(),
        0
    );

    database.cleanup().await;
}

#[tokio::test]
async fn stale_authenticated_generation_cannot_decide_after_rotation() {
    let database = support::TestDatabase::migrated().await;
    let (_, _, approval_id, actor_id, old_generation) = create_pending(&database).await;
    let current_generation = database
        .repository
        .rotate_operator_authority(actor_id, [12_u8; 32])
        .await
        .unwrap();
    assert_eq!(current_generation, old_generation + 1);
    assert_eq!(
        database
            .repository
            .decide_approval(
                approval_id,
                Uuid::new_v4(),
                1,
                ApprovalAction::Approve,
                actor_id,
                old_generation,
            )
            .await
            .unwrap_err(),
        PersistenceError::ApprovalConflict
    );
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
    let receipt = database
        .repository
        .decide_approval(
            approval_id,
            Uuid::new_v4(),
            1,
            ApprovalAction::Approve,
            actor_id,
            current_generation,
        )
        .await
        .unwrap();
    assert_eq!(receipt.approval.status, "APPROVED");

    database.cleanup().await;
}

#[tokio::test]
async fn rejection_is_terminal_and_never_creates_a_handler_attempt() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_id, approval_id, actor_id, actor_generation) =
        create_pending(&database).await;
    let receipt = database
        .repository
        .decide_approval(
            approval_id,
            Uuid::new_v4(),
            1,
            ApprovalAction::Reject,
            actor_id,
            actor_generation,
        )
        .await
        .unwrap();
    assert_eq!(receipt.approval.status, "REJECTED");
    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), std::time::Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    assert!(
        database
            .repository
            .list_attempts(run_id, step_id, 10)
            .await
            .unwrap()
            .is_empty()
    );
    let workflow = database.repository.get_workflow(run_id).await.unwrap();
    assert_eq!(workflow.status.as_str(), "FAILED");

    database.cleanup().await;
}

#[tokio::test]
async fn stale_payload_supersedes_old_approval_and_requests_a_new_binding() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_id, approval_id, actor_id, actor_generation) =
        create_pending(&database).await;
    sqlx::query("UPDATE workflow_steps SET input = $2 WHERE workflow_run_id = $1 AND id = $3")
        .bind(run_id.as_uuid())
        .bind(json!({"value":"changed-input"}))
        .bind(step_id.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();
    assert_eq!(
        database
            .repository
            .decide_approval(
                approval_id,
                Uuid::new_v4(),
                1,
                ApprovalAction::Approve,
                actor_id,
                actor_generation,
            )
            .await
            .unwrap_err(),
        PersistenceError::ApprovalConflict
    );
    assert_eq!(
        database
            .repository
            .get_approval(approval_id)
            .await
            .unwrap()
            .approval
            .status,
        "SUPERSEDED"
    );
    assert!(
        database
            .repository
            .claim_next_step(WorkerId::new(), std::time::Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );
    let requests = database
        .repository
        .list_pending_approvals(10, 0)
        .await
        .unwrap();
    assert_eq!(requests.len(), 1);
    assert_ne!(requests[0].id, approval_id);

    database.cleanup().await;
}

#[tokio::test]
async fn concurrent_approve_and_reject_has_one_atomic_winner() {
    let database = support::TestDatabase::migrated().await;
    let (_, _, approval_id, actor_id, actor_generation) = create_pending(&database).await;
    let (approved, rejected) = tokio::join!(
        database.repository.decide_approval(
            approval_id,
            Uuid::new_v4(),
            1,
            ApprovalAction::Approve,
            actor_id,
            actor_generation,
        ),
        database.repository.decide_approval(
            approval_id,
            Uuid::new_v4(),
            1,
            ApprovalAction::Reject,
            actor_id,
            actor_generation,
        ),
    );
    assert_ne!(approved.is_ok(), rejected.is_ok());
    assert!(matches!(
        approved.err().or_else(|| rejected.err()),
        Some(PersistenceError::ApprovalConflict)
    ));

    database.cleanup().await;
}

#[tokio::test]
async fn cancellation_supersedes_pending_approval_and_late_decision_cannot_revive_work() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_id, approval_id, actor_id, actor_generation) =
        create_pending(&database).await;
    database.repository.cancel_workflow(run_id).await.unwrap();
    assert_eq!(
        database
            .repository
            .get_approval(approval_id)
            .await
            .unwrap()
            .approval
            .status,
        "SUPERSEDED"
    );
    assert_eq!(
        database.repository.list_steps(run_id, 10, 0).await.unwrap()[0].status,
        StepStatus::Cancelled
    );
    assert_eq!(
        database
            .repository
            .decide_approval(
                approval_id,
                Uuid::new_v4(),
                1,
                ApprovalAction::Approve,
                actor_id,
                actor_generation,
            )
            .await
            .unwrap_err(),
        PersistenceError::ApprovalConflict
    );
    assert!(
        database
            .repository
            .list_attempts(run_id, step_id, 10)
            .await
            .unwrap()
            .is_empty()
    );

    database.cleanup().await;
}

#[tokio::test]
async fn operator_authority_setup_is_one_shot_and_rotation_revokes_old_generation() {
    let database = support::TestDatabase::migrated().await;
    let first_id = Uuid::new_v4();
    let first_verifier = [7_u8; 32];
    assert_eq!(
        database
            .repository
            .provision_operator_authority(first_id, first_verifier)
            .await
            .unwrap(),
        1
    );
    assert_eq!(
        database
            .repository
            .provision_operator_authority(Uuid::new_v4(), [8_u8; 32])
            .await
            .unwrap_err(),
        PersistenceError::OperatorAuthorityExists
    );
    assert_eq!(
        database.repository.operator_authority().await.unwrap(),
        Some((first_id, first_verifier, 1))
    );

    let second_id = Uuid::new_v4();
    let second_verifier = [9_u8; 32];
    assert_eq!(
        database
            .repository
            .rotate_operator_authority(second_id, second_verifier)
            .await
            .unwrap(),
        2
    );
    assert_eq!(
        database.repository.operator_authority().await.unwrap(),
        Some((second_id, second_verifier, 2))
    );
    assert_eq!(
        database
            .repository
            .rotate_operator_authority(Uuid::new_v4(), [1_u8; 32])
            .await
            .unwrap(),
        3
    );

    database.cleanup().await;
}
