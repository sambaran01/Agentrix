#![forbid(unsafe_code)]

mod handlers;
mod redis_wake;

use std::{
    env, fmt,
    net::IpAddr,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use agentrix_core::WorkerId;
use agentrix_core::retry::ExecutionErrorCategory;
use agentrix_protocol::worker::{
    DiagnosticOperation, DiagnosticSpan, DiagnosticSpanBatch, DiagnosticStatus,
    MAX_REMOTE_TASKS_PER_CLAIM, StepLeaseHeartbeatRequest, StepLeaseHeartbeatResponse,
    TaskAssignment, TaskClaimRequest, TaskClaimResponse, TaskResultAcknowledgement,
    TaskResultOutcome, TaskResultSubmission, WORKER_PROTOCOL_V1, WorkerCapabilities, WorkerFeature,
    WorkerHeartbeatRequest, WorkerHeartbeatResponse, WorkerHeartbeatStatus, WorkerInstanceId,
    WorkerProtocolVersion, WorkerRegisterRequest, WorkerRegistrationResponse, WorkerRuntime,
};
use anyhow::{Context, bail};
use chrono::Utc;
#[cfg(feature = "otel")]
use opentelemetry::trace::TracerProvider;
use reqwest::{Client, Url};
use serde::Deserialize;
use serde_json::Value;
use tokio::{
    signal,
    sync::watch,
    time::{Instant, sleep, timeout},
};
use tracing::Instrument;
use tracing::{debug, error, info, warn};
#[cfg(feature = "otel")]
use tracing_opentelemetry::OpenTelemetrySpanExt;
#[cfg(feature = "otel")]
use tracing_subscriber::filter::filter_fn;
use tracing_subscriber::prelude::*;
use uuid::Uuid;

use crate::handlers::WorkerHandlerRegistry;

const MAX_TOKEN_BYTES: usize = 4_096;
const REQUEST_TIMEOUT_MAX_SECONDS: u64 = 30;
const SHUTDOWN_TIMEOUT_MAX_SECONDS: u64 = 30;
const DEFAULT_RETRY_BASE_DELAY: Duration = Duration::from_millis(250);
const DEFAULT_RETRY_MAX_DELAY: Duration = Duration::from_secs(5);
const MIN_REDIS_WAKE_INTERVAL: Duration = Duration::from_millis(50);

#[derive(Clone)]
struct WorkerConfig {
    worker_id: WorkerId,
    coordinator_url: Url,
    credential: String,
    runtime_version: String,
    capabilities: WorkerCapabilities,
    metadata: Option<serde_json::Value>,
    request_timeout: Duration,
    shutdown_timeout: Duration,
    retry_base_delay: Duration,
    retry_max_delay: Duration,
    execution_enabled: bool,
    diagnostics_enabled: bool,
    handler_registry: WorkerHandlerRegistry,
    redis_url: Option<String>,
}

impl fmt::Debug for WorkerConfig {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("WorkerConfig")
            .field("worker_id", &self.worker_id)
            .field("coordinator_host", &self.coordinator_url.host_str())
            .field("credential", &"[REDACTED]")
            .field("runtime_version", &self.runtime_version)
            .field("capabilities", &self.capabilities)
            .field("metadata", &self.metadata.as_ref().map(|_| "[OMITTED]"))
            .field("request_timeout", &self.request_timeout)
            .field("shutdown_timeout", &self.shutdown_timeout)
            .field("retry_base_delay", &self.retry_base_delay)
            .field("retry_max_delay", &self.retry_max_delay)
            .field("execution_enabled", &self.execution_enabled)
            .field("diagnostics_enabled", &self.diagnostics_enabled)
            .field("redis_url", &self.redis_url.as_ref().map(|_| "[REDACTED]"))
            .finish()
    }
}

impl WorkerConfig {
    fn from_env() -> anyhow::Result<Self> {
        let worker_id = env::var("AGENTRIX_WORKER_ID")
            .context("AGENTRIX_WORKER_ID must be a lowercase hyphenated UUID")?
            .parse::<WorkerId>()
            .context("AGENTRIX_WORKER_ID must be a lowercase hyphenated UUID")?;
        let coordinator_url = env::var("AGENTRIX_COORDINATOR_URL")
            .unwrap_or_else(|_| "http://127.0.0.1:8080".to_owned());
        let coordinator_url = validate_coordinator_url(&coordinator_url)?;
        let credential = env::var("AGENTRIX_WORKER_AUTH_TOKEN")
            .context("AGENTRIX_WORKER_AUTH_TOKEN is required")?;
        validate_auth_token(&credential)?;
        let execution_enabled = parse_bool("AGENTRIX_WORKER_EXECUTION_ENABLED", false)?;
        let diagnostics_enabled = parse_bool("AGENTRIX_DIAGNOSTICS_ENABLED", true)?;
        let redis_url = match env::var("AGENTRIX_REDIS_URL") {
            Ok(url) => Some(url),
            Err(env::VarError::NotPresent) => None,
            Err(_) => bail!("invalid AGENTRIX_REDIS_URL"),
        };
        let handler_registry = WorkerHandlerRegistry::reference();
        let supported_handlers = handler_registry.identifiers();
        let configured_handler_ids = env::var("AGENTRIX_WORKER_HANDLER_IDS")
            .unwrap_or_default()
            .split(',')
            .filter(|item| !item.is_empty())
            .map(str::to_owned)
            .collect::<Vec<_>>();
        let handler_ids = if execution_enabled {
            if configured_handler_ids.is_empty() {
                supported_handlers.clone()
            } else {
                configured_handler_ids
            }
        } else {
            configured_handler_ids
        };
        if execution_enabled
            && handler_ids
                .iter()
                .any(|identifier| !supported_handlers.contains(identifier))
        {
            bail!("AGENTRIX_WORKER_HANDLER_IDS contains a handler not built into this worker");
        }
        let max_concurrency = parse_bounded("AGENTRIX_WORKER_MAX_CONCURRENCY", 1, 1024, 1)?;
        let max_metadata_bytes =
            parse_bounded("AGENTRIX_WORKER_MAX_METADATA_BYTES", 256, 16_384, 4_096)? as usize;
        let metadata = match env::var("AGENTRIX_WORKER_METADATA") {
            Ok(value) => {
                let parsed: serde_json::Value = serde_json::from_str(&value)
                    .context("AGENTRIX_WORKER_METADATA must be valid JSON")?;
                if serde_json::to_vec(&parsed)?.len() > max_metadata_bytes {
                    bail!("AGENTRIX_WORKER_METADATA exceeds its configured size limit");
                }
                Some(parsed)
            }
            Err(env::VarError::NotPresent) => None,
            Err(error) => return Err(error).context("read AGENTRIX_WORKER_METADATA"),
        };
        let request_timeout = Duration::from_secs(parse_bounded(
            "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS",
            1,
            REQUEST_TIMEOUT_MAX_SECONDS,
            5,
        )?);
        let shutdown_timeout = Duration::from_secs(parse_bounded(
            "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS",
            1,
            SHUTDOWN_TIMEOUT_MAX_SECONDS,
            5,
        )?);
        let retry_base_delay = Duration::from_millis(parse_bounded(
            "AGENTRIX_WORKER_RETRY_BASE_MS",
            50,
            10_000,
            DEFAULT_RETRY_BASE_DELAY.as_millis() as u64,
        )?);
        let retry_max_delay = Duration::from_millis(parse_bounded(
            "AGENTRIX_WORKER_RETRY_MAX_MS",
            100,
            60_000,
            DEFAULT_RETRY_MAX_DELAY.as_millis() as u64,
        )?);
        if retry_base_delay > retry_max_delay {
            bail!("AGENTRIX_WORKER_RETRY_BASE_MS must not exceed AGENTRIX_WORKER_RETRY_MAX_MS");
        }
        let mut protocol_features = vec![
            WorkerFeature::RegistrationV1,
            WorkerFeature::HeartbeatsV1,
            WorkerFeature::GracefulStopV1,
        ];
        if execution_enabled {
            protocol_features.push(WorkerFeature::TaskExecutionV1);
        }
        let mut capabilities = WorkerCapabilities {
            runtime: WorkerRuntime::Rust,
            handler_ids,
            protocol_features,
            max_concurrency: max_concurrency as u16,
        };
        capabilities.canonicalize();
        capabilities
            .validate()
            .context("AGENTRIX_WORKER_HANDLER_IDS or capabilities are invalid")?;
        Ok(Self {
            worker_id,
            coordinator_url,
            credential,
            runtime_version: env!("CARGO_PKG_VERSION").to_owned(),
            capabilities,
            metadata,
            request_timeout,
            shutdown_timeout,
            retry_base_delay,
            retry_max_delay,
            execution_enabled,
            diagnostics_enabled,
            handler_registry,
            redis_url,
        })
    }
}

