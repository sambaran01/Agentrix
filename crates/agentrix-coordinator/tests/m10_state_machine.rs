mod support;

use agentrix_coordinator::persistence::{StepCreate, WorkflowCreate};
use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{HandlerRetrySafety, RetryPolicy},
    workflow::{StepStatus, WorkflowStatus},
};
use serde_json::json;
use std::time::Duration;

async fn create(database: &support::TestDatabase, seed: u64) -> (RunId, StepId) {
    let run = RunId::new();
    let step = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run,
            name: format!("m10-seed-{seed}"),
            input: json!({"seed":seed}),
            steps: vec![StepCreate {
                id: step,
                name: "pure".into(),
                handler_id: Some("json.identity".into()),
                input: Some(json!({})),
                retry_policy: RetryPolicy {
                    handler_safety: HandlerRetrySafety::Pure,
                    max_attempts: 4,
                    ..Default::default()
                },
            }],
        })
        .await
        .unwrap();
    (run, step)
}

// Deterministic generator is test-only. Seeds and operation numbers are printed on failure.
fn next(state: &mut u64) -> u64 {
    *state = state
        .wrapping_mul(6364136223846793005)
        .wrapping_add(1442695040888963407);
    *state
}

#[tokio::test]
async fn seeded_races_preserve_terminal_attempt_and_event_invariants() {
    let database = support::TestDatabase::migrated().await;
    let _isolated_connection_url = database.connection_url();
    for seed in 0..32_u64 {
        let (run, step) = create(&database, seed).await;
        let mut random = seed;
        let repo = &database.repository;
        // Same task is offered to competing workers concurrently.
        let (a, b) = tokio::join!(
            repo.claim_next_step(WorkerId::new(), Duration::from_secs(30)),
            repo.claim_next_step(WorkerId::new(), Duration::from_secs(30))
        );
        let a = a.unwrap();
        let b = b.unwrap();
        assert_eq!(
            usize::from(a.is_some()) + usize::from(b.is_some()),
            1,
            "seed={seed}"
        );
        let claim = a.or(b).unwrap();
        assert_eq!(claim.step_id, step);
        repo.mark_handler_invocation_started(&claim).await.unwrap();
        // Lease renewal and forged fencing must never transfer authority.
        repo.renew_lease(&claim, Duration::from_secs(30))
            .await
            .unwrap();
        let mut forged = claim.clone();
        forged.fencing_token += 1;
        assert!(
            repo.complete_step(&forged, json!({"forged":true}))
                .await
                .is_err(),
            "seed={seed}"
        );
        match next(&mut random) % 3 {
            0 => {
                let _ = tokio::join!(
                    repo.complete_step(&claim, json!({"winner":seed})),
                    repo.cancel_workflow(run)
                );
            }
            1 => {
                let _ = tokio::join!(
                    repo.complete_step(&claim, json!({"winner":seed})),
                    repo.complete_step(&claim, json!({"duplicate":seed}))
                );
            }
            _ => {
                let _ = tokio::join!(
                    repo.cancel_workflow(run),
                    repo.renew_lease(&claim, Duration::from_secs(30))
                );
            }
        }
        let terminal = repo.get_workflow(run).await.unwrap();
        assert!(
            matches!(
                terminal.status,
                WorkflowStatus::Completed | WorkflowStatus::Cancelled
            ),
            "seed={seed}"
        );
        for operation in 0..8 {
            match next(&mut random) % 3 {
                0 => {
                    let _ = repo.cancel_workflow(run).await;
                }
                1 => {
                    assert!(
                        repo.complete_step(&claim, json!({"late":operation}))
                            .await
                            .is_err(),
                        "seed={seed} operation={operation}"
                    );
                }
                _ => {
                    assert!(
                        repo.claim_next_step(WorkerId::new(), Duration::from_secs(30))
                            .await
                            .unwrap()
                            .is_none(),
                        "seed={seed} operation={operation}"
                    );
                }
            }
            assert_eq!(
                repo.get_workflow(run).await.unwrap(),
                terminal,
                "terminal changed seed={seed} operation={operation}"
            );
        }
        let steps = repo.list_steps(run, 10, 0).await.unwrap();
        assert_eq!(steps.len(), 1);
        assert!(matches!(
            steps[0].status,
            StepStatus::Completed | StepStatus::Cancelled
        ));
        let attempts = repo.list_attempts(run, step, 10).await.unwrap();
        assert_eq!(attempts.len(), 1, "seed={seed}");
        assert!(attempts[0].completed_at.is_some());
        let events = repo.list_events(run, 100, None).await.unwrap();
        assert!(
            events
                .windows(2)
                .all(|p| p[0].sequence + 1 == p[1].sequence),
            "seed={seed}"
        );
        assert_eq!(
            events
                .iter()
                .filter(|e| e.event_type == "workflow.completed"
                    || e.event_type == "workflow.cancelled")
                .count(),
            1,
            "seed={seed}"
        );
    }
    database.cleanup().await;
}

