mod support;

use std::{net::TcpListener as StdTcpListener, path::PathBuf, process::Stdio, time::Duration};

use agentrix_coordinator::operator_auth::GeneratedOperatorCredential;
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
#[ignore = "real M7 approval/restart acceptance; run explicitly with an isolated PostgreSQL database"]
async fn authenticated_approval_survives_coordinator_and_worker_restarts() {
    let database = support::TestDatabase::migrated().await;
    let database_url = database.connection_url();
    let authority = GeneratedOperatorCredential::generate();
    let credential_id = authority.credential_id();
    let verifier = authority.verifier();
    let operator_token = authority.into_token();
    database
        .repository
        .provision_operator_authority(credential_id, verifier)
        .await
        .unwrap();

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
    let worker_id = WorkerId::new();
    let mut worker = spawn_execution_worker(worker_id, &coordinator_url);
    wait_for_active_count(&client, &coordinator_url, 1).await;

    let policy = json!({
        "schema_version": 1,
        "policy_id": "m7-worker-approval",
        "version": 1,
        "default_decision": "DENY",
        "rules": [{"handler_id": "json.identity", "decision": "REQUIRE_APPROVAL"}]
    });
    let workflow_request = json!({
        "name": "m7-persisted-approval-restart",
        "input": {},
        "steps": [{"name": "protected identity", "handler_id": "json.identity", "input": {"value": 42}}],
        "policy": policy
    });
    let unauthenticated = client
        .post(format!("{coordinator_url}/v1/workflows"))
        .json(&workflow_request)
        .send()
        .await
        .unwrap();
    assert_eq!(unauthenticated.status(), StatusCode::UNAUTHORIZED);
    let forged = client
        .post(format!("{coordinator_url}/v1/workflows"))
        .bearer_auth("agx_op_v1_0000000000000000000000000000000000000000000000000000000000000000")
        .json(&workflow_request)
        .send()
        .await
        .unwrap();
    assert_eq!(forged.status(), StatusCode::UNAUTHORIZED);

    let created = client
        .post(format!("{coordinator_url}/v1/workflows"))
        .bearer_auth(&operator_token)
        .json(&workflow_request)
        .send()
        .await
        .unwrap();
    assert_eq!(created.status(), StatusCode::CREATED);
    let workflow_id = created.json::<Value>().await.unwrap()["id"]
        .as_str()
        .unwrap()
        .to_owned();

    let approvals = timeout(Duration::from_secs(10), async {
        loop {
            let response = client
                .get(format!("{coordinator_url}/v1/approvals?limit=10&offset=0"))
                .bearer_auth(&operator_token)
                .send()
                .await
                .unwrap();
            assert_eq!(response.status(), StatusCode::OK);
            let page = response.json::<Value>().await.unwrap();
            if page["items"]
                .as_array()
                .is_some_and(|items| !items.is_empty())
            {
                break page;
            }
            sleep(Duration::from_millis(25)).await;
        }
    })
    .await
    .expect("worker claim creates a persisted approval request");
    let approval_id = approvals["items"][0]["id"].as_str().unwrap().to_owned();
    let steps_response = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{workflow_id}/steps"
        ))
        .send()
        .await
        .unwrap();
    assert_eq!(steps_response.status(), StatusCode::OK);
    let steps = steps_response.json::<Value>().await.unwrap();
    let step_id = steps[0]["id"].as_str().unwrap().to_owned();
    assert_eq!(steps[0]["status"], "WAITING_APPROVAL");
    let attempts = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{workflow_id}/steps/{step_id}/attempts?limit=10"
        ))
        .send()
        .await
        .unwrap()
        .json::<Value>()
        .await
        .unwrap();
    assert!(attempts.as_array().unwrap().is_empty());

    let missing_auth = client
        .post(format!(
            "{coordinator_url}/v1/approvals/{approval_id}/approve"
        ))
        .json(&json!({"decision_id": Uuid::new_v4(), "expected_version": 1}))
        .send()
        .await
        .unwrap();
    assert_eq!(missing_auth.status(), StatusCode::UNAUTHORIZED);
    let forged_actor = client
        .post(format!(
            "{coordinator_url}/v1/approvals/{approval_id}/approve"
        ))
        .bearer_auth(&operator_token)
        .json(&json!({
            "decision_id": Uuid::new_v4(),
            "expected_version": 1,
            "actor_credential_id": Uuid::new_v4()
        }))
        .send()
        .await
        .unwrap();
    assert_eq!(forged_actor.status(), StatusCode::BAD_REQUEST);

    worker.kill().await;
    coordinator.kill().await;
    coordinator = spawn_remote_coordinator(&database_url, &address.to_string());
    wait_ready(&client, &coordinator_url).await;
    worker = spawn_execution_worker(worker_id, &coordinator_url);
    wait_for_generation(&client, &coordinator_url, worker_id, 2).await;

    let persisted = client
        .get(format!("{coordinator_url}/v1/approvals/{approval_id}"))
        .bearer_auth(&operator_token)
        .send()
        .await
        .unwrap();
    assert_eq!(persisted.status(), StatusCode::OK);
    let persisted = persisted.json::<Value>().await.unwrap();
    assert_eq!(persisted["approval"]["status"], "PENDING");
    assert_eq!(persisted["step_status"], "WAITING_APPROVAL");
    assert_eq!(persisted["handler_dispatched"], false);

    let decision_id = Uuid::new_v4();
    let decision = json!({"decision_id": decision_id, "expected_version": 1});
    let approved = client
        .post(format!(
            "{coordinator_url}/v1/approvals/{approval_id}/approve"
        ))
        .bearer_auth(&operator_token)
        .json(&decision)
        .send()
        .await
        .unwrap();
    assert_eq!(approved.status(), StatusCode::OK);
    assert_eq!(
        approved.json::<Value>().await.unwrap()["status"],
        "APPROVED"
    );
    let duplicate = client
        .post(format!(
            "{coordinator_url}/v1/approvals/{approval_id}/approve"
        ))
        .bearer_auth(&operator_token)
        .json(&decision)
        .send()
        .await
        .unwrap();
    assert_eq!(duplicate.status(), StatusCode::OK);
    let conflict = client
        .post(format!(
            "{coordinator_url}/v1/approvals/{approval_id}/reject"
        ))
        .bearer_auth(&operator_token)
        .json(&json!({"decision_id": Uuid::new_v4(), "expected_version": 1}))
        .send()
        .await
        .unwrap();
    assert_eq!(conflict.status(), StatusCode::CONFLICT);

    wait_for_workflow_status(&client, &coordinator_url, &workflow_id, "COMPLETED").await;
    let detail = client
        .get(format!("{coordinator_url}/v1/approvals/{approval_id}"))
        .bearer_auth(&operator_token)
        .send()
        .await
        .unwrap()
        .json::<Value>()
        .await
        .unwrap();
    assert_eq!(detail["handler_dispatched"], true);
    assert_eq!(detail["step_status"], "COMPLETED");
    let history = client
        .get(format!(
            "{coordinator_url}/v1/approvals/{approval_id}/history?limit=10&offset=0"
        ))
        .bearer_auth(&operator_token)
        .send()
        .await
        .unwrap()
        .json::<Value>()
        .await
        .unwrap();
    assert_eq!(history["items"].as_array().unwrap().len(), 2);
    assert_eq!(history["items"][0]["event_type"], "APPROVED");
    assert_eq!(history["items"][1]["event_type"], "REQUESTED");

    let cancelled_request = json!({
        "name": "m7-cancel-pending-approval",
        "input": {},
        "steps": [{"name": "protected identity", "handler_id": "json.identity", "input": {"value": 7}}],
        "policy": {
            "schema_version": 1,
            "policy_id": "m7-worker-approval",
            "version": 1,
            "default_decision": "DENY",
            "rules": [{"handler_id": "json.identity", "decision": "REQUIRE_APPROVAL"}]
        }
    });
    let created_cancelled = client
        .post(format!("{coordinator_url}/v1/workflows"))
        .bearer_auth(&operator_token)
        .json(&cancelled_request)
        .send()
        .await
        .unwrap();
    assert_eq!(created_cancelled.status(), StatusCode::CREATED);
    let cancelled_workflow_id = created_cancelled.json::<Value>().await.unwrap()["id"]
        .as_str()
        .unwrap()
        .to_owned();
    let cancelled_page = timeout(Duration::from_secs(10), async {
        loop {
            let response = client
                .get(format!("{coordinator_url}/v1/approvals?limit=10&offset=0"))
                .bearer_auth(&operator_token)
                .send()
                .await
                .unwrap();
            let page = response.json::<Value>().await.unwrap();
            if let Some(item) = page["items"].as_array().and_then(|items| {
                items
                    .iter()
                    .find(|item| item["workflow_run_id"] == cancelled_workflow_id)
            }) {
                break item["id"].as_str().unwrap().to_owned();
            }
            sleep(Duration::from_millis(25)).await;
        }
    })
    .await
    .expect("cancellation test request waits for approval persistence");
    let cancelled_approval_id = cancelled_page;
    let cancelled = client
        .post(format!(
            "{coordinator_url}/v1/workflows/{cancelled_workflow_id}/cancel"
        ))
        .send()
        .await
        .unwrap();
    assert_eq!(cancelled.status(), StatusCode::OK);
    wait_for_workflow_status(
        &client,
        &coordinator_url,
        &cancelled_workflow_id,
        "CANCELLED",
    )
    .await;
    let invalidated = client
        .get(format!(
            "{coordinator_url}/v1/approvals/{cancelled_approval_id}"
        ))
        .bearer_auth(&operator_token)
        .send()
        .await
        .unwrap()
        .json::<Value>()
        .await
        .unwrap();
    assert_eq!(invalidated["approval"]["status"], "SUPERSEDED");
    let cancelled_steps = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{cancelled_workflow_id}/steps"
        ))
        .send()
        .await
        .unwrap()
        .json::<Value>()
        .await
        .unwrap();
    assert_eq!(cancelled_steps[0]["status"], "CANCELLED");

    worker.kill().await;
    coordinator.kill().await;
    database.cleanup().await;
}

