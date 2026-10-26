mod support;

use agentrix_coordinator::persistence::{
    WorkflowListOptions, WorkflowListSort, WorkflowListTimeBasis,
};
use chrono::{DateTime, Duration, Utc};
use serde_json::{Value, json};
use uuid::Uuid;

struct WorkflowSeed {
    id: Uuid,
    name: &'static str,
    status: &'static str,
    created_at: DateTime<Utc>,
    started_at: Option<DateTime<Utc>>,
    completed_at: Option<DateTime<Utc>>,
    policy: Option<Value>,
}

impl WorkflowSeed {
    fn new(id: Uuid, name: &'static str, status: &'static str, created_at: DateTime<Utc>) -> Self {
        Self {
            id,
            name,
            status,
            created_at,
            started_at: None,
            completed_at: None,
            policy: None,
        }
    }

    fn executed(mut self, started_at: DateTime<Utc>, completed_at: DateTime<Utc>) -> Self {
        self.started_at = Some(started_at);
        self.completed_at = Some(completed_at);
        self
    }

    fn policy(mut self, policy: Value) -> Self {
        self.policy = Some(policy);
        self
    }
}

struct StepSeed {
    workflow_id: Uuid,
    id: Uuid,
    name: &'static str,
    status: &'static str,
    ordinal: i32,
    handler_id: Option<&'static str>,
    next_eligible_at: Option<DateTime<Utc>>,
}

impl StepSeed {
    fn new(
        workflow_id: Uuid,
        id: Uuid,
        name: &'static str,
        status: &'static str,
        ordinal: i32,
    ) -> Self {
        Self {
            workflow_id,
            id,
            name,
            status,
            ordinal,
            handler_id: None,
            next_eligible_at: None,
        }
    }

    fn handler(mut self, handler_id: &'static str) -> Self {
        self.handler_id = Some(handler_id);
        self
    }

    fn eligible_at(mut self, time: DateTime<Utc>) -> Self {
        self.next_eligible_at = Some(time);
        self
    }
}

async fn insert_workflow(database: &support::TestDatabase, seed: WorkflowSeed) {
    sqlx::query(
        "INSERT INTO workflow_runs (id, name, status, input, created_at, updated_at, completed_at, policy) VALUES ($1, $2, $3, '{}'::JSONB, $4, COALESCE($5, $4), $5, $6)",
    )
    .bind(seed.id)
    .bind(seed.name)
    .bind(seed.status)
    .bind(seed.created_at)
    .bind(seed.completed_at)
    .bind(seed.policy)
    .execute(database.repository.pool())
    .await
    .unwrap();

    if let Some(started_at) = seed.started_at {
        sqlx::query(
            "INSERT INTO workflow_events (id, workflow_run_id, sequence, event_type, new_status, occurred_at) VALUES ($1, $2, 1, 'workflow.started', 'RUNNING', $3)",
        )
        .bind(Uuid::new_v4())
        .bind(seed.id)
        .bind(started_at)
        .execute(database.repository.pool())
        .await
        .unwrap();
    }
    if let Some(completed_at) = seed.completed_at {
        let event_type = match seed.status {
            "COMPLETED" => "workflow.completed",
            "FAILED" => "workflow.failed",
            "CANCELLED" => "workflow.cancelled",
            _ => panic!("test terminal state required"),
        };
        sqlx::query(
            "INSERT INTO workflow_events (id, workflow_run_id, sequence, event_type, previous_status, new_status, occurred_at) VALUES ($1, $2, 2, $3, 'RUNNING', $4, $5)",
        )
        .bind(Uuid::new_v4())
        .bind(seed.id)
        .bind(event_type)
        .bind(seed.status)
        .bind(completed_at)
        .execute(database.repository.pool())
        .await
        .unwrap();
    }
}