#[tokio::test]
async fn expired_claim_cannot_commit_after_reassignment_or_cancel() {
    let database = support::TestDatabase::migrated().await;
    let _isolated_connection_url = database.connection_url();
    let (run, step) = create(&database, 901).await;
    let repo = &database.repository;
    let old = repo
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    // Database-clock boundary, no arbitrary wall-clock sleeps.
    sqlx::query("UPDATE workflow_steps SET lease_expires_at=clock_timestamp()-INTERVAL '1 second' WHERE id=$1").bind(step.as_uuid()).execute(repo.pool()).await.unwrap();
    sqlx::query("UPDATE workflow_step_attempts SET lease_expires_at=clock_timestamp()-INTERVAL '1 second' WHERE id=$1").bind(old.attempt_id).execute(repo.pool()).await.unwrap();
    let new = repo
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert!(new.fencing_token > old.fencing_token);
    assert!(
        repo.complete_step(&old, json!({"stale":true}))
            .await
            .is_err()
    );
    assert!(
        repo.renew_lease(&old, Duration::from_secs(30))
            .await
            .is_err()
    );
    repo.cancel_workflow(run).await.unwrap();
    assert!(
        repo.complete_step(&new, json!({"late":true}))
            .await
            .is_err()
    );
    assert_eq!(
        repo.get_workflow(run).await.unwrap().status,
        WorkflowStatus::Cancelled
    );
    assert_eq!(repo.list_attempts(run, step, 10).await.unwrap().len(), 2);
    database.cleanup().await;
}

#[tokio::test]
async fn duplicate_ids_rollback_and_database_constraints_fail_closed() {
    let database = support::TestDatabase::migrated().await;
    let _isolated_connection_url = database.connection_url();
    let (run, step) = create(&database, 902).await;
    let repo = &database.repository;
    let before = repo.list_events(run, 100, None).await.unwrap();
    let duplicate = WorkflowCreate {
        id: run,
        name: "duplicate".into(),
        input: json!({}),
        steps: vec![StepCreate {
            id: step,
            name: "duplicate".into(),
            handler_id: None,
            input: None,
            retry_policy: Default::default(),
        }],
    };
    assert!(repo.create_workflow(duplicate).await.is_err());
    assert_eq!(repo.list_events(run, 100, None).await.unwrap(), before);
    let orphan = sqlx::query("UPDATE workflow_steps SET workflow_run_id=$2 WHERE id=$1")
        .bind(step.as_uuid())
        .bind(RunId::new().as_uuid())
        .execute(repo.pool())
        .await
        .unwrap_err();
    assert_eq!(
        orphan.as_database_error().unwrap().code().as_deref(),
        Some("23503")
    );
    let invalid = sqlx::query("UPDATE workflow_runs SET status='INVENTED' WHERE id=$1")
        .bind(run.as_uuid())
        .execute(repo.pool())
        .await
        .unwrap_err();
    assert_eq!(
        invalid.as_database_error().unwrap().code().as_deref(),
        Some("23514")
    );
    let mut tx = repo.pool().begin().await.unwrap();
    sqlx::query("UPDATE workflow_runs SET name='rolled-back' WHERE id=$1")
        .bind(run.as_uuid())
        .execute(&mut *tx)
        .await
        .unwrap();
    tx.rollback().await.unwrap();
    assert_eq!(repo.get_workflow(run).await.unwrap().name, "m10-seed-902");
    repo.verify_migrations().await.unwrap();
    repo.apply_migrations().await.unwrap();
    assert_eq!(repo.list_steps(run, 10, 0).await.unwrap().len(), 1);
    database.cleanup().await;
}
