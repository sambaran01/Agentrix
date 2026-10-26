mod support;

use std::{net::TcpListener as StdTcpListener, path::PathBuf, process::Stdio, time::Duration};

use agentrix_core::WorkerId;
use agentrix_protocol::worker::WORKER_PROTOCOL_V1;
use reqwest::{Client, StatusCode};
use serde_json::{Value, json};
use tokio::{
    process::{Child, Command},
    time::{sleep, timeout},
};
use uuid::Uuid;

const TOKEN: &str = "worker-process-test-token-with-more-than-32-bytes";

struct ChildProcess(Child);

impl Drop for ChildProcess {
    fn drop(&mut self) {
        let _ = self.0.start_kill();
    }
}

impl ChildProcess {
    async fn kill(&mut self) {
        let _ = self.0.start_kill();
        let _ = self.0.wait().await;
    }
}

#[tokio::test]
#[ignore = "real multi-process acceptance; run explicitly with an isolated PostgreSQL database"]
async fn two_workers_register_heartbeat_expire_restart_and_reconnect() {
    let database = support::TestDatabase::migrated().await;
    let database_url = database.connection_url();
    let listener = StdTcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    drop(listener);
    let coordinator_url = format!("http://{address}");
    let client = Client::builder()
        .timeout(Duration::from_secs(2))
        .no_proxy()
        .build()
        .unwrap();

    let mut coordinator = spawn_coordinator(&database_url, &address.to_string());
    wait_ready(&client, &coordinator_url).await;

    let worker_a = WorkerId::new();
    let worker_b = WorkerId::new();
    let mut worker_a_process = spawn_worker(worker_a, &coordinator_url);
    let mut worker_b_process = spawn_worker(worker_b, &coordinator_url);
    let records = wait_for_active_count(&client, &coordinator_url, 2).await;
    let old_a = records
        .iter()
        .find(|record| record["worker_id"] == worker_a.to_string())
        .expect("worker A registration is visible");
    let old_generation = old_a["registration_generation"].as_u64().unwrap();
    let old_instance = old_a["instance_id"].as_str().unwrap().to_owned();
    assert_ne!(
        old_a["capabilities"]["runtime"],
        Value::Null,
        "worker capabilities are persisted"
    );

    let unauthenticated = client
        .get(format!("{coordinator_url}/v1/workers"))
        .send()
        .await
        .unwrap();
    assert_eq!(unauthenticated.status(), StatusCode::UNAUTHORIZED);

    let incompatible = client
        .post(format!("{coordinator_url}/v1/workers/register"))
        .bearer_auth(TOKEN)
        .json(&json!({
            "protocol_version": "worker-protocol/v9",
            "worker_id": Uuid::new_v4(),
            "instance_id": Uuid::new_v4(),
            "runtime_version": "test",
            "capabilities": {"runtime":"rust","handler_ids":[],"protocol_features":[],"max_concurrency":1}
        }))
        .send()
        .await
        .unwrap();
    assert_eq!(incompatible.status(), StatusCode::BAD_REQUEST);

    worker_a_process.kill().await;
    let expired_a = wait_for_status(&client, &coordinator_url, worker_a, "EXPIRED").await;
    assert_eq!(expired_a["registration_generation"], old_generation);
    let active_b = get_worker(&client, &coordinator_url, worker_b).await;
    assert_eq!(active_b["status"], "ACTIVE");

    worker_a_process = spawn_worker(worker_a, &coordinator_url);
    let restarted_a =
        wait_for_generation(&client, &coordinator_url, worker_a, old_generation + 1).await;
    assert_eq!(restarted_a["status"], "ACTIVE");
    let stale_pulse = client
        .post(format!("{coordinator_url}/v1/workers/{worker_a}/heartbeat"))
        .bearer_auth(TOKEN)
        .json(&json!({
            "protocol_version": WORKER_PROTOCOL_V1,
            "instance_id": old_instance,
            "registration_generation": old_generation,
            "sequence": 1,
            "status": "ACTIVE"
        }))
        .send()
        .await
        .unwrap();
    assert_eq!(stale_pulse.status(), StatusCode::CONFLICT);

    coordinator.kill().await;
    drop(coordinator);
    coordinator = spawn_coordinator(&database_url, &address.to_string());
    wait_ready(&client, &coordinator_url).await;
    let after_restart = wait_for_active_count(&client, &coordinator_url, 2).await;
    assert!(
        after_restart
            .iter()
            .any(|record| record["worker_id"] == worker_a.to_string())
    );
    assert!(
        after_restart
            .iter()
            .any(|record| record["worker_id"] == worker_b.to_string())
    );

    worker_a_process.kill().await;
    worker_b_process.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

#[tokio::test]
#[ignore = "real remote-execution acceptance; run explicitly with an isolated PostgreSQL database"]
async fn independent_workers_execute_a_sequential_workflow() {
    let database = support::TestDatabase::migrated().await;
    let database_url = database.connection_url();
    let listener = StdTcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    drop(listener);
    let coordinator_url = format!("http://{address}");
    let client = Client::builder()
        .timeout(Duration::from_secs(2))
        .no_proxy()
        .build()
        .unwrap();

    let mut coordinator = spawn_remote_coordinator(&database_url, &address.to_string());
    wait_ready(&client, &coordinator_url).await;
    let worker_a = WorkerId::new();
    let worker_b = WorkerId::new();
    let mut worker_a_process = spawn_execution_worker(worker_a, &coordinator_url);
    let mut worker_b_process = spawn_execution_worker(worker_b, &coordinator_url);
    let registrations = wait_for_active_count(&client, &coordinator_url, 2).await;
    assert!(registrations.iter().any(|record| {
        record["worker_id"] == worker_a.to_string()
            && record["capabilities"]["protocol_features"]
                .as_array()
                .is_some_and(|features| {
                    features
                        .iter()
                        .any(|feature| feature == "task_execution_v1")
                })
    }));
    assert!(
        registrations
            .iter()
            .any(|record| record["worker_id"] == worker_b.to_string())
    );

    let created = client
        .post(format!("{coordinator_url}/v1/workflows"))
        .json(&json!({
            "name": "remote-three-step",
            "input": {},
            "steps": [
                {"name": "first", "handler_id": "json.identity", "input": {"ordinal": 1}},
                {"name": "second", "handler_id": "json.identity", "input": {"ordinal": 2}},
                {"name": "third", "handler_id": "json.identity", "input": {"ordinal": 3}}
            ]
        }))
        .send()
        .await
        .unwrap();
    assert_eq!(created.status(), StatusCode::CREATED);
    let workflow = created.json::<Value>().await.unwrap();
    let workflow_id = workflow["id"].as_str().unwrap();

    let completed = timeout(Duration::from_secs(20), async {
        loop {
            let response = client
                .get(format!("{coordinator_url}/v1/workflows/{workflow_id}"))
                .send()
                .await
                .unwrap();
            let state = response.json::<Value>().await.unwrap();
            if state["status"] == "COMPLETED" {
                break state;
            }
            assert_ne!(state["status"], "FAILED", "workflow failed: {state}");
            sleep(Duration::from_millis(50)).await;
        }
    })
    .await
    .expect("remote workers complete the workflow");
    assert_eq!(completed["status"], "COMPLETED");

    let steps = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{workflow_id}/steps"
        ))
        .send()
        .await
        .unwrap()
        .json::<Vec<Value>>()
        .await
        .unwrap();
    assert_eq!(steps.len(), 3);
    assert!(steps.iter().all(|step| step["status"] == "COMPLETED"));
    for (index, step) in steps.iter().enumerate() {
        assert_eq!(step["ordinal"], index as i32);
    }

    let results = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{workflow_id}/results"
        ))
        .send()
        .await
        .unwrap()
        .json::<Vec<Value>>()
        .await
        .unwrap();
    assert_eq!(
        results
            .iter()
            .map(|result| result["output"]["ordinal"].as_i64().unwrap())
            .collect::<Vec<_>>(),
        [1, 2, 3]
    );

    for step in &steps {
        let attempts = client
            .get(format!(
                "{coordinator_url}/v1/workflows/{workflow_id}/steps/{}/attempts?limit=10",
                step["id"].as_str().unwrap()
            ))
            .send()
            .await
            .unwrap()
            .json::<Vec<Value>>()
            .await
            .unwrap();
        assert_eq!(attempts.len(), 1);
        assert_eq!(attempts[0]["status"], "SUCCEEDED");
        assert!(
            attempts[0]["worker_id"] == worker_a.to_string()
                || attempts[0]["worker_id"] == worker_b.to_string()
        );
    }

    let events = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{workflow_id}/events?limit=100"
        ))
        .send()
        .await
        .unwrap()
        .json::<Vec<Value>>()
        .await
        .unwrap();
    let completed_steps = events
        .iter()
        .filter(|event| event["event_type"] == "step.completed")
        .map(|event| event["step_id"].as_str().unwrap())
        .collect::<Vec<_>>();
    assert_eq!(completed_steps.len(), 3);
    assert_eq!(
        completed_steps,
        steps
            .iter()
            .map(|step| step["id"].as_str().unwrap())
            .collect::<Vec<_>>()
    );

    let delayed_workflows = [
        create_delayed_remote_workflow(&client, &coordinator_url, "remote-delayed-a", 1800).await,
        create_delayed_remote_workflow(&client, &coordinator_url, "remote-delayed-b", 1800).await,
    ];
    for delayed_id in &delayed_workflows {
        wait_for_workflow_status(&client, &coordinator_url, delayed_id, "COMPLETED").await;
    }
    let mut executing_workers = Vec::new();
    for delayed_id in &delayed_workflows {
        let delayed_steps = client
            .get(format!("{coordinator_url}/v1/workflows/{delayed_id}/steps"))
            .send()
            .await
            .unwrap()
            .json::<Vec<Value>>()
            .await
            .unwrap();
        let delayed_attempts = client
            .get(format!(
                "{coordinator_url}/v1/workflows/{delayed_id}/steps/{}/attempts?limit=10",
                delayed_steps[0]["id"].as_str().unwrap()
            ))
            .send()
            .await
            .unwrap()
            .json::<Vec<Value>>()
            .await
            .unwrap();
        assert_eq!(delayed_attempts.len(), 1);
        executing_workers.push(
            delayed_attempts[0]["worker_id"]
                .as_str()
                .unwrap()
                .to_owned(),
        );
    }
    assert_ne!(executing_workers[0], executing_workers[1]);

    let slow_workflow =
        create_delayed_remote_workflow(&client, &coordinator_url, "remote-slow-worker", 5_000)
            .await;
    let slow_attempt = wait_for_started_attempt(&client, &coordinator_url, &slow_workflow).await;
    let slow_worker_id = slow_attempt["worker_id"].as_str().unwrap();

    let fast_workflow =
        create_identity_remote_workflow(&client, &coordinator_url, "remote-fast-on-free-worker")
            .await;
    wait_for_workflow_status(&client, &coordinator_url, &fast_workflow, "COMPLETED").await;

    let slow_state = client
        .get(format!("{coordinator_url}/v1/workflows/{slow_workflow}"))
        .send()
        .await
        .unwrap()
        .json::<Value>()
        .await
        .unwrap();
    assert_eq!(slow_state["status"], "RUNNING");

    let fast_steps = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{fast_workflow}/steps"
        ))
        .send()
        .await
        .unwrap()
        .json::<Vec<Value>>()
        .await
        .unwrap();
    let fast_attempts = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{fast_workflow}/steps/{}/attempts?limit=10",
            fast_steps[0]["id"].as_str().unwrap()
        ))
        .send()
        .await
        .unwrap()
        .json::<Vec<Value>>()
        .await
        .unwrap();
    assert_eq!(fast_attempts.len(), 1);
    assert_ne!(
        fast_attempts[0]["worker_id"].as_str().unwrap(),
        slow_worker_id
    );

    let crash_workflow =
        create_delayed_remote_workflow(&client, &coordinator_url, "remote-worker-crash", 8_000)
            .await;
    let first_attempt = wait_for_started_attempt(&client, &coordinator_url, &crash_workflow).await;
    let crashed_worker = first_attempt["worker_id"].as_str().unwrap();
    if crashed_worker == worker_a.to_string() {
        worker_a_process.kill().await;
    } else {
        assert_eq!(crashed_worker, worker_b.to_string());
        worker_b_process.kill().await;
    }
    wait_for_workflow_status(&client, &coordinator_url, &crash_workflow, "COMPLETED").await;
    let crash_steps = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{crash_workflow}/steps"
        ))
        .send()
        .await
        .unwrap()
        .json::<Vec<Value>>()
        .await
        .unwrap();
    let recovered_attempts = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{crash_workflow}/steps/{}/attempts?limit=10",
            crash_steps[0]["id"].as_str().unwrap()
        ))
        .send()
        .await
        .unwrap()
        .json::<Vec<Value>>()
        .await
        .unwrap();
    assert_eq!(recovered_attempts.len(), 2);
    assert_eq!(recovered_attempts[0]["status"], "ABANDONED");
    assert_eq!(recovered_attempts[1]["status"], "SUCCEEDED");
    assert!(
        recovered_attempts[1]["fencing_token"].as_i64().unwrap()
            > recovered_attempts[0]["fencing_token"].as_i64().unwrap()
    );
    assert_ne!(
        recovered_attempts[0]["worker_id"],
        recovered_attempts[1]["worker_id"]
    );

    coordinator.kill().await;
    drop(coordinator);
    coordinator = spawn_remote_coordinator(&database_url, &address.to_string());
    wait_ready(&client, &coordinator_url).await;
    let after_restart =
        create_identity_remote_workflow(&client, &coordinator_url, "remote-after-restart").await;
    wait_for_workflow_status(&client, &coordinator_url, &after_restart, "COMPLETED").await;

    let cancelled_workflow =
        create_delayed_remote_workflow(&client, &coordinator_url, "remote-cancel-active", 20_000)
            .await;
    let _ = wait_for_started_attempt(&client, &coordinator_url, &cancelled_workflow).await;
    let cancellation = client
        .post(format!(
            "{coordinator_url}/v1/workflows/{cancelled_workflow}/cancel"
        ))
        .send()
        .await
        .unwrap();
    assert_eq!(cancellation.status(), StatusCode::OK);
    wait_for_workflow_status(&client, &coordinator_url, &cancelled_workflow, "CANCELLED").await;
    let cancelled_steps = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{cancelled_workflow}/steps"
        ))
        .send()
        .await
        .unwrap()
        .json::<Vec<Value>>()
        .await
        .unwrap();
    assert_eq!(cancelled_steps[0]["status"], "CANCELLED");
    let cancelled_events = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{cancelled_workflow}/events?limit=100"
        ))
        .send()
        .await
        .unwrap()
        .json::<Vec<Value>>()
        .await
        .unwrap();
    assert!(
        !cancelled_events
            .iter()
            .any(|event| event["event_type"] == "step.completed")
    );

    worker_a_process.kill().await;
    worker_b_process.kill().await;
    coordinator.kill().await;
    drop(coordinator);
    database.cleanup().await;
}