async fn insert_step(database: &support::TestDatabase, seed: StepSeed) {
    sqlx::query(
        "INSERT INTO workflow_steps (id, workflow_run_id, name, status, ordinal, handler_id, input, created_at, updated_at, completed_at, next_eligible_at) VALUES ($1, $2, $3, $4, $5, $6, '{}'::JSONB, clock_timestamp(), clock_timestamp(), CASE WHEN $4 IN ('COMPLETED','FAILED','CANCELLED') THEN clock_timestamp() END, $7)",
    )
    .bind(seed.id)
    .bind(seed.workflow_id)
    .bind(seed.name)
    .bind(seed.status)
    .bind(seed.ordinal)
    .bind(seed.handler_id)
    .bind(seed.next_eligible_at)
    .execute(database.repository.pool())
    .await
    .unwrap();
}

#[tokio::test]
async fn real_metrics_return_truthful_empty_values_and_reject_unbounded_queries() {
    let database = support::TestDatabase::migrated().await;
    assert!(database.connection_url().contains("search_path"));
    let snapshot = database
        .repository
        .console_metrics(3_600, 300)
        .await
        .unwrap();

    assert_eq!(snapshot.total_runs, 0);
    assert_eq!(snapshot.terminal_sample_count, 0);
    assert_eq!(snapshot.success_rate, None);
    assert_eq!(snapshot.latency_sample_count, 0);
    assert_eq!(snapshot.p50_latency_ms, None);
    assert_eq!(snapshot.p95_latency_ms, None);
    assert_eq!(snapshot.p99_latency_ms, None);
    assert_eq!(snapshot.started_attempt_count, 0);
    assert_eq!(snapshot.retry_rate, None);
    assert_eq!(snapshot.pending_approvals, 0);
    assert_eq!(snapshot.queue_depth, Some(0));
    assert_eq!(snapshot.queue_depth_availability, "available");
    assert_eq!(snapshot.registered_workers, 0);
    assert_eq!(snapshot.healthy_workers, 0);
    assert_eq!(snapshot.active_slots, 0);
    assert_eq!(snapshot.capacity_slots, Some(0));
    assert_eq!(snapshot.worker_utilization_availability, "unavailable");
    assert_eq!(snapshot.activity.len(), 12);
    assert_eq!(snapshot.run_creation_series.len(), 12);
    assert_eq!(snapshot.retry_series.len(), 12);
    assert_eq!(snapshot.pending_approval_series.len(), 12);
    assert!(
        snapshot
            .activity
            .iter()
            .all(|bucket| bucket.sample_count == 0)
    );
    assert!(
        snapshot
            .run_creation_series
            .iter()
            .all(|bucket| bucket.count == 0)
    );
    assert!(
        snapshot
            .pending_approval_series
            .iter()
            .all(|bucket| bucket.count == 0 && bucket.sample_count == 1)
    );
    assert_eq!(snapshot.failure_categories.len(), 7);

    assert!(database.repository.console_metrics(0, 1).await.is_err());
    assert!(database.repository.console_metrics(3_600, 0).await.is_err());
    assert!(
        database
            .repository
            .console_metrics(30_000, 1)
            .await
            .is_err()
    );
    assert!(
        database
            .repository
            .console_attention(0, 3_600)
            .await
            .is_err()
    );
    assert!(
        database
            .repository
            .console_attention(10, 2_592_001)
            .await
            .is_err()
    );

    database.cleanup().await;
}