#[tokio::test]
#[ignore = "real M7 stale-worker-fence acceptance; run explicitly with an isolated PostgreSQL database"]
async fn stale_worker_generation_cannot_start_or_complete_an_approved_remote_operation() {
    let database = support::TestDatabase::migrated().await;
    let database_url = database.connection_url();
    let authority = GeneratedOperatorCredential::generate();
    let credential_id = authority.credential_id();
    let verifier = authority.verifier();
    let operator_token = authority.into_token();
    database
        .repository
        .provision_operator_authority(credential_id, verifier)
        .await
        .unwrap();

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

    let worker_id = WorkerId::new();
    let instance_one = Uuid::new_v4();
    let registration_one =
        register_protocol_worker(&client, &coordinator_url, worker_id, instance_one).await;
    let generation_one = registration_one["registration_generation"]
        .as_u64()
        .unwrap();
    assert_eq!(generation_one, 1);
    heartbeat_protocol_worker(
        &client,
        &coordinator_url,
        worker_id,
        instance_one,
        generation_one,
        1,
        "ACTIVE",
    )
    .await;

    let workflow_request = json!({
        "name": "m7-stale-worker-generation",
        "input": {},
        "steps": [{
            "name": "protected pure operation",
            "handler_id": "json.identity",
            "input": {"value": 42}
        }],
        "policy": {
            "schema_version": 1,
            "policy_id": "m7-stale-worker-generation",
            "version": 1,
            "default_decision": "DENY",
            "rules": [{"handler_id": "json.identity", "decision": "REQUIRE_APPROVAL"}]
        }
    });
    let created = client
        .post(format!("{coordinator_url}/v1/workflows"))
        .bearer_auth(&operator_token)
        .json(&workflow_request)
        .send()
        .await
        .unwrap();
    assert_eq!(created.status(), StatusCode::CREATED);
    let workflow_id = created.json::<Value>().await.unwrap()["id"]
        .as_str()
        .unwrap()
        .to_owned();

    let claim_url = format!("{coordinator_url}/v1/workers/{worker_id}/tasks/claim");
    let pending_claim = client
        .post(&claim_url)
        .bearer_auth(TOKEN)
        .json(&json!({
            "protocol_version": WORKER_PROTOCOL_V1,
            "registration_generation": generation_one,
            "max_tasks": 1
        }))
        .send()
        .await
        .unwrap();
    let pending_claim_body =
        response_body_with_status(pending_claim, StatusCode::OK, "pending task claim").await;
    assert_eq!(
        serde_json::from_str::<Value>(&pending_claim_body).unwrap()["status"],
        "no_work_available",
        "the protected operation must remain unclaimable before approval"
    );

    let approvals = timeout(Duration::from_secs(10), async {
        loop {
            let response = client
                .get(format!("{coordinator_url}/v1/approvals?limit=10&offset=0"))
                .bearer_auth(&operator_token)
                .send()
                .await
                .unwrap();
            assert_eq!(response.status(), StatusCode::OK);
            let page = response.json::<Value>().await.unwrap();
            if let Some(item) = page["items"].as_array().and_then(|items| {
                items
                    .iter()
                    .find(|item| item["workflow_run_id"] == workflow_id)
            }) {
                break item["id"].as_str().unwrap().to_owned();
            }
            sleep(Duration::from_millis(25)).await;
        }
    })
    .await
    .expect("claiming a protected workflow persists its approval request");

    let approved = client
        .post(format!(
            "{coordinator_url}/v1/approvals/{approvals}/approve"
        ))
        .bearer_auth(&operator_token)
        .json(&json!({"decision_id": Uuid::new_v4(), "expected_version": 1}))
        .send()
        .await
        .unwrap();
    assert_eq!(approved.status(), StatusCode::OK);

    let assigned = client
        .post(&claim_url)
        .bearer_auth(TOKEN)
        .json(&json!({
            "protocol_version": WORKER_PROTOCOL_V1,
            "registration_generation": generation_one,
            "max_tasks": 1
        }))
        .send()
        .await
        .unwrap();
    let assigned_body =
        response_body_with_status(assigned, StatusCode::OK, "approved task claim").await;
    let assignment = serde_json::from_str::<Value>(&assigned_body).unwrap()["task"].clone();
    let attempt_id = assignment["attempt_id"].as_str().unwrap();
    let fencing_token = assignment["fencing_token"].as_i64().unwrap();
    assert_eq!(assignment["registration_generation"], generation_one);
    assert_eq!(assignment["handler_id"], "json.identity");

    heartbeat_protocol_worker(
        &client,
        &coordinator_url,
        worker_id,
        instance_one,
        generation_one,
        2,
        "STOPPED",
    )
    .await;
    let instance_two = Uuid::new_v4();
    let registration_two =
        register_protocol_worker(&client, &coordinator_url, worker_id, instance_two).await;
    let generation_two = registration_two["registration_generation"]
        .as_u64()
        .unwrap();
    assert_eq!(generation_two, generation_one + 1);
    heartbeat_protocol_worker(
        &client,
        &coordinator_url,
        worker_id,
        instance_two,
        generation_two,
        1,
        "ACTIVE",
    )
    .await;

    let stale_start = client
        .post(format!(
            "{coordinator_url}/v1/workers/{worker_id}/tasks/{attempt_id}/start"
        ))
        .bearer_auth(TOKEN)
        .json(&json!({
            "protocol_version": WORKER_PROTOCOL_V1,
            "registration_generation": generation_one,
            "attempt_id": attempt_id,
            "fencing_token": fencing_token
        }))
        .send()
        .await
        .unwrap();
    response_body_with_status(stale_start, StatusCode::CONFLICT, "stale worker start").await;

    let stale_result = client
        .post(format!(
            "{coordinator_url}/v1/workers/{worker_id}/tasks/{attempt_id}/result"
        ))
        .bearer_auth(TOKEN)
        .json(&json!({
            "protocol_version": WORKER_PROTOCOL_V1,
            "registration_generation": generation_one,
            "attempt_id": attempt_id,
            "fencing_token": fencing_token,
            "outcome": {"outcome": "succeeded", "output": {"value": 42}}
        }))
        .send()
        .await
        .unwrap();
    response_body_with_status(stale_result, StatusCode::CONFLICT, "stale worker result").await;

    let workflow_steps = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{workflow_id}/steps"
        ))
        .send()
        .await
        .unwrap()
        .json::<Vec<Value>>()
        .await
        .unwrap();
    let step_id = workflow_steps[0]["id"].as_str().unwrap();
    let attempts = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{workflow_id}/steps/{step_id}/attempts?limit=10"
        ))
        .send()
        .await
        .unwrap()
        .json::<Vec<Value>>()
        .await
        .unwrap();
    assert_eq!(attempts.len(), 1, "stale submissions must not add attempts");
    assert_eq!(attempts[0]["id"], attempt_id);
    assert!(
        attempts[0]["handler_started_at"].is_null(),
        "stale start must not create an authoritative handler-start receipt"
    );
    let approval_detail = client
        .get(format!("{coordinator_url}/v1/approvals/{approvals}"))
        .bearer_auth(&operator_token)
        .send()
        .await
        .unwrap()
        .json::<Value>()
        .await
        .unwrap();
    assert_eq!(approval_detail["approval"]["status"], "APPROVED");
    assert_eq!(approval_detail["handler_dispatched"], false);
    assert_eq!(approval_detail["handler_ever_dispatched"], false);
    assert_eq!(approval_detail["external_operation_status"], Value::Null);
    assert_eq!(workflow_steps[0]["status"], "RUNNING");

    // Remote worker capabilities intentionally contain only pure handlers. This test proves the stale
    // generation is rejected before the authoritative start receipt and no external operation is
    // recorded; remote effectful/provider handlers remain unsupported.
    let provider_operation = client
        .get(format!(
            "{coordinator_url}/v1/workflows/{workflow_id}/steps/{step_id}/external-operation"
        ))
        .send()
        .await
        .unwrap();
    assert_eq!(provider_operation.status(), StatusCode::NOT_FOUND);

    coordinator.kill().await;
    database.cleanup().await;
}

