#[path = "support/fault_proxy.rs"]
mod fault_proxy;
mod support;

use std::{
    net::{SocketAddr, TcpListener as StdTcpListener},
    path::PathBuf,
    process::Stdio,
    time::Duration,
};

use agentrix_core::WorkerId;
use fault_proxy::{FaultPlan, FaultProxy};
use reqwest::{Client, StatusCode};
use serde_json::{Value, json};
use sqlx::postgres::PgPoolOptions;
use tokio::{
    process::{Child, Command},
    time::{sleep, timeout},
};
use uuid::Uuid;

const TOKEN: &str = "fault-injection-process-test-token-with-more-than-32-bytes";

struct ChildProcess(Child);

impl Drop for ChildProcess {
    fn drop(&mut self) {
        let _ = self.0.start_kill();
    }
}

impl ChildProcess {
    async fn kill(&mut self) {
        let _ = self.0.start_kill();
        let _ = timeout(Duration::from_secs(5), self.0.wait()).await;
    }
}

#[tokio::test]
#[ignore = "real process fault injection; run serially with an isolated PostgreSQL database"]
async fn registration_persisted_but_ack_lost_retries_same_generation() {
    let database = support::TestDatabase::migrated().await;
    let _operator_token = database.provision_test_operator().await;
    let database_url = database.connection_url();
    let coordinator_address = reserve_address();
    let coordinator_url = format!("http://{coordinator_address}");
    let client = http_client();
    let mut coordinator = spawn_coordinator(&database_url, coordinator_address);
    wait_ready(&client, &coordinator_url).await;

    let proxy = FaultProxy::start(
        &coordinator_url,
        FaultPlan {
            lose_first_registration_ack: true,
            ..FaultPlan::default()
        },
    )
    .await;
    let worker_id = WorkerId::new();
    let mut worker = spawn_worker(worker_id, &proxy.url);
    let registration = wait_for_worker(&client, &coordinator_url, worker_id).await;
    wait_for_proxy_count(&proxy, |counts| counts.registrations >= 2).await;
    wait_for_proxy_count(&proxy, |counts| counts.registration_acks_forwarded == 1).await;
    wait_for_proxy_count(&proxy, |counts| counts.registration_heartbeats >= 1).await;

    assert_eq!(registration["registration_generation"], 1);
    assert_eq!(proxy.counts().registration_ack_losses, 1);

    worker.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

#[tokio::test]
#[ignore = "real process fault injection; run serially with an isolated PostgreSQL database"]
async fn assigned_claim_response_loss_leaves_unstarted_attempt_then_reclaims_with_new_fence() {
    let database = support::TestDatabase::migrated().await;
    let _operator_token = database.provision_test_operator().await;
    let database_url = database.connection_url();
    let coordinator_address = reserve_address();
    let coordinator_url = format!("http://{coordinator_address}");
    let client = http_client();
    let mut coordinator = spawn_coordinator(&database_url, coordinator_address);
    wait_ready(&client, &coordinator_url).await;

    let proxy = FaultProxy::start(
        &coordinator_url,
        FaultPlan {
            lose_first_assigned_claim_response: true,
            ..FaultPlan::default()
        },
    )
    .await;
    let worker_id = WorkerId::new();
    let mut worker = spawn_worker(worker_id, &proxy.url);
    wait_for_worker(&client, &coordinator_url, worker_id).await;
    let workflow_id =
        create_delayed_workflow(&client, &coordinator_url, &_operator_token, 100).await;
    wait_for_workflow_status(&client, &coordinator_url, &workflow_id, "COMPLETED").await;

    let attempts = attempts_for_workflow(&client, &coordinator_url, &workflow_id).await;
    assert_eq!(attempts.len(), 2);
    assert_eq!(attempts[0]["status"], "ABANDONED");
    assert!(attempts[0]["handler_started_at"].is_null());
    assert_eq!(attempts[1]["status"], "SUCCEEDED");
    assert!(attempts[1]["handler_started_at"].is_string());
    assert!(
        attempts[1]["fencing_token"].as_i64().unwrap()
            > attempts[0]["fencing_token"].as_i64().unwrap()
    );
    assert_eq!(proxy.counts().assigned_claim_response_losses, 1);
    assert!(proxy.counts().claims >= 2);
    assert_one_step_completion(&client, &coordinator_url, &workflow_id).await;

    worker.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

#[tokio::test]
#[ignore = "real process fault injection; run serially with an isolated PostgreSQL database"]
async fn lease_renewal_interruption_abandons_attempt_and_fences_recovery() {
    let database = support::TestDatabase::migrated().await;
    let _operator_token = database.provision_test_operator().await;
    let database_url = database.connection_url();
    let coordinator_address = reserve_address();
    let coordinator_url = format!("http://{coordinator_address}");
    let client = http_client();
    let mut coordinator = spawn_coordinator(&database_url, coordinator_address);
    wait_ready(&client, &coordinator_url).await;

    let proxy = FaultProxy::start(
        &coordinator_url,
        FaultPlan {
            fail_first_task_heartbeat: true,
            ..FaultPlan::default()
        },
    )
    .await;
    let worker_id = WorkerId::new();
    let mut worker = spawn_worker(worker_id, &proxy.url);
    wait_for_worker(&client, &coordinator_url, worker_id).await;
    let workflow_id =
        create_delayed_workflow(&client, &coordinator_url, &_operator_token, 3_000).await;
    wait_for_workflow_status(&client, &coordinator_url, &workflow_id, "COMPLETED").await;

    let attempts = attempts_for_workflow(&client, &coordinator_url, &workflow_id).await;
    assert_eq!(attempts.len(), 2);
    assert_eq!(attempts[0]["status"], "ABANDONED");
    assert!(attempts[0]["handler_started_at"].is_string());
    assert_eq!(attempts[1]["status"], "SUCCEEDED");
    assert!(
        attempts[1]["fencing_token"].as_i64().unwrap()
            > attempts[0]["fencing_token"].as_i64().unwrap()
    );
    assert_eq!(proxy.counts().task_heartbeat_interruptions, 1);
    assert!(proxy.counts().task_heartbeats >= 2);
    assert_one_step_completion(&client, &coordinator_url, &workflow_id).await;

    worker.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

#[tokio::test]
#[ignore = "real process fault injection; run serially with an isolated PostgreSQL database"]
async fn result_commit_ack_loss_retries_to_one_receipt_and_one_completion_event() {
    let database = support::TestDatabase::migrated().await;
    let _operator_token = database.provision_test_operator().await;
    let database_url = database.connection_url();
    let coordinator_address = reserve_address();
    let coordinator_url = format!("http://{coordinator_address}");
    let client = http_client();
    let mut coordinator = spawn_coordinator(&database_url, coordinator_address);
    wait_ready(&client, &coordinator_url).await;

    let proxy = FaultProxy::start(
        &coordinator_url,
        FaultPlan {
            lose_first_result_ack: true,
            ..FaultPlan::default()
        },
    )
    .await;
    let worker_id = WorkerId::new();
    let mut worker = spawn_worker(worker_id, &proxy.url);
    wait_for_worker(&client, &coordinator_url, worker_id).await;
    let workflow_id =
        create_delayed_workflow(&client, &coordinator_url, &_operator_token, 100).await;
    wait_for_workflow_status(&client, &coordinator_url, &workflow_id, "COMPLETED").await;

    let attempts = attempts_for_workflow(&client, &coordinator_url, &workflow_id).await;
    assert_eq!(attempts.len(), 1);
    assert_eq!(attempts[0]["status"], "SUCCEEDED");
    wait_for_proxy_count(&proxy, |counts| counts.results >= 2).await;
    wait_for_proxy_count(&proxy, |counts| counts.result_acks_forwarded >= 1).await;
    let receipt_count = result_receipt_count(&database_url, &attempts[0]["id"]).await;
    assert_eq!(
        receipt_count, 1,
        "duplicate result delivery creates one durable receipt"
    );
    assert_eq!(
        proxy.counts().result_ack_losses,
        1,
        "worker retries after the committed result acknowledgment is lost"
    );
    assert_one_step_completion(&client, &coordinator_url, &workflow_id).await;

    worker.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

#[tokio::test]
#[ignore = "real process fault injection; run serially with an isolated PostgreSQL database"]
async fn diagnostic_upload_loss_does_not_change_completed_result() {
    let database = support::TestDatabase::migrated().await;
    let _operator_token = database.provision_test_operator().await;
    let database_url = database.connection_url();
    let coordinator_address = reserve_address();
    let coordinator_url = format!("http://{coordinator_address}");
    let client = http_client();
    let mut coordinator = spawn_coordinator(&database_url, coordinator_address);
    wait_ready(&client, &coordinator_url).await;

    let proxy = FaultProxy::start(
        &coordinator_url,
        FaultPlan {
            fail_diagnostic_uploads: true,
            ..FaultPlan::default()
        },
    )
    .await;
    let worker_id = WorkerId::new();
    let mut worker = spawn_worker(worker_id, &proxy.url);
    wait_for_worker(&client, &coordinator_url, worker_id).await;
    let workflow_id =
        create_delayed_workflow(&client, &coordinator_url, &_operator_token, 100).await;
    wait_for_workflow_status(&client, &coordinator_url, &workflow_id, "COMPLETED").await;

    wait_for_proxy_count(&proxy, |counts| counts.diagnostic_upload_failures >= 1).await;
    let timeline = get_json(
        &client,
        &format!("{coordinator_url}/v1/workflows/{workflow_id}/timeline"),
    )
    .await;
    assert_eq!(timeline["diagnostic_status"], "unavailable");
    assert_eq!(
        timeline["diagnostic_reason_codes"],
        json!(["no_diagnostic_spans_available"])
    );
    assert_eq!(proxy.counts().diagnostic_upload_failures, 1);
    assert_eq!(proxy.counts().diagnostic_uploads, 1);
    assert_one_step_completion(&client, &coordinator_url, &workflow_id).await;

    worker.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

#[tokio::test]
#[ignore = "real process fault injection; run serially with an isolated PostgreSQL database"]
async fn worker_termination_during_in_flight_lease_renewal_reclaims_attempt() {
    let database = support::TestDatabase::migrated().await;
    let _operator_token = database.provision_test_operator().await;
    let database_url = database.connection_url();
    let coordinator_address = reserve_address();
    let coordinator_url = format!("http://{coordinator_address}");
    let client = http_client();
    let mut coordinator = spawn_coordinator(&database_url, coordinator_address);
    wait_ready(&client, &coordinator_url).await;

    let proxy = FaultProxy::start(
        &coordinator_url,
        FaultPlan {
            hold_first_task_heartbeat: true,
            ..FaultPlan::default()
        },
    )
    .await;
    let worker_a = WorkerId::new();
    let mut worker_a_process = spawn_worker(worker_a, &proxy.url);
    wait_for_worker(&client, &coordinator_url, worker_a).await;
    let workflow_id =
        create_delayed_workflow(&client, &coordinator_url, &_operator_token, 8_000).await;
    let first_attempt = wait_for_started_attempt(&client, &coordinator_url, &workflow_id).await;
    assert_eq!(first_attempt["worker_id"], worker_a.to_string());
    proxy.wait_for_task_heartbeat().await;
    assert_eq!(proxy.counts().held_task_heartbeats, 1);

    let worker_b = WorkerId::new();
    let mut worker_b_process = spawn_worker(worker_b, &proxy.url);
    wait_for_worker(&client, &coordinator_url, worker_b).await;
    worker_a_process.kill().await;

    wait_for_workflow_status(&client, &coordinator_url, &workflow_id, "COMPLETED").await;
    let attempts = attempts_for_workflow(&client, &coordinator_url, &workflow_id).await;
    assert_eq!(attempts.len(), 2);
    assert_eq!(attempts[0]["status"], "ABANDONED");
    assert_eq!(attempts[1]["status"], "SUCCEEDED");
    assert_ne!(attempts[0]["worker_id"], attempts[1]["worker_id"]);
    assert!(
        attempts[1]["fencing_token"].as_i64().unwrap()
            > attempts[0]["fencing_token"].as_i64().unwrap()
    );
    assert_one_step_completion(&client, &coordinator_url, &workflow_id).await;

    worker_b_process.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

#[tokio::test]
#[ignore = "real process fault injection; run serially with an isolated PostgreSQL database"]
async fn coordinator_restart_with_active_claim_preserves_recoverable_attempt() {
    let database = support::TestDatabase::migrated().await;
    let _operator_token = database.provision_test_operator().await;
    let database_url = database.connection_url();
    let coordinator_address = reserve_address();
    let coordinator_url = format!("http://{coordinator_address}");
    let client = http_client();
    let mut coordinator = spawn_coordinator(&database_url, coordinator_address);
    wait_ready(&client, &coordinator_url).await;

    let worker_id = WorkerId::new();
    let mut worker = spawn_worker(worker_id, &coordinator_url);
    wait_for_worker(&client, &coordinator_url, worker_id).await;
    let workflow_id =
        create_delayed_workflow(&client, &coordinator_url, &_operator_token, 3_000).await;
    let running_attempt = wait_for_started_attempt(&client, &coordinator_url, &workflow_id).await;
    assert_eq!(running_attempt["status"], "RUNNING");

    coordinator.kill().await;
    coordinator = spawn_coordinator(&database_url, coordinator_address);
    wait_ready(&client, &coordinator_url).await;
    wait_for_workflow_status(&client, &coordinator_url, &workflow_id, "COMPLETED").await;

    let attempts = attempts_for_workflow(&client, &coordinator_url, &workflow_id).await;
    assert!(
        attempts
            .iter()
            .any(|attempt| attempt["status"] == "SUCCEEDED")
    );
    assert!(
        attempts.len() <= 2,
        "active claim is resumed or retried once after restart"
    );
    if attempts.len() == 2 {
        assert!(
            attempts[1]["fencing_token"].as_i64().unwrap()
                > attempts[0]["fencing_token"].as_i64().unwrap()
        );
    }
    let completed_attempt = attempts
        .iter()
        .find(|attempt| attempt["status"] == "SUCCEEDED")
        .expect("active-claim attempt completes after coordinator restart");
    assert_eq!(
        result_receipt_count(&database_url, &completed_attempt["id"]).await,
        1
    );
    assert_one_step_completion(&client, &coordinator_url, &workflow_id).await;

    worker.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

#[tokio::test]
#[ignore = "real process fault injection; run serially with an isolated PostgreSQL database"]
async fn terminating_coordinator_postgres_sessions_during_active_claim_allows_reconnect() {
    let database = support::TestDatabase::migrated().await;
    let _operator_token = database.provision_test_operator().await;
    let application_name = format!("agentrix-m46-{}", Uuid::new_v4().simple());
    let database_url = database.connection_url();
    let coordinator_database_url = format!("{database_url}&application_name={application_name}");
    let coordinator_address = reserve_address();
    let coordinator_url = format!("http://{coordinator_address}");
    let client = http_client();
    let mut coordinator = spawn_coordinator(&coordinator_database_url, coordinator_address);
    wait_ready(&client, &coordinator_url).await;

    let worker_id = WorkerId::new();
    let mut worker = spawn_worker(worker_id, &coordinator_url);
    wait_for_worker(&client, &coordinator_url, worker_id).await;
    let workflow_id =
        create_delayed_workflow(&client, &coordinator_url, &_operator_token, 3_000).await;
    let _ = wait_for_started_attempt(&client, &coordinator_url, &workflow_id).await;

    let terminated = terminate_sessions(&database_url, &application_name).await;
    assert!(
        terminated > 0,
        "at least one coordinator PostgreSQL session is terminated"
    );
    wait_for_workflow_status(&client, &coordinator_url, &workflow_id, "COMPLETED").await;
    assert!(
        session_count(&database_url, &application_name).await > 0,
        "coordinator reconnects to PostgreSQL"
    );

    let attempts = attempts_for_workflow(&client, &coordinator_url, &workflow_id).await;
    assert!(
        attempts
            .iter()
            .any(|attempt| attempt["status"] == "SUCCEEDED")
    );
    assert!(attempts.len() <= 2);
    if attempts.len() == 2 {
        assert!(
            attempts[1]["fencing_token"].as_i64().unwrap()
                > attempts[0]["fencing_token"].as_i64().unwrap()
        );
    }
    let completed_attempt = attempts
        .iter()
        .find(|attempt| attempt["status"] == "SUCCEEDED")
        .expect("active-claim attempt completes after PostgreSQL reconnect");
    assert_eq!(
        result_receipt_count(&database_url, &completed_attempt["id"]).await,
        1
    );
    assert_one_step_completion(&client, &coordinator_url, &workflow_id).await;

    worker.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

fn http_client() -> Client {
    Client::builder()
        .timeout(Duration::from_secs(2))
        .no_proxy()
        .build()
        .expect("build process-test HTTP client")
}

fn reserve_address() -> SocketAddr {
    let listener = StdTcpListener::bind("127.0.0.1:0").expect("reserve coordinator address");
    let address = listener.local_addr().expect("read coordinator address");
    drop(listener);
    address
}

fn spawn_coordinator(database_url: &str, address: SocketAddr) -> ChildProcess {
    let child = Command::new(env!("CARGO_BIN_EXE_agentrix-coordinator"))
        .env("AGENTRIX_HTTP_ADDR", address.to_string())
        .env("AGENTRIX_PERSISTENCE_MODE", "postgres")
        .env("AGENTRIX_DATABASE_URL", database_url)
        .env("AGENTRIX_DATABASE_POOL_SIZE", "2")
        .env("AGENTRIX_WORKER_CONTROL_PLANE", "enabled")
        .env("AGENTRIX_WORKER_AUTH_TOKEN", TOKEN)
        .env("AGENTRIX_WORKER_HEARTBEAT_SECS", "1")
        .env("AGENTRIX_WORKER_LEASE_SECS", "4")
        .env("AGENTRIX_WORKER_EXPIRATION_SCAN_SECS", "1")
        .env("AGENTRIX_DATABASE_MIGRATION_MODE", "apply")
        .env("AGENTRIX_EXECUTION_MODE", "remote")
        .env("AGENTRIX_WORKFLOW_LEASE_SECS", "4")
        .env("AGENTRIX_WORKFLOW_HEARTBEAT_SECS", "1")
        .env("RUST_LOG", "error")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn coordinator OS process");
    ChildProcess(child)
}

fn spawn_worker(worker_id: WorkerId, coordinator_url: &str) -> ChildProcess {
    let binary = worker_binary_path();
    assert!(
        binary.exists(),
        "worker executable is missing: {}",
        binary.display()
    );
    let child = Command::new(binary)
        .env("AGENTRIX_WORKER_ID", worker_id.to_string())
        .env("AGENTRIX_COORDINATOR_URL", coordinator_url)
        .env("AGENTRIX_WORKER_AUTH_TOKEN", TOKEN)
        .env("AGENTRIX_WORKER_HANDLER_IDS", "json.identity,test.delay")
        .env("AGENTRIX_WORKER_EXECUTION_ENABLED", "true")
        .env("AGENTRIX_WORKER_MAX_CONCURRENCY", "1")
        .env("AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS", "1")
        .env("AGENTRIX_WORKER_RETRY_BASE_MS", "100")
        .env("AGENTRIX_WORKER_RETRY_MAX_MS", "250")
        .env("RUST_LOG", "error")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn independent remote execution worker process");
    ChildProcess(child)
}

fn worker_binary_path() -> PathBuf {
    if let Some(configured) = std::env::var_os("AGENTRIX_WORKER_BINARY") {
        return PathBuf::from(configured);
    }
    let current = std::env::current_exe().expect("test executable path");
    let debug_dir = current
        .parent()
        .expect("test deps directory")
        .parent()
        .expect("target debug directory");
    debug_dir.join(format!("agentrix-worker{}", std::env::consts::EXE_SUFFIX))
}

async fn wait_ready(client: &Client, base_url: &str) {
    timeout(Duration::from_secs(15), async {
        loop {
            if client
                .get(format!("{base_url}/health/ready"))
                .send()
                .await
                .is_ok_and(|response| response.status().is_success())
            {
                return;
            }
            sleep(Duration::from_millis(100)).await;
        }
    })
    .await
    .expect("coordinator becomes ready");
}

async fn wait_for_worker(client: &Client, base_url: &str, worker_id: WorkerId) -> Value {
    timeout(Duration::from_secs(15), async {
        loop {
            let response = match client
                .get(format!("{base_url}/v1/workers/{worker_id}"))
                .bearer_auth(TOKEN)
                .send()
                .await
            {
                Ok(response) => response,
                Err(_) => {
                    sleep(Duration::from_millis(50)).await;
                    continue;
                }
            };
            if response.status().is_success() {
                if let Ok(record) = response.json::<Value>().await {
                    if record["status"] == "ACTIVE" {
                        return record;
                    }
                }
            }
            sleep(Duration::from_millis(50)).await;
        }
    })
    .await
    .expect("worker registers and becomes active")
}

async fn create_delayed_workflow(
    client: &Client,
    base_url: &str,
    operator_token: &str,
    duration_ms: u64,
) -> String {
    let response = client
        .post(format!("{base_url}/v1/workflows"))
        .bearer_auth(operator_token)
        .json(&json!({
            "name": format!("process-fault-{}", Uuid::new_v4()),
            "input": {},
            "steps": [{
                "name": "delay",
                "handler_id": "test.delay",
                "input": {"duration_ms": duration_ms}
            }]
        }))
        .send()
        .await
        .expect("create test workflow");
    assert_eq!(response.status(), StatusCode::CREATED);
    let workflow = response
        .json::<Value>()
        .await
        .expect("workflow response JSON");
    workflow["id"].as_str().expect("workflow ID").to_owned()
}

async fn wait_for_workflow_status(
    client: &Client,
    base_url: &str,
    workflow_id: &str,
    expected: &str,
) {
    timeout(Duration::from_secs(30), async {
        loop {
            let response = client
                .get(format!("{base_url}/v1/workflows/{workflow_id}"))
                .send()
                .await;
            if let Ok(response) = response {
                if response.status().is_success() {
                    if let Ok(workflow) = response.json::<Value>().await {
                        if workflow["status"] == expected {
                            return;
                        }
                        assert_ne!(workflow["status"], "FAILED", "workflow failed: {workflow}");
                    }
                }
            }
            sleep(Duration::from_millis(50)).await;
        }
    })
    .await
    .expect("workflow reaches the expected state");
}

async fn wait_for_started_attempt(client: &Client, base_url: &str, workflow_id: &str) -> Value {
    timeout(Duration::from_secs(15), async {
        loop {
            if let Ok(steps) = get_steps(client, base_url, workflow_id).await {
                if let Some(step) = steps.first() {
                    if let Ok(attempts) =
                        get_attempts(client, base_url, workflow_id, &step["id"]).await
                    {
                        if let Some(attempt) = attempts
                            .iter()
                            .find(|attempt| !attempt["handler_started_at"].is_null())
                        {
                            return attempt.clone();
                        }
                    }
                }
            }
            sleep(Duration::from_millis(25)).await;
        }
    })
    .await
    .expect("a worker starts the attempt handler")
}

async fn attempts_for_workflow(client: &Client, base_url: &str, workflow_id: &str) -> Vec<Value> {
    let steps = get_steps(client, base_url, workflow_id)
        .await
        .expect("workflow step list succeeds");
    assert_eq!(steps.len(), 1);
    let mut attempts = get_attempts(client, base_url, workflow_id, &steps[0]["id"])
        .await
        .expect("attempt list succeeds");
    attempts.sort_by_key(|attempt| attempt["attempt_number"].as_i64().unwrap_or_default());
    attempts
}

async fn get_steps(client: &Client, base_url: &str, workflow_id: &str) -> Result<Vec<Value>, ()> {
    let response = client
        .get(format!("{base_url}/v1/workflows/{workflow_id}/steps"))
        .send()
        .await
        .map_err(|_| ())?;
    response.json::<Vec<Value>>().await.map_err(|_| ())
}

async fn get_attempts(
    client: &Client,
    base_url: &str,
    workflow_id: &str,
    step_id: &Value,
) -> Result<Vec<Value>, ()> {
    let response = client
        .get(format!(
            "{base_url}/v1/workflows/{workflow_id}/steps/{}/attempts?limit=10",
            step_id.as_str().ok_or(())?
        ))
        .send()
        .await
        .map_err(|_| ())?;
    response.json::<Vec<Value>>().await.map_err(|_| ())
}

async fn assert_one_step_completion(client: &Client, base_url: &str, workflow_id: &str) {
    let events = get_json(
        client,
        &format!("{base_url}/v1/workflows/{workflow_id}/events?limit=100"),
    )
    .await;
    let steps = get_steps(client, base_url, workflow_id)
        .await
        .expect("workflow step list succeeds");
    let step_id = steps[0]["id"].as_str().expect("step ID");
    let completions = events
        .as_array()
        .expect("event list is an array")
        .iter()
        .filter(|event| event["event_type"] == "step.completed" && event["step_id"] == step_id)
        .count();
    assert_eq!(completions, 1, "workflow records one completion transition");
    let results = get_json(
        client,
        &format!("{base_url}/v1/workflows/{workflow_id}/results?limit=100"),
    )
    .await;
    let persisted_results = results.as_array().expect("result list is an array");
    assert_eq!(persisted_results.len(), 1);
    assert_eq!(persisted_results[0]["status"], "COMPLETED");
    assert_eq!(persisted_results[0]["has_output"], true);
}

async fn get_json(client: &Client, url: &str) -> Value {
    client
        .get(url)
        .send()
        .await
        .expect("GET request succeeds")
        .error_for_status()
        .expect("GET response is successful")
        .json::<Value>()
        .await
        .expect("GET response is JSON")
}

async fn wait_for_proxy_count<F>(proxy: &FaultProxy, predicate: F)
where
    F: Fn(fault_proxy::FaultCounts) -> bool,
{
    timeout(Duration::from_secs(10), async {
        while !predicate(proxy.counts()) {
            sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("proxy observes the expected process request");
}

async fn result_receipt_count(database_url: &str, attempt_id: &Value) -> i64 {
    let attempt_id =
        Uuid::parse_str(attempt_id.as_str().expect("attempt ID")).expect("UUID attempt ID");
    let pool = PgPoolOptions::new()
        .max_connections(1)
        .connect(database_url)
        .await
        .expect("connect to isolated PostgreSQL schema for receipt assertion");
    let count = sqlx::query_scalar::<_, i64>(
        "SELECT count(*) FROM worker_task_result_receipts WHERE attempt_id = $1",
    )
    .bind(attempt_id)
    .fetch_one(&pool)
    .await
    .expect("read persisted result receipt count");
    pool.close().await;
    count
}

async fn terminate_sessions(database_url: &str, application_name: &str) -> i64 {
    let pool = PgPoolOptions::new()
        .max_connections(1)
        .connect(database_url)
        .await
        .expect("connect to isolated PostgreSQL database to interrupt coordinator sessions");
    let terminated = sqlx::query_scalar::<_, i64>(
        "SELECT COALESCE(sum(pg_terminate_backend(pid)::int), 0) FROM pg_stat_activity WHERE application_name = $1 AND pid <> pg_backend_pid()",
    )
    .bind(application_name)
    .fetch_one(&pool)
    .await
    .expect("terminate coordinator PostgreSQL sessions");
    pool.close().await;
    terminated
}

async fn session_count(database_url: &str, application_name: &str) -> i64 {
    let pool = PgPoolOptions::new()
        .max_connections(1)
        .connect(database_url)
        .await
        .expect("connect to isolated PostgreSQL database to inspect coordinator sessions");
    let count = sqlx::query_scalar::<_, i64>(
        "SELECT count(*) FROM pg_stat_activity WHERE application_name = $1 AND pid <> pg_backend_pid()",
    )
    .bind(application_name)
    .fetch_one(&pool)
    .await
    .expect("read coordinator PostgreSQL session count");
    pool.close().await;
    count
}