#[derive(Deserialize)]
struct ErrorEnvelope {
    error: ErrorDetail,
}

#[derive(Deserialize)]
struct ErrorDetail {
    code: String,
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let config = WorkerConfig::from_env()?;
    let telemetry = initialize_logging()?;
    info!(
        worker_id = %config.worker_id,
        coordinator_host = config.coordinator_url.host_str().unwrap_or("invalid"),
        protocol = WORKER_PROTOCOL_V1,
        execution_enabled = config.execution_enabled,
        "worker control client starting"
    );
    let client = Client::builder()
        .no_proxy()
        .connect_timeout(config.request_timeout)
        .timeout(config.request_timeout)
        .build()
        .context("build coordinator HTTP client")?;
    let (shutdown_sender, shutdown_receiver) = watch::channel(false);
    tokio::spawn(shutdown_signal(shutdown_sender));
    let (redis_receiver, redis_task) = if config.execution_enabled {
        match config.redis_url.as_deref() {
            Some(url) => {
                let (receiver, task) = redis_wake::start(url, shutdown_receiver.clone())?;
                (Some(receiver), Some(task))
            }
            None => (None, None),
        }
    } else {
        (None, None)
    };
    let result = async {
        let final_registration = run_control_loop(
            config.clone(),
            client.clone(),
            shutdown_receiver.clone(),
            redis_receiver,
        )
        .await?;
        notify_stopped(&config, &client, final_registration).await;
        Ok(())
    }
    .await;
    if let Some(task) = redis_task {
        task.abort();
    }
    telemetry.shutdown();
    result
}

async fn run_control_loop(
    config: WorkerConfig,
    client: Client,
    shutdown: watch::Receiver<bool>,
    redis_wake: Option<watch::Receiver<u64>>,
) -> anyhow::Result<Option<(WorkerInstanceId, u64, u64)>> {
    if config.execution_enabled {
        run_execution_control_loop(config, client, shutdown, redis_wake).await
    } else {
        run_registration_control_loop(config, client, shutdown).await
    }
}

async fn run_registration_control_loop(
    config: WorkerConfig,
    client: Client,
    mut shutdown: watch::Receiver<bool>,
) -> anyhow::Result<Option<(WorkerInstanceId, u64, u64)>> {
    let instance_id = WorkerInstanceId::new();
    let mut registration_request = WorkerRegisterRequest {
        protocol_version: WorkerProtocolVersion::V1,
        worker_id: config.worker_id,
        instance_id,
        runtime_version: config.runtime_version.clone(),
        capabilities: config.capabilities.clone(),
        metadata: config.metadata.clone(),
    };
    registration_request.canonicalize();
    let mut registration: Option<WorkerRegistrationResponse> = None;
    let mut sequence = 1_u64;
    let mut retry_round = 0_u32;

    loop {
        if *shutdown.borrow() {
            break;
        }
        if registration.is_none() {
            match register(&config, &client, &registration_request).await {
                Ok(accepted) => {
                    info!(
                        worker_id = %config.worker_id,
                        generation = accepted.registration_generation,
                        "worker registration accepted"
                    );
                    registration = Some(accepted);
                    retry_round = 0;
                }
                Err(error) if error.permanent => return Err(error.into()),
                Err(error) => {
                    warn!(worker_id = %config.worker_id, error = %error, "worker registration will retry");
                    retry_round = retry_round.saturating_add(1);
                    if wait_or_shutdown(
                        backoff(retry_round, config.retry_base_delay, config.retry_max_delay),
                        &mut shutdown,
                    )
                    .await
                    {
                        break;
                    }
                    continue;
                }
            }
        }

        let current = registration.as_ref().expect("registered before heartbeat");
        let heartbeat_request = WorkerHeartbeatRequest {
            protocol_version: WorkerProtocolVersion::V1,
            instance_id,
            registration_generation: current.registration_generation,
            sequence,
            status: WorkerHeartbeatStatus::Active,
            health: None,
        };
        match heartbeat(&config, &client, &heartbeat_request).await {
            Ok(response) => {
                retry_round = 0;
                info!(
                    worker_id = %config.worker_id,
                    generation = response.registration_generation,
                    sequence = response.sequence,
                    lease_expires_at = %response.lease_expires_at,
                    duplicate = response.duplicate,
                    "worker heartbeat acknowledged"
                );
                sequence = sequence.saturating_add(1);
                if wait_or_shutdown(
                    Duration::from_millis(current.heartbeat_interval_ms),
                    &mut shutdown,
                )
                .await
                {
                    break;
                }
            }
            Err(error) if error.code.as_deref() == Some("worker_generation_stale") => {
                warn!(worker_id = %config.worker_id, "worker registration lease was lost; re-registering");
                registration = None;
                sequence = 1;
                retry_round = 0;
            }
            Err(error) if error.permanent => return Err(error.into()),
            Err(error) => {
                warn!(worker_id = %config.worker_id, error = %error, "worker heartbeat will retry");
                retry_round = retry_round.saturating_add(1);
                if wait_or_shutdown(
                    backoff(retry_round, config.retry_base_delay, config.retry_max_delay),
                    &mut shutdown,
                )
                .await
                {
                    break;
                }
            }
        }
    }
    Ok(registration.map(|accepted| (instance_id, accepted.registration_generation, sequence)))
}

