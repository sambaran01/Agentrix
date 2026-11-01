mod support;

use agentrix_coordinator::persistence::{
    PersistenceError, RemoteTaskContext, StepCreate, WorkflowCreate, WorkflowGraphCreate,
    WorkflowRepository,
};
use agentrix_coordinator::{
    app::build_router_with_repository,
    config::{AppConfig, PersistenceMode},
    provider_credentials::{
        self, AttemptCredential, CredentialCipher, InferenceCompletion, InferenceTransitionBinding,
    },
    worker_auth::WorkerCredential,
};
use agentrix_core::{
    RunId, StepId, WorkerId,
    retry::{AttemptOutcomeCategory, ExecutionErrorCategory, ExternalOperationStatus, RetryPolicy},
    workflow::{AttemptStatus, StepStatus, WorkflowStatus},
};
use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use serde_json::json;
use sha2::Digest;
use std::{
    net::{SocketAddr, TcpListener},
    process::{Child, Command, Stdio},
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpStream,
    time::sleep,
};
use tower::ServiceExt;

async fn graph_api_request(
    app: axum::Router,
    request: Request<Body>,
) -> (StatusCode, serde_json::Value) {
    let response = app.oneshot(request).await.unwrap();
    let status = response.status();
    let body = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
    (status, serde_json::from_slice(&body).unwrap())
}

fn graph_api_post(steps: serde_json::Value) -> Request<Body> {
    Request::post("/v1/workflows")
        .header("content-type", "application/json")
        .header(
            "authorization",
            format!("Bearer agx_op_v1_{}", "1".repeat(64)),
        )
        .body(Body::from(
            json!({"name":"api-graph", "input":{"secret":"workflow-secret"}, "steps": steps})
                .to_string(),
        ))
        .unwrap()
}