#[tokio::test]
async fn metrics_use_terminal_time_start_events_retry_attempts_and_safe_failure_evidence() {
    let database = support::TestDatabase::migrated().await;
    let now: DateTime<Utc> = sqlx::query_scalar("SELECT clock_timestamp()")
        .fetch_one(database.repository.pool())
        .await
        .unwrap();
    let created = now - Duration::minutes(20);
    let completed_at = now - Duration::minutes(1);
    let completed_id = Uuid::new_v4();
    let failed_id = Uuid::new_v4();
    let cancelled_id = Uuid::new_v4();
    let pending_id = Uuid::new_v4();

    insert_workflow(
        &database,
        WorkflowSeed::new(completed_id, "completed", "COMPLETED", created)
            .executed(completed_at - Duration::seconds(60), completed_at),
    )
    .await;
    insert_workflow(
        &database,
        WorkflowSeed::new(failed_id, "failed", "FAILED", created)
            .executed(completed_at - Duration::seconds(300), completed_at),
    )
    .await;
    insert_workflow(
        &database,
        WorkflowSeed::new(cancelled_id, "cancelled", "CANCELLED", created)
            .executed(completed_at - Duration::seconds(120), completed_at),
    )
    .await;
    insert_workflow(
        &database,
        WorkflowSeed::new(pending_id, "pending", "PENDING", created),
    )
    .await;

    let retry_step_id = Uuid::new_v4();
    insert_step(
        &database,
        StepSeed::new(failed_id, retry_step_id, "provider", "FAILED", 0).handler("test.provider"),
    )
    .await;
    let first_attempt_id = Uuid::new_v4();
    let retry_attempt_id = Uuid::new_v4();
    let latest_worker_id = Uuid::new_v4();
    for (attempt_id, number, attempt_status, attempt_start, attempt_end, retry_decision) in [
        (
            first_attempt_id,
            1_i64,
            "SUCCEEDED",
            completed_at - Duration::seconds(30),
            completed_at - Duration::seconds(29),
            "SCHEDULED",
        ),
        (
            retry_attempt_id,
            2_i64,
            "FAILED",
            completed_at - Duration::seconds(10),
            completed_at,
            "EXHAUSTED",
        ),
    ] {
        sqlx::query(
            "INSERT INTO workflow_step_attempts (id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at, completed_at, error_code, outcome_category, retry_decision) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8, $9, $10, $11, 'KNOWN_NO_EFFECT', $12)",
        )
        .bind(attempt_id)
        .bind(failed_id)
        .bind(retry_step_id)
        .bind(number)
        .bind(if number == 2 {
            latest_worker_id
        } else {
            Uuid::new_v4()
        })
        .bind(number)
        .bind(attempt_status)
        .bind(attempt_start)
        .bind(attempt_end)
        .bind(attempt_end)
        .bind(if number == 2 { Some("handler_failed") } else { None })
        .bind(retry_decision)
        .execute(database.repository.pool())
        .await
        .unwrap();
    }
    sqlx::query(
        "INSERT INTO workflow_events (id, workflow_run_id, workflow_step_id, sequence, event_type, previous_status, new_status, occurred_at) VALUES ($1, $2, $3, 3, 'step.retry_scheduled', 'RUNNING', 'RETRY_WAIT', $4)",
    )
    .bind(Uuid::new_v4())
    .bind(failed_id)
    .bind(retry_step_id)
    .bind(completed_at - Duration::seconds(15))
    .execute(database.repository.pool())
    .await
    .unwrap();

    let snapshot = database
        .repository
        .console_metrics(3_600, 900)
        .await
        .unwrap();
    assert_eq!(snapshot.total_runs, 4);
    assert_eq!(snapshot.terminal_completed, 1);
    assert_eq!(snapshot.terminal_failed, 1);
    assert_eq!(snapshot.terminal_cancelled, 1);
    assert_eq!(snapshot.terminal_sample_count, 3);
    assert!((snapshot.success_rate.unwrap() - 100.0 / 3.0).abs() < 0.001);
    assert_eq!(snapshot.latency_sample_count, 3);
    assert_eq!(snapshot.p50_latency_ms, Some(120_000.0));
    assert_eq!(snapshot.p95_latency_ms, None);
    assert_eq!(snapshot.p99_latency_ms, None);
    assert_eq!(snapshot.retry_attempt_count, 1);
    assert_eq!(snapshot.started_attempt_count, 2);
    assert_eq!(snapshot.scheduled_retry_count, 1);
    assert_eq!(snapshot.retry_rate, Some(50.0));
    assert_eq!(
        snapshot
            .activity
            .iter()
            .map(|point| point.completed)
            .sum::<i64>(),
        1
    );
    assert_eq!(
        snapshot
            .activity
            .iter()
            .map(|point| point.failed)
            .sum::<i64>(),
        1
    );
    assert_eq!(
        snapshot
            .activity
            .iter()
            .map(|point| point.cancelled)
            .sum::<i64>(),
        1
    );
    assert_eq!(
        snapshot
            .run_creation_series
            .iter()
            .map(|point| point.count)
            .sum::<i64>(),
        4
    );
    assert_eq!(
        snapshot
            .retry_series
            .iter()
            .map(|point| point.started_attempt_count)
            .sum::<i64>(),
        2
    );
    assert_eq!(
        snapshot
            .failure_categories
            .iter()
            .find(|category| category.category == "retry_exhaustion")
            .unwrap()
            .count,
        1
    );

    let page = database
        .repository
        .list_workflows_sorted(WorkflowListOptions {
            limit: 10,
            offset: 0,
            status: None,
            window_start: Some(now - Duration::hours(1)),
            window_end: Some(now),
            time_basis: WorkflowListTimeBasis::CreatedAt,
            sort: WorkflowListSort::CompletedAtDesc,
        })
        .await
        .unwrap();
    assert_eq!(page.total, 4);
    let failed = page
        .items
        .iter()
        .find(|item| item.id.as_uuid() == failed_id)
        .unwrap();
    assert_eq!(
        failed.started_at,
        Some(completed_at - Duration::seconds(300))
    );
    assert_eq!(failed.duration_ms, Some(300_000));
    assert_eq!(failed.worker_id, Some(latest_worker_id));

    let attention = database
        .repository
        .console_attention(20, 3_600)
        .await
        .unwrap();
    assert!(
        attention.items.iter().any(|item| {
            item.category == "failed_workflow" && item.workflow_id == Some(failed_id)
        })
    );
    assert!(
        attention.items.iter().any(|item| {
            item.category == "retry_exhausted" && item.workflow_id == Some(failed_id)
        })
    );

    database.cleanup().await;
}