async fn run_execution_control_loop(
    config: WorkerConfig,
    client: Client,
    mut shutdown: watch::Receiver<bool>,
    mut redis_wake: Option<watch::Receiver<u64>>,
) -> anyhow::Result<Option<(WorkerInstanceId, u64, u64)>> {
    let instance_id = WorkerInstanceId::new();
    let mut registration_request = WorkerRegisterRequest {
        protocol_version: WorkerProtocolVersion::V1,
        worker_id: config.worker_id,
        instance_id,
        runtime_version: config.runtime_version.clone(),
        capabilities: config.capabilities.clone(),
        metadata: config.metadata.clone(),
    };
    registration_request.canonicalize();
    let mut registration: Option<WorkerRegistrationResponse> = None;
    let mut sequence = 1_u64;
    let mut retry_round = 0_u32;
    let mut next_registration_heartbeat = Instant::now();
    let mut next_claim = Instant::now();
    let mut hint_wake_allowed = true;
    let mut last_hint_trigger: Option<Instant> = None;
    let mut redis_hint_claim_sequence: Option<u64> = None;
    let mut active_tasks = tokio::task::JoinSet::new();
    let concurrency = usize::from(config.capabilities.max_concurrency);

    loop {
        if *shutdown.borrow() {
            break;
        }

        if registration.is_none() {
            match register(&config, &client, &registration_request).await {
                Ok(accepted) => {
                    info!(
                        worker_id = %config.worker_id,
                        generation = accepted.registration_generation,
                        "remote execution worker registered"
                    );
                    next_registration_heartbeat = Instant::now();
                    next_claim = Instant::now();
                    hint_wake_allowed = true;
                    retry_round = 0;
                    registration = Some(accepted);
                }
                Err(error) if error.permanent => return Err(error.into()),
                Err(error) => {
                    warn!(worker_id = %config.worker_id, error = %error, "worker registration will retry");
                    retry_round = retry_round.saturating_add(1);
                    if wait_or_shutdown(
                        backoff(retry_round, config.retry_base_delay, config.retry_max_delay),
                        &mut shutdown,
                    )
                    .await
                    {
                        break;
                    }
                    continue;
                }
            }
        }

        let current = registration.as_ref().expect("registration set above");
        if Instant::now() >= next_registration_heartbeat {
            let request = WorkerHeartbeatRequest {
                protocol_version: WorkerProtocolVersion::V1,
                instance_id,
                registration_generation: current.registration_generation,
                sequence,
                status: WorkerHeartbeatStatus::Active,
                health: None,
            };
            match heartbeat(&config, &client, &request).await {
                Ok(response) => {
                    info!(
                        worker_id = %config.worker_id,
                        generation = response.registration_generation,
                        sequence = response.sequence,
                        lease_expires_at = %response.lease_expires_at,
                        duplicate = response.duplicate,
                        "worker registration heartbeat acknowledged"
                    );
                    sequence = sequence.saturating_add(1);
                    retry_round = 0;
                    next_registration_heartbeat =
                        Instant::now() + Duration::from_millis(current.heartbeat_interval_ms);
                }
                Err(error) if error.code.as_deref() == Some("worker_generation_stale") => {
                    warn!(worker_id = %config.worker_id, "worker generation lost; re-registering");
                    registration = None;
                    sequence = 1;
                    continue;
                }
                Err(error) if error.permanent => return Err(error.into()),
                Err(error) => {
                    warn!(worker_id = %config.worker_id, error = %error, "registration heartbeat will retry");
                    retry_round = retry_round.saturating_add(1);
                    next_registration_heartbeat = Instant::now()
                        + backoff(retry_round, config.retry_base_delay, config.retry_max_delay);
                }
            }
        }

        if active_tasks.len() < concurrency && Instant::now() >= next_claim {
            let current = registration.as_ref().expect("registration set above");
            let claim_request = TaskClaimRequest {
                protocol_version: WorkerProtocolVersion::V1,
                registration_generation: current.registration_generation,
                max_tasks: MAX_REMOTE_TASKS_PER_CLAIM,
            };
            let hint_sequence_for_claim = redis_hint_claim_sequence.take();
            if let Some(hint_sequence) = hint_sequence_for_claim {
                debug!(
                    worker_id = %config.worker_id,
                    hint_sequence,
                    "worker.redis_hint_claim_started"
                );
            }
            match claim_task(&config, &client, &claim_request).await {
                Ok(TaskClaimResponse::Assigned { task }) => {
                    if let Some(hint_sequence) = hint_sequence_for_claim {
                        debug!(
                            worker_id = %config.worker_id,
                            hint_sequence,
                            workflow_id = %task.workflow_id,
                            attempt_id = %task.attempt_id,
                            registration_generation = task.registration_generation,
                            fencing_token = task.fencing_token,
                            "worker.redis_hint_claim_assigned"
                        );
                    }
                    next_claim = Instant::now();
                    hint_wake_allowed = true;
                    retry_round = 0;
                    let task_config = config.clone();
                    let task_client = client.clone();
                    let task_shutdown = shutdown.clone();
                    active_tasks.spawn(async move {
                        if let Err(error) =
                            execute_assignment(&task_config, &task_client, *task, task_shutdown)
                                .await
                        {
                            warn!(error = %error, "remote task stopped without a submitted result");
                        }
                    });
                    continue;
                }
                Ok(TaskClaimResponse::NoWorkAvailable { retry_after_ms }) => {
                    debug!(
                        worker_id = %config.worker_id,
                        retry_after_ms,
                        "worker.task_claim_no_work"
                    );
                    next_claim =
                        Instant::now() + Duration::from_millis(retry_after_ms.clamp(50, 5_000));
                    hint_wake_allowed = true;
                    retry_round = 0;
                }
                Err(error) if error.code.as_deref() == Some("worker_generation_stale") => {
                    warn!(worker_id = %config.worker_id, "claim rejected for stale generation; re-registering");
                    registration = None;
                    sequence = 1;
                    hint_wake_allowed = false;
                    continue;
                }
                Err(error) if error.permanent => return Err(error.into()),
                Err(error) => {
                    warn!(worker_id = %config.worker_id, error = %error, "task claim will retry");
                    retry_round = retry_round.saturating_add(1);
                    next_claim = Instant::now()
                        + backoff(retry_round, config.retry_base_delay, config.retry_max_delay);
                    hint_wake_allowed = false;
                }
            }
        }

        let wake_at = if active_tasks.len() < concurrency {
            next_registration_heartbeat.min(next_claim)
        } else {
            next_registration_heartbeat
        };
        tokio::select! {
            changed = shutdown.changed() => {
                if changed.is_err() || *shutdown.borrow() { break; }
            }
            completed = active_tasks.join_next(), if !active_tasks.is_empty() => {
                if let Some(Err(error)) = completed {
                    warn!(error = %error, "remote task worker task failed");
                }
            }
            changed = async {
                match &mut redis_wake {
                    Some(receiver) => receiver.changed().await,
                    None => std::future::pending().await,
                }
            } => {
                if changed.is_ok() {
                    let now = Instant::now();
                    if accept_redis_wake(hint_wake_allowed, last_hint_trigger, now) {
                        next_claim = now;
                        last_hint_trigger = Some(now);
                        redis_hint_claim_sequence = redis_wake
                            .as_ref()
                            .map(|receiver| *receiver.borrow());
                    }
                } else {
                    redis_wake = None;
                }
            }
            _ = tokio::time::sleep_until(wake_at) => {}
        }
    }

    if !active_tasks.is_empty() {
        let drain = async { while active_tasks.join_next().await.is_some() {} };
        if timeout(config.shutdown_timeout, drain).await.is_err() {
            active_tasks.abort_all();
        }
    }
    Ok(registration.map(|accepted| (instance_id, accepted.registration_generation, sequence)))
}

