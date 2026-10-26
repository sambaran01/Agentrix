mod support;

use std::{net::TcpListener as StdTcpListener, path::PathBuf, process::Stdio, time::Duration};

use agentrix_core::WorkerId;
use reqwest::{Client, StatusCode, Url};
use serde_json::{Value, json};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpStream,
    process::{Child, Command},
    time::{sleep, timeout},
};
use uuid::Uuid;

const TOKEN: &str = "redis-hint-test-token-with-more-than-32-bytes";
const STREAM: &str = "agentrix:work:wake:v1";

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
#[ignore = "requires isolated PostgreSQL and disposable loopback Redis; run serially"]
async fn duplicate_and_forged_redis_hints_cannot_authorize_a_result() {
    let redis_url = std::env::var("AGENTRIX_REDIS_URL")
        .expect("AGENTRIX_REDIS_URL must identify a disposable loopback Redis instance");
    let redis_address = plain_loopback_redis_address(&redis_url);
    let database = support::TestDatabase::migrated().await;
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

    let first = create_identity_workflow(&client, &base_url).await;
    wait_completed(&client, &base_url, &first).await;
    for _ in 0..3 {
        xadd_hint(redis_address, &[("kind", "wake".to_owned())]).await;
    }
    let second = create_identity_workflow(&client, &base_url).await;
    wait_completed(&client, &base_url, &second).await;
    assert_single_authoritative_completion(&client, &base_url, &first, worker_id).await;
    assert_single_authoritative_completion(&client, &base_url, &second, worker_id).await;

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
#[ignore = "requires isolated PostgreSQL; run serially"]
async fn unreachable_redis_does_not_authorize_or_block_postgres_claims() {
    let database = support::TestDatabase::migrated().await;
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

    let workflow_id = create_identity_workflow(&client, &base_url).await;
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
        .env("AGENTRIX_REDIS_URL", redis_url)
        .env("RUST_LOG", "error")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn coordinator OS process");
    ChildProcess(child)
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
        .env("RUST_LOG", "error")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn independent Rust worker OS process");
    ChildProcess(child)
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

async fn create_identity_workflow(client: &Client, base_url: &str) -> String {
    let response = client
        .post(format!("{base_url}/v1/workflows"))
        .json(&json!({
            "name": format!("redis-hint-security-{}", Uuid::new_v4()),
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
) {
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
}
