mod support;

use std::{
    collections::VecDeque,
    net::{SocketAddr, TcpListener as StdTcpListener},
    path::PathBuf,
    process::Stdio,
    sync::{Arc, Mutex},
    time::Duration,
};

use agentrix_core::WorkerId;
use chrono::{DateTime, Utc};
use redis::streams::StreamRangeReply;
use reqwest::{Client, StatusCode, Url};
use serde_json::{Value, json};
use sqlx::{PgPool, postgres::PgPoolOptions};
use tokio::{
    io::{AsyncBufReadExt, AsyncRead, BufReader},
    process::{Child, Command},
    time::{sleep, timeout},
};
use uuid::Uuid;

const TOKEN: &str = "redis-lifecycle-test-token-with-more-than-32-bytes";
const STREAM: &str = "agentrix:work:wake:v1";
const PROCESS_TIMEOUT: Duration = Duration::from_secs(10);
const WORKFLOW_TIMEOUT: Duration = Duration::from_secs(30);

type CapturedLines = Arc<Mutex<VecDeque<String>>>;

struct ChildProcess {
    child: Child,
    logs: CapturedLines,
}

impl Drop for ChildProcess {
    fn drop(&mut self) {
        let _ = self.child.start_kill();
    }
}

impl ChildProcess {
    fn capture(mut child: Child, secrets: &[String]) -> Self {
        let logs = Arc::new(Mutex::new(VecDeque::new()));
        if let Some(stdout) = child.stdout.take() {
            capture_process_output(stdout, logs.clone(), secrets.to_vec());
        }
        if let Some(stderr) = child.stderr.take() {
            capture_process_output(stderr, logs.clone(), secrets.to_vec());
        }
        Self { child, logs }
    }

    fn logs(&self) -> Vec<String> {
        self.logs
            .lock()
            .expect("child output capture mutex is not poisoned")
            .iter()
            .cloned()
            .collect()
    }

    async fn kill(&mut self) {
        let _ = self.child.start_kill();
        let _ = timeout(PROCESS_TIMEOUT, self.child.wait()).await;
    }
}

fn capture_process_output<R>(reader: R, captured: CapturedLines, secrets: Vec<String>)
where
    R: AsyncRead + Unpin + Send + 'static,
{
    tokio::spawn(async move {
        let mut lines = BufReader::new(reader).lines();
        while let Ok(Some(line)) = lines.next_line().await {
            let sanitized = sanitize(&line, &secrets);
            let mut captured = captured
                .lock()
                .expect("child output capture mutex is not poisoned");
            if captured.len() == 256 {
                captured.pop_front();
            }
            captured.push_back(sanitized);
        }
    });
}

fn sanitize(value: &str, secrets: &[String]) -> String {
    secrets
        .iter()
        .filter(|secret| !secret.is_empty())
        .fold(value.to_owned(), |sanitized, secret| {
            sanitized.replace(secret, "[REDACTED]")
        })
}

