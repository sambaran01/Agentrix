mod support;

use std::{
    sync::Arc,
    time::{Duration, Instant},
};

use agentrix_coordinator::persistence::{
    ClaimedStep, DatabaseConfig, MigrationMode, PersistenceError, StepCreate, WorkflowCreate,
    WorkflowRepository, create_pool,
};
use agentrix_core::{
    RunId, StepId, WorkerId,
    workflow::{AttemptStatus, StepStatus, WorkflowStatus},
};
use serde_json::json;
use sqlx::Postgres;
use tokio::{sync::Barrier, task::JoinHandle, time::timeout};

const MAX_TEST_WAIT: Duration = Duration::from_secs(8);

#[tokio::test]
async fn pool_acquire_timeout_recovers_when_connection_is_released() {
    let database = support::TestDatabase::migrated().await;
    let pool = create_pool(&DatabaseConfig {
        connection_url: database.connection_url(),
        pool_size: 1,
        connection_timeout: Duration::from_secs(2),
        operation_timeout: Duration::from_secs(5),
        migration_mode: MigrationMode::Verify,
    })
    .await
    .unwrap();

    let held = timeout(MAX_TEST_WAIT, pool.acquire())
        .await
        .expect("first pool acquire should be bounded")
        .unwrap();
    let started = Instant::now();
    let timed_out = timeout(Duration::from_secs(4), pool.acquire())
        .await
        .expect("second acquire should return within the outer bound")
        .unwrap_err();

    assert!(matches!(timed_out, sqlx::Error::PoolTimedOut));
    assert!(started.elapsed() < Duration::from_secs(4));
    drop(held);

    let recovered = timeout(MAX_TEST_WAIT, pool.acquire())
        .await
        .expect("pool should serve a connection after it is released")
        .unwrap();
    drop(recovered);
    pool.close().await;
    database.cleanup().await;
}

#[tokio::test]
async fn statement_timeout_cancels_slow_query_and_connection_remains_usable() {
    let database = support::TestDatabase::migrated().await;
    let pool = create_pool(&DatabaseConfig {
        connection_url: database.connection_url(),
        pool_size: 1,
        connection_timeout: Duration::from_secs(2),
        operation_timeout: Duration::from_millis(150),
        migration_mode: MigrationMode::Verify,
    })
    .await
    .unwrap();

    let started = Instant::now();
    let error = timeout(
        Duration::from_secs(3),
        sqlx::query("SELECT pg_sleep(5)").execute(&pool),
    )
    .await
    .expect("statement_timeout should bound the slow query")
    .unwrap_err();

    let sql_state = match error {
        sqlx::Error::Database(error) => error.code().map(|code| code.into_owned()),
        other => panic!("expected PostgreSQL query cancellation, got {other:?}"),
    };
    assert_eq!(sql_state.as_deref(), Some("57014"));
    assert!(started.elapsed() < Duration::from_secs(3));

    let value: i32 = timeout(
        MAX_TEST_WAIT,
        sqlx::query_scalar("SELECT 1").fetch_one(&pool),
    )
    .await
    .expect("connection should recover after statement cancellation")
    .unwrap();
    assert_eq!(value, 1);

    pool.close().await;
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_transition_waits_for_row_lock_then_completes() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "row-lock-contention".to_owned(),
            input: json!({}),
            steps: vec![],
        })
        .await
        .unwrap();

    let mut lock_holder = database.repository.pool().begin().await.unwrap();
    sqlx::query("SELECT id FROM workflow_runs WHERE id = $1 FOR UPDATE")
        .bind(run_id.as_uuid())
        .fetch_one(&mut *lock_holder)
        .await
        .unwrap();
    let blocking_pid: i32 = sqlx::query_scalar("SELECT pg_backend_pid()")
        .fetch_one(&mut *lock_holder)
        .await
        .unwrap();

    let repository = database.repository.clone();
    let mut transition = tokio::spawn(async move {
        repository
            .transition_workflow(run_id, 1, WorkflowStatus::Running, None, None)
            .await
    });
    wait_until_blocked(&database, blocking_pid).await;
    assert!(
        timeout(Duration::from_millis(100), &mut transition)
            .await
            .is_err(),
        "transition should be waiting while another transaction owns the row lock"
    );

    lock_holder.commit().await.unwrap();
    let transitioned = timeout(MAX_TEST_WAIT, &mut transition)
        .await
        .expect("transition should finish after lock release")
        .unwrap()
        .unwrap();
    assert_eq!(transitioned.status, WorkflowStatus::Running);
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Running
    );

    database.cleanup().await;
}