#[tokio::test]
async fn queue_depth_matches_claim_eligibility_and_marks_approval_binding_uncertainty() {
    let database = support::TestDatabase::migrated().await;
    let now: DateTime<Utc> = sqlx::query_scalar("SELECT clock_timestamp()")
        .fetch_one(database.repository.pool())
        .await
        .unwrap();

    let plain_run = Uuid::new_v4();
    insert_workflow(
        &database,
        WorkflowSeed::new(plain_run, "plain", "PENDING", now),
    )
    .await;
    insert_step(
        &database,
        StepSeed::new(plain_run, Uuid::new_v4(), "root", "PENDING", 0).handler("test.identity"),
    )
    .await;

    let graph_run = Uuid::new_v4();
    insert_workflow(
        &database,
        WorkflowSeed::new(graph_run, "graph", "PENDING", now),
    )
    .await;
    let root_step = Uuid::new_v4();
    let dependent_step = Uuid::new_v4();
    insert_step(
        &database,
        StepSeed::new(graph_run, root_step, "root", "PENDING", 0),
    )
    .await;
    insert_step(
        &database,
        StepSeed::new(graph_run, dependent_step, "dependent", "PENDING", 1),
    )
    .await;
    sqlx::query(
        "INSERT INTO workflow_step_dependencies (workflow_run_id, step_id, depends_on_step_id) VALUES ($1, $2, $3)",
    )
    .bind(graph_run)
    .bind(dependent_step)
    .bind(root_step)
    .execute(database.repository.pool())
    .await
    .unwrap();

    let due_retry_run = Uuid::new_v4();
    insert_workflow(
        &database,
        WorkflowSeed::new(due_retry_run, "due-retry", "RUNNING", now),
    )
    .await;
    insert_step(
        &database,
        StepSeed::new(due_retry_run, Uuid::new_v4(), "due", "RETRY_WAIT", 0)
            .eligible_at(now - Duration::seconds(1)),
    )
    .await;

    let future_retry_run = Uuid::new_v4();
    insert_workflow(
        &database,
        WorkflowSeed::new(future_retry_run, "future-retry", "RUNNING", now),
    )
    .await;
    insert_step(
        &database,
        StepSeed::new(future_retry_run, Uuid::new_v4(), "future", "RETRY_WAIT", 0)
            .eligible_at(now + Duration::minutes(5)),
    )
    .await;

    let allowed_policy = json!({
        "schema_version": 1,
        "policy_id": "queue-policy",
        "version": 1,
        "default_decision": "DENY",
        "rules": [{"handler_id":"test.allowed","decision":"ALLOW"}]
    });
    let allowed_run = Uuid::new_v4();
    insert_workflow(
        &database,
        WorkflowSeed::new(allowed_run, "allowed-policy", "PENDING", now).policy(allowed_policy),
    )
    .await;
    insert_step(
        &database,
        StepSeed::new(allowed_run, Uuid::new_v4(), "allowed", "PENDING", 0).handler("test.allowed"),
    )
    .await;

    let waiting_run = Uuid::new_v4();
    insert_workflow(
        &database,
        WorkflowSeed::new(waiting_run, "waiting-approval", "PENDING", now).policy(json!({
            "schema_version":1,
            "policy_id":"approval-policy",
            "version":1,
            "default_decision":"REQUIRE_APPROVAL",
            "rules":[]
        })),
    )
    .await;
    insert_step(
        &database,
        StepSeed::new(
            waiting_run,
            Uuid::new_v4(),
            "blocked",
            "WAITING_APPROVAL",
            0,
        )
        .handler("test.protected"),
    )
    .await;

    let snapshot = database
        .repository
        .console_metrics(3_600, 900)
        .await
        .unwrap();
    assert_eq!(snapshot.queue_depth, Some(4));
    assert_eq!(snapshot.queue_depth_availability, "available");

    database.cleanup().await;
}