fn spawn_coordinator(database_url: &str, address: &str) -> ChildProcess {
    let child = Command::new(env!("CARGO_BIN_EXE_agentrix-coordinator"))
        .env("AGENTRIX_HTTP_ADDR", address)
        .env("AGENTRIX_PERSISTENCE_MODE", "postgres")
        .env("AGENTRIX_DATABASE_URL", database_url)
        .env("AGENTRIX_WORKER_CONTROL_PLANE", "enabled")
        .env("AGENTRIX_WORKER_AUTH_TOKEN", TOKEN)
        .env("AGENTRIX_WORKER_HEARTBEAT_SECS", "1")
        .env("AGENTRIX_WORKER_LEASE_SECS", "4")
        .env("AGENTRIX_WORKER_EXPIRATION_SCAN_SECS", "1")
        .env("AGENTRIX_DATABASE_MIGRATION_MODE", "apply")
        .env("RUST_LOG", "error")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn coordinator OS process");
    ChildProcess(child)
}

fn spawn_remote_coordinator(database_url: &str, address: &str) -> ChildProcess {
    let child = Command::new(env!("CARGO_BIN_EXE_agentrix-coordinator"))
        .env("AGENTRIX_HTTP_ADDR", address)
        .env("AGENTRIX_PERSISTENCE_MODE", "postgres")
        .env("AGENTRIX_DATABASE_URL", database_url)
        .env("AGENTRIX_EXECUTION_MODE", "remote")
        .env("AGENTRIX_WORKER_CONTROL_PLANE", "enabled")
        .env("AGENTRIX_WORKER_AUTH_TOKEN", TOKEN)
        .env("AGENTRIX_WORKER_HEARTBEAT_SECS", "1")
        .env("AGENTRIX_WORKER_LEASE_SECS", "4")
        .env("AGENTRIX_WORKER_EXPIRATION_SCAN_SECS", "1")
        .env("AGENTRIX_DATABASE_MIGRATION_MODE", "apply")
        .env("AGENTRIX_WORKFLOW_LEASE_SECS", "4")
        .env("AGENTRIX_WORKFLOW_HEARTBEAT_SECS", "1")
        .env("RUST_LOG", "error")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn remote coordinator OS process");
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
        .env("AGENTRIX_WORKER_HANDLER_IDS", "json.identity")
        .env("AGENTRIX_WORKER_MAX_CONCURRENCY", "2")
        .env("RUST_LOG", "error")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn independent worker OS process");
    ChildProcess(child)
}