async fn register_protocol_worker(
    client: &Client,
    coordinator_url: &str,
    worker_id: WorkerId,
    instance_id: Uuid,
) -> Value {
    let response = client
        .post(format!("{coordinator_url}/v1/workers/register"))
        .bearer_auth(TOKEN)
        .json(&json!({
            "protocol_version": WORKER_PROTOCOL_V1,
            "worker_id": worker_id,
            "instance_id": instance_id,
            "runtime_version": "agentrix-stale-generation-test/1",
            "capabilities": {
                "runtime": "rust",
                "handler_ids": ["json.identity"],
                "protocol_features": [
                    "registration_v1",
                    "heartbeats_v1",
                    "graceful_stop_v1",
                    "task_execution_v1"
                ],
                "max_concurrency": 1
            }
        }))
        .send()
        .await
        .unwrap();
    let body = response_body_with_status(
        response,
        StatusCode::OK,
        "protocol-level worker registration",
    )
    .await;
    serde_json::from_str(&body).unwrap()
}

async fn heartbeat_protocol_worker(
    client: &Client,
    coordinator_url: &str,
    worker_id: WorkerId,
    instance_id: Uuid,
    registration_generation: u64,
    sequence: u64,
    status: &str,
) {
    let response = client
        .post(format!(
            "{coordinator_url}/v1/workers/{worker_id}/heartbeat"
        ))
        .bearer_auth(TOKEN)
        .json(&json!({
            "protocol_version": WORKER_PROTOCOL_V1,
            "instance_id": instance_id,
            "registration_generation": registration_generation,
            "sequence": sequence,
            "status": status
        }))
        .send()
        .await
        .unwrap();
    response_body_with_status(response, StatusCode::OK, "worker heartbeat").await;
}