#[tokio::test]
async fn postgres_deadlock_aborts_one_transaction_and_both_sessions_recover() {
    let database = support::TestDatabase::migrated().await;
    let mut left = timeout(MAX_TEST_WAIT, database.repository.pool().acquire())
        .await
        .unwrap()
        .unwrap();
    let mut right = timeout(MAX_TEST_WAIT, database.repository.pool().acquire())
        .await
        .unwrap()
        .unwrap();

    let left_key = advisory_lock_key();
    let mut right_key = advisory_lock_key();
    while right_key == left_key {
        right_key = advisory_lock_key();
    }
    sqlx::query("BEGIN").execute(&mut *left).await.unwrap();
    sqlx::query("BEGIN").execute(&mut *right).await.unwrap();
    sqlx::query("SELECT pg_advisory_xact_lock($1)")
        .bind(left_key)
        .execute(&mut *left)
        .await
        .unwrap();
    sqlx::query("SELECT pg_advisory_xact_lock($1)")
        .bind(right_key)
        .execute(&mut *right)
        .await
        .unwrap();

    let barrier = Arc::new(Barrier::new(2));
    let mut left_wait = spawn_lock_attempt(left, right_key, Arc::clone(&barrier));
    let mut right_wait = spawn_lock_attempt(right, left_key, barrier);
    let joined = timeout(MAX_TEST_WAIT, async {
        tokio::join!(&mut left_wait, &mut right_wait)
    })
    .await;
    let ((mut left, left_result, left_rollback), (mut right, right_result, right_rollback)) =
        match joined {
            Ok((Ok(left), Ok(right))) => (left, right),
            Ok((left, right)) => {
                panic!("deadlock sessions failed unexpectedly: {left:?}, {right:?}")
            }
            Err(_) => {
                left_wait.abort();
                right_wait.abort();
                let _ = left_wait.await;
                let _ = right_wait.await;
                panic!("PostgreSQL deadlock detection did not finish within {MAX_TEST_WAIT:?}");
            }
        };

    assert_eq!(
        is_deadlock(&left_result) as u8 + is_deadlock(&right_result) as u8,
        1
    );
    assert!(left_result.is_ok() || right_result.is_ok());
    assert!(left_rollback.is_ok());
    assert!(right_rollback.is_ok());
    let left_usable: i32 = sqlx::query_scalar("SELECT 1")
        .fetch_one(&mut *left)
        .await
        .unwrap();
    let right_usable: i32 = sqlx::query_scalar("SELECT 1")
        .fetch_one(&mut *right)
        .await
        .unwrap();
    assert_eq!((left_usable, right_usable), (1, 1));

    drop(left);
    drop(right);
    database.cleanup().await;
}

#[tokio::test]
async fn failed_completion_event_rolls_back_step_attempt_and_event_then_can_retry() {
    let database = support::TestDatabase::migrated().await;
    let (run_id, step_id, claim) = create_claimed_step(&database).await;
    let events_before = database
        .repository
        .list_events(run_id, 50, None)
        .await
        .unwrap()
        .len();

    sqlx::query(
        "CREATE FUNCTION fail_step_completion_event() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.event_type = 'step.completed' THEN RAISE EXCEPTION 'forced result rollback'; END IF; RETURN NEW; END; $$",
    )
    .execute(database.repository.pool())
    .await
    .unwrap();
    sqlx::query(
        "CREATE TRIGGER fail_step_completion BEFORE INSERT ON workflow_events FOR EACH ROW EXECUTE FUNCTION fail_step_completion_event()",
    )
    .execute(database.repository.pool())
    .await
    .unwrap();

    let result = database
        .repository
        .complete_step(&claim, json!({"committed": true}))
        .await;
    assert!(matches!(result, Err(PersistenceError::Database)));
    let step = database
        .repository
        .list_steps(run_id, 10, 0)
        .await
        .unwrap()
        .into_iter()
        .find(|step| step.id == step_id)
        .unwrap();
    let attempts = database
        .repository
        .list_attempts(run_id, step_id, 10)
        .await
        .unwrap();
    assert_eq!(step.status, StepStatus::Running);
    assert_eq!(step.output, None);
    assert_eq!(attempts.len(), 1);
    assert_eq!(attempts[0].status, AttemptStatus::Running);
    assert_eq!(
        database
            .repository
            .list_events(run_id, 50, None)
            .await
            .unwrap()
            .len(),
        events_before
    );

    sqlx::query("DROP TRIGGER fail_step_completion ON workflow_events")
        .execute(database.repository.pool())
        .await
        .unwrap();
    sqlx::query("DROP FUNCTION fail_step_completion_event()")
        .execute(database.repository.pool())
        .await
        .unwrap();

    let completed = database
        .repository
        .complete_step(&claim, json!({"committed": true}))
        .await
        .unwrap();
    assert_eq!(completed.status, StepStatus::Completed);
    assert_eq!(completed.output, Some(json!({"committed": true})));
    assert_eq!(
        database
            .repository
            .list_attempts(run_id, step_id, 10)
            .await
            .unwrap()[0]
            .status,
        AttemptStatus::Succeeded
    );

    database.cleanup().await;
}