#[tokio::test]
async fn worker_recovery_attention_is_bound_to_persisted_attempts_and_resolution() {
    let database = support::TestDatabase::migrated().await;
    let now: DateTime<Utc> = sqlx::query_scalar("SELECT clock_timestamp()")
        .fetch_one(database.repository.pool())
        .await
        .unwrap();

    let recovered_run = Uuid::new_v4();
    let recovered_step = Uuid::new_v4();
    let old_worker = Uuid::new_v4();
    let new_worker = Uuid::new_v4();
    let abandoned = Uuid::new_v4();
    let retry = Uuid::new_v4();
    let recovered_event = Uuid::new_v4();
    insert_workflow(
        &database,
        WorkflowSeed::new(recovered_run, "customer_support", "RUNNING", now),
    )
    .await;
    insert_step(
        &database,
        StepSeed::new(recovered_run, recovered_step, "Search", "RETRY_WAIT", 0)
            .eligible_at(now + Duration::seconds(10)),
    )
    .await;
    sqlx::query(
        "INSERT INTO workflow_step_attempts (id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at, completed_at, error_code, outcome_category, retry_decision, lease_lost_at) VALUES ($1, $2, $3, 1, $4, 1, 'ABANDONED', $5, $5, $5, $5, 'lease_expired', 'LEASE_EXPIRED', 'SCHEDULED', $5)",
    )
    .bind(abandoned)
    .bind(recovered_run)
    .bind(recovered_step)
    .bind(old_worker)
    .bind(now - Duration::seconds(30))
    .execute(database.repository.pool())
    .await
    .unwrap();
    sqlx::query(
        "INSERT INTO workflow_step_attempts (id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at) VALUES ($1, $2, $3, 2, $4, 2, 'RUNNING', $5, $5, $6)",
    )
    .bind(retry)
    .bind(recovered_run)
    .bind(recovered_step)
    .bind(new_worker)
    .bind(now - Duration::seconds(10))
    .bind(now + Duration::minutes(1))
    .execute(database.repository.pool())
    .await
    .unwrap();
    sqlx::query(
        "INSERT INTO workflow_events (id, workflow_run_id, workflow_step_id, sequence, event_type, occurred_at, metadata) VALUES ($1, $2, $3, 1, 'step.attempt_abandoned', $4, $5)",
    )
    .bind(recovered_event)
    .bind(recovered_run)
    .bind(recovered_step)
    .bind(now - Duration::seconds(30))
    .bind(json!({ "attempt_id": abandoned, "reason": "lease_expired" }))
    .execute(database.repository.pool())
    .await
    .unwrap();

    let unresolved_run = Uuid::new_v4();
    let unresolved_step = Uuid::new_v4();
    let unresolved_worker = Uuid::new_v4();
    let unresolved_attempt = Uuid::new_v4();
    let unresolved_event = Uuid::new_v4();
    insert_workflow(
        &database,
        WorkflowSeed::new(unresolved_run, "research_agent", "PENDING", now),
    )
    .await;
    insert_step(
        &database,
        StepSeed::new(unresolved_run, unresolved_step, "Generate", "PENDING", 0),
    )
    .await;
    sqlx::query(
        "INSERT INTO workflow_step_attempts (id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at, completed_at, error_code, outcome_category, retry_decision, lease_lost_at) VALUES ($1, $2, $3, 1, $4, 1, 'ABANDONED', $5, $5, $5, $5, 'lease_expired', 'LEASE_EXPIRED', 'SCHEDULED', $5)",
    )
    .bind(unresolved_attempt)
    .bind(unresolved_run)
    .bind(unresolved_step)
    .bind(unresolved_worker)
    .bind(now - Duration::seconds(5))
    .execute(database.repository.pool())
    .await
    .unwrap();
    sqlx::query(
        "INSERT INTO workflow_events (id, workflow_run_id, workflow_step_id, sequence, event_type, occurred_at, metadata) VALUES ($1, $2, $3, 1, 'step.attempt_abandoned', $4, $5)",
    )
    .bind(unresolved_event)
    .bind(unresolved_run)
    .bind(unresolved_step)
    .bind(now - Duration::seconds(5))
    .bind(json!({ "attempt_id": unresolved_attempt, "reason": "lease_expired" }))
    .execute(database.repository.pool())
    .await
    .unwrap();

    let attention = database
        .repository
        .console_attention(20, 3_600)
        .await
        .unwrap();
    let recovered_item = attention
        .items
        .iter()
        .find(|item| item.evidence_id == recovered_event.to_string())
        .unwrap();
    assert_eq!(recovered_item.state, "resolved");
    assert_eq!(recovered_item.run_name.as_deref(), Some("customer_support"));
    assert_eq!(recovered_item.worker_id, Some(old_worker));
    assert_eq!(recovered_item.recovery_worker_id, Some(new_worker));
    assert_eq!(
        recovered_item.resolution_reason.as_deref(),
        Some("A replacement attempt was recorded.")
    );
    assert!(recovered_item.resolved_at.is_some());

    let unresolved_item = attention
        .items
        .iter()
        .find(|item| item.evidence_id == unresolved_event.to_string())
        .unwrap();
    assert_eq!(unresolved_item.state, "active");
    assert_eq!(unresolved_item.run_name.as_deref(), Some("research_agent"));
    assert_eq!(unresolved_item.worker_id, Some(unresolved_worker));
    assert_eq!(unresolved_item.recovery_worker_id, None);
    assert_eq!(unresolved_item.resolved_at, None);
    assert_eq!(
        unresolved_item.resolution_reason.as_deref(),
        Some("No replacement attempt has been recorded.")
    );

    database.cleanup().await;
}