async fn response_body_with_status(
    response: reqwest::Response,
    expected: StatusCode,
    description: &str,
) -> String {
    let status = response.status();
    let body = response.text().await.unwrap();
    assert_eq!(status, expected, "{description} response body: {body}");
    body
}

#[tokio::test]
#[ignore = "real remote-execution acceptance; run explicitly with an isolated PostgreSQL database"]
async fn independent_workers_execute_a_sequential_workflow() {
    let database = support::TestDatabase::migrated().await;
    let operator_token = database.provision_test_operator().await;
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
        .bearer_auth(&operator_token)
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
        create_delayed_remote_workflow(
            &client,
            &coordinator_url,
            &operator_token,
            "remote-delayed-a",
            1800,
        )
        .await,
        create_delayed_remote_workflow(
            &client,
            &coordinator_url,
            &operator_token,
            "remote-delayed-b",
            1800,
        )
        .await,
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

    let slow_workflow = create_delayed_remote_workflow(
        &client,
        &coordinator_url,
        &operator_token,
        "remote-slow-worker",
        5_000,
    )
    .await;
    let slow_attempt = wait_for_started_attempt(&client, &coordinator_url, &slow_workflow).await;
    let slow_worker_id = slow_attempt["worker_id"].as_str().unwrap();

    let fast_workflow = create_identity_remote_workflow(
        &client,
        &coordinator_url,
        &operator_token,
        "remote-fast-on-free-worker",
    )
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

    let crash_workflow = create_delayed_remote_workflow(
        &client,
        &coordinator_url,
        &operator_token,
        "remote-worker-crash",
        8_000,
    )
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
    let after_restart = create_identity_remote_workflow(
        &client,
        &coordinator_url,
        &operator_token,
        "remote-after-restart",
    )
    .await;
    wait_for_workflow_status(&client, &coordinator_url, &after_restart, "COMPLETED").await;

    let cancelled_workflow = create_delayed_remote_workflow(
        &client,
        &coordinator_url,
        &operator_token,
        "remote-cancel-active",
        20_000,
    )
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
    operator_token: &str,
    name: &str,
    duration_ms: u64,
) -> String {
    let response = client
        .post(format!("{base_url}/v1/workflows"))
        .bearer_auth(operator_token)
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
    let status = response.status();
    let body = response.text().await.unwrap();
    assert_eq!(
        status,
        StatusCode::CREATED,
        "workflow creation for {name:?} body: {body}"
    );
    serde_json::from_str::<Value>(&body).unwrap()["id"]
        .as_str()
        .unwrap()
        .to_owned()
}

async fn create_identity_remote_workflow(
    client: &Client,
    base_url: &str,
    operator_token: &str,
    name: &str,
) -> String {
    let response = client
        .post(format!("{base_url}/v1/workflows"))
        .bearer_auth(operator_token)
        .json(&json!({
            "name": name,
            "input": {},
            "steps": [{"name": "identity", "handler_id": "json.identity", "input": {"value": 42}}]
        }))
        .send()
        .await
        .unwrap();
    let status = response.status();
    let body = response.text().await.unwrap();
    assert_eq!(
        status,
        StatusCode::CREATED,
        "workflow creation for {name:?} body: {body}"
    );
    serde_json::from_str::<Value>(&body).unwrap()["id"]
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