fn spawn_execution_worker(worker_id: WorkerId, coordinator_url: &str) -> ChildProcess {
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
        .env("RUST_LOG", "error")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn independent remote execution worker OS process");
    ChildProcess(child)
}

async fn create_delayed_remote_workflow(
    client: &Client,
    base_url: &str,
    name: &str,
    duration_ms: u64,
) -> String {
    let response = client
        .post(format!("{base_url}/v1/workflows"))
        .json(&json!({
            "name": name,
            "input": {},
            "steps": [{
                "name": "delay",
                "handler_id": "test.delay",
                "input": {"duration_ms": duration_ms}
            }]
        }))
        .send()
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::CREATED);
    response.json::<Value>().await.unwrap()["id"]
        .as_str()
        .unwrap()
        .to_owned()
}

async fn create_identity_remote_workflow(client: &Client, base_url: &str, name: &str) -> String {
    let response = client
        .post(format!("{base_url}/v1/workflows"))
        .json(&json!({
            "name": name,
            "input": {},
            "steps": [{"name": "identity", "handler_id": "json.identity", "input": {"value": 42}}]
        }))
        .send()
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::CREATED);
    response.json::<Value>().await.unwrap()["id"]
        .as_str()
        .unwrap()
        .to_owned()
}

async fn wait_for_started_attempt(client: &Client, base_url: &str, workflow_id: &str) -> Value {
    timeout(Duration::from_secs(10), async {
        loop {
            let steps = client
                .get(format!("{base_url}/v1/workflows/{workflow_id}/steps"))
                .send()
                .await
                .unwrap()
                .json::<Vec<Value>>()
                .await
                .unwrap();
            if let Some(step) = steps.first() {
                let attempts = client
                    .get(format!(
                        "{base_url}/v1/workflows/{workflow_id}/steps/{}/attempts?limit=10",
                        step["id"].as_str().unwrap()
                    ))
                    .send()
                    .await
                    .unwrap()
                    .json::<Vec<Value>>()
                    .await
                    .unwrap();
                if let Some(attempt) = attempts
                    .iter()
                    .find(|attempt| !attempt["handler_started_at"].is_null())
                {
                    return attempt.clone();
                }
            }
            sleep(Duration::from_millis(25)).await;
        }
    })
    .await
    .expect("a remote worker starts the handler")
}

