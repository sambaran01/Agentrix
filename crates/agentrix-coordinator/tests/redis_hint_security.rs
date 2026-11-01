mod support;

use std::{
    collections::VecDeque,
    net::TcpListener as StdTcpListener,
    path::PathBuf,
    process::Stdio,
    sync::{Arc, Mutex},
    time::Duration,
};

use agentrix_core::WorkerId;
use redis::streams::StreamRangeReply;
use reqwest::{Client, StatusCode, Url};
use serde_json::{Value, json};
use tokio::{
    io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWriteExt, BufReader},
    net::TcpStream,
    process::{Child, Command},
    time::{sleep, timeout},
};
use uuid::Uuid;

const TOKEN: &str = "redis-hint-test-token-with-more-than-32-bytes";
const STREAM: &str = "agentrix:work:wake:v1";

struct ChildProcess {
    child: Child,
    stderr_lines: Arc<Mutex<VecDeque<String>>>,
}

impl Drop for ChildProcess {
    fn drop(&mut self) {
        let _ = self.child.start_kill();
    }
}

impl ChildProcess {
    fn capture(mut child: Child) -> Self {
        let stderr_lines = Arc::new(Mutex::new(VecDeque::new()));
        if let Some(stdout) = child.stdout.take() {
            capture_process_output(stdout, stderr_lines.clone());
        }
        if let Some(stderr) = child.stderr.take() {
            capture_process_output(stderr, stderr_lines.clone());
        }
        Self {
            child,
            stderr_lines,
        }
    }

    fn logs(&self) -> Vec<String> {
        self.stderr_lines
            .lock()
            .expect("worker stderr capture mutex is not poisoned")
            .iter()
            .cloned()
            .collect()
    }

    async fn kill(&mut self) {
        let _ = self.child.start_kill();
        let _ = timeout(Duration::from_secs(5), self.child.wait()).await;
    }
}

fn capture_process_output<R>(reader: R, captured_lines: Arc<Mutex<VecDeque<String>>>)
where
    R: AsyncRead + Unpin + Send + 'static,
{
    tokio::spawn(async move {
        let mut lines = BufReader::new(reader).lines();
        while let Ok(Some(line)) = lines.next_line().await {
            let mut captured = captured_lines
                .lock()
                .expect("child output capture mutex is not poisoned");
            if captured.len() == 256 {
                captured.pop_front();
            }
            captured.push_back(line);
        }
    });
}

async fn wait_worker_log(process: &ChildProcess, needles: &[&str], deadline: Duration) -> String {
    timeout(deadline, async {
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
        let redis_url = std::env::var("AGENTRIX_REDIS_URL").unwrap_or_default();
        let recent_logs = process
            .logs()
            .into_iter()
            .rev()
            .take(40)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .map(|line| {
                line.replace(TOKEN, "[REDACTED]")
                    .replace(&redis_url, "[REDACTED]")
            })
            .collect::<Vec<_>>()
            .join("\n");
        panic!("worker log did not contain {needles:?}; recent sanitized stderr:\n{recent_logs}")
    })
}