#[tokio::test]
async fn workflow_graph_api_preserves_legacy_chains_and_explicit_roots_in_both_execution_modes() {
    use agentrix_coordinator::{
        app::build_router_with_execution,
        config::WorkflowExecutionMode,
        execution::{WorkerReadiness, reference_handlers},
    };
    let database = support::TestDatabase::migrated().await;
    database.provision_test_operator().await;
    for remote in [false, true] {
        let config = AppConfig {
            persistence_mode: PersistenceMode::Postgres,
            execution_mode: if remote {
                WorkflowExecutionMode::Remote
            } else {
                WorkflowExecutionMode::Enabled
            },
            ..AppConfig::default()
        };
        let app = build_router_with_execution(
            config,
            Some(database.repository.clone()),
            reference_handlers().unwrap(),
            WorkerReadiness::default(),
        );
        for explicit in [false, true] {
            let ids = [StepId::new(), StepId::new(), StepId::new()];
            // The first submitted node depends on the last; roots must remain explicit.
            let mut steps = json!([
                {"id":ids[0], "name":"join", "handler_id":"json.identity", "input":{"secret":"step-secret"}},
                {"id":ids[1], "name":"left", "handler_id":"json.identity"},
                {"id":ids[2], "name":"right", "handler_id":"json.identity"}
            ]);
            if explicit {
                steps[0]["depends_on"] = json!([ids[2]]);
                steps[1]["depends_on"] = json!([]);
                steps[2]["depends_on"] = json!([]);
            }
            let (status, body) = graph_api_request(app.clone(), graph_api_post(steps)).await;
            assert_eq!(status, StatusCode::CREATED, "{body}");
            let run_id: RunId = body["id"].as_str().unwrap().parse().unwrap();
            sqlx::query("UPDATE workflow_steps SET output = '{\"secret\":\"output-secret\"}' WHERE workflow_run_id = $1")
                .bind(run_id.as_uuid()).execute(database.repository.pool()).await.unwrap();
            let (status, graph) = graph_api_request(
                app.clone(),
                Request::get(format!("/v1/workflows/{run_id}/graph"))
                    .body(Body::empty())
                    .unwrap(),
            )
            .await;
            assert_eq!(status, StatusCode::OK);
            assert_eq!(
                graph,
                json!({"workflow_id":run_id, "nodes":[
                    {"step_id":ids[0], "name":"join", "ordinal":0, "depends_on": if explicit { vec![ids[2]] } else { vec![] }},
                    {"step_id":ids[1], "name":"left", "ordinal":1, "depends_on": if explicit { vec![] } else { vec![ids[0]] }},
                    {"step_id":ids[2], "name":"right", "ordinal":2, "depends_on": if explicit { vec![] } else { vec![ids[1]] }}
                ]})
            );
            assert!(!graph.to_string().contains("secret"));
            let mode: String =
                sqlx::query_scalar("SELECT execution_mode FROM workflow_runs WHERE id = $1")
                    .bind(run_id.as_uuid())
                    .fetch_one(database.repository.pool())
                    .await
                    .unwrap();
            assert_eq!(mode, if remote { "REMOTE" } else { "LOCAL" });
        }
        let (status, body) = graph_api_request(
            app.clone(),
            graph_api_post(json!([
                {"name":"generated-first", "handler_id":"json.identity"},
                {"name":"generated-second", "handler_id":"json.identity"}
            ])),
        )
        .await;
        assert_eq!(status, StatusCode::CREATED);
        let run_id = body["id"].as_str().unwrap().parse().unwrap();
        let graph = database
            .repository
            .get_workflow_graph(run_id)
            .await
            .unwrap();
        assert_eq!(graph[1].depends_on, vec![graph[0].id]);

        let (status, body) = graph_api_request(
            app,
            graph_api_post(json!([
                {"id":StepId::new(), "name":"first-root", "handler_id":"json.identity", "depends_on":[]},
                {"id":StepId::new(), "name":"second-root", "handler_id":"json.identity", "depends_on":[]}
            ])),
        ).await;
        assert_eq!(status, StatusCode::CREATED);
        let graph = database
            .repository
            .get_workflow_graph(body["id"].as_str().unwrap().parse().unwrap())
            .await
            .unwrap();
        assert!(graph.iter().all(|node| node.depends_on.is_empty()));
    }
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_graph_api_enforces_execution_handler_allowlists_before_persistence() {
    use agentrix_coordinator::{
        app::build_router_with_execution,
        config::WorkflowExecutionMode,
        execution::{WorkerReadiness, reference_handlers},
    };
    let database = support::TestDatabase::migrated().await;
    database.provision_test_operator().await;
    let mut handlers = reference_handlers().unwrap();
    handlers
        .register(
            "local.only",
            |input: serde_json::Value| async move { Ok(input) },
        )
        .unwrap();
    for remote in [false, true] {
        let mut config = AppConfig {
            execution_mode: if remote {
                WorkflowExecutionMode::Remote
            } else {
                WorkflowExecutionMode::Enabled
            },
            ..AppConfig::default()
        };
        config.worker_control.python_handler_allowlist = vec!["python.safe".to_owned()];
        let app = build_router_with_execution(
            config,
            Some(database.repository.clone()),
            handlers.clone(),
            WorkerReadiness::default(),
        );
        for handler in [
            None,
            Some("unknown.secret"),
            Some("python.not_allowed"),
            Some(if remote { "local.only" } else { "python.safe" }),
        ] {
            let before: (i64, i64) = sqlx::query_as("SELECT (SELECT count(*) FROM workflow_runs), (SELECT count(*) FROM workflow_events)")
                .fetch_one(database.repository.pool()).await.unwrap();
            let (status, body) = graph_api_request(
                app.clone(),
                graph_api_post(json!([
                    {"id":StepId::new(), "name":"rejected", "handler_id":handler, "depends_on":[]}
                ])),
            )
            .await;
            assert_eq!(status, StatusCode::BAD_REQUEST, "{body}");
            assert_eq!(body["error"]["code"], "invalid_workflow");
            assert!(!body.to_string().contains("secret"));
            let after: (i64, i64) = sqlx::query_as("SELECT (SELECT count(*) FROM workflow_runs), (SELECT count(*) FROM workflow_events)")
                .fetch_one(database.repository.pool()).await.unwrap();
            assert_eq!(after, before);
        }
        let (status, _) = graph_api_request(app.clone(), graph_api_post(json!([]))).await;
        assert_eq!(status, StatusCode::BAD_REQUEST);
        let (status, body) = graph_api_request(app, graph_api_post(json!([
            {"id":StepId::new(), "name":"allowed", "handler_id":if remote { "python.safe" } else { "local.only" }, "depends_on":[]}
        ]))).await;
        assert_eq!(status, StatusCode::CREATED, "{body}");
    }
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_graph_api_rejects_invalid_definitions_without_persisting_runs_or_events() {
    let database = support::TestDatabase::migrated().await;
    database.provision_test_operator().await;
    let app = build_router_with_repository(AppConfig::default(), Some(database.repository.clone()));
    let first = StepId::new();
    let second = StepId::new();
    let foreign = StepId::new();
    database
        .repository
        .create_workflow(graph_workflow(RunId::new(), &[foreign]))
        .await
        .unwrap();
    let base = json!([
        {"id":first, "name":"first", "depends_on":[]},
        {"id":second, "name":"second", "depends_on":[]}
    ]);
    let mut invalid_cases = Vec::new();
    for invalid in [
        json!(null),
        json!("secret"),
        json!({}),
        json!([null]),
        json!(["not-a-uuid-secret"]),
    ] {
        let mut steps = base.clone();
        steps[0]["depends_on"] = invalid;
        invalid_cases.push(steps);
    }
    for dependency in [first, foreign, StepId::new()] {
        let mut steps = base.clone();
        steps[0]["depends_on"] = json!([dependency]);
        invalid_cases.push(steps);
    }
    let mut cycle = base.clone();
    cycle[0]["depends_on"] = json!([second]);
    cycle[1]["depends_on"] = json!([first]);
    invalid_cases.push(cycle);
    let mut duplicate_edge = base.clone();
    duplicate_edge[1]["depends_on"] = json!([first, first]);
    invalid_cases.push(duplicate_edge);
    let mut duplicate_id = base.clone();
    duplicate_id[1]["id"] = json!(first);
    invalid_cases.push(duplicate_id);
    for field in ["depends_on", "id"] {
        let mut steps = base.clone();
        steps[0].as_object_mut().unwrap().remove(field);
        invalid_cases.push(steps);
    }
    let mut null_id = base.clone();
    null_id[0]["id"] = json!(null);
    invalid_cases.push(null_id);
    let mut invalid_retry = base.clone();
    invalid_retry[0]["retry_policy"] = json!({"max_attempts":0});
    invalid_cases.push(invalid_retry);
    invalid_cases.push(json!(
        (0..257)
            .map(|index| json!({"id":StepId::new(),"name":format!("step-{index}"),"depends_on":[]}))
            .collect::<Vec<_>>()
    ));
    for steps in invalid_cases {
        let before: (i64, i64, i64, i64) = sqlx::query_as("SELECT (SELECT count(*) FROM workflow_runs), (SELECT count(*) FROM workflow_steps), (SELECT count(*) FROM workflow_events), (SELECT count(*) FROM workflow_step_dependencies)")
            .fetch_one(database.repository.pool()).await.unwrap();
        let (status, body) = graph_api_request(app.clone(), graph_api_post(steps.clone())).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{steps}: {body}");
        assert!(body["error"]["code"].is_string());
        assert!(!body.to_string().contains("secret"));
        let after: (i64, i64, i64, i64) = sqlx::query_as("SELECT (SELECT count(*) FROM workflow_runs), (SELECT count(*) FROM workflow_steps), (SELECT count(*) FROM workflow_events), (SELECT count(*) FROM workflow_step_dependencies)")
            .fetch_one(database.repository.pool()).await.unwrap();
        assert_eq!(after, before);
    }
    database.cleanup().await;
}

#[tokio::test]
async fn strict_replay_restores_completed_owner_bound_outputs_and_rejects_incomplete_runs() {
    let database = support::TestDatabase::migrated().await;
    let operator_token = database.provision_test_operator().await;
    let owner_id: uuid::Uuid = sqlx::query_scalar(
        "SELECT credential_id FROM local_operator_authority WHERE singleton = TRUE",
    )
    .fetch_one(database.repository.pool())
    .await
    .unwrap();
    let ids = [StepId::new(), StepId::new()];
    let graph = WorkflowGraphCreate::new(
        WorkflowCreate {
            id: RunId::new(),
            name: "strict replay source".to_owned(),
            input: json!({"question":"What is Agentrix?"}),
            steps: vec![
                StepCreate {
                    id: ids[0],
                    name: "model response".to_owned(),
                    handler_id: Some("python.agentrix.llm_model_call".to_owned()),
                    input: Some(json!({"credential_id":uuid::Uuid::new_v4(),"provider_id":"groq","model_id":"agentrix-local-openai-v1","user_prompt":"What is Agentrix?"})),
                    retry_policy: RetryPolicy::default(),
                },
                StepCreate {
                    id: ids[1],
                    name: "answer".to_owned(),
                    handler_id: Some("python.agentrix.workflow_output".to_owned()),
                    input: Some(json!({"value":"Agentrix is local-first."})),
                    retry_policy: RetryPolicy::default(),
                },
            ],
        },
        vec![(ids[1], ids[0])],
    )
    .unwrap()
    .with_dataflow_version(0)
    .with_owner(owner_id);
    let original = database
        .repository
        .create_workflow_graph(graph)
        .await
        .unwrap();
    sqlx::query("UPDATE workflow_runs SET status = 'COMPLETED', output = NULL, completed_at = clock_timestamp() WHERE id = $1")
        .bind(original.id.as_uuid())
        .execute(database.repository.pool()).await.unwrap();
    for (step_id, output) in [
        (
            ids[0],
            json!({"text":"Agentrix local result.","provider_id":"groq","model_id":"agentrix-local-openai-v1","input_tokens":10,"output_tokens":4}),
        ),
        (ids[1], json!({"result":"Agentrix is local-first."})),
    ] {
        sqlx::query("UPDATE workflow_steps SET status = 'COMPLETED', output = $3, completed_at = clock_timestamp() WHERE workflow_run_id = $1 AND id = $2")
            .bind(original.id.as_uuid()).bind(step_id.as_uuid()).bind(output)
            .execute(database.repository.pool()).await.unwrap();
    }

    let model_attempt_id = uuid::Uuid::new_v4();
    let model_worker_id = uuid::Uuid::new_v4();
    let model_credential_id = uuid::Uuid::new_v4();
    let model_resolved_input = json!({"provider_id":"groq","model_id":"agentrix-local-openai-v1","user_prompt":"What is Agentrix?"});
    sqlx::query("INSERT INTO workflow_step_attempts (id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, lease_expires_at, completed_at, resolved_input) VALUES ($1,$2,$3,1,$4,1,'SUCCEEDED',clock_timestamp(),clock_timestamp(),$5)")
        .bind(model_attempt_id)
        .bind(original.id.as_uuid())
        .bind(ids[0].as_uuid())
        .bind(model_worker_id)
        .bind(&model_resolved_input)
        .execute(database.repository.pool()).await.unwrap();
    let model_output = json!({"text":"Agentrix local result.","provider_id":"groq","model_id":"agentrix-local-openai-v1","input_tokens":10,"output_tokens":4});
    sqlx::query("INSERT INTO workflow_inference_attempts (workflow_run_id, step_id, step_attempt_id, owner_credential_id, credential_id, provider_id, model_id, status, worker_id, worker_registration_generation, fencing_token, request_id, input_tokens, output_tokens, latency_ms, sanitized_result, finish_reason, dispatched_at, completed_at) VALUES ($1,$2,$3,$4,$5,'groq','agentrix-local-openai-v1','SUCCEEDED',$6,1,1,'replay-fixture-request',10,4,2,$7,'stop',clock_timestamp(),clock_timestamp())")
        .bind(original.id.as_uuid())
        .bind(ids[0].as_uuid())
        .bind(model_attempt_id)
        .bind(owner_id)
        .bind(model_credential_id)
        .bind(model_worker_id)
        .bind(&model_output)
        .execute(database.repository.pool()).await.unwrap();
    let output_attempt_id = uuid::Uuid::new_v4();
    sqlx::query("INSERT INTO workflow_step_attempts (id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, lease_expires_at, completed_at, resolved_input) VALUES ($1,$2,$3,1,$4,1,'SUCCEEDED',clock_timestamp(),clock_timestamp(),$5)")
        .bind(output_attempt_id)
        .bind(original.id.as_uuid())
        .bind(ids[1].as_uuid())
        .bind(model_worker_id)
        .bind(json!({"value":"Agentrix is local-first."}))
        .execute(database.repository.pool()).await.unwrap();

    let app = build_router_with_repository(
        AppConfig {
            persistence_mode: PersistenceMode::Postgres,
            ..AppConfig::default()
        },
        Some(database.repository.clone()),
    );
    let replay_request = || {
        Request::post(format!("/v1/workflows/{}/replay", original.id))
            .header("authorization", format!("Bearer {operator_token}"))
            .body(Body::empty())
            .unwrap()
    };
    let (status, body) = graph_api_request(app.clone(), replay_request()).await;
    assert_eq!(status, StatusCode::CREATED, "{body}");
    let replay_id: RunId = body["replay"]["replay_workflow_id"]
        .as_str()
        .unwrap()
        .parse()
        .unwrap();
    assert_eq!(body["replay"]["original_workflow_id"], json!(original.id));
    assert_eq!(body["workflow"]["status"], "COMPLETED");
    assert_eq!(
        body["replay"]["recording_sha256"].as_str().unwrap().len(),
        64
    );
    let replay_output: Option<serde_json::Value> = sqlx::query_scalar(
        "SELECT output FROM workflow_runs WHERE id = $1 AND owner_credential_id = $2",
    )
    .bind(replay_id.as_uuid())
    .bind(owner_id)
    .fetch_optional(database.repository.pool())
    .await
    .unwrap();
    assert_eq!(
        replay_output,
        Some(json!({"result":"Agentrix is local-first."}))
    );
    let replay_inference_count: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM workflow_inference_attempts WHERE workflow_run_id = $1",
    )
    .bind(replay_id.as_uuid())
    .fetch_one(database.repository.pool())
    .await
    .unwrap();
    assert_eq!(
        replay_inference_count, 0,
        "strict replay must restore the recorded model output without creating a provider attempt"
    );
    let replay_manifest: serde_json::Value = sqlx::query_scalar(
        "SELECT recording_manifest FROM workflow_replay_records WHERE replay_workflow_id = $1 AND owner_credential_id = $2",
    )
    .bind(replay_id.as_uuid())
    .bind(owner_id)
    .fetch_one(database.repository.pool())
    .await
    .unwrap();
    assert_eq!(
        replay_manifest["steps"][0]["resolved_input"],
        model_resolved_input
    );
    assert_eq!(
        replay_manifest["steps"][0]["inference"][2],
        "replay-fixture-request"
    );
    let replay_graph = database
        .repository
        .get_workflow_graph(replay_id)
        .await
        .unwrap();
    assert_eq!(replay_graph.len(), 2);
    assert_eq!(replay_graph[1].depends_on, vec![replay_graph[0].id]);
    let audit = database
        .repository
        .get_strict_replay(replay_id, owner_id)
        .await
        .unwrap();
    assert_eq!(audit.original_workflow_id, original.id);
    assert!(
        database
            .repository
            .get_strict_replay(replay_id, uuid::Uuid::new_v4())
            .await
            .is_err()
    );
    sqlx::query("UPDATE workflow_steps SET output = '{\"tampered\":true}'::jsonb WHERE workflow_run_id = $1 AND id = $2")
        .bind(replay_id.as_uuid())
        .bind(replay_graph[0].id.as_uuid())
        .execute(database.repository.pool()).await.unwrap();
    assert!(matches!(
        database
            .repository
            .get_strict_replay(replay_id, owner_id)
            .await,
        Err(PersistenceError::ReplayNotEligible)
    ));
    sqlx::query("UPDATE workflow_steps SET output = $3 WHERE workflow_run_id = $1 AND id = $2")
        .bind(replay_id.as_uuid())
        .bind(replay_graph[0].id.as_uuid())
        .bind(&model_output)
        .execute(database.repository.pool())
        .await
        .unwrap();

    let incomplete = database
        .repository
        .create_workflow_graph(
            WorkflowGraphCreate::new(
                WorkflowCreate {
                    id: RunId::new(),
                    name: "incomplete source".to_owned(),
                    input: json!({}),
                    steps: vec![StepCreate {
                        id: StepId::new(),
                        name: "pending".to_owned(),
                        handler_id: Some("json.identity".to_owned()),
                        input: Some(json!({})),
                        retry_policy: RetryPolicy::default(),
                    }],
                },
                vec![],
            )
            .unwrap()
            .with_owner(owner_id),
        )
        .await
        .unwrap();
    let response = app
        .oneshot(
            Request::post(format!("/v1/workflows/{}/replay", incomplete.id))
                .header("authorization", format!("Bearer {operator_token}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::CONFLICT);
    let replay_count: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM workflow_replay_records WHERE original_workflow_id = $1",
    )
    .bind(incomplete.id.as_uuid())
    .fetch_one(database.repository.pool())
    .await
    .unwrap();
    assert_eq!(replay_count, 0);
    database.cleanup().await;
}

#[tokio::test]
async fn ambiguous_inference_recovery_is_owner_scoped_versioned_and_audited() {
    let database = support::TestDatabase::migrated().await;
    let operator_token = database.provision_test_operator().await;
    let owner_id: uuid::Uuid = sqlx::query_scalar(
        "SELECT credential_id FROM local_operator_authority WHERE singleton = TRUE",
    )
    .fetch_one(database.repository.pool())
    .await
    .unwrap();
    let workflow_id = RunId::new();
    let step_id = StepId::new();
    let attempt_id = uuid::Uuid::new_v4();
    let inference_id = uuid::Uuid::new_v4();
    let worker_id = uuid::Uuid::new_v4();
    let credential_id = uuid::Uuid::new_v4();
    let one_attempt_policy = RetryPolicy {
        max_attempts: 1,
        ..RetryPolicy::default()
    };
    let workflow = database
        .repository
        .create_remote_workflow_graph(
            WorkflowGraphCreate::new(
                WorkflowCreate {
                    id: workflow_id,
                    name: "ambiguous inference recovery".to_owned(),
                    input: json!({"question":"test"}),
                    steps: vec![StepCreate {
                        id: step_id,
                        name: "model call".to_owned(),
                        handler_id: Some("python.agentrix.llm_model_call".to_owned()),
                        input: Some(json!({"credential_id":credential_id,"provider_id":"groq","model_id":"test-model"})),
                        retry_policy: one_attempt_policy,
                    }],
                },
                vec![],
            )
            .unwrap()
            .with_owner(owner_id),
        )
        .await
        .unwrap();
    assert_eq!(workflow.id, workflow_id);

    let pool = database.repository.pool();
    sqlx::query("UPDATE workflow_runs SET status='NEEDS_ATTENTION' WHERE id=$1")
        .bind(workflow_id.as_uuid())
        .execute(pool)
        .await
        .unwrap();
    sqlx::query("UPDATE workflow_steps SET status='NEEDS_ATTENTION', error_code='external_effect_ambiguous', fencing_token=1 WHERE workflow_run_id=$1 AND id=$2")
        .bind(workflow_id.as_uuid())
        .bind(step_id.as_uuid())
        .execute(pool)
        .await
        .unwrap();
    sqlx::query("INSERT INTO workflow_step_attempts (id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, started_at, heartbeat_at, lease_expires_at, completed_at, outcome_category, retry_decision) VALUES ($1,$2,$3,1,$4,1,'AMBIGUOUS',clock_timestamp()-INTERVAL '1 minute',clock_timestamp()-INTERVAL '1 minute',clock_timestamp()-INTERVAL '30 seconds',clock_timestamp(),'AMBIGUOUS','BLOCKED_AMBIGUOUS')")
        .bind(attempt_id)
        .bind(workflow_id.as_uuid())
        .bind(step_id.as_uuid())
        .bind(worker_id)
        .execute(pool)
        .await
        .unwrap();
    sqlx::query("INSERT INTO workflow_inference_attempts (id, workflow_run_id, step_id, step_attempt_id, owner_credential_id, credential_id, provider_id, model_id, status, worker_id, worker_registration_generation, fencing_token, error_code, dispatched_at) VALUES ($1,$2,$3,$4,$5,$6,'groq','test-model','OUTCOME_UNKNOWN',$7,1,1,'provider_timeout',clock_timestamp())")
        .bind(inference_id)
        .bind(workflow_id.as_uuid())
        .bind(step_id.as_uuid())
        .bind(attempt_id)
        .bind(owner_id)
        .bind(credential_id)
        .bind(worker_id)
        .execute(pool)
        .await
        .unwrap();
    sqlx::query("INSERT INTO workflow_inference_events (inference_attempt_id,event_type,actor,metadata) VALUES ($1,'outcome_unknown','python_worker','{}')")
        .bind(inference_id)
        .execute(pool)
        .await
        .unwrap();
    let operation_key: uuid::Uuid = sqlx::query_scalar(
        "SELECT operation_key FROM workflow_steps WHERE workflow_run_id=$1 AND id=$2",
    )
    .bind(workflow_id.as_uuid())
    .bind(step_id.as_uuid())
    .fetch_one(pool)
    .await
    .unwrap();
    // The production ambiguity path persists this row together with the
    // OUTCOME_UNKNOWN inference attempt. Seed both records so this test
    // exercises the same state that completion must resolve transactionally.
    sqlx::query("INSERT INTO workflow_external_operations (workflow_run_id,step_id,operation_key,status,declared_attempt_id,last_attempt_id,evidence) VALUES ($1,$2,$3,'UNKNOWN',$4,$4,'{\"reason\":\"worker_lost_after_dispatch\"}'::jsonb)")
        .bind(workflow_id.as_uuid())
        .bind(step_id.as_uuid())
        .bind(operation_key)
        .bind(attempt_id)
        .execute(pool)
        .await
        .unwrap();

    let app = build_router_with_repository(
        AppConfig {
            persistence_mode: PersistenceMode::Postgres,
            ..AppConfig::default()
        },
        Some(database.repository.clone()),
    );
    let auth = format!("Bearer {operator_token}");
    let (status, _) = graph_api_request(
        app.clone(),
        Request::get("/v1/inference-attempts/ambiguous")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    let (status, listed) = graph_api_request(
        app.clone(),
        Request::get("/v1/inference-attempts/ambiguous")
            .header("authorization", &auth)
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{listed}");
    assert_eq!(listed["items"].as_array().unwrap().len(), 1);
    assert_eq!(listed["items"][0]["id"], json!(inference_id));
    assert_eq!(listed["items"][0]["dispatch_may_have_occurred"], true);

    let wrong_owner = database
        .repository
        .get_ambiguous_inference_attempt(inference_id, uuid::Uuid::new_v4())
        .await;
    assert!(matches!(wrong_owner, Err(PersistenceError::NotFound)));
    let (status, detail) = graph_api_request(
        app.clone(),
        Request::post(format!("/v1/inference-attempts/{inference_id}/recovery"))
            .header("authorization", &auth)
            .header("content-type", "application/json")
            .body(Body::from(json!({
                "expected_version": 0,
                "action": "authorize_retry",
                "reason": "Operator reviewed the ambiguous request and explicitly accepts a fresh attempt."
            }).to_string()))
            .unwrap(),
    ).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{detail}");

    let (status, detail) = graph_api_request(
        app.clone(),
        Request::post(format!("/v1/inference-attempts/{inference_id}/recovery"))
            .header("authorization", &auth)
            .header("content-type", "application/json")
            .body(Body::from(json!({
                "expected_version": 1,
                "action": "authorize_retry",
                "reason": "Operator reviewed the ambiguous request and explicitly accepts a fresh attempt."
            }).to_string()))
            .unwrap(),
    ).await;
    assert_eq!(status, StatusCode::OK, "{detail}");
    assert_eq!(detail["audit"].as_array().unwrap().len(), 2);
    assert_eq!(detail["audit"][1]["event_type"], "recovery_authorized");

    let worker_id = WorkerId::new();
    let worker_instance_id = uuid::Uuid::new_v4();
    let worker_credential = WorkerCredential::from_token("manual-retry-worker-token-0123456789");
    sqlx::query("INSERT INTO worker_registrations (worker_id, instance_id, authentication_fingerprint, protocol_version, runtime_version, capabilities, registration_request, registration_generation, lifecycle_status, lease_expires_at, event_sequence) VALUES ($1, $2, $3, 'worker-protocol/v1', 'integration-test', $4, '{}'::jsonb, 1, 'ACTIVE', clock_timestamp() + INTERVAL '1 hour', 1)")
        .bind(worker_id.as_uuid())
        .bind(worker_instance_id)
        .bind(worker_credential.fingerprint().as_slice())
        .bind(json!({
            "handler_ids":["python.agentrix.llm_model_call"],
            "runtime":"python",
            "protocol_features":["task_execution_v1","python_execution_v1"],
            "max_concurrency":1
        }))
        .execute(pool)
        .await
        .unwrap();
    let claim = database
        .repository
        .claim_next_remote_step(
            worker_id,
            1,
            worker_credential.fingerprint(),
            vec![],
            vec!["python.agentrix.llm_model_call".to_owned()],
            Duration::from_secs(30),
        )
        .await;
    let claim = match claim {
        Ok(Some(claim)) => claim,
        Ok(None) => {
            database.cleanup().await;
            panic!("explicitly authorized retry did not produce a worker assignment");
        }
        Err(error) => {
            database.cleanup().await;
            panic!("explicitly authorized retry claim failed: {error:?}");
        }
    };
    assert_eq!(claim.attempt_number, 2);
    let consumed: i64 = sqlx::query_scalar("SELECT count(*) FROM workflow_inference_events WHERE inference_attempt_id=$1 AND event_type='retry_authorization_consumed'")
        .bind(inference_id)
        .fetch_one(pool)
        .await
        .unwrap();
    assert_eq!(consumed, 1);
    let attempts_before_retry_dispatch: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM workflow_inference_attempts WHERE workflow_run_id=$1",
    )
    .bind(workflow_id.as_uuid())
    .fetch_one(pool)
    .await
    .unwrap();
    assert_eq!(
        attempts_before_retry_dispatch, 1,
        "authorizing a retry must not itself dispatch a provider request"
    );

    // Model a successful provider response from the newly authorized attempt.
    // The worker result is accepted only when this same attempt has a durable
    // SUCCEEDED inference record, then the earlier UNKNOWN effect is resolved.
    let retry_inference_id = uuid::Uuid::new_v4();
    let retry_output = json!({
        "text":"authorized retry result",
        "provider":"groq",
        "model":"test-model",
        "usage":{"input_tokens":3,"output_tokens":4},
        "request_id":"local-provider-request-retry"
    });
    sqlx::query("INSERT INTO workflow_inference_attempts (id, workflow_run_id, step_id, step_attempt_id, owner_credential_id, credential_id, provider_id, model_id, status, worker_id, worker_registration_generation, fencing_token, request_id, sanitized_result, dispatched_at, completed_at) VALUES ($1,$2,$3,$4,$5,$6,'groq','test-model','SUCCEEDED',$7,1,$8,'local-provider-request-retry',$9,clock_timestamp(),clock_timestamp())")
        .bind(retry_inference_id)
        .bind(workflow_id.as_uuid())
        .bind(step_id.as_uuid())
        .bind(claim.attempt_id)
        .bind(owner_id)
        .bind(credential_id)
        .bind(worker_id.as_uuid())
        .bind(claim.fencing_token)
        .bind(&retry_output)
        .execute(pool)
        .await
        .unwrap();
    let worker_fingerprint = worker_credential.fingerprint();
    let output_fingerprint: [u8; 32] =
        sha2::Sha256::digest(serde_json::to_vec(&retry_output).unwrap()).into();
    database
        .repository
        .complete_remote_step(
            RemoteTaskContext {
                worker_id: claim.worker_id,
                registration_generation: 1,
                attempt_id: claim.attempt_id,
                fencing_token: claim.fencing_token,
                authentication_fingerprint: worker_fingerprint,
                outcome_fingerprint: output_fingerprint,
            },
            retry_output.clone(),
        )
        .await
        .unwrap();
    let operation: (String, serde_json::Value, serde_json::Value) = sqlx::query_as(
        "SELECT status, result, evidence FROM workflow_external_operations WHERE workflow_run_id=$1 AND step_id=$2",
    )
    .bind(workflow_id.as_uuid())
    .bind(step_id.as_uuid())
    .fetch_one(pool)
    .await
    .unwrap();
    assert_eq!(operation.0, "CONFIRMED_APPLIED");
    assert_eq!(operation.1, retry_output);
    assert_eq!(
        operation.2["resolution"],
        "authorized_inference_retry_succeeded"
    );
    assert_eq!(
        operation.2["inference_attempt_id"],
        retry_inference_id.to_string()
    );
    let prior_status: String =
        sqlx::query_scalar("SELECT status FROM workflow_inference_attempts WHERE id=$1")
            .bind(inference_id)
            .fetch_one(pool)
            .await
            .unwrap();
    assert_eq!(prior_status, "OUTCOME_UNKNOWN");

    let (status, stale) = graph_api_request(
        app.clone(),
        Request::post(format!("/v1/inference-attempts/{inference_id}/recovery"))
            .header("authorization", &auth)
            .header("content-type", "application/json")
            .body(Body::from(json!({
                "expected_version": 1,
                "action": "acknowledge_unknown",
                "reason": "A stale operator decision must not overwrite the current recovery record."
            }).to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT, "{stale}");
    let (workflow_status, step_status, inference_status, inference_count): (String, String, String, i64) = sqlx::query_as(
        "SELECT w.status,s.status,i.status,(SELECT count(*) FROM workflow_inference_attempts WHERE workflow_run_id=w.id) FROM workflow_runs w JOIN workflow_steps s ON s.workflow_run_id=w.id JOIN workflow_inference_attempts i ON i.workflow_run_id=w.id WHERE w.id=$1",
    ).bind(workflow_id.as_uuid()).fetch_one(pool).await.unwrap();
    assert_eq!(
        (workflow_status.as_str(), step_status.as_str()),
        ("COMPLETED", "COMPLETED"),
        "the explicitly authorized successful retry must finalize its step and workflow"
    );
    assert_eq!(
        inference_status, "OUTCOME_UNKNOWN",
        "recovery must preserve the original ambiguous attempt"
    );
    assert_eq!(
        inference_count, 2,
        "the original and replacement attempts are both retained"
    );
    let (status, resolved) = graph_api_request(
        app,
        Request::get(format!("/v1/inference-attempts/{inference_id}/recovery"))
            .header("authorization", &auth)
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{resolved}");
    assert_eq!(resolved["attempt"]["status"], "OUTCOME_UNKNOWN");
    assert_eq!(
        resolved["attempt"]["replacement_attempt_id"],
        json!(retry_inference_id)
    );
    assert_eq!(
        resolved["attempt"]["replacement_attempt_status"],
        "SUCCEEDED"
    );
    assert_eq!(
        resolved["attempt"]["replacement_attempt_request_id"],
        "local-provider-request-retry"
    );
    assert!(resolved["attempt"]["replacement_attempt_updated_at"].is_string());
    assert_eq!(resolved["audit"].as_array().unwrap().len(), 3);
    assert_eq!(
        resolved["audit"][2]["event_type"],
        "retry_authorization_consumed"
    );
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_creation_without_operator_authority_cannot_create_a_run() {
    let database = support::TestDatabase::migrated().await;
    let app = build_router_with_repository(AppConfig::default(), Some(database.repository.clone()));
    let (status, body) = graph_api_request(
        app,
        Request::post("/v1/workflows")
            .header("content-type", "application/json")
            .body(Body::from(
                json!({"name":"anonymous","input":{},"steps":[]}).to_string(),
            ))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE, "{body}");
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM workflow_runs")
        .fetch_one(database.repository.pool())
        .await
        .unwrap();
    assert_eq!(count, 0);
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_graph_api_isolates_reads_and_distinguishes_empty_from_missing() {
    let database = support::TestDatabase::migrated().await;
    let app = build_router_with_repository(AppConfig::default(), Some(database.repository.clone()));
    let empty_id = RunId::new();
    database
        .repository
        .create_workflow(graph_workflow(empty_id, &[]))
        .await
        .unwrap();
    let isolated_id = RunId::new();
    let isolated_step = StepId::new();
    database
        .repository
        .create_workflow(graph_workflow(isolated_id, &[isolated_step]))
        .await
        .unwrap();
    let (status, body) = graph_api_request(
        app.clone(),
        Request::get(format!("/v1/workflows/{empty_id}/graph"))
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, json!({"workflow_id":empty_id, "nodes":[]}));
    let (status, body) = graph_api_request(
        app.clone(),
        Request::get(format!("/v1/workflows/{isolated_id}/graph"))
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["nodes"].as_array().unwrap().len(), 1);
    assert_eq!(body["nodes"][0]["step_id"], isolated_step.to_string());
    let (status, body) = graph_api_request(
        app.clone(),
        Request::get(format!("/v1/workflows/{}/graph", RunId::new()))
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body["error"]["code"], "not_found");
    let (status, body) = graph_api_request(
        app,
        Request::post(format!("/v1/workflows/{isolated_id}/graph"))
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::METHOD_NOT_ALLOWED);
    assert_eq!(body["error"]["code"], "method_not_allowed");
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_graph_migration_backfills_ordinal_predecessors_without_changing_steps() {
    let database = support::TestDatabase::new().await;
    let mut legacy_migrator = sqlx::migrate!("./migrations");
    legacy_migrator.migrations = std::borrow::Cow::Owned(
        legacy_migrator
            .iter()
            .filter(|migration| migration.version < 9)
            .cloned()
            .collect(),
    );
    legacy_migrator
        .run(database.repository.pool())
        .await
        .unwrap();
    let run_id = RunId::new();
    let isolated_run_id = RunId::new();
    let step_ids = [StepId::new(), StepId::new(), StepId::new()];
    for id in [run_id, isolated_run_id] {
        sqlx::query("INSERT INTO workflow_runs (id, name, status, input) VALUES ($1, 'legacy', 'PENDING', '{}')")
            .bind(id.as_uuid())
            .execute(database.repository.pool())
            .await
            .unwrap();
    }
    // Gaps and insertion order must not change the ordinal predecessor relation.
    for index in [2usize, 0, 1] {
        sqlx::query("INSERT INTO workflow_steps (id, workflow_run_id, ordinal, name, status) VALUES ($1, $2, $3, $4, 'PENDING')")
            .bind(step_ids[index].as_uuid())
            .bind(run_id.as_uuid())
            .bind([2, 7, 11][index])
            .bind(format!("legacy-{index}"))
            .execute(database.repository.pool())
            .await
            .unwrap();
    }
    sqlx::query("INSERT INTO workflow_steps (id, workflow_run_id, ordinal, name, status) VALUES ($1, $2, 0, 'isolated-root', 'PENDING')")
        .bind(StepId::new().as_uuid())
        .bind(isolated_run_id.as_uuid())
        .execute(database.repository.pool())
        .await
        .unwrap();
    let before: Vec<serde_json::Value> = sqlx::query_scalar(
        "SELECT to_jsonb(s) FROM workflow_steps s ORDER BY workflow_run_id, ordinal",
    )
    .fetch_all(database.repository.pool())
    .await
    .unwrap();

    database.repository.apply_migrations().await.unwrap();
    database.repository.apply_migrations().await.unwrap();
    let edges: Vec<(uuid::Uuid, uuid::Uuid)> = sqlx::query_as(
        "SELECT d.step_id, d.depends_on_step_id FROM workflow_step_dependencies d JOIN workflow_steps s ON s.id = d.step_id ORDER BY s.ordinal",
    )
    .fetch_all(database.repository.pool())
    .await
    .unwrap();
    assert_eq!(
        edges,
        vec![
            (step_ids[1].as_uuid(), step_ids[0].as_uuid()),
            (step_ids[2].as_uuid(), step_ids[1].as_uuid()),
        ]
    );
    let after: Vec<serde_json::Value> = sqlx::query_scalar(
        "SELECT to_jsonb(s) FROM workflow_steps s ORDER BY workflow_run_id, ordinal",
    )
    .fetch_all(database.repository.pool())
    .await
    .unwrap();
    assert_eq!(after, before);
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_graph_database_rejects_cross_workflow_missing_self_and_duplicate_edges() {
    let database = support::TestDatabase::migrated().await;
    let first_run = RunId::new();
    let second_run = RunId::new();
    let first = StepId::new();
    let second = StepId::new();
    let foreign = StepId::new();
    for (run_id, steps) in [
        (first_run, vec![first, second]),
        (second_run, vec![foreign]),
    ] {
        database
            .repository
            .create_workflow(graph_workflow(run_id, &steps))
            .await
            .unwrap();
    }
    for (run_id, step_id, dependency, code) in [
        (first_run, first, foreign, "23503"),
        (second_run, first, foreign, "23503"),
        (first_run, first, StepId::new(), "23503"),
        (first_run, StepId::new(), first, "23503"),
        (first_run, first, first, "23514"),
        (first_run, second, first, "23505"),
    ] {
        let error = sqlx::query("INSERT INTO workflow_step_dependencies (workflow_run_id, step_id, depends_on_step_id) VALUES ($1, $2, $3)")
            .bind(run_id.as_uuid())
            .bind(step_id.as_uuid())
            .bind(dependency.as_uuid())
            .execute(database.repository.pool())
            .await
            .unwrap_err();
        assert_eq!(
            error.as_database_error().unwrap().code().as_deref(),
            Some(code)
        );
    }
    database.cleanup().await;
}

fn graph_workflow(id: RunId, steps: &[StepId]) -> WorkflowCreate {
    WorkflowCreate {
        id,
        name: "graph-test".to_owned(),
        input: json!({"secret": "must-not-appear-in-graph"}),
        steps: steps
            .iter()
            .enumerate()
            .map(|(ordinal, id)| StepCreate {
                id: *id,
                name: format!("node-{ordinal}"),
                handler_id: Some("json.identity".to_owned()),
                input: Some(json!({"secret": "step-payload"})),
                retry_policy: RetryPolicy::default(),
            })
            .collect(),
    }
}

#[tokio::test]
async fn workflow_graph_preserves_explicit_roots_forward_edges_and_ordinal_read_order() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let join = StepId::new();
    let left = StepId::new();
    let right = StepId::new();
    database
        .repository
        .create_workflow_graph(
            WorkflowGraphCreate::new(
                graph_workflow(run_id, &[join, left, right]),
                vec![(join, right), (join, left)],
            )
            .unwrap(),
        )
        .await
        .unwrap();

    let graph = database
        .repository
        .get_workflow_graph(run_id)
        .await
        .unwrap();
    assert_eq!(
        graph.iter().map(|node| node.id).collect::<Vec<_>>(),
        [join, left, right]
    );
    assert_eq!(
        graph.iter().map(|node| node.ordinal).collect::<Vec<_>>(),
        [0, 1, 2]
    );
    assert_eq!(graph[0].name, "node-0");
    assert_eq!(graph[0].depends_on, vec![left, right]);
    assert!(graph[1].depends_on.is_empty());
    assert!(graph[2].depends_on.is_empty());
    let projection = serde_json::to_value(&graph).unwrap();
    for node in projection.as_array().unwrap() {
        assert_eq!(node.as_object().unwrap().len(), 4);
        assert!(node.get("input").is_none());
        assert!(node.get("output").is_none());
    }
    assert!(!projection.to_string().contains("secret"));
    let events = database
        .repository
        .list_events(run_id, 10, None)
        .await
        .unwrap();
    assert_eq!(events.len(), 4);
    assert_eq!(events[0].event_type, "workflow.created");
    database.cleanup().await;
}

#[tokio::test]
async fn versioned_dataflow_resolves_run_scoped_outputs_and_persists_each_attempt_input() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let source = StepId::new();
    let consumer = StepId::new();
    let workflow = WorkflowCreate {
        id: run_id,
        name: "typed-dataflow".to_owned(),
        input: json!({"question": "What does the source say?"}),
        steps: vec![
            StepCreate {
                id: source,
                name: "retrieval".to_owned(),
                handler_id: Some("json.identity".to_owned()),
                input: Some(json!({"query": "literal"})),
                retry_policy: RetryPolicy::default(),
            },
            StepCreate {
                id: consumer,
                name: "model".to_owned(),
                handler_id: Some("json.identity".to_owned()),
                input: Some(json!({
                    "question": {"$agentrix_ref": {
                        "version": 1,
                        "source": {"kind": "workflow_input", "path": ["question"]},
                        "expected_type": "string"
                    }},
                    "evidence": {"$agentrix_ref": {
                        "version": 1,
                        "source": {"kind": "step_output", "step_id": source, "path": ["passages"]},
                        "expected_type": "array"
                    }}
                })),
                retry_policy: RetryPolicy::default(),
            },
        ],
    };
    let graph = WorkflowGraphCreate::new(workflow, vec![(consumer, source)])
        .unwrap()
        .with_dataflow_version(1);
    database
        .repository
        .create_workflow_graph(graph)
        .await
        .unwrap();

    let worker = WorkerId::new();
    let first = database
        .repository
        .claim_next_step(worker, Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(first.step_id, source);
    database
        .repository
        .complete_step(&first, json!({"passages": ["retrieved evidence"]}))
        .await
        .unwrap();

    let second = database
        .repository
        .claim_next_step(worker, Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(second.step_id, consumer);
    let expected = json!({
        "question": "What does the source say?",
        "evidence": ["retrieved evidence"]
    });
    assert_eq!(second.input, Some(expected.clone()));
    let persisted: Option<serde_json::Value> =
        sqlx::query_scalar("SELECT resolved_input FROM workflow_step_attempts WHERE id = $1")
            .bind(second.attempt_id)
            .fetch_one(database.repository.pool())
            .await
            .unwrap();
    assert_eq!(persisted, Some(expected));
    database.cleanup().await;
}

#[tokio::test]
async fn missing_dataflow_output_fails_the_durable_run_instead_of_repolling_forever() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let source = StepId::new();
    let consumer = StepId::new();
    let workflow = WorkflowCreate {
        id: run_id,
        name: "missing-dataflow-value".to_owned(),
        input: json!({}),
        steps: vec![
            StepCreate {
                id: source,
                name: "source".to_owned(),
                handler_id: Some("json.identity".to_owned()),
                input: Some(json!({"ok": true})),
                retry_policy: RetryPolicy::default(),
            },
            StepCreate {
                id: consumer,
                name: "consumer".to_owned(),
                handler_id: Some("json.identity".to_owned()),
                input: Some(json!({"missing": {"$agentrix_ref": {
                    "version": 1,
                    "source": {"kind": "step_output", "step_id": source, "path": ["absent"]}
                }}})),
                retry_policy: RetryPolicy::default(),
            },
        ],
    };
    database
        .repository
        .create_workflow_graph(
            WorkflowGraphCreate::new(workflow, vec![(consumer, source)])
                .unwrap()
                .with_dataflow_version(1),
        )
        .await
        .unwrap();

    let worker = WorkerId::new();
    let first = database
        .repository
        .claim_next_step(worker, Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    database
        .repository
        .complete_step(&first, json!({"present": true}))
        .await
        .unwrap();
    assert!(
        database
            .repository
            .claim_next_step(worker, Duration::from_secs(30))
            .await
            .unwrap()
            .is_none()
    );

    let run_status: String = sqlx::query_scalar("SELECT status FROM workflow_runs WHERE id = $1")
        .bind(run_id.as_uuid())
        .fetch_one(database.repository.pool())
        .await
        .unwrap();
    let (step_status, error_code): (String, Option<String>) = sqlx::query_as(
        "SELECT status, error_code FROM workflow_steps WHERE workflow_run_id = $1 AND id = $2",
    )
    .bind(run_id.as_uuid())
    .bind(consumer.as_uuid())
    .fetch_one(database.repository.pool())
    .await
    .unwrap();
    assert_eq!(run_status, "FAILED");
    assert_eq!(step_status, "FAILED");
    assert_eq!(error_code.as_deref(), Some("data_reference_invalid"));
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_graph_empty_edges_remain_roots_while_legacy_creation_builds_chains() {
    let database = support::TestDatabase::migrated().await;
    for remote in [false, true] {
        for legacy in [false, true] {
            let run_id = RunId::new();
            let ids = [StepId::new(), StepId::new(), StepId::new()];
            let workflow = graph_workflow(run_id, &ids);
            match (remote, legacy) {
                (false, false) => {
                    database
                        .repository
                        .create_workflow_graph(WorkflowGraphCreate::new(workflow, vec![]).unwrap())
                        .await
                }
                (true, false) => {
                    database
                        .repository
                        .create_remote_workflow_graph(
                            WorkflowGraphCreate::new(workflow, vec![]).unwrap(),
                        )
                        .await
                }
                (false, true) => database.repository.create_workflow(workflow).await,
                (true, true) => database.repository.create_remote_workflow(workflow).await,
            }
            .unwrap();
            let graph = database
                .repository
                .get_workflow_graph(run_id)
                .await
                .unwrap();
            let expected = if legacy {
                vec![vec![], vec![ids[0]], vec![ids[1]]]
            } else {
                vec![vec![], vec![], vec![]]
            };
            assert_eq!(
                graph
                    .iter()
                    .map(|node| node.depends_on.clone())
                    .collect::<Vec<_>>(),
                expected
            );
            let mode: String =
                sqlx::query_scalar("SELECT execution_mode FROM workflow_runs WHERE id = $1")
                    .bind(run_id.as_uuid())
                    .fetch_one(database.repository.pool())
                    .await
                    .unwrap();
            assert_eq!(mode, if remote { "REMOTE" } else { "LOCAL" });
        }
    }
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_owner_is_persisted_immutably_and_legacy_runs_remain_ownerless() {
    let database = support::TestDatabase::migrated().await;
    let owner = uuid::Uuid::new_v4();
    let owned_id = RunId::new();
    let step_id = StepId::new();
    let graph = WorkflowGraphCreate::new(
        WorkflowCreate {
            id: owned_id,
            name: "owned-run".to_owned(),
            input: json!({"question":"safe"}),
            steps: vec![StepCreate {
                id: step_id,
                name: "identity".to_owned(),
                handler_id: Some("json.identity".to_owned()),
                input: Some(json!({"value":1})),
                retry_policy: RetryPolicy::default(),
            }],
        },
        vec![],
    )
    .unwrap()
    .with_owner(owner);
    database
        .repository
        .create_workflow_graph(graph)
        .await
        .unwrap();
    let persisted_owner: Option<uuid::Uuid> =
        sqlx::query_scalar("SELECT owner_credential_id FROM workflow_runs WHERE id = $1")
            .bind(owned_id.as_uuid())
            .fetch_one(database.repository.pool())
            .await
            .unwrap();
    assert_eq!(persisted_owner, Some(owner));

    let mutation = sqlx::query("UPDATE workflow_runs SET owner_credential_id = $2 WHERE id = $1")
        .bind(owned_id.as_uuid())
        .bind(uuid::Uuid::new_v4())
        .execute(database.repository.pool())
        .await;
    assert!(mutation.is_err(), "workflow owner must be immutable");
    let owner_after: Option<uuid::Uuid> =
        sqlx::query_scalar("SELECT owner_credential_id FROM workflow_runs WHERE id = $1")
            .bind(owned_id.as_uuid())
            .fetch_one(database.repository.pool())
            .await
            .unwrap();
    assert_eq!(owner_after, Some(owner));

    let legacy_id = RunId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: legacy_id,
            name: "legacy-ownerless".to_owned(),
            input: json!({}),
            steps: vec![],
        })
        .await
        .unwrap();
    let legacy_owner: Option<uuid::Uuid> =
        sqlx::query_scalar("SELECT owner_credential_id FROM workflow_runs WHERE id = $1")
            .bind(legacy_id.as_uuid())
            .fetch_one(database.repository.pool())
            .await
            .unwrap();
    assert_eq!(legacy_owner, None);
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_graph_read_distinguishes_empty_and_missing_and_supports_the_step_limit() {
    let database = support::TestDatabase::migrated().await;
    let empty_id = RunId::new();
    database
        .repository
        .create_workflow_graph(
            WorkflowGraphCreate::new(graph_workflow(empty_id, &[]), vec![]).unwrap(),
        )
        .await
        .unwrap();
    assert!(
        database
            .repository
            .get_workflow_graph(empty_id)
            .await
            .unwrap()
            .is_empty()
    );
    assert_eq!(
        database.repository.get_workflow_graph(RunId::new()).await,
        Err(PersistenceError::NotFound)
    );
    let ids: Vec<_> = (0..256).map(|_| StepId::new()).collect();
    let run_id = RunId::new();
    database
        .repository
        .create_workflow_graph(
            WorkflowGraphCreate::new(graph_workflow(run_id, &ids), vec![]).unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(
        database
            .repository
            .get_workflow_graph(run_id)
            .await
            .unwrap()
            .len(),
        256
    );
    let oversized_id = RunId::new();
    let ids: Vec<_> = (0..257).map(|_| StepId::new()).collect();
    assert_eq!(
        database
            .repository
            .create_workflow_graph(
                WorkflowGraphCreate::new(graph_workflow(oversized_id, &ids), vec![]).unwrap()
            )
            .await,
        Err(PersistenceError::TooManySteps)
    );
    assert_eq!(
        database.repository.get_workflow(oversized_id).await,
        Err(PersistenceError::NotFound)
    );
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_graph_creation_failure_rolls_back_nodes_edges_and_events() {
    let database = support::TestDatabase::migrated().await;
    let existing = StepId::new();
    database
        .repository
        .create_workflow(graph_workflow(RunId::new(), &[existing]))
        .await
        .unwrap();
    let run_id = RunId::new();
    let new_node = StepId::new();
    let result = database
        .repository
        .create_workflow_graph(
            WorkflowGraphCreate::new(
                graph_workflow(run_id, &[new_node, existing]),
                vec![(existing, new_node)],
            )
            .unwrap(),
        )
        .await;
    assert_eq!(result, Err(PersistenceError::DuplicateStepId));
    assert_eq!(
        database.repository.get_workflow(run_id).await,
        Err(PersistenceError::NotFound)
    );
    // A dependency-write failure occurs after node and event insertion.
    sqlx::raw_sql(
        "CREATE FUNCTION reject_test_dependency() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'injected dependency write failure'; END; $$; CREATE TRIGGER reject_test_dependency BEFORE INSERT ON workflow_step_dependencies FOR EACH ROW EXECUTE FUNCTION reject_test_dependency();",
    )
    .execute(database.repository.pool())
    .await
    .unwrap();
    let dependency = StepId::new();
    let result = database
        .repository
        .create_workflow_graph(
            WorkflowGraphCreate::new(
                graph_workflow(run_id, &[new_node, dependency]),
                vec![(new_node, dependency)],
            )
            .unwrap(),
        )
        .await;
    assert_eq!(result, Err(PersistenceError::Database));
    assert_eq!(
        database.repository.get_workflow(run_id).await,
        Err(PersistenceError::NotFound)
    );
    for table in [
        "workflow_steps",
        "workflow_step_dependencies",
        "workflow_events",
    ] {
        let count: i64 = sqlx::query_scalar(&format!(
            "SELECT count(*) FROM {table} WHERE workflow_run_id = $1"
        ))
        .bind(run_id.as_uuid())
        .fetch_one(database.repository.pool())
        .await
        .unwrap();
        assert_eq!(count, 0);
    }
    database.cleanup().await;
}

#[test]
fn workflow_graph_input_rejects_invalid_edges_before_persistence() {
    use agentrix_core::workflow_graph::WorkflowGraphError;
    let first = StepId::new();
    let second = StepId::new();
    let absent = StepId::new();
    for (edges, expected) in [
        (vec![(first, absent)], WorkflowGraphError::MissingDependency),
        (vec![(absent, first)], WorkflowGraphError::MissingDependency),
        (vec![(first, first)], WorkflowGraphError::SelfDependency),
        (
            vec![(second, first), (second, first)],
            WorkflowGraphError::DuplicateEdge,
        ),
        (
            vec![(first, second), (second, first)],
            WorkflowGraphError::Cycle,
        ),
    ] {
        assert_eq!(
            WorkflowGraphCreate::new(graph_workflow(RunId::new(), &[first, second]), edges)
                .unwrap_err(),
            expected
        );
    }
    assert_eq!(
        WorkflowGraphCreate::new(graph_workflow(RunId::new(), &[first, first]), vec![])
            .unwrap_err(),
        WorkflowGraphError::DuplicateNode
    );
}

#[tokio::test]
async fn migrations_apply_idempotently() {
    let database = support::TestDatabase::new().await;
    assert!(matches!(
        database.repository.verify_migrations().await,
        Err(PersistenceError::Migration)
    ));
    database.repository.apply_migrations().await.unwrap();
    database.repository.apply_migrations().await.unwrap();
    database.repository.verify_migrations().await.unwrap();

    assert!(database.repository.ping().await.is_ok());
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_steps_and_creation_events_commit_together_in_order() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let first_step = StepId::new();
    let second_step = StepId::new();
    let created = database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "refund-check".to_owned(),
            input: json!({"order_id": "o-17"}),
            steps: vec![
                StepCreate {
                    id: first_step,
                    name: "load-order".to_owned(),
                    handler_id: None,
                    input: Some(json!({"source": "fixture"})),
                    retry_policy: Default::default(),
                },
                StepCreate {
                    id: second_step,
                    name: "check-policy".to_owned(),
                    handler_id: None,
                    input: None,
                    retry_policy: Default::default(),
                },
            ],
        })
        .await
        .unwrap();

    assert_eq!(created.id, run_id);
    assert_eq!(created.status, WorkflowStatus::Pending);
    assert_eq!(created.version, 1);
    assert_eq!(created.input, json!({"order_id": "o-17"}));

    let steps = database.repository.list_steps(run_id, 50, 0).await.unwrap();
    assert_eq!(steps.len(), 2);
    assert_eq!(steps[0].id, first_step);
    assert_eq!(steps[1].id, second_step);

    let events = database
        .repository
        .list_events(run_id, 50, None)
        .await
        .unwrap();
    assert_eq!(
        events
            .iter()
            .map(|event| event.sequence)
            .collect::<Vec<_>>(),
        [1, 2, 3]
    );
    assert_eq!(events[0].event_type, "workflow.created");
    assert_eq!(events[1].event_type, "step.created");
    assert_eq!(events[1].step_id, Some(first_step));
    assert_eq!(events[2].step_id, Some(second_step));
    let mutation =
        sqlx::query("UPDATE workflow_events SET metadata = '{\"changed\":true}' WHERE id = $1")
            .bind(events[0].id)
            .execute(database.repository.pool())
            .await;
    assert!(mutation.is_err(), "event history must be append-only");

    database.cleanup().await;
}

#[tokio::test]
async fn duplicate_step_ids_are_rejected_without_creating_a_run() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let duplicate_step_id = StepId::new();
    let error = database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "invalid-duplicate-ids".to_owned(),
            input: json!({}),
            steps: vec![
                StepCreate {
                    id: duplicate_step_id,
                    name: "first".to_owned(),
                    handler_id: None,
                    input: None,
                    retry_policy: Default::default(),
                },
                StepCreate {
                    id: duplicate_step_id,
                    name: "second".to_owned(),
                    handler_id: None,
                    input: None,
                    retry_policy: Default::default(),
                },
            ],
        })
        .await
        .unwrap_err();

    assert!(matches!(error, PersistenceError::DuplicateStepId));
    assert!(matches!(
        database.repository.get_workflow(run_id).await,
        Err(PersistenceError::NotFound)
    ));
    database.cleanup().await;
}

#[tokio::test]
async fn duplicate_step_names_are_rejected() {
    let database = support::TestDatabase::migrated().await;
    let error = database
        .repository
        .create_workflow(WorkflowCreate {
            id: RunId::new(),
            name: "duplicate-step-names".to_owned(),
            input: json!({}),
            steps: vec![
                StepCreate {
                    id: StepId::new(),
                    name: "same-name".to_owned(),
                    handler_id: None,
                    input: None,
                    retry_policy: Default::default(),
                },
                StepCreate {
                    id: StepId::new(),
                    name: "same-name".to_owned(),
                    handler_id: None,
                    input: None,
                    retry_policy: Default::default(),
                },
            ],
        })
        .await
        .unwrap_err();

    assert!(matches!(error, PersistenceError::DuplicateStepName));
    database.cleanup().await;
}

#[tokio::test]
async fn database_step_id_conflict_rolls_back_entire_workflow_creation() {
    let database = support::TestDatabase::migrated().await;
    let first_run_id = RunId::new();
    let shared_step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: first_run_id,
            name: "first-run".to_owned(),
            input: json!({}),
            steps: vec![StepCreate {
                id: shared_step_id,
                name: "first-step".to_owned(),
                handler_id: None,
                input: None,
                retry_policy: Default::default(),
            }],
        })
        .await
        .unwrap();

    let second_run_id = RunId::new();
    let result = database
        .repository
        .create_workflow(WorkflowCreate {
            id: second_run_id,
            name: "must-roll-back".to_owned(),
            input: json!({}),
            steps: vec![StepCreate {
                id: shared_step_id,
                name: "duplicate-across-runs".to_owned(),
                handler_id: None,
                input: None,
                retry_policy: Default::default(),
            }],
        })
        .await;
    assert!(matches!(result, Err(PersistenceError::DuplicateStepId)));
    assert!(matches!(
        database.repository.get_workflow(second_run_id).await,
        Err(PersistenceError::NotFound)
    ));
    assert_eq!(
        database
            .repository
            .list_events(first_run_id, 50, None)
            .await
            .unwrap()
            .len(),
        2
    );
    database.cleanup().await;
}

#[tokio::test]
async fn encrypted_provider_credentials_are_owner_scoped_and_replaceable() {
    use agentrix_coordinator::provider_credentials::{self, CredentialCipher, CredentialMetadata};
    use chrono::Utc;
    use std::collections::BTreeMap;
    use uuid::Uuid;

    let database = support::TestDatabase::migrated().await;
    let cipher = CredentialCipher::from_hex_key(&"a".repeat(64)).unwrap();
    let owner = Uuid::new_v4();
    let other_owner = Uuid::new_v4();
    let id = Uuid::new_v4();
    let secret = b"synthetic-provider-key-do-not-use";
    let encrypted = cipher
        .encrypt(id, owner, "openai", secret)
        .expect("encrypts a synthetic secret");
    let metadata = CredentialMetadata {
        id,
        provider_id: "openai".to_owned(),
        display_name: "Synthetic OpenAI".to_owned(),
        model_id: "test-model".to_owned(),
        status: "configured".to_owned(),
        verification_level: "configured".to_owned(),
        last_error_code: None,
        created_at: Utc::now(),
        updated_at: Utc::now(),
        last_verified_at: None,
        has_credential: true,
    };
    let created = provider_credentials::create_credential(
        database.repository.pool(),
        owner,
        &metadata,
        &encrypted,
    )
    .await
    .unwrap();
    assert!(created.has_credential);
    assert_eq!(
        provider_credentials::list_metadata(database.repository.pool(), other_owner)
            .await
            .unwrap()
            .len(),
        0
    );
    let stored: (Vec<u8>, Vec<u8>, i16) = sqlx::query_as(
        "SELECT ciphertext, nonce, key_version FROM provider_credentials WHERE id = $1",
    )
    .bind(id)
    .fetch_one(database.repository.pool())
    .await
    .unwrap();
    assert!(
        !stored
            .0
            .windows(secret.len())
            .any(|window| window == secret)
    );
    assert_eq!(stored.1.len(), 12);
    assert_eq!(stored.2, 1);
    assert!(
        !serde_json::to_string(&created)
            .unwrap()
            .contains("synthetic-provider-key")
    );

    let rotating_cipher =
        CredentialCipher::from_keyring(2, BTreeMap::from([(1, [0xaa; 32]), (2, [0xbb; 32])]))
            .unwrap();
    assert_eq!(
        provider_credentials::rotate_owner_credentials(
            database.repository.pool(),
            owner,
            &rotating_cipher,
        )
        .await
        .unwrap(),
        1
    );
    let (rotated_ciphertext, rotated_nonce, rotated_version): (Vec<u8>, Vec<u8>, i16) =
        sqlx::query_as(
            "SELECT ciphertext, nonce, key_version FROM provider_credentials WHERE id = $1",
        )
        .bind(id)
        .fetch_one(database.repository.pool())
        .await
        .unwrap();
    assert_eq!(rotated_version, 2);
    let rotated_nonce: [u8; 12] = rotated_nonce.try_into().unwrap();
    assert_eq!(
        rotating_cipher
            .decrypt(
                id,
                owner,
                "openai",
                rotated_version,
                rotated_nonce,
                &rotated_ciphertext,
            )
            .unwrap(),
        secret
    );

    let replacement = b"replacement-synthetic-provider-key";
    let encrypted_replacement = rotating_cipher
        .encrypt(id, owner, "openai", replacement)
        .expect("encrypts replacement");
    let updated = provider_credentials::update_credential(
        database.repository.pool(),
        owner,
        id,
        "Synthetic OpenAI",
        "new-test-model",
        Some(&encrypted_replacement),
    )
    .await
    .unwrap()
    .expect("owner can replace credential");
    assert_eq!(updated.model_id, "new-test-model");
    assert!(
        !provider_credentials::delete_credential(database.repository.pool(), other_owner, id)
            .await
            .unwrap()
    );
    assert!(
        provider_credentials::delete_credential(database.repository.pool(), owner, id)
            .await
            .unwrap()
    );
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_transitions_update_state_and_append_events_atomically() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "transition-run".to_owned(),
            input: json!({}),
            steps: vec![],
        })
        .await
        .unwrap();

    let running = database
        .repository
        .transition_workflow(run_id, 1, WorkflowStatus::Running, None, None)
        .await
        .unwrap();
    assert_eq!(running.status, WorkflowStatus::Running);
    assert_eq!(running.version, 2);

    let repeated = database
        .repository
        .transition_workflow(run_id, 2, WorkflowStatus::Running, None, None)
        .await
        .unwrap();
    assert_eq!(repeated.version, 2);

    let completed = database
        .repository
        .transition_workflow(
            run_id,
            2,
            WorkflowStatus::Completed,
            Some(json!({"ok": true})),
            None,
        )
        .await
        .unwrap();
    assert_eq!(completed.status, WorkflowStatus::Completed);
    assert_eq!(completed.version, 3);
    assert_eq!(completed.output, Some(json!({"ok": true})));

    let conflict = database
        .repository
        .transition_workflow(run_id, 2, WorkflowStatus::Failed, None, None)
        .await
        .unwrap_err();
    assert!(matches!(conflict, PersistenceError::VersionConflict));

    let illegal = database
        .repository
        .transition_workflow(run_id, 3, WorkflowStatus::Failed, None, None)
        .await
        .unwrap_err();
    assert!(matches!(illegal, PersistenceError::InvalidTransition));

    let events = database
        .repository
        .list_events(run_id, 50, None)
        .await
        .unwrap();
    assert_eq!(events.len(), 3);
    assert_eq!(
        events
            .iter()
            .map(|event| event.sequence)
            .collect::<Vec<_>>(),
        [1, 2, 3]
    );
    assert_eq!(events[1].new_status.as_deref(), Some("RUNNING"));
    assert_eq!(events[2].new_status.as_deref(), Some("COMPLETED"));
    database.cleanup().await;
}

#[tokio::test]
async fn step_transitions_are_ordered_with_workflow_events() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "step-transition-run".to_owned(),
            input: json!({}),
            steps: vec![StepCreate {
                id: step_id,
                name: "step-one".to_owned(),
                handler_id: None,
                input: None,
                retry_policy: Default::default(),
            }],
        })
        .await
        .unwrap();
    let pending_workflow_step_change = database
        .repository
        .transition_step(run_id, step_id, 1, StepStatus::Running, None, None)
        .await
        .unwrap_err();
    assert!(matches!(
        pending_workflow_step_change,
        PersistenceError::InvalidTransition
    ));
    database
        .repository
        .transition_workflow(run_id, 1, WorkflowStatus::Running, None, None)
        .await
        .unwrap();

    let running = database
        .repository
        .transition_step(run_id, step_id, 1, StepStatus::Running, None, None)
        .await
        .unwrap();
    assert_eq!(running.status, StepStatus::Running);
    assert_eq!(running.version, 2);
    let claim = database
        .repository
        .claim_next_step(WorkerId::new(), Duration::from_secs(30))
        .await
        .unwrap()
        .unwrap();
    let completed = database
        .repository
        .complete_step(&claim, json!({"ok": true}))
        .await
        .unwrap();
    assert_eq!(completed.status, StepStatus::Completed);
    assert_eq!(completed.output, Some(json!({"ok": true})));

    let events = database
        .repository
        .list_events(run_id, 50, None)
        .await
        .unwrap();
    assert!(
        events
            .windows(2)
            .all(|pair| pair[0].sequence < pair[1].sequence)
    );
    assert_eq!(events[2].event_type, "workflow.transitioned");
    assert_eq!(events[3].step_id, Some(step_id));
    assert!(
        events
            .iter()
            .any(|event| event.event_type == "step.completed")
    );
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Completed
    );
    let terminal_transition = database
        .repository
        .transition_step(run_id, step_id, 3, StepStatus::Failed, None, None)
        .await
        .unwrap_err();
    assert!(matches!(
        terminal_transition,
        PersistenceError::InvalidTransition
    ));
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_transition_rolls_back_when_event_append_fails() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "rollback-transition".to_owned(),
            input: json!({}),
            steps: vec![],
        })
        .await
        .unwrap();
    sqlx::query(
        "CREATE FUNCTION fail_workflow_transition_event() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.event_type = 'workflow.transitioned' THEN RAISE EXCEPTION 'forced rollback'; END IF; RETURN NEW; END; $$",
    )
    .execute(database.repository.pool())
    .await
    .unwrap();
    sqlx::query(
        "CREATE TRIGGER fail_workflow_transition BEFORE INSERT ON workflow_events FOR EACH ROW EXECUTE FUNCTION fail_workflow_transition_event()",
    )
    .execute(database.repository.pool())
    .await
    .unwrap();

    let error = database
        .repository
        .transition_workflow(run_id, 1, WorkflowStatus::Running, None, None)
        .await
        .unwrap_err();
    assert!(matches!(error, PersistenceError::Database));
    let workflow = database.repository.get_workflow(run_id).await.unwrap();
    assert_eq!(workflow.status, WorkflowStatus::Pending);
    assert_eq!(workflow.version, 1);
    assert_eq!(
        database
            .repository
            .list_events(run_id, 50, None)
            .await
            .unwrap()
            .len(),
        1
    );
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_http_routes_create_and_query_without_echoing_input() {
    let database = support::TestDatabase::migrated().await;
    database.provision_test_operator().await;
    let config = AppConfig {
        persistence_mode: PersistenceMode::Postgres,
        ..AppConfig::default()
    };
    let app = build_router_with_repository(config, Some(database.repository.clone()));

    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/v1/workflows")
                .header("content-type", "application/json")
                .header(
                    "authorization",
                    format!("Bearer agx_op_v1_{}", "1".repeat(64)),
                )
                .body(Body::from(
                    r#"{"name":"http-run","input":{"api_token":"do-not-echo"},"steps":[{"name":"fetch"}]}"#,
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::CREATED);
    let response_body = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
    let response_json: serde_json::Value = serde_json::from_slice(&response_body).unwrap();
    assert!(!response_json.to_string().contains("do-not-echo"));
    let run_id = response_json["id"].as_str().unwrap();
    let authenticated_owner = database
        .repository
        .operator_authority()
        .await
        .unwrap()
        .unwrap()
        .0;
    let persisted_owner: Option<uuid::Uuid> =
        sqlx::query_scalar("SELECT owner_credential_id FROM workflow_runs WHERE id = $1")
            .bind(run_id.parse::<RunId>().unwrap().as_uuid())
            .fetch_one(database.repository.pool())
            .await
            .unwrap();
    assert_eq!(persisted_owner, Some(authenticated_owner));
    let step_id = database
        .repository
        .list_steps(run_id.parse().unwrap(), 10, 0)
        .await
        .unwrap()[0]
        .id;

    let workflow_response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!("/v1/workflows/{run_id}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(workflow_response.status(), StatusCode::OK);
    let steps_response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!("/v1/workflows/{run_id}/steps?limit=1&offset=0"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(steps_response.status(), StatusCode::OK);
    let steps_body = to_bytes(steps_response.into_body(), 1024 * 1024)
        .await
        .unwrap();
    let steps_json: serde_json::Value = serde_json::from_slice(&steps_body).unwrap();
    assert_eq!(steps_json[0]["id"], step_id.to_string());
    assert!(steps_json[0].get("input").is_none());

    let events_response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!("/v1/workflows/{run_id}/events?limit=1"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(events_response.status(), StatusCode::OK);
    let first_event_body = to_bytes(events_response.into_body(), 1024 * 1024)
        .await
        .unwrap();
    let first_event: serde_json::Value = serde_json::from_slice(&first_event_body).unwrap();
    assert_eq!(first_event[0]["sequence"], 1);
    let next_event = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!(
                    "/v1/workflows/{run_id}/events?limit=1&after_sequence=1"
                ))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    let next_event_body = to_bytes(next_event.into_body(), 1024 * 1024).await.unwrap();
    let next_event_json: serde_json::Value = serde_json::from_slice(&next_event_body).unwrap();
    assert_eq!(next_event_json[0]["sequence"], 2);
    let malformed_id = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/v1/workflows/not-a-uuid")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(malformed_id.status(), StatusCode::BAD_REQUEST);

    let invalid_page = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!("/v1/workflows/{run_id}/events?offset=0"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(invalid_page.status(), StatusCode::BAD_REQUEST);

    let unknown_field = app
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/v1/workflows")
                .header("content-type", "application/json")
                .header(
                    "authorization",
                    format!("Bearer agx_op_v1_{}", "1".repeat(64)),
                )
                .body(Body::from(
                    r#"{"name":"invalid","input":{},"untrusted":"never echo this"}"#,
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(unknown_field.status(), StatusCode::BAD_REQUEST);
    let unknown_body = to_bytes(unknown_field.into_body(), 1024).await.unwrap();
    assert!(!String::from_utf8_lossy(&unknown_body).contains("never echo this"));
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_http_route_rejects_oversized_authenticated_payload() {
    let database = support::TestDatabase::migrated().await;
    let operator_token = database.provision_test_operator().await;
    let config = AppConfig {
        persistence_mode: PersistenceMode::Postgres,
        ..AppConfig::default()
    };
    let app = build_router_with_repository(config, Some(database.repository.clone()));
    let payload = json!({
        "name": "oversized",
        "input": "x".repeat(2 * 1024 * 1024),
        "steps": []
    });
    let request = Request::post("/v1/workflows")
        .header("content-type", "application/json")
        .header("authorization", format!("Bearer {operator_token}"))
        .body(Body::from(payload.to_string()))
        .unwrap();
    let (status, body) = graph_api_request(app, request).await;
    assert_eq!(status, StatusCode::PAYLOAD_TOO_LARGE);
    assert_eq!(body["error"]["code"], "payload_too_large");
    database.cleanup().await;
}

#[tokio::test]
async fn persistent_readiness_degrades_when_database_pool_is_closed() {
    let database = support::TestDatabase::migrated().await;
    let config = AppConfig {
        persistence_mode: PersistenceMode::Postgres,
        ..AppConfig::default()
    };
    let app = build_router_with_repository(config, Some(database.repository.clone()));
    database.repository.close().await;
    let response = app
        .oneshot(
            Request::builder()
                .uri("/health/ready")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_creation_rejects_oversized_aggregate_payloads() {
    let database = support::TestDatabase::migrated().await;
    let too_large = "s".repeat(1_048_000);
    let result = database
        .repository
        .create_workflow(WorkflowCreate {
            id: RunId::new(),
            name: "oversized-payload".to_owned(),
            input: json!({"payload": too_large}),
            steps: vec![StepCreate {
                id: StepId::new(),
                name: "large-step-input".to_owned(),
                handler_id: None,
                input: Some(json!({"padding": "x".repeat(100_000)})),
                retry_policy: Default::default(),
            }],
        })
        .await;
    assert!(matches!(result, Err(PersistenceError::PayloadTooLarge)));
    database.cleanup().await;
}

#[tokio::test]
async fn concurrent_workflow_transitions_have_one_winner_for_a_version() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "concurrent-run".to_owned(),
            input: json!({}),
            steps: vec![],
        })
        .await
        .unwrap();

    let first_repository = database.repository.clone();
    let second_repository = database.repository.clone();
    let (first, second) = tokio::join!(
        first_repository.transition_workflow(run_id, 1, WorkflowStatus::Running, None, None),
        second_repository.transition_workflow(run_id, 1, WorkflowStatus::Running, None, None),
    );
    assert_eq!(usize::from(first.is_ok()) + usize::from(second.is_ok()), 1);
    assert!(matches!(
        if first.is_err() {
            first.unwrap_err()
        } else {
            second.unwrap_err()
        },
        PersistenceError::VersionConflict | PersistenceError::InvalidTransition
    ));
    let events = database
        .repository
        .list_events(run_id, 50, None)
        .await
        .unwrap();
    assert_eq!(events.len(), 2);
    assert_eq!(events[1].sequence, 2);
    database.cleanup().await;
}

#[tokio::test]
async fn generic_transition_apis_reject_cancellation_without_execution_cleanup() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let first_step_id = StepId::new();
    let second_step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "guarded-cancellation".to_owned(),
            input: json!({}),
            steps: vec![
                StepCreate {
                    id: first_step_id,
                    name: "first".to_owned(),
                    handler_id: Some("json.identity".to_owned()),
                    input: Some(json!({})),
                    retry_policy: RetryPolicy::default(),
                },
                StepCreate {
                    id: second_step_id,
                    name: "second".to_owned(),
                    handler_id: Some("json.identity".to_owned()),
                    input: Some(json!({})),
                    retry_policy: RetryPolicy::default(),
                },
            ],
        })
        .await
        .unwrap();
    database
        .repository
        .transition_workflow(run_id, 1, WorkflowStatus::Running, None, None)
        .await
        .unwrap();

    assert!(matches!(
        database
            .repository
            .transition_step(run_id, second_step_id, 1, StepStatus::Cancelled, None, None,)
            .await,
        Err(PersistenceError::InvalidTransition)
    ));
    assert!(matches!(
        database
            .repository
            .transition_workflow(run_id, 2, WorkflowStatus::Cancelled, None, None)
            .await,
        Err(PersistenceError::InvalidTransition)
    ));
    assert!(matches!(
        database
            .repository
            .transition_workflow(run_id, 2, WorkflowStatus::Completed, None, None)
            .await,
        Err(PersistenceError::InvalidTransition)
    ));
    assert!(matches!(
        database
            .repository
            .transition_step(run_id, first_step_id, 1, StepStatus::Completed, None, None)
            .await,
        Err(PersistenceError::InvalidTransition)
    ));
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Running
    );
    let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    assert_eq!(steps[0].status, StepStatus::Pending);
    assert_eq!(steps[1].status, StepStatus::Pending);

    let cancelled = database.repository.cancel_workflow(run_id).await.unwrap();
    assert_eq!(cancelled.status, WorkflowStatus::Cancelled);
    let steps = database.repository.list_steps(run_id, 10, 0).await.unwrap();
    assert!(
        steps
            .iter()
            .all(|step| step.status == StepStatus::Cancelled)
    );
    let events = database
        .repository
        .list_events(run_id, 50, None)
        .await
        .unwrap();
    assert!(
        events
            .windows(2)
            .all(|pair| pair[0].sequence < pair[1].sequence)
    );
    database.cleanup().await;
}

#[tokio::test]
async fn workflow_metadata_survives_repository_recreation() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: "durable-run".to_owned(),
            input: json!({"stable": true}),
            steps: vec![],
        })
        .await
        .unwrap();

    let pool = database.repository.pool().clone();
    let reopened = WorkflowRepository::new(pool);
    let recovered = reopened.get_workflow(run_id).await.unwrap();
    assert_eq!(recovered.input, json!({"stable": true}));
    assert_eq!(
        reopened.list_events(run_id, 50, None).await.unwrap().len(),
        1
    );
    database.cleanup().await;
}