async fn wait_for_workflow_status(
    client: &Client,
    base_url: &str,
    workflow_id: &str,
    expected: &str,
) {
    timeout(Duration::from_secs(20), async {
        loop {
            let response = client
                .get(format!("{base_url}/v1/workflows/{workflow_id}"))
                .send()
                .await
                .unwrap();
            let workflow = response.json::<Value>().await.unwrap();
            if workflow["status"] == expected {
                return;
            }
            assert_ne!(workflow["status"], "FAILED", "workflow failed: {workflow}");
            sleep(Duration::from_millis(50)).await;
        }
    })
    .await
    .expect("remote workflow reaches expected state");
}

fn worker_binary_path() -> PathBuf {
    if let Some(configured) = std::env::var_os("AGENTRIX_WORKER_BINARY") {
        return PathBuf::from(configured);
    }
    let current = std::env::current_exe().unwrap();
    let debug_dir = current.parent().unwrap().parent().unwrap();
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

async fn list_workers(client: &Client, base_url: &str) -> Vec<Value> {
    client
        .get(format!("{base_url}/v1/workers?limit=100&offset=0"))
        .bearer_auth(TOKEN)
        .send()
        .await
        .expect("worker listing request")
        .error_for_status()
        .expect("worker listing succeeds")
        .json::<Value>()
        .await
        .expect("worker listing is JSON")["items"]
        .as_array()
        .unwrap()
        .clone()
}

async fn get_worker(client: &Client, base_url: &str, worker_id: WorkerId) -> Value {
    client
        .get(format!("{base_url}/v1/workers/{worker_id}"))
        .bearer_auth(TOKEN)
        .send()
        .await
        .expect("worker inspection request")
        .error_for_status()
        .expect("worker inspection succeeds")
        .json()
        .await
        .expect("worker response is JSON")
}

async fn wait_for_active_count(client: &Client, base_url: &str, count: usize) -> Vec<Value> {
    timeout(Duration::from_secs(15), async {
        loop {
            let workers = list_workers(client, base_url).await;
            if workers
                .iter()
                .filter(|worker| {
                    worker["status"] == "ACTIVE" && worker["available"].as_bool() == Some(true)
                })
                .count()
                >= count
            {
                return workers;
            }
            sleep(Duration::from_millis(100)).await;
        }
    })
    .await
    .expect("requested workers become active")
}

async fn wait_for_status(
    client: &Client,
    base_url: &str,
    worker_id: WorkerId,
    expected: &str,
) -> Value {
    timeout(Duration::from_secs(15), async {
        loop {
            let record = get_worker(client, base_url, worker_id).await;
            if record["status"] == expected {
                return record;
            }
            sleep(Duration::from_millis(100)).await;
        }
    })
    .await
    .expect("worker reaches requested lifecycle status")
}

async fn wait_for_generation(
    client: &Client,
    base_url: &str,
    worker_id: WorkerId,
    generation: u64,
) -> Value {
    timeout(Duration::from_secs(15), async {
        loop {
            let record = get_worker(client, base_url, worker_id).await;
            if record["registration_generation"] == generation && record["status"] == "ACTIVE" {
                return record;
            }
            sleep(Duration::from_millis(100)).await;
        }
    })
    .await
    .expect("worker registers a fresh generation and becomes active")
}