fn accept_redis_wake(allowed: bool, last_trigger: Option<Instant>, now: Instant) -> bool {
    allowed && last_trigger.is_none_or(|last| now >= last + MIN_REDIS_WAKE_INTERVAL)
}

async fn claim_task(
    config: &WorkerConfig,
    client: &Client,
    request: &TaskClaimRequest,
) -> Result<TaskClaimResponse, ControlRequestError> {
    let url = config
        .coordinator_url
        .join(&format!("/v1/workers/{}/tasks/claim", config.worker_id))
        .map_err(|_| ControlRequestError::permanent("invalid coordinator URL"))?;
    let response = client
        .post(url)
        .bearer_auth(&config.credential)
        .json(request)
        .send()
        .await
        .map_err(|_| ControlRequestError::temporary("coordinator request failed"))?;
    decode_response(response).await
}

async fn execute_assignment(
    config: &WorkerConfig,
    client: &Client,
    task: TaskAssignment,
    mut shutdown: watch::Receiver<bool>,
) -> anyhow::Result<()> {
    task.validate_trace_context()
        .context("coordinator provided invalid trace context")?;
    let started = StepLeaseHeartbeatRequest {
        protocol_version: WORKER_PROTOCOL_V1.parse()?,
        registration_generation: task.registration_generation,
        attempt_id: task.attempt_id,
        fencing_token: task.fencing_token,
    };
    let start_url = config.coordinator_url.join(&format!(
        "/v1/workers/{}/tasks/{}/start",
        config.worker_id, task.attempt_id
    ))?;
    let response = client
        .post(start_url)
        .bearer_auth(&config.credential)
        .json(&started)
        .send()
        .await
        .context("notify coordinator that handler invocation started")?;
    ensure_success(response)
        .await
        .context("coordinator rejected handler invocation start")?;

    let deadline_remaining = Duration::from_millis(task.execution_timeout_ms);
    if deadline_remaining.is_zero() {
        let submitted = submit_task_result(
            config,
            client,
            &task,
            TaskResultOutcome::Failed {
                error_code: "handler_timeout".to_owned(),
                category: ExecutionErrorCategory::Timeout,
            },
            &mut shutdown,
        )
        .await;
        submit_attempt_diagnostic(
            config,
            client,
            &task,
            DiagnosticStatus::Error,
            0,
            Some("handler_timeout"),
        )
        .await;
        return submitted;
    }

    let lease_remaining = task
        .lease_expires_at
        .signed_duration_since(Utc::now())
        .to_std()
        .unwrap_or(Duration::from_millis(100));
    let heartbeat_interval = (lease_remaining / 3).max(Duration::from_millis(100));
    let mut heartbeat_at = Instant::now() + heartbeat_interval;
    let deadline = Instant::now() + deadline_remaining;
    let handler_started = Instant::now();
    let handler_span = tracing::info_span!(
        "worker.attempt",
        workflow_id = %task.workflow_id,
        step_id = %task.step_id,
        attempt_id = %task.attempt_id,
        worker_id = %task.worker_id,
        registration_generation = task.registration_generation,
        fencing_token = task.fencing_token,
    );
    #[cfg(feature = "otel")]
    if handler_span
        .set_parent(remote_trace_context(&task)?)
        .is_err()
    {
        warn!(attempt_id = %task.attempt_id, "worker trace parent could not be attached");
    }
    let handler_future = config
        .handler_registry
        .execute(&task.handler_id, task.input.clone().unwrap_or(Value::Null))
        .instrument(handler_span);
    tokio::pin!(handler_future);

    let result = loop {
        tokio::select! {
            handler_result = &mut handler_future => break Some(handler_result),
            changed = shutdown.changed() => {
                if changed.is_err() || *shutdown.borrow() {
                    return Ok(());
                }
            }
            _ = tokio::time::sleep_until(deadline) => break None,
            _ = tokio::time::sleep_until(heartbeat_at) => {
                match renew_task_lease(config, client, &task).await {
                    Ok(StepLeaseHeartbeatResponse::Renewed { lease_expires_at }) => {
                        let remaining = lease_expires_at
                            .signed_duration_since(Utc::now())
                            .to_std()
                            .unwrap_or(Duration::from_millis(100));
                        heartbeat_at = Instant::now() + (remaining / 3).max(Duration::from_millis(100));
                    }
                    Ok(StepLeaseHeartbeatResponse::LeaseLost) => {
                        submit_attempt_diagnostic(
                            config,
                            client,
                            &task,
                            DiagnosticStatus::Cancelled,
                            handler_started.elapsed().as_millis() as u64,
                            Some("lease_lost"),
                        )
                        .await;
                        return Ok(());
                    }
                    Err(error) => {
                        warn!(attempt_id = %task.attempt_id, error = %error, "step lease renewal failed; abandoning task result");
                        submit_attempt_diagnostic(
                            config,
                            client,
                            &task,
                            DiagnosticStatus::Cancelled,
                            handler_started.elapsed().as_millis() as u64,
                            Some("lease_renewal_failed"),
                        )
                        .await;
                        return Ok(());
                    }
                }
            }
        }
    };

    let (outcome, diagnostic_status, error_category) = match result {
        Some(Ok(output)) => (
            TaskResultOutcome::Succeeded { output },
            DiagnosticStatus::Ok,
            None,
        ),
        Some(Err(error)) => (
            TaskResultOutcome::Failed {
                error_code: error.code.to_owned(),
                category: error.category,
            },
            DiagnosticStatus::Error,
            Some(error.category.as_str().to_ascii_lowercase()),
        ),
        None => (
            TaskResultOutcome::Failed {
                error_code: "handler_timeout".to_owned(),
                category: ExecutionErrorCategory::Timeout,
            },
            DiagnosticStatus::Error,
            Some("handler_timeout".to_owned()),
        ),
    };
    let submitted = submit_task_result(config, client, &task, outcome, &mut shutdown).await;
    submit_attempt_diagnostic(
        config,
        client,
        &task,
        diagnostic_status,
        handler_started.elapsed().as_millis() as u64,
        error_category.as_deref(),
    )
    .await;
    submitted
}