async fn wait_worker_log(process: &ChildProcess, needles: &[&str], duration: Duration) -> String {
    timeout(duration, async {
        loop {
            if let Some(line) = process
                .logs()
                .into_iter()
                .find(|line| needles.iter().all(|needle| line.contains(needle)))
            {
                return line;
            }
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .unwrap_or_else(|_| {
        let recent_logs = process
            .logs()
            .into_iter()
            .rev()
            .take(40)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .collect::<Vec<_>>()
            .join("\n");
        panic!("worker log did not contain {needles:?}; recent sanitized output:\n{recent_logs}")
    })
}

fn latest_worker_readiness_sequence(process: &ChildProcess) -> Option<u64> {
    process.logs().into_iter().rev().find_map(|line| {
        line.contains("worker.redis_hint_consumer_ready")
            .then(|| field_value(&line, "readiness_sequence"))
            .flatten()
            .and_then(|value| value.parse().ok())
    })
}

async fn wait_worker_readiness_after(
    process: &ChildProcess,
    previous_sequence: u64,
    duration: Duration,
) -> u64 {
    timeout(duration, async {
        loop {
            if let Some(sequence) = latest_worker_readiness_sequence(process)
                && sequence > previous_sequence
            {
                return sequence;
            }
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .unwrap_or_else(|_| {
        let recent_logs = process
            .logs()
            .into_iter()
            .rev()
            .take(256)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .collect::<Vec<_>>()
            .join("\n");
        panic!(
            "Redis consumer performs a healthy read after restart within a bounded interval; recent sanitized output:\n{recent_logs}"
        )
    })
}

#[tokio::test]
#[ignore = "requires the M6 wrapper-owned disposable PostgreSQL/Redis services; run serially"]
async fn redis_outage_restart_and_process_restarts_preserve_postgres_execution() {
    let redis_url = std::env::var("AGENTRIX_REDIS_URL")
        .expect("M6 wrapper must set AGENTRIX_REDIS_URL to disposable loopback Redis");
    let redis_address = plain_loopback_redis_address(&redis_url);
    let container = TestOwnedRedis::from_environment().await;

    let database = support::TestDatabase::migrated().await;
    let operator_token = database.provision_test_operator().await;
    let database_url = database.connection_url();
    let database_pool = PgPoolOptions::new()
        .max_connections(2)
        .connect(&database_url)
        .await
        .expect("connect to this test's isolated PostgreSQL schema");
    let address = reserve_address();
    let base_url = format!("http://{address}");
    let client = http_client();
    let secrets = vec![
        TOKEN.to_owned(),
        operator_token.clone(),
        database_url.clone(),
        redis_url.clone(),
    ];

    let mut coordinator = spawn_coordinator(&database_url, address, &redis_url, &secrets);
    wait_ready(&client, &base_url).await;
    let worker_id = WorkerId::new();
    let mut worker = spawn_worker(worker_id, &base_url, &redis_url, &secrets);
    wait_worker(&client, &base_url, worker_id, None).await;
    wait_worker_log(
        &worker,
        &["worker.task_claim_no_work"],
        Duration::from_secs(15),
    )
    .await;

    // A worker warning proves the live Redis consumer detected the outage before
    // the workflow is submitted. The persisted claim timestamp below proves the
    // remaining polling path acquired work while the container was stopped.
    container.stop().await;
    assert_redis_unreachable(redis_address).await;
    wait_worker_log(
        &worker,
        &["Redis wake hints unavailable"],
        Duration::from_secs(8),
    )
    .await;
    let redis_down_at = database_now(&database_pool).await;
    let fallback_workflow = create_identity_workflow(&client, &base_url, &operator_token).await;
    let fallback_attempt_started_at =
        wait_attempt_started_at(&database_pool, &fallback_workflow, Duration::from_secs(20)).await;
    assert!(
        fallback_attempt_started_at >= redis_down_at,
        "PostgreSQL attempt started before Redis was confirmed down: attempt={fallback_attempt_started_at}, outage={redis_down_at}"
    );
    wait_completed(&client, &base_url, &fallback_workflow).await;
    assert_single_authoritative_completion(&client, &base_url, &fallback_workflow, worker_id).await;

    let restart_boundary = database_now(&database_pool).await;
    assert!(
        fallback_attempt_started_at < restart_boundary,
        "polling fallback attempt must start before Redis restart: attempt={fallback_attempt_started_at}, restart={restart_boundary}"
    );
    container.start().await;
    assert_redis_reachable(&redis_url).await;
    let previous_readiness_sequence = latest_worker_readiness_sequence(&worker).unwrap_or(0);
    wait_worker_readiness_after(
        &worker,
        previous_readiness_sequence,
        Duration::from_secs(10),
    )
    .await;
    let previous_stream_id = latest_stream_id(&redis_url).await;
    let hinted_workflow = create_identity_workflow(&client, &base_url, &operator_token).await;
    let stream_id = wait_new_stream_id(&redis_url, previous_stream_id.as_deref()).await;
    let consumed = wait_worker_log(
        &worker,
        &[
            "worker.redis_hint_consumed",
            &format!("stream_id={stream_id}"),
        ],
        Duration::from_secs(10),
    )
    .await;
    let sequence = field_value(&consumed, "hint_sequence")
        .expect("consumed Redis stream ID has a hint sequence");
    let claim_assignment = wait_worker_log(
        &worker,
        &[
            "worker.redis_hint_claim_assigned",
            &format!("hint_sequence={sequence}"),
            &format!("workflow_id={hinted_workflow}"),
        ],
        Duration::from_secs(10),
    )
    .await;
    let claimed_attempt_id =
        field_value(&claim_assignment, "attempt_id").expect("claim event has attempt ID");
    wait_completed(&client, &base_url, &hinted_workflow).await;
    let hinted_attempt =
        assert_single_authoritative_completion(&client, &base_url, &hinted_workflow, worker_id)
            .await;
    assert_eq!(
        claimed_attempt_id,
        hinted_attempt.to_string(),
        "the correlated authenticated PostgreSQL claim must own the persisted attempt"
    );
    assert_attempt_started_after(&database_pool, &hinted_attempt, restart_boundary).await;

    // Coordinator restart must not require restarting the still-live worker.
    let generation_before_coordinator_restart =
        worker_generation(&client, &base_url, worker_id).await;
    coordinator.kill().await;
    let mut coordinator = spawn_coordinator(&database_url, address, &redis_url, &secrets);
    wait_ready(&client, &base_url).await;
    let after_coordinator_restart =
        create_identity_workflow(&client, &base_url, &operator_token).await;
    wait_completed(&client, &base_url, &after_coordinator_restart).await;
    assert_single_authoritative_completion(
        &client,
        &base_url,
        &after_coordinator_restart,
        worker_id,
    )
    .await;
    assert_eq!(
        worker_generation(&client, &base_url, worker_id).await,
        generation_before_coordinator_restart,
        "coordinator restart preserves the live worker registration generation"
    );

    // A real worker process restart must re-register with a newer generation and
    // execute work through the normal authenticated PostgreSQL claim path.
    let generation_before_worker_restart = worker_generation(&client, &base_url, worker_id).await;
    worker.kill().await;
    let mut worker = spawn_worker(worker_id, &base_url, &redis_url, &secrets);
    wait_worker(
        &client,
        &base_url,
        worker_id,
        Some(generation_before_worker_restart),
    )
    .await;
    let after_worker_restart = create_identity_workflow(&client, &base_url, &operator_token).await;
    wait_completed(&client, &base_url, &after_worker_restart).await;
    assert_single_authoritative_completion(&client, &base_url, &after_worker_restart, worker_id)
        .await;

    worker.kill().await;
    coordinator.kill().await;
    database_pool.close().await;
    database.cleanup().await;
}

struct TestOwnedRedis {
    name: String,
    label_value: String,
}

impl TestOwnedRedis {
    async fn from_environment() -> Self {
        let name = std::env::var("AGENTRIX_M62_REDIS_CONTAINER")
            .expect("M6 wrapper must set AGENTRIX_M62_REDIS_CONTAINER");
        let run_id = name
            .strip_prefix("agentrix-m62-redis-")
            .expect("refusing to control a non-M6 Redis container");
        assert_eq!(run_id.len(), 32, "M6 container name has a unique run ID");
        assert!(
            run_id.bytes().all(|byte| byte.is_ascii_hexdigit()),
            "M6 container run ID must be hexadecimal"
        );

        let metadata =
            docker_output(&["inspect", "--format", "{{json .Config.Labels}}", &name]).await;
        let labels: Value = serde_json::from_str(metadata.trim())
            .expect("docker inspect returns container labels as JSON");
        let label_value = labels["com.agentrix.m62-run"]
            .as_str()
            .expect("Redis container has the M6 ownership label")
            .to_owned();
        assert_eq!(
            label_value, run_id,
            "refusing to control a container whose M6 label does not match its unique name"
        );
        let actual_name = docker_output(&["inspect", "--format", "{{.Name}}", &name]).await;
        assert_eq!(
            actual_name.trim(),
            format!("/{name}"),
            "Docker resolved the exact wrapper-owned container name"
        );
        let running = docker_output(&["inspect", "--format", "{{.State.Running}}", &name]).await;
        assert_eq!(running.trim(), "true", "wrapper-owned Redis starts running");
        Self { name, label_value }
    }

    async fn stop(&self) {
        self.verify_ownership().await;
        docker_output(&["stop", "--time", "5", &self.name]).await;
        let running =
            docker_output(&["inspect", "--format", "{{.State.Running}}", &self.name]).await;
        assert_eq!(running.trim(), "false", "Redis container has stopped");
    }

    async fn start(&self) {
        self.verify_ownership().await;
        docker_output(&["start", &self.name]).await;
        let running =
            docker_output(&["inspect", "--format", "{{.State.Running}}", &self.name]).await;
        assert_eq!(running.trim(), "true", "Redis container has restarted");
    }

    async fn verify_ownership(&self) {
        let metadata =
            docker_output(&["inspect", "--format", "{{json .Config.Labels}}", &self.name]).await;
        let labels: Value = serde_json::from_str(metadata.trim())
            .expect("docker inspect returns container labels as JSON");
        assert_eq!(
            labels["com.agentrix.m62-run"].as_str(),
            Some(self.label_value.as_str()),
            "refusing to control a container whose M6 ownership label changed"
        );
        let actual_name = docker_output(&["inspect", "--format", "{{.Name}}", &self.name]).await;
        assert_eq!(actual_name.trim(), format!("/{}", self.name));
    }
}

async fn docker_output(arguments: &[&str]) -> String {
    let mut command = Command::new("docker");
    command
        .args(arguments)
        .kill_on_drop(true)
        .stdin(Stdio::null());
    let output = timeout(PROCESS_TIMEOUT, command.output())
        .await
        .expect("Docker command completes within its bounded timeout")
        .expect("Docker CLI starts");
    assert!(
        output.status.success(),
        "Docker command {:?} failed with status {}; stderr: {}",
        arguments,
        output.status,
        String::from_utf8_lossy(&output.stderr)
    );
    String::from_utf8(output.stdout).expect("Docker metadata is UTF-8")
}

fn plain_loopback_redis_address(redis_url: &str) -> SocketAddr {
    let url = Url::parse(redis_url).expect("AGENTRIX_REDIS_URL is a valid URL");
    assert_eq!(url.scheme(), "redis", "test requires plain loopback Redis");
    assert!(url.username().is_empty(), "test Redis has no username");
    assert!(url.password().is_none(), "test Redis has no password");
    let host = url.host_str().expect("Redis host");
    assert!(
        host == "127.0.0.1" || host == "localhost" || host == "[::1]",
        "test Redis must bind loopback"
    );
    let port = url.port().unwrap_or(6379);
    format!("{host}:{port}").parse().unwrap_or_else(|_| {
        format!("127.0.0.1:{port}")
            .parse()
            .expect("loopback Redis address")
    })
}

async fn assert_redis_unreachable(address: SocketAddr) {
    let redis_url = format!("redis://{address}/");
    let result = timeout(Duration::from_secs(2), async {
        let client = redis::Client::open(redis_url).expect("test Redis URL is valid");
        let mut connection = client.get_multiplexed_async_connection().await?;
        redis::cmd("PING")
            .query_async::<String>(&mut connection)
            .await
    })
    .await;
    assert!(
        !matches!(result, Ok(Ok(response)) if response == "PONG"),
        "Redis must not answer PING while its container is stopped"
    );
}

async fn assert_redis_reachable(redis_url: &str) {
    let client = redis::Client::open(redis_url).expect("test Redis URL is valid");
    let deadline = tokio::time::Instant::now() + Duration::from_secs(20);
    loop {
        let response = timeout(Duration::from_secs(2), async {
            let mut connection = client.get_multiplexed_async_connection().await?;
            redis::cmd("PING")
                .query_async::<String>(&mut connection)
                .await
        })
        .await;
        if response.is_ok_and(|reply| reply.is_ok_and(|value| value == "PONG")) {
            return;
        }
        assert!(
            tokio::time::Instant::now() < deadline,
            "Redis PING did not recover within 20 seconds"
        );
        sleep(Duration::from_millis(200)).await;
    }
}

fn reserve_address() -> SocketAddr {
    let listener = StdTcpListener::bind("127.0.0.1:0").expect("reserve loopback address");
    let address = listener.local_addr().expect("read loopback address");
    drop(listener);
    address
}

fn http_client() -> Client {
    Client::builder()
        .timeout(Duration::from_secs(3))
        .no_proxy()
        .build()
        .expect("HTTP client")
}

fn spawn_coordinator(
    database_url: &str,
    address: SocketAddr,
    redis_url: &str,
    secrets: &[String],
) -> ChildProcess {
    let child = Command::new(env!("CARGO_BIN_EXE_agentrix-coordinator"))
        .env("AGENTRIX_HTTP_ADDR", address.to_string())
        .env("AGENTRIX_PERSISTENCE_MODE", "postgres")
        .env("AGENTRIX_DATABASE_URL", database_url)
        .env("AGENTRIX_DATABASE_POOL_SIZE", "2")
        .env("AGENTRIX_WORKER_CONTROL_PLANE", "enabled")
        .env("AGENTRIX_WORKER_AUTH_TOKEN", TOKEN)
        .env("AGENTRIX_WORKER_HEARTBEAT_SECS", "1")
        .env("AGENTRIX_WORKER_LEASE_SECS", "6")
        .env("AGENTRIX_WORKER_EXPIRATION_SCAN_SECS", "1")
        .env("AGENTRIX_DATABASE_MIGRATION_MODE", "apply")
        .env("AGENTRIX_EXECUTION_MODE", "remote")
        .env("AGENTRIX_WORKER_POLL_INTERVAL_MS", "5000")
        .env("AGENTRIX_REDIS_URL", redis_url)
        .env("RUST_LOG", "info")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true)
        .spawn()
        .expect("spawn coordinator OS process");
    ChildProcess::capture(child, secrets)
}

fn spawn_worker(
    worker_id: WorkerId,
    coordinator_url: &str,
    redis_url: &str,
    secrets: &[String],
) -> ChildProcess {
    let child = Command::new(worker_binary_path())
        .env("AGENTRIX_WORKER_ID", worker_id.to_string())
        .env("AGENTRIX_COORDINATOR_URL", coordinator_url)
        .env("AGENTRIX_WORKER_AUTH_TOKEN", TOKEN)
        .env("AGENTRIX_WORKER_HANDLER_IDS", "json.identity")
        .env("AGENTRIX_WORKER_EXECUTION_ENABLED", "true")
        .env("AGENTRIX_WORKER_MAX_CONCURRENCY", "1")
        .env("AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS", "1")
        .env("AGENTRIX_WORKER_RETRY_BASE_MS", "100")
        .env("AGENTRIX_WORKER_RETRY_MAX_MS", "250")
        .env("AGENTRIX_REDIS_URL", redis_url)
        .env("RUST_LOG", "debug")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true)
        .spawn()
        .expect("spawn independent Rust worker OS process");
    ChildProcess::capture(child, secrets)
}

fn worker_binary_path() -> PathBuf {
    if let Some(configured) = std::env::var_os("AGENTRIX_WORKER_BINARY") {
        return PathBuf::from(configured);
    }
    let current = std::env::current_exe().expect("test executable path");
    current
        .parent()
        .expect("test deps directory")
        .parent()
        .expect("target debug directory")
        .join(format!("agentrix-worker{}", std::env::consts::EXE_SUFFIX))
}

async fn wait_ready(client: &Client, base_url: &str) {
    timeout(Duration::from_secs(20), async {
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

async fn wait_worker(
    client: &Client,
    base_url: &str,
    worker_id: WorkerId,
    generation_greater_than: Option<u64>,
) -> u64 {
    timeout(Duration::from_secs(20), async {
        loop {
            if let Ok(response) = client
                .get(format!("{base_url}/v1/workers/{worker_id}"))
                .bearer_auth(TOKEN)
                .send()
                .await
                && response.status().is_success()
            {
                let worker = response.json::<Value>().await.expect("worker JSON");
                let generation = worker["registration_generation"]
                    .as_u64()
                    .expect("worker registration generation");
                if worker["status"] == "ACTIVE"
                    && generation_greater_than.is_none_or(|previous| generation > previous)
                {
                    return generation;
                }
            }
            sleep(Duration::from_millis(50)).await;
        }
    })
    .await
    .expect("worker registers with the expected generation")
}

async fn worker_generation(client: &Client, base_url: &str, worker_id: WorkerId) -> u64 {
    let response = client
        .get(format!("{base_url}/v1/workers/{worker_id}"))
        .bearer_auth(TOKEN)
        .send()
        .await
        .expect("inspect worker registration");
    assert_eq!(response.status(), StatusCode::OK);
    response.json::<Value>().await.expect("worker JSON")["registration_generation"]
        .as_u64()
        .expect("registration generation")
}

async fn create_identity_workflow(client: &Client, base_url: &str, operator_token: &str) -> String {
    let response = client
        .post(format!("{base_url}/v1/workflows"))
        .bearer_auth(operator_token)
        .json(&json!({
            "name": format!("redis-lifecycle-{}", Uuid::new_v4()),
            "input": {},
            "steps": [{"name":"identity", "handler_id":"json.identity", "input":{"value":1}}]
        }))
        .send()
        .await
        .expect("create workflow");
    assert_eq!(response.status(), StatusCode::CREATED);
    response.json::<Value>().await.expect("workflow JSON")["id"]
        .as_str()
        .expect("workflow ID")
        .to_owned()
}

async fn wait_completed(client: &Client, base_url: &str, workflow_id: &str) {
    timeout(WORKFLOW_TIMEOUT, async {
        loop {
            if let Ok(response) = client
                .get(format!("{base_url}/v1/workflows/{workflow_id}"))
                .send()
                .await
                && response.status().is_success()
            {
                let workflow = response.json::<Value>().await.expect("workflow JSON");
                if workflow["status"] == "COMPLETED" {
                    return;
                }
                assert_ne!(workflow["status"], "FAILED", "workflow failed: {workflow}");
            }
            sleep(Duration::from_millis(50)).await;
        }
    })
    .await
    .expect("workflow completes");
}

async fn assert_single_authoritative_completion(
    client: &Client,
    base_url: &str,
    workflow_id: &str,
    worker_id: WorkerId,
) -> String {
    let workflow = client
        .get(format!("{base_url}/v1/workflows/{workflow_id}"))
        .send()
        .await
        .expect("fetch workflow")
        .json::<Value>()
        .await
        .expect("workflow JSON");
    assert_eq!(workflow["status"], "COMPLETED");
    let steps = client
        .get(format!("{base_url}/v1/workflows/{workflow_id}/steps"))
        .send()
        .await
        .expect("fetch steps")
        .json::<Vec<Value>>()
        .await
        .expect("steps JSON");
    assert_eq!(steps.len(), 1);
    let step_id = steps[0]["id"].as_str().expect("step ID");
    let attempts = client
        .get(format!(
            "{base_url}/v1/workflows/{workflow_id}/steps/{step_id}/attempts?limit=10"
        ))
        .send()
        .await
        .expect("fetch attempts")
        .json::<Vec<Value>>()
        .await
        .expect("attempts JSON");
    assert_eq!(attempts.len(), 1, "one authoritative attempt persisted");
    assert_eq!(attempts[0]["worker_id"], worker_id.to_string());
    assert_eq!(attempts[0]["status"], "SUCCEEDED");
    let attempt_id = attempts[0]["id"]
        .as_str()
        .expect("persisted attempt ID")
        .to_owned();
    let events = client
        .get(format!(
            "{base_url}/v1/workflows/{workflow_id}/events?limit=100"
        ))
        .send()
        .await
        .expect("fetch events")
        .json::<Vec<Value>>()
        .await
        .expect("events JSON");
    assert_eq!(
        events
            .iter()
            .filter(|event| event["event_type"] == "step.completed" && event["step_id"] == step_id)
            .count(),
        1,
        "one authoritative completion event"
    );
    let results = client
        .get(format!(
            "{base_url}/v1/workflows/{workflow_id}/results?limit=100"
        ))
        .send()
        .await
        .expect("fetch results")
        .json::<Vec<Value>>()
        .await
        .expect("results JSON");
    assert_eq!(results.len(), 1, "one result persisted");
    attempt_id
}

async fn database_now(pool: &PgPool) -> DateTime<Utc> {
    sqlx::query_scalar("SELECT clock_timestamp()")
        .fetch_one(pool)
        .await
        .expect("read PostgreSQL clock")
}

async fn wait_attempt_started_at(
    pool: &PgPool,
    workflow_id: &str,
    duration: Duration,
) -> DateTime<Utc> {
    let workflow_id = Uuid::parse_str(workflow_id).expect("workflow ID is UUID");
    timeout(duration, async {
        loop {
            if let Some(started_at) = sqlx::query_scalar(
                "SELECT started_at FROM workflow_step_attempts WHERE workflow_run_id = $1 ORDER BY attempt_number LIMIT 1",
            )
            .bind(workflow_id)
            .fetch_optional(pool)
            .await
            .expect("query persisted attempt timestamp")
            {
                return started_at;
            }
            sleep(Duration::from_millis(50)).await;
        }
    })
    .await
    .expect("polling fallback persists a claim while Redis is down")
}

async fn assert_attempt_started_after(pool: &PgPool, attempt_id: &str, boundary: DateTime<Utc>) {
    let attempt_id = Uuid::parse_str(attempt_id).expect("attempt ID is UUID");
    let started_at = sqlx::query_scalar::<_, DateTime<Utc>>(
        "SELECT started_at FROM workflow_step_attempts WHERE id = $1",
    )
    .bind(attempt_id)
    .fetch_one(pool)
    .await
    .expect("query persisted attempt timestamp");
    assert!(
        started_at >= boundary,
        "attempt started before its expected lifecycle boundary: attempt={started_at}, boundary={boundary}"
    );
}

async fn latest_stream_id(redis_url: &str) -> Option<String> {
    let client = redis::Client::open(redis_url).expect("test Redis URL is valid");
    let mut connection = client
        .get_multiplexed_async_connection()
        .await
        .expect("connect to disposable Redis");
    let range = redis::cmd("XREVRANGE")
        .arg(STREAM)
        .arg("+")
        .arg("-")
        .arg("COUNT")
        .arg(1)
        .query_async::<StreamRangeReply>(&mut connection)
        .await
        .expect("read latest stream entry");
    range.ids.first().map(|entry| entry.id.clone())
}

async fn wait_new_stream_id(redis_url: &str, previous_id: Option<&str>) -> String {
    timeout(Duration::from_secs(10), async {
        loop {
            if let Some(id) = latest_stream_id(redis_url).await
                && Some(id.as_str()) != previous_id
            {
                return id;
            }
            sleep(Duration::from_millis(25)).await;
        }
    })
    .await
    .expect("coordinator publishes a Redis hint for the persisted workflow")
}

fn field_value(line: &str, field: &str) -> Option<String> {
    line.split_whitespace()
        .find_map(|part| part.strip_prefix(&format!("{field}=")).map(str::to_owned))
}