#[tokio::test]
async fn replacement_pool_recovers_committed_workflow_after_original_pool_closes() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let expected = database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "pool-replacement-recovery".to_owned(),
            input: json!({"durable": true}),
            steps: vec![],
        })
        .await
        .unwrap();

    let connection_url = database.connection_url();
    database.repository.close().await;
    assert!(matches!(
        database.repository.ping().await,
        Err(PersistenceError::Database)
    ));

    let replacement = WorkflowRepository::new(
        create_pool(&DatabaseConfig {
            connection_url,
            pool_size: 2,
            connection_timeout: Duration::from_secs(2),
            operation_timeout: Duration::from_secs(5),
            migration_mode: MigrationMode::Verify,
        })
        .await
        .unwrap(),
    );
    timeout(MAX_TEST_WAIT, replacement.verify_migrations())
        .await
        .expect("replacement pool should verify persisted migrations")
        .unwrap();
    let recovered = timeout(MAX_TEST_WAIT, replacement.get_workflow(run_id))
        .await
        .expect("replacement pool should recover committed workflow state")
        .unwrap();
    assert_eq!(recovered.id, expected.id);
    assert_eq!(recovered.input, expected.input);
    assert_eq!(recovered.status, expected.status);

    replacement.close().await;
    database.cleanup().await;
}

async fn create_claimed_step(database: &support::TestDatabase) -> (RunId, StepId, ClaimedStep) {
    let run_id = RunId::new();
    let step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "rollback-on-completion-event".to_owned(),
            input: json!({}),
            steps: vec![StepCreate {
                id: step_id,
                name: "complete-me".to_owned(),
                handler_id: None,
                input: None,
                retry_policy: Default::default(),
            }],
        })
        .await
        .unwrap();
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    (run_id, step_id, claim)
}

async fn wait_until_blocked(database: &support::TestDatabase, blocking_pid: i32) {
    timeout(Duration::from_secs(2), async {
        loop {
            let blocked: bool = sqlx::query_scalar(
                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE $1 = ANY(pg_blocking_pids(pid)))",
            )
            .bind(blocking_pid)
            .fetch_one(database.repository.pool())
            .await
            .unwrap();
            if blocked {
                return;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("repository query should become blocked on the held workflow row");
}

type LockAttemptResult = (
    sqlx::pool::PoolConnection<Postgres>,
    Result<sqlx::postgres::PgQueryResult, sqlx::Error>,
    Result<sqlx::postgres::PgQueryResult, sqlx::Error>,
);

fn spawn_lock_attempt(
    mut connection: sqlx::pool::PoolConnection<Postgres>,
    key: i64,
    barrier: Arc<Barrier>,
) -> JoinHandle<LockAttemptResult> {
    tokio::spawn(async move {
        barrier.wait().await;
        let lock_result = sqlx::query("SELECT pg_advisory_xact_lock($1)")
            .bind(key)
            .execute(&mut *connection)
            .await;
        let rollback_result = sqlx::query("ROLLBACK").execute(&mut *connection).await;
        (connection, lock_result, rollback_result)
    })
}

fn is_deadlock(result: &Result<sqlx::postgres::PgQueryResult, sqlx::Error>) -> bool {
    matches!(result, Err(sqlx::Error::Database(error)) if error.code().as_deref() == Some("40P01"))
}

fn advisory_lock_key() -> i64 {
    i64::from_be_bytes(uuid::Uuid::new_v4().as_bytes()[..8].try_into().unwrap())
}