async fn submit_attempt_diagnostic(
    config: &WorkerConfig,
    client: &Client,
    task: &TaskAssignment,
    status: DiagnosticStatus,
    duration_ms: u64,
    error_category: Option<&str>,
) {
    if !config.diagnostics_enabled {
        return;
    }
    let Ok(url) = config
        .coordinator_url
        .join(&format!("/v1/workers/{}/diagnostics", config.worker_id))
    else {
        return;
    };
    let Ok(protocol_version) = WORKER_PROTOCOL_V1.parse::<WorkerProtocolVersion>() else {
        return;
    };
    let batch = DiagnosticSpanBatch {
        protocol_version,
        registration_generation: task.registration_generation,
        dropped_count: 0,
        capture_complete: false,
        spans: vec![DiagnosticSpan {
            event_id: Uuid::new_v4(),
            workflow_id: task.workflow_id,
            step_id: task.step_id,
            attempt_id: task.attempt_id,
            operation_id: task.operation_id,
            registration_generation: task.registration_generation,
            fencing_token: task.fencing_token,
            trace_id: task.effective_trace_id(),
            span_id: task.effective_attempt_span_id(),
            sequence: 1,
            parent_span_id: None,
            operation: DiagnosticOperation::Attempt,
            target: Some(task.handler_id.clone()),
            status,
            duration_ms: Some(duration_ms.min(3_600_000)),
            error_category: error_category.map(ToOwned::to_owned),
            fault_injected: false,
            result_count: None,
            top_k: None,
        }],
    };
    let result = timeout(
        config.request_timeout,
        client
            .post(url)
            .bearer_auth(&config.credential)
            .json(&batch)
            .send(),
    )
    .await;
    if !matches!(result, Ok(Ok(response)) if response.status().is_success()) {
        warn!(
            workflow_id = %task.workflow_id,
            step_id = %task.step_id,
            attempt_id = %task.attempt_id,
            "attempt diagnostic was not acknowledged; execution result is unaffected"
        );
    }
}

async fn renew_task_lease(
    config: &WorkerConfig,
    client: &Client,
    task: &TaskAssignment,
) -> Result<StepLeaseHeartbeatResponse, ControlRequestError> {
    let url = config
        .coordinator_url
        .join(&format!(
            "/v1/workers/{}/tasks/{}/heartbeat",
            config.worker_id, task.attempt_id
        ))
        .map_err(|_| ControlRequestError::permanent("invalid coordinator URL"))?;
    let request = StepLeaseHeartbeatRequest {
        protocol_version: WORKER_PROTOCOL_V1
            .parse()
            .map_err(|_| ControlRequestError::permanent("unsupported worker protocol"))?,
        registration_generation: task.registration_generation,
        attempt_id: task.attempt_id,
        fencing_token: task.fencing_token,
    };
    let response = client
        .post(url)
        .bearer_auth(&config.credential)
        .json(&request)
        .send()
        .await
        .map_err(|_| ControlRequestError::temporary("coordinator request failed"))?;
    decode_response(response).await
}

async fn submit_task_result(
    config: &WorkerConfig,
    client: &Client,
    task: &TaskAssignment,
    outcome: TaskResultOutcome,
    shutdown: &mut watch::Receiver<bool>,
) -> anyhow::Result<()> {
    let request = TaskResultSubmission {
        protocol_version: WORKER_PROTOCOL_V1.parse()?,
        registration_generation: task.registration_generation,
        attempt_id: task.attempt_id,
        fencing_token: task.fencing_token,
        outcome,
    };
    request.validate()?;
    let url = config.coordinator_url.join(&format!(
        "/v1/workers/{}/tasks/{}/result",
        config.worker_id, task.attempt_id
    ))?;
    let mut round = 0_u32;
    loop {
        if *shutdown.borrow() {
            return Ok(());
        }
        let result = timeout(
            config.request_timeout,
            client
                .post(url.clone())
                .bearer_auth(&config.credential)
                .json(&request)
                .send(),
        )
        .await;
        let response = match result {
            Ok(Ok(response)) => response,
            Ok(Err(_)) | Err(_) => {
                round = round.saturating_add(1);
                if wait_or_shutdown(
                    backoff(round, config.retry_base_delay, config.retry_max_delay),
                    shutdown,
                )
                .await
                {
                    return Ok(());
                }
                continue;
            }
        };
        match decode_response::<TaskResultAcknowledgement>(response).await {
            Ok(acknowledgement) => {
                info!(attempt_id = %acknowledgement.attempt_id, duplicate = acknowledgement.duplicate, retry_decision = ?acknowledgement.retry_decision, "remote task result acknowledged");
                return Ok(());
            }
            Err(error) if error.permanent => return Err(error.into()),
            Err(error) => {
                warn!(attempt_id = %task.attempt_id, error = %error, "result submission will retry idempotently");
                round = round.saturating_add(1);
                if wait_or_shutdown(
                    backoff(round, config.retry_base_delay, config.retry_max_delay),
                    shutdown,
                )
                .await
                {
                    return Ok(());
                }
            }
        }
    }
}