#[tokio::test]
async fn coordinator_restart_keeps_workflow_queryable() {
    let database = support::TestDatabase::migrated().await;
    database.provision_test_operator().await;
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    drop(listener);

    let mut coordinator = start_coordinator(address, &database.connection_url());
    wait_until_ready(address, &mut coordinator).await;
    assert!(
        http_request(address, "GET", "/health/live", None)
            .await
            .unwrap()
            .starts_with("HTTP/1.1 200")
    );
    assert!(
        http_request(address, "GET", "/version", None)
            .await
            .unwrap()
            .contains(r#""version":"0.1.0""#)
    );
    let created = http_request(
        address,
        "POST",
        "/v1/workflows",
        Some(
            r#"{"name":"restart-proof","input":{"persisted":true},"steps":[{"name":"step-survives-restart","input":{"checkpoint":"untouched"}}]}"#,
        ),
    )
    .await
    .unwrap();
    assert!(created.starts_with("HTTP/1.1 201"), "{created}");
    let body = created.split("\r\n\r\n").nth(1).unwrap();
    let response: serde_json::Value = serde_json::from_str(body).unwrap();
    let run_id = response["id"].as_str().unwrap();

    stop_coordinator(&mut coordinator);
    coordinator = start_coordinator(address, &database.connection_url());
    wait_until_ready(address, &mut coordinator).await;
    let recovered = http_request(address, "GET", &format!("/v1/workflows/{run_id}"), None)
        .await
        .unwrap();
    assert!(recovered.starts_with("HTTP/1.1 200"), "{recovered}");
    assert!(recovered.contains(r#""name":"restart-proof""#));
    assert!(recovered.contains(r#""status":"PENDING""#));
    let steps = http_request(
        address,
        "GET",
        &format!("/v1/workflows/{run_id}/steps"),
        None,
    )
    .await
    .unwrap();
    assert!(steps.starts_with("HTTP/1.1 200"));
    assert!(steps.contains(r#""name":"step-survives-restart""#));
    let history = http_request(
        address,
        "GET",
        &format!("/v1/workflows/{run_id}/events"),
        None,
    )
    .await
    .unwrap();
    assert!(history.starts_with("HTTP/1.1 200"));
    assert!(history.contains(r#""event_type":"workflow.created""#));

    stop_coordinator(&mut coordinator);
    database.cleanup().await;
}

struct CoordinatorProcess(Child);

impl Drop for CoordinatorProcess {
    fn drop(&mut self) {
        if self.0.try_wait().ok().flatten().is_none() {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
}

fn start_coordinator(address: SocketAddr, database_url: &str) -> CoordinatorProcess {
    CoordinatorProcess(
        Command::new(env!("CARGO_BIN_EXE_agentrix-coordinator"))
            .env("AGENTRIX_HTTP_ADDR", address.to_string())
            .env("AGENTRIX_PERSISTENCE_MODE", "postgres")
            .env("AGENTRIX_DATABASE_URL", database_url)
            .env("AGENTRIX_LOG_FORMAT", "json")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("start coordinator against isolated test schema"),
    )
}

async fn wait_until_ready(address: SocketAddr, child: &mut CoordinatorProcess) {
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        if let Ok(response) = http_request(address, "GET", "/health/ready", None).await
            && response.starts_with("HTTP/1.1 200")
        {
            return;
        }
        assert!(
            child.0.try_wait().unwrap().is_none(),
            "coordinator exited before becoming ready"
        );
        assert!(
            Instant::now() < deadline,
            "coordinator did not become ready"
        );
        sleep(Duration::from_millis(50)).await;
    }
}

fn stop_coordinator(child: &mut CoordinatorProcess) {
    let _ = child.0.kill();
    let _ = child.0.wait();
}

async fn http_request(
    address: SocketAddr,
    method: &str,
    path: &str,
    body: Option<&str>,
) -> Result<String, std::io::Error> {
    let mut stream = TcpStream::connect(address).await?;
    let body = body.unwrap_or("");
    let request = format!(
        "{method} {path} HTTP/1.1\r\nHost: {address}\r\nConnection: close\r\nContent-Type: application/json\r\nAuthorization: Bearer agx_op_v1_{}\r\nContent-Length: {}\r\n\r\n{body}",
        "1".repeat(64),
        body.len()
    );
    stream.write_all(request.as_bytes()).await?;
    let mut response = String::new();
    stream.read_to_string(&mut response).await?;
    Ok(response)
}

#[tokio::test]
async fn external_operation_http_resolution_is_versioned_and_hides_operation_key() {
    let database = support::TestDatabase::migrated().await;
    let run_id = RunId::new();
    let step_id = StepId::new();
    database
        .repository
        .create_workflow(WorkflowCreate {
            id: run_id,
            name: format!("resolution-{run_id}"),
            input: json!({}),
            steps: vec![StepCreate {
                id: step_id,
                name: "refund".to_owned(),
                handler_id: Some("test.refund".to_owned()),
                input: Some(json!({})),
                retry_policy: RetryPolicy::default(),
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
    database
        .repository
        .mark_handler_invocation_started(&claim)
        .await
        .unwrap();
    database
        .repository
        .declare_external_operation(&claim)
        .await
        .unwrap();
    database
        .repository
        .fail_step_with_retry(
            &claim,
            AttemptStatus::Failed,
            "provider_timeout",
            ExecutionErrorCategory::Timeout,
            AttemptOutcomeCategory::Ambiguous,
            false,
        )
        .await
        .unwrap();
    let operation = database
        .repository
        .get_external_operation(run_id, step_id)
        .await
        .unwrap();
    assert_eq!(operation.status, ExternalOperationStatus::Unknown);

    let app = build_router_with_repository(
        AppConfig {
            persistence_mode: PersistenceMode::Postgres,
            ..AppConfig::default()
        },
        Some(database.repository.clone()),
    );
    let operation_path = format!("/v1/workflows/{run_id}/steps/{step_id}/external-operation");
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(&operation_path)
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let response_body = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
    let response_json: serde_json::Value = serde_json::from_slice(&response_body).unwrap();
    assert_eq!(response_json["status"], "UNKNOWN");
    assert!(response_json.get("operation_key").is_none());

    let resolution_request = json!({
        "expected_version": operation.version,
        "status": "CONFIRMED_APPLIED",
        "result": {"refund_id": "refund-1"},
        "evidence": {"operator_ticket": "CASE-1"}
    });
    let resolve_path = format!("/v1/workflows/{run_id}/steps/{step_id}/resolve");
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method("POST")
                .uri(&resolve_path)
                .header("content-type", "application/json")
                .body(Body::from(resolution_request.to_string()))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(
        database
            .repository
            .get_workflow(run_id)
            .await
            .unwrap()
            .status,
        WorkflowStatus::Completed
    );

    let response = app
        .oneshot(
            Request::builder()
                .method("POST")
                .uri(&resolve_path)
                .header("content-type", "application/json")
                .body(Body::from(resolution_request.to_string()))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::CONFLICT);
    database.cleanup().await;
}

#[tokio::test]
async fn attempt_credential_resolution_and_inference_completion_are_lease_bound() {
    use agentrix_coordinator::persistence::{WorkflowCreate, WorkflowGraphCreate};
    use agentrix_core::retry::RetryPolicy;
    use uuid::Uuid;

    let database = support::TestDatabase::migrated().await;
    let pool = database.repository.pool();
    let owner_id = Uuid::new_v4();
    let other_owner_id = Uuid::new_v4();
    let worker_id = WorkerId::new();
    let worker_instance_id = Uuid::new_v4();
    let worker_token = "w".repeat(64);
    let worker_credential = WorkerCredential::from_token(&worker_token);
    let handler_id = "python.agentrix.llm_model_call";
    let worker_generation = 1_i64;
    let fencing_token = 1_i64;
    let workflow_id = RunId::new();
    let step_id = StepId::new();
    let attempt_id = Uuid::new_v4();
    let credential_id = Uuid::new_v4();
    let other_credential_id = Uuid::new_v4();
    let model_id = "openai/gpt-oss-120b";
    let api_key_canary = b"provider-canary-attempt-scope";
    let cipher = CredentialCipher::from_hex_key(&"31".repeat(32)).unwrap();
    let encrypted = cipher
        .encrypt(credential_id, owner_id, "groq", api_key_canary)
        .unwrap();
    let other_encrypted = cipher
        .encrypt(other_credential_id, other_owner_id, "groq", api_key_canary)
        .unwrap();

    let step_input = json!({
        "credential_id": credential_id,
        "provider_id": "groq",
        "model_id": model_id,
        "user_prompt": "Say hello."
    });
    let workflow = WorkflowCreate {
        id: workflow_id,
        name: "lease-bound-provider-test".to_owned(),
        input: json!({"question":"hello"}),
        steps: vec![StepCreate {
            id: step_id,
            name: "model".to_owned(),
            handler_id: Some(handler_id.to_owned()),
            input: Some(step_input.clone()),
            retry_policy: RetryPolicy::default(),
        }],
    };
    let graph = WorkflowGraphCreate::new(workflow, vec![])
        .unwrap()
        .with_owner(owner_id);
    database
        .repository
        .create_remote_workflow_graph(graph)
        .await
        .unwrap();

    sqlx::query("INSERT INTO provider_credentials (id, owner_credential_id, provider_id, display_name, model_id, ciphertext, nonce, key_version) VALUES ($1, $2, 'groq', 'Test model', $3, $4, $5, $6), ($7, $8, 'groq', 'Other owner model', $3, $9, $10, $11)")
        .bind(credential_id)
        .bind(owner_id)
        .bind(model_id)
        .bind(&encrypted.ciphertext)
        .bind(encrypted.nonce.as_slice())
        .bind(encrypted.key_version)
        .bind(other_credential_id)
        .bind(other_owner_id)
        .bind(&other_encrypted.ciphertext)
        .bind(other_encrypted.nonce.as_slice())
        .bind(other_encrypted.key_version)
        .execute(pool)
        .await
        .unwrap();
    sqlx::query("INSERT INTO worker_registrations (worker_id, instance_id, authentication_fingerprint, protocol_version, runtime_version, capabilities, registration_request, registration_generation, lifecycle_status, lease_expires_at, event_sequence) VALUES ($1, $2, $3, 'worker-protocol/v1', 'integration-test', $4, '{}'::jsonb, $5, 'ACTIVE', clock_timestamp() + INTERVAL '1 hour', 1)")
        .bind(worker_id.as_uuid())
        .bind(worker_instance_id)
        .bind(worker_credential.fingerprint().as_slice())
        .bind(json!({"handler_ids":[handler_id],"runtime":"python"}))
        .bind(worker_generation)
        .execute(pool)
        .await
        .unwrap();
    sqlx::query("UPDATE workflow_runs SET status = 'RUNNING', completed_at = NULL WHERE id = $1")
        .bind(workflow_id.as_uuid())
        .execute(pool)
        .await
        .unwrap();
    sqlx::query("INSERT INTO workflow_step_attempts (id, workflow_run_id, step_id, attempt_number, worker_id, fencing_token, status, lease_expires_at, worker_registration_generation, resolved_input, handler_started_at) VALUES ($1, $2, $3, 1, $4, $5, 'RUNNING', clock_timestamp() + INTERVAL '10 minutes', $6, $7, clock_timestamp())")
        .bind(attempt_id)
        .bind(workflow_id.as_uuid())
        .bind(step_id.as_uuid())
        .bind(worker_id.as_uuid())
        .bind(fencing_token)
        .bind(worker_generation)
        .bind(&step_input)
        .execute(pool)
        .await
        .unwrap();
    sqlx::query("UPDATE workflow_steps SET status = 'RUNNING', lease_owner = $2, lease_expires_at = clock_timestamp() + INTERVAL '10 minutes', current_attempt_id = $3, fencing_token = $4, heartbeat_at = clock_timestamp() WHERE id = $1")
        .bind(step_id.as_uuid())
        .bind(worker_id.as_uuid())
        .bind(attempt_id)
        .bind(fencing_token)
        .execute(pool)
        .await
        .unwrap();

    let binding = AttemptCredential {
        credential_id,
        workflow_id: workflow_id.as_uuid().to_owned(),
        step_id: step_id.as_uuid().to_owned(),
        attempt_id,
        worker_id: worker_id.as_uuid().to_owned(),
        registration_generation: worker_generation,
        fencing_token,
        provider_id: "groq".to_owned(),
        model_id: model_id.to_owned(),
    };
    let mut wrong = AttemptCredential {
        credential_id: other_credential_id,
        ..binding.clone()
    };
    assert!(
        provider_credentials::resolve_attempt_credential(pool, &cipher, &wrong)
            .await
            .unwrap()
            .is_none()
    );
    wrong.credential_id = Uuid::new_v4();
    assert!(
        provider_credentials::resolve_attempt_credential(pool, &cipher, &wrong)
            .await
            .unwrap()
            .is_none()
    );
    wrong = AttemptCredential {
        provider_id: "openai".to_owned(),
        ..binding.clone()
    };
    assert!(
        provider_credentials::resolve_attempt_credential(pool, &cipher, &wrong)
            .await
            .unwrap()
            .is_none()
    );
    wrong = binding.clone();
    wrong.model_id = "different-model".to_owned();
    assert!(
        provider_credentials::resolve_attempt_credential(pool, &cipher, &wrong)
            .await
            .unwrap()
            .is_none()
    );
    wrong = binding.clone();
    wrong.fencing_token += 1;
    assert!(
        provider_credentials::resolve_attempt_credential(pool, &cipher, &wrong)
            .await
            .unwrap()
            .is_none()
    );
    wrong = binding.clone();
    wrong.worker_id = Uuid::new_v4();
    assert!(
        provider_credentials::resolve_attempt_credential(pool, &cipher, &wrong)
            .await
            .unwrap()
            .is_none()
    );

    sqlx::query("UPDATE provider_credentials SET revoked_at = clock_timestamp() WHERE id = $1")
        .bind(credential_id)
        .execute(pool)
        .await
        .unwrap();
    assert!(
        provider_credentials::resolve_attempt_credential(pool, &cipher, &binding)
            .await
            .unwrap()
            .is_none()
    );
    sqlx::query("UPDATE provider_credentials SET revoked_at = NULL WHERE id = $1")
        .bind(credential_id)
        .execute(pool)
        .await
        .unwrap();

    let tampered_ciphertext = vec![0_u8; encrypted.ciphertext.len()];
    sqlx::query("UPDATE provider_credentials SET ciphertext = $2 WHERE id = $1")
        .bind(credential_id)
        .bind(&tampered_ciphertext)
        .execute(pool)
        .await
        .unwrap();
    assert!(
        provider_credentials::resolve_attempt_credential(pool, &cipher, &binding)
            .await
            .is_err()
    );
    sqlx::query("UPDATE provider_credentials SET ciphertext = $2 WHERE id = $1")
        .bind(credential_id)
        .bind(&encrypted.ciphertext)
        .execute(pool)
        .await
        .unwrap();

    let resolved = provider_credentials::resolve_attempt_credential(pool, &cipher, &binding)
        .await
        .unwrap()
        .expect("current owner and lease may resolve the saved credential");
    assert_eq!(resolved.secret.as_slice(), api_key_canary);
    assert!(
        !serde_json::to_string(&resolved.inference_attempt_id)
            .unwrap()
            .contains(std::str::from_utf8(api_key_canary).unwrap())
    );
    let inference = InferenceTransitionBinding {
        inference_attempt_id: resolved.inference_attempt_id,
        workflow_id: binding.workflow_id,
        step_id: binding.step_id,
        attempt_id,
        worker_id: binding.worker_id,
        registration_generation: worker_generation,
        fencing_token,
    };
    assert!(
        provider_credentials::transition_inference_attempt(
            pool,
            &inference,
            "PREPARED",
            "DISPATCH_RESERVED",
        )
        .await
        .unwrap()
    );
    assert!(
        !provider_credentials::transition_inference_attempt(
            pool,
            &inference,
            "PREPARED",
            "DISPATCH_RESERVED",
        )
        .await
        .unwrap()
    );
    assert!(
        provider_credentials::transition_inference_attempt(
            pool,
            &inference,
            "DISPATCH_RESERVED",
            "DISPATCHED",
        )
        .await
        .unwrap()
    );
    let model_output = json!({"text":"fixture response","provider_id":"groq","model_id":model_id});
    assert!(
        provider_credentials::complete_inference_attempt(
            pool,
            &inference,
            &InferenceCompletion {
                request_id: Some("local-fixture-request".to_owned()),
                input_tokens: Some(8),
                output_tokens: Some(4),
                reasoning_tokens: Some(0),
                latency_ms: 1,
                finish_reason: Some("stop".to_owned()),
                result: model_output.clone(),
            },
        )
        .await
        .unwrap()
    );

    let secret_text = std::str::from_utf8(api_key_canary).unwrap();
    let persisted_artifacts: String = sqlx::query_scalar("SELECT concat_ws('|', w.input::TEXT, s.input::TEXT, s.output::TEXT, i.sanitized_result::TEXT, (SELECT string_agg(metadata::TEXT, '|') FROM workflow_inference_events)) FROM workflow_runs w JOIN workflow_steps s ON s.workflow_run_id = w.id JOIN workflow_step_attempts a ON a.step_id = s.id JOIN workflow_inference_attempts i ON i.step_attempt_id = a.id WHERE w.id = $1")
        .bind(workflow_id.as_uuid())
        .fetch_one(pool)
        .await
        .unwrap();
    assert!(!persisted_artifacts.contains(secret_text));
    let access_events: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM provider_credential_access_events WHERE step_attempt_id = $1",
    )
    .bind(attempt_id)
    .fetch_one(pool)
    .await
    .unwrap();
    assert_eq!(access_events, 1);

    database.cleanup().await;
}