#[tokio::test]
#[ignore = "requires isolated PostgreSQL and disposable loopback Redis; run serially"]
async fn duplicate_and_forged_redis_hints_cannot_authorize_a_result() {
    let redis_url = std::env::var("AGENTRIX_REDIS_URL")
        .expect("AGENTRIX_REDIS_URL must identify a disposable loopback Redis instance");
    let redis_address = plain_loopback_redis_address(&redis_url);
    let database = support::TestDatabase::migrated().await;
    let operator_token = database.provision_test_operator().await;
    let database_url = database.connection_url();
    let address = reserve_address();
    let base_url = format!("http://{address}");
    let client = http_client();
    let mut coordinator = spawn_coordinator(&database_url, address, &redis_url);
    wait_ready(&client, &base_url).await;
    let worker_id = WorkerId::new();
    let mut worker = spawn_worker(worker_id, &base_url, &redis_url);
    wait_worker(&client, &base_url, worker_id).await;

    let fake_worker = WorkerId::new();
    let fake_attempt = Uuid::new_v4();
    for _ in 0..3 {
        // Redis data is untrusted. The only authoritative assignment comes from
        // the subsequent authenticated HTTP claim and PostgreSQL transaction.
        xadd_hint(
            redis_address,
            &[
                ("kind", "wake".to_owned()),
                ("worker_id", fake_worker.to_string()),
                ("attempt_id", fake_attempt.to_string()),
                ("fencing_token", "999999".to_owned()),
            ],
        )
        .await;
    }
    let forged_registration = client
        .get(format!("{base_url}/v1/workers/{fake_worker}"))
        .bearer_auth(TOKEN)
        .send()
        .await
        .expect("inspect forged worker");
    assert_eq!(forged_registration.status(), StatusCode::NOT_FOUND);

    let first = create_identity_workflow(&client, &base_url, &operator_token).await;
    wait_completed(&client, &base_url, &first).await;
    let stale_attempt = first_attempt_json(&client, &base_url, &first).await;
    xadd_hint(
        redis_address,
        &[
            ("kind", "wake".to_owned()),
            ("worker_id", worker_id.to_string()),
            (
                "attempt_id",
                stale_attempt["id"]
                    .as_str()
                    .expect("persisted attempt ID")
                    .to_owned(),
            ),
            (
                "fencing_token",
                stale_attempt["fencing_token"]
                    .as_u64()
                    .expect("persisted fencing token")
                    .to_string(),
            ),
        ],
    )
    .await;
    for _ in 0..3 {
        xadd_hint(redis_address, &[("kind", "wake".to_owned())]).await;
    }
    let second = create_identity_workflow(&client, &base_url, &operator_token).await;
    wait_completed(&client, &base_url, &second).await;
    assert_single_authoritative_completion(&client, &base_url, &first, worker_id).await;
    let second_attempt_id =
        assert_single_authoritative_completion(&client, &base_url, &second, worker_id).await;
    assert_ne!(
        second_attempt_id,
        stale_attempt["id"].as_str().unwrap_or_default(),
        "stale Redis hint cannot assign the completed attempt"
    );

    let steps = client
        .get(format!("{base_url}/v1/workflows/{first}/steps"))
        .send()
        .await
        .expect("fetch first steps")
        .json::<Vec<Value>>()
        .await
        .expect("first steps JSON");
    let step_id = steps[0]["id"].as_str().expect("first step ID");
    let attempts = client
        .get(format!(
            "{base_url}/v1/workflows/{first}/steps/{step_id}/attempts?limit=10"
        ))
        .send()
        .await
        .expect("fetch first attempts")
        .json::<Vec<Value>>()
        .await
        .expect("first attempts JSON");
    assert_ne!(attempts[0]["id"], fake_attempt.to_string());
    assert_ne!(attempts[0]["fencing_token"], 999999);

    worker.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

#[tokio::test]
#[ignore = "requires isolated PostgreSQL and disposable loopback Redis; run serially"]
async fn coordinator_hint_is_consumed_and_schedules_a_postgres_claim() {
    let redis_url = std::env::var("AGENTRIX_REDIS_URL")
        .expect("AGENTRIX_REDIS_URL must identify a disposable loopback Redis instance");
    let database = support::TestDatabase::migrated().await;
    let operator_token = database.provision_test_operator().await;
    let database_url = database.connection_url();
    let address = reserve_address();
    let base_url = format!("http://{address}");
    let client = http_client();
    let mut coordinator = spawn_coordinator(&database_url, address, &redis_url);
    wait_ready(&client, &base_url).await;
    let worker_id = WorkerId::new();
    let mut worker = spawn_worker(worker_id, &base_url, &redis_url);
    wait_worker(&client, &base_url, worker_id).await;

    // Establish that the worker received a real no-work response with the
    // maximum polling delay before placing the workflow into PostgreSQL.
    let idle = wait_worker_log(
        &worker,
        &["worker.task_claim_no_work", "retry_after_ms=5000"],
        Duration::from_secs(15),
    )
    .await;
    assert!(idle.contains("retry_after_ms=5000"));
    let previous_hint_id = latest_stream_id(&redis_url).await;

    let workflow_id = create_identity_workflow(&client, &base_url, &operator_token).await;
    let hint_id = wait_new_stream_id(&redis_url, previous_hint_id.as_deref()).await;
    let consumed = wait_worker_log(
        &worker,
        &[
            "worker.redis_hint_consumed",
            &format!("stream_id={hint_id}"),
        ],
        Duration::from_secs(5),
    )
    .await;
    let sequence =
        field_value(&consumed, "hint_sequence").expect("consumed hint includes its sequence");
    wait_worker_log(
        &worker,
        &[
            "worker.redis_hint_claim_started",
            &format!("hint_sequence={sequence}"),
        ],
        Duration::from_secs(5),
    )
    .await;

    wait_completed(&client, &base_url, &workflow_id).await;
    assert_single_authoritative_completion(&client, &base_url, &workflow_id, worker_id).await;

    worker.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

#[tokio::test]
#[ignore = "requires isolated PostgreSQL; run serially"]
async fn unreachable_redis_does_not_authorize_or_block_postgres_claims() {
    let database = support::TestDatabase::migrated().await;
    let operator_token = database.provision_test_operator().await;
    let database_url = database.connection_url();
    let address = reserve_address();
    let base_url = format!("http://{address}");
    let redis_address = reserve_address();
    let unreachable_redis_url = format!("redis://{redis_address}/");
    let client = http_client();
    let mut coordinator = spawn_coordinator(&database_url, address, &unreachable_redis_url);
    wait_ready(&client, &base_url).await;
    let worker_id = WorkerId::new();
    let mut worker = spawn_worker(worker_id, &base_url, &unreachable_redis_url);
    wait_worker(&client, &base_url, worker_id).await;

    let workflow_id = create_identity_workflow(&client, &base_url, &operator_token).await;
    wait_completed(&client, &base_url, &workflow_id).await;
    assert_single_authoritative_completion(&client, &base_url, &workflow_id, worker_id).await;

    worker.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

fn plain_loopback_redis_address(redis_url: &str) -> std::net::SocketAddr {
    let url = Url::parse(redis_url).expect("AGENTRIX_REDIS_URL is a valid URL");
    assert_eq!(url.scheme(), "redis", "test injector requires plain Redis");
    assert!(
        url.username().is_empty(),
        "test Redis must not require credentials"
    );
    assert!(
        url.password().is_none(),
        "test Redis must not require credentials"
    );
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

async fn xadd_hint(address: std::net::SocketAddr, fields: &[(&str, String)]) {
    let mut stream = timeout(Duration::from_secs(2), TcpStream::connect(address))
        .await
        .expect("connect to disposable Redis before timeout")
        .expect("connect to disposable Redis");
    let mut args = vec!["XADD".to_owned(), STREAM.to_owned(), "*".to_owned()];
    for (name, value) in fields {
        args.push((*name).to_owned());
        args.push(value.clone());
    }
    let mut request = format!("*{}\r\n", args.len());
    for argument in &args {
        request.push_str(&format!("${}\r\n{argument}\r\n", argument.len()));
    }
    stream
        .write_all(request.as_bytes())
        .await
        .expect("XADD request");
    let mut response = [0_u8; 256];
    let count = timeout(Duration::from_secs(2), stream.read(&mut response))
        .await
        .expect("XADD response before timeout")
        .expect("read XADD response");
    assert!(
        count > 0 && response[0] == b'$',
        "XADD must return a stream ID"
    );
}

fn reserve_address() -> std::net::SocketAddr {
    let listener = StdTcpListener::bind("127.0.0.1:0").expect("reserve address");
    let address = listener.local_addr().expect("read local address");
    drop(listener);
    address
}

fn http_client() -> Client {
    Client::builder()
        .timeout(Duration::from_secs(2))
        .no_proxy()
        .build()
        .expect("HTTP client")
}

fn spawn_coordinator(
    database_url: &str,
    address: std::net::SocketAddr,
    redis_url: &str,
) -> ChildProcess {
    let child = Command::new(env!("CARGO_BIN_EXE_agentrix-coordinator"))
        .env("AGENTRIX_HTTP_ADDR", address.to_string())
        .env("AGENTRIX_PERSISTENCE_MODE", "postgres")
        .env("AGENTRIX_DATABASE_URL", database_url)
        .env("AGENTRIX_DATABASE_POOL_SIZE", "2")
        .env("AGENTRIX_WORKER_CONTROL_PLANE", "enabled")
        .env("AGENTRIX_WORKER_AUTH_TOKEN", TOKEN)
        .env("AGENTRIX_DATABASE_MIGRATION_MODE", "apply")
        .env("AGENTRIX_EXECUTION_MODE", "remote")
        .env("AGENTRIX_WORKER_POLL_INTERVAL_MS", "5000")
        .env("AGENTRIX_REDIS_URL", redis_url)
        .env("RUST_LOG", "error")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn coordinator OS process");
    ChildProcess::capture(child)
}

fn spawn_worker(worker_id: WorkerId, coordinator_url: &str, redis_url: &str) -> ChildProcess {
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
        .spawn()
        .expect("spawn independent Rust worker OS process");
    ChildProcess::capture(child)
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
        .expect("read latest disposable stream entry");
    range.ids.first().map(|entry| entry.id.clone())
}

async fn wait_new_stream_id(redis_url: &str, previous_id: Option<&str>) -> String {
    timeout(Duration::from_secs(5), async {
        loop {
            if let Some(id) = latest_stream_id(redis_url).await
                && Some(id.as_str()) != previous_id
            {
                return id;
            }
            sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("coordinator publishes the persisted workflow hint")
}

fn field_value(line: &str, field: &str) -> Option<String> {
    line.split_whitespace()
        .find_map(|part| part.strip_prefix(&format!("{field}=")).map(str::to_owned))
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

async fn wait_worker(client: &Client, base_url: &str, worker_id: WorkerId) {
    timeout(Duration::from_secs(15), async {
        loop {
            if let Ok(response) = client
                .get(format!("{base_url}/v1/workers/{worker_id}"))
                .bearer_auth(TOKEN)
                .send()
                .await
            {
                if response.status().is_success() {
                    let worker = response.json::<Value>().await.expect("worker JSON");
                    if worker["status"] == "ACTIVE" {
                        return;
                    }
                }
            }
            sleep(Duration::from_millis(50)).await;
        }
    })
    .await
    .expect("worker registers");
}

async fn create_identity_workflow(client: &Client, base_url: &str, operator_token: &str) -> String {
    let response = client
        .post(format!("{base_url}/v1/workflows"))
        .bearer_auth(operator_token)
        .json(&json!({
            "name": format!("redis-hint-security-{}", Uuid::new_v4()),
            "input": {},
            "steps": [{"name":"identity", "handler_id":"json.identity", "input":{"value":1}}]
        }))
        .send()
        .await
        .expect("create workflow");
    if response.status() != StatusCode::CREATED {
        let status = response.status();
        let body = response.text().await.unwrap_or_default();
        panic!("create workflow returned {status}: {body}");
    }
    response.json::<Value>().await.expect("workflow JSON")["id"]
        .as_str()
        .expect("workflow ID")
        .to_owned()
}

async fn wait_completed(client: &Client, base_url: &str, workflow_id: &str) {
    timeout(Duration::from_secs(30), async {
        loop {
            let response = client
                .get(format!("{base_url}/v1/workflows/{workflow_id}"))
                .send()
                .await;
            if let Ok(response) = response {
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
    assert_eq!(workflow["status"], "COMPLETED", "terminal state persists");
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
    assert_eq!(attempts.len(), 1, "wake hints cannot create extra attempts");
    assert_eq!(attempts[0]["worker_id"], worker_id.to_string());
    assert_eq!(attempts[0]["status"], "SUCCEEDED");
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
    let completions = events
        .iter()
        .filter(|event| event["event_type"] == "step.completed" && event["step_id"] == step_id)
        .count();
    assert_eq!(completions, 1, "one authoritative step completion");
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
    assert_eq!(results.len(), 1, "one persisted result");
    attempts[0]["id"]
        .as_str()
        .expect("persisted attempt ID")
        .to_owned()
}

async fn first_attempt_json(client: &Client, base_url: &str, workflow_id: &str) -> Value {
    let steps = client
        .get(format!("{base_url}/v1/workflows/{workflow_id}/steps"))
        .send()
        .await
        .expect("fetch steps")
        .json::<Vec<Value>>()
        .await
        .expect("steps JSON");
    let step_id = steps
        .first()
        .and_then(|step| step["id"].as_str())
        .expect("step ID");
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
    attempts.into_iter().next().expect("persisted attempt")
}