async fn register(
    config: &WorkerConfig,
    client: &Client,
    request: &WorkerRegisterRequest,
) -> Result<WorkerRegistrationResponse, ControlRequestError> {
    let response = client
        .post(
            config
                .coordinator_url
                .join("/v1/workers/register")
                .map_err(|_| ControlRequestError::permanent("invalid coordinator URL"))?,
        )
        .bearer_auth(&config.credential)
        .json(request)
        .send()
        .await
        .map_err(|_| ControlRequestError::temporary("coordinator request failed"))?;
    decode_response(response).await
}

async fn heartbeat(
    config: &WorkerConfig,
    client: &Client,
    request: &WorkerHeartbeatRequest,
) -> Result<WorkerHeartbeatResponse, ControlRequestError> {
    let url = config
        .coordinator_url
        .join(&format!("/v1/workers/{}/heartbeat", config.worker_id))
        .map_err(|_| ControlRequestError::permanent("invalid coordinator URL"))?;
    let response = client
        .post(url)
        .bearer_auth(&config.credential)
        .json(request)
        .send()
        .await
        .map_err(|_| ControlRequestError::temporary("coordinator request failed"))?;
    decode_response(response).await
}

async fn decode_response<T: for<'de> Deserialize<'de>>(
    response: reqwest::Response,
) -> Result<T, ControlRequestError> {
    let status = response.status();
    if !status.is_success() {
        let body = response
            .json::<ErrorEnvelope>()
            .await
            .unwrap_or(ErrorEnvelope {
                error: ErrorDetail {
                    code: "unknown_error".to_owned(),
                },
            });
        let code = body.error.code;
        let retryable_conflict = matches!(
            code.as_str(),
            "worker_generation_stale" | "worker_registration_conflict"
        );
        let permanent = status.is_client_error() && !retryable_conflict;
        return Err(ControlRequestError {
            message: "coordinator rejected the worker request",
            permanent,
            code: Some(code),
        });
    }
    response
        .json::<T>()
        .await
        .map_err(|_| ControlRequestError::permanent("coordinator response is invalid"))
}

async fn ensure_success(response: reqwest::Response) -> Result<(), ControlRequestError> {
    if response.status().is_success() {
        return Ok(());
    }
    let status = response.status();
    let body = response
        .json::<ErrorEnvelope>()
        .await
        .unwrap_or(ErrorEnvelope {
            error: ErrorDetail {
                code: "unknown_error".to_owned(),
            },
        });
    let code = body.error.code;
    let retryable_conflict = matches!(
        code.as_str(),
        "worker_generation_stale" | "worker_registration_conflict"
    );
    Err(ControlRequestError {
        message: "coordinator rejected the worker request",
        permanent: status.is_client_error() && !retryable_conflict,
        code: Some(code),
    })
}

async fn notify_stopped(
    config: &WorkerConfig,
    client: &Client,
    registration: Option<(WorkerInstanceId, u64, u64)>,
) {
    let Some((instance_id, generation, sequence)) = registration else {
        return;
    };
    let url = match config
        .coordinator_url
        .join(&format!("/v1/workers/{}/heartbeat", config.worker_id))
    {
        Ok(url) => url,
        Err(_) => return,
    };
    let request = WorkerHeartbeatRequest {
        protocol_version: WorkerProtocolVersion::V1,
        instance_id,
        registration_generation: generation,
        sequence,
        status: WorkerHeartbeatStatus::Stopped,
        health: None,
    };
    let request_result = timeout(
        config.shutdown_timeout,
        client
            .post(url)
            .bearer_auth(&config.credential)
            .json(&request)
            .send(),
    )
    .await;
    match request_result {
        Ok(Ok(response)) if response.status().is_success() => {
            info!(worker_id = %config.worker_id, generation, "worker stop notification acknowledged");
        }
        Ok(Ok(_)) | Ok(Err(_)) | Err(_) => {
            warn!(worker_id = %config.worker_id, generation, "coordinator did not confirm worker shutdown; registration will expire");
        }
    }
}

struct ControlRequestError {
    message: &'static str,
    permanent: bool,
    code: Option<String>,
}

impl ControlRequestError {
    fn permanent(message: &'static str) -> Self {
        Self {
            message,
            permanent: true,
            code: None,
        }
    }

    fn temporary(message: &'static str) -> Self {
        Self {
            message,
            permanent: false,
            code: None,
        }
    }
}

impl fmt::Display for ControlRequestError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.message)
    }
}

impl fmt::Debug for ControlRequestError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("ControlRequestError")
            .field("message", &self.message)
            .field("permanent", &self.permanent)
            .field("code", &self.code)
            .finish()
    }
}

impl std::error::Error for ControlRequestError {}

async fn wait_or_shutdown(duration: Duration, shutdown: &mut watch::Receiver<bool>) -> bool {
    tokio::select! {
        _ = sleep(duration) => false,
        changed = shutdown.changed() => changed.is_err() || *shutdown.borrow(),
    }
}

fn backoff(round: u32, base: Duration, maximum: Duration) -> Duration {
    let exponent = round.min(6);
    let delay = base.saturating_mul(1_u32 << exponent).min(maximum);
    let jitter_max = (delay.as_millis() / 4).min(u64::MAX as u128) as u64;
    let jitter = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.subsec_millis() as u64 % jitter_max.saturating_add(1))
        .unwrap_or(0);
    delay
        .saturating_add(Duration::from_millis(jitter))
        .min(maximum)
}

fn parse_bounded(name: &str, minimum: u64, maximum: u64, default: u64) -> anyhow::Result<u64> {
    match env::var(name) {
        Ok(value) => parse_bounded_value(name, &value, minimum, maximum),
        Err(env::VarError::NotPresent) => Ok(default),
        Err(error) => Err(error).with_context(|| format!("read {name}")),
    }
}

fn parse_bounded_value(name: &str, value: &str, minimum: u64, maximum: u64) -> anyhow::Result<u64> {
    let parsed = value
        .parse::<u64>()
        .with_context(|| format!("{name} must be an integer"))?;
    if !(minimum..=maximum).contains(&parsed) {
        bail!("{name} must be between {minimum} and {maximum}");
    }
    Ok(parsed)
}

fn parse_bool(name: &str, default: bool) -> anyhow::Result<bool> {
    match env::var(name) {
        Ok(value) => {
            parse_bool_value(&value).with_context(|| format!("{name} must be true, false, 1, or 0"))
        }
        Err(env::VarError::NotPresent) => Ok(default),
        Err(error) => Err(error).with_context(|| format!("read {name}")),
    }
}

fn parse_bool_value(value: &str) -> anyhow::Result<bool> {
    match value {
        "1" | "true" => Ok(true),
        "0" | "false" => Ok(false),
        _ => bail!("invalid boolean value"),
    }
}

fn validate_auth_token(token: &str) -> anyhow::Result<()> {
    if token.len() < 32
        || token.len() > MAX_TOKEN_BYTES
        || !token.is_ascii()
        || token.chars().any(char::is_whitespace)
        || token.chars().any(char::is_control)
    {
        bail!(
            "AGENTRIX_WORKER_AUTH_TOKEN must be visible ASCII, 32 through 4096 bytes, without whitespace"
        );
    }
    Ok(())
}

fn validate_coordinator_url(value: &str) -> anyhow::Result<Url> {
    let url = Url::parse(value).context("AGENTRIX_COORDINATOR_URL must be an absolute HTTP URL")?;
    if !matches!(url.scheme(), "http" | "https")
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || url.path() != "/"
    {
        bail!(
            "AGENTRIX_COORDINATOR_URL must not include credentials, a base path, query, or fragment"
        );
    }
    let secure = url.scheme() == "https";
    let loopback = match url.host_str() {
        Some("localhost") => true,
        Some(host) => host
            .parse::<IpAddr>()
            .is_ok_and(|address| address.is_loopback()),
        None => false,
    };
    if !secure && !loopback {
        bail!("remote coordinators require HTTPS; plaintext HTTP is restricted to loopback");
    }
    Ok(url)
}

struct TelemetryGuard {
    #[cfg(feature = "otel")]
    provider: opentelemetry_sdk::trace::SdkTracerProvider,
}

impl TelemetryGuard {
    fn shutdown(self) {
        #[cfg(feature = "otel")]
        if let Err(error) = self.provider.force_flush() {
            warn!(error = %error, "OpenTelemetry flush failed; worker execution is unaffected");
        }
    }
}

fn initialize_logging() -> anyhow::Result<TelemetryGuard> {
    let filter = env::var("RUST_LOG").unwrap_or_else(|_| "info".to_owned());
    let registry = tracing_subscriber::registry().with(
        tracing_subscriber::EnvFilter::try_new(filter).context("build worker tracing filter")?,
    );
    #[cfg(feature = "otel")]
    let provider = build_otel_provider()?;
    #[cfg(feature = "otel")]
    let telemetry_layer = tracing_opentelemetry::layer()
        .with_tracer(provider.tracer("agentrix-worker"))
        .with_filter(filter_fn(|metadata| metadata.name() == "worker.attempt"));
    #[cfg(feature = "otel")]
    let registry = registry.with(telemetry_layer);
    registry
        .with(tracing_subscriber::fmt::layer())
        .try_init()
        .map_err(|_| anyhow::anyhow!("initialize worker tracing"))?;
    #[cfg(feature = "otel")]
    return Ok(TelemetryGuard { provider });
    #[cfg(not(feature = "otel"))]
    Ok(TelemetryGuard {})
}

#[cfg(feature = "otel")]
fn build_otel_provider() -> anyhow::Result<opentelemetry_sdk::trace::SdkTracerProvider> {
    use opentelemetry_otlp::WithExportConfig;
    use opentelemetry_sdk::trace::{BatchConfigBuilder, BatchSpanProcessor};
    use std::time::Duration;

    let mode = env::var("AGENTRIX_OTEL_EXPORTER").unwrap_or_else(|_| "none".to_owned());
    let mut builder = opentelemetry_sdk::trace::SdkTracerProvider::builder();
    match mode.as_str() {
        "none" => info!("OpenTelemetry exporter disabled"),
        "otlp" => {
            let endpoint = env::var("AGENTRIX_OTEL_ENDPOINT")
                .context("AGENTRIX_OTEL_ENDPOINT is required when exporter=otlp")?;
            if !valid_otlp_endpoint(&endpoint) {
                bail!("AGENTRIX_OTEL_ENDPOINT must be a bounded HTTP(S) endpoint");
            }
            let queue_size = parse_bounded("AGENTRIX_OTEL_MAX_QUEUE_SIZE", 16, 16_384, 2048)?;
            let batch_size = parse_bounded("AGENTRIX_OTEL_MAX_BATCH_SIZE", 1, queue_size, 512)?;
            let timeout_seconds = parse_bounded("AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS", 1, 30, 3)?;
            let exporter = opentelemetry_otlp::SpanExporter::builder()
                .with_http()
                .with_endpoint(endpoint)
                .with_timeout(Duration::from_secs(timeout_seconds))
                .build()
                .context("configure worker OTLP exporter")?;
            let batch_config = BatchConfigBuilder::default()
                .with_max_queue_size(queue_size as usize)
                .with_max_export_batch_size(batch_size as usize)
                .build();
            builder = builder.with_span_processor(
                BatchSpanProcessor::builder(exporter)
                    .with_batch_config(batch_config)
                    .build(),
            );
            info!("OpenTelemetry OTLP span exporter enabled");
        }
        _ => bail!("AGENTRIX_OTEL_EXPORTER must be none or otlp"),
    }
    Ok(builder.build())
}

#[cfg(feature = "otel")]
fn valid_otlp_endpoint(value: &str) -> bool {
    let Some((scheme, remainder)) = value.split_once("://") else {
        return false;
    };
    let authority = remainder.split('/').next().unwrap_or_default();
    matches!(scheme, "http" | "https")
        && value.len() <= 2048
        && !authority.is_empty()
        && !authority.contains(['@', '?', '#'])
        && !remainder.contains(['?', '#'])
        && !value.chars().any(char::is_whitespace)
}

#[cfg(feature = "otel")]
fn remote_trace_context(task: &TaskAssignment) -> anyhow::Result<opentelemetry::Context> {
    use opentelemetry::trace::{
        SpanContext, SpanId, TraceContextExt, TraceFlags, TraceId, TraceState,
    };

    let trace_id = u128::from_str_radix(&task.effective_trace_id(), 16)
        .context("parse validated worker trace identifier")?;
    let parent_span_id = u64::from_str_radix(&task.effective_attempt_span_id(), 16)
        .context("parse validated worker parent span identifier")?;
    let remote = SpanContext::new(
        TraceId::from(trace_id),
        SpanId::from(parent_span_id),
        TraceFlags::new(1),
        true,
        TraceState::default(),
    );
    Ok(opentelemetry::Context::new().with_remote_span_context(remote))
}

async fn shutdown_signal(sender: watch::Sender<bool>) {
    #[cfg(unix)]
    {
        let ctrl_c = signal::ctrl_c();
        let terminate = async {
            match signal::unix::signal(signal::unix::SignalKind::terminate()) {
                Ok(mut signal) => {
                    signal.recv().await;
                }
                Err(_) => std::future::pending::<()>().await,
            }
        };
        tokio::select! {
            result = ctrl_c => {
                if let Err(error) = result { error!(error = %error, "failed to listen for Ctrl+C"); }
            }
            _ = terminate => info!("SIGTERM received"),
        }
    }
    #[cfg(not(unix))]
    if let Err(error) = signal::ctrl_c().await {
        error!(error = %error, "failed to listen for Ctrl+C");
    }
    let _ = sender.send(true);
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn coordinator_url_requires_tls_for_non_loopback_hosts() {
        assert!(validate_coordinator_url("http://127.0.0.1:8080").is_ok());
        assert!(validate_coordinator_url("http://localhost:8080").is_ok());
        assert!(validate_coordinator_url("https://worker-coordinator.example:8443").is_ok());
        assert!(validate_coordinator_url("http://worker-coordinator.example:8080").is_err());
        assert!(validate_coordinator_url("https://user:password@example.com").is_err());
        assert!(validate_coordinator_url("https://example.com/?token=secret").is_err());
        assert!(validate_coordinator_url("https://example.com/prefix").is_err());
    }

    #[test]
    fn retry_delay_is_bounded() {
        for round in [0, 1, 2, 6, u32::MAX] {
            let delay = backoff(round, DEFAULT_RETRY_BASE_DELAY, DEFAULT_RETRY_MAX_DELAY);
            assert!(delay <= DEFAULT_RETRY_MAX_DELAY);
            assert!(delay >= DEFAULT_RETRY_BASE_DELAY);
        }
    }

    #[cfg(feature = "otel")]
    #[test]
    fn otlp_batch_resources_are_bounded() {
        let queue = parse_bounded_value("queue", "64", 16, 16_384).unwrap();
        let batch = parse_bounded_value("batch", "16", 1, queue).unwrap();
        let timeout = parse_bounded_value("timeout", "2", 1, 30).unwrap();
        assert_eq!((queue, batch, timeout), (64, 16, 2));
        assert!(parse_bounded_value("batch", "65", 1, queue).is_err());
        assert!(parse_bounded_value("queue", "15", 16, 16_384).is_err());
        assert!(parse_bounded_value("timeout", "31", 1, 30).is_err());
    }

    #[test]
    fn execution_opt_in_boolean_is_strict() {
        assert!(parse_bool_value("true").unwrap());
        assert!(parse_bool_value("1").unwrap());
        assert!(!parse_bool_value("false").unwrap());
        assert!(!parse_bool_value("0").unwrap());
        assert!(parse_bool_value("yes").is_err());
    }

    #[test]
    fn redis_hints_respect_error_backoff_and_rate_limit() {
        let now = Instant::now();
        assert!(!accept_redis_wake(false, None, now));
        assert!(accept_redis_wake(true, None, now));
        assert!(!accept_redis_wake(true, Some(now), now));
        assert!(accept_redis_wake(
            true,
            Some(now),
            now + MIN_REDIS_WAKE_INTERVAL,
        ));
    }

    #[test]
    fn worker_debug_output_omits_credentials_and_metadata() {
        let config = WorkerConfig {
            worker_id: WorkerId::new(),
            coordinator_url: validate_coordinator_url("http://127.0.0.1:8080").unwrap(),
            credential: "do-not-log-this-worker-secret".to_owned(),
            runtime_version: "0.1.0".to_owned(),
            capabilities: WorkerCapabilities {
                runtime: WorkerRuntime::Rust,
                handler_ids: vec![],
                protocol_features: vec![],
                max_concurrency: 1,
            },
            metadata: Some(json!({"api_token": "metadata-secret"})),
            request_timeout: Duration::from_secs(1),
            shutdown_timeout: Duration::from_secs(1),
            retry_base_delay: DEFAULT_RETRY_BASE_DELAY,
            retry_max_delay: DEFAULT_RETRY_MAX_DELAY,
            execution_enabled: false,
            diagnostics_enabled: true,
            handler_registry: WorkerHandlerRegistry::reference(),
            redis_url: Some("redis://secret@127.0.0.1/".to_owned()),
        };
        let debug = format!("{config:?}");
        assert!(!debug.contains("do-not-log-this-worker-secret"));
        assert!(!debug.contains("metadata-secret"));
        assert!(!debug.contains("secret@"));
        assert!(debug.contains("[REDACTED]"));
    }

    #[test]
    fn worker_auth_token_rejects_embedded_whitespace_and_accepts_size_bound() {
        assert!(validate_auth_token("a-long-worker-token with-space-0123456789").is_err());
        assert!(validate_auth_token(&"a".repeat(MAX_TOKEN_BYTES)).is_ok());
        assert!(validate_auth_token("abcdefghijklmnopqrstuvwxyz012345é").is_err());
    }

    #[cfg(feature = "otel")]
    #[test]
    fn otlp_endpoint_validation_rejects_credentials() {
        assert!(valid_otlp_endpoint("http://127.0.0.1:4318/v1/traces"));
        assert!(!valid_otlp_endpoint(
            "https://user:secret@collector.example"
        ));
        assert!(!valid_otlp_endpoint("http://"));
        assert!(!valid_otlp_endpoint(
            "http://collector.example/v1/traces?token=secret"
        ));
        assert!(!valid_otlp_endpoint(
            "http://collector.example/v1/traces#fragment"
        ));
    }
}
