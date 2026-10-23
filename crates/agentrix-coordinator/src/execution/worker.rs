use std::{
    ops::{Deref, DerefMut},
    sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    },
    time::Duration,
};

use agentrix_core::{WorkerId, workflow::AttemptStatus};
use serde_json::Value;
use thiserror::Error;
use tokio::{
    sync::watch,
    task::JoinHandle,
    time::{interval, sleep, timeout},
};
use tracing::{debug, error, info, warn};

use crate::{
    execution::handlers::StepHandlerRegistry,
    persistence::{ClaimedStep, PersistenceError, WorkflowRepository},
};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ExecutionConfig {
    pub concurrency: usize,
    pub poll_interval: Duration,
    pub lease_duration: Duration,
    pub heartbeat_interval: Duration,
    pub handler_timeout: Duration,
    pub shutdown_timeout: Duration,
}

impl Default for ExecutionConfig {
    fn default() -> Self {
        Self {
            concurrency: 4,
            poll_interval: Duration::from_millis(250),
            lease_duration: Duration::from_secs(30),
            heartbeat_interval: Duration::from_secs(5),
            handler_timeout: Duration::from_secs(300),
            shutdown_timeout: Duration::from_secs(30),
        }
    }
}

#[derive(Debug, Error)]
pub enum WorkerPoolError {
    #[error("invalid worker execution configuration")]
    InvalidConfig,
}

#[derive(Clone, Default)]
pub struct WorkerReadiness {
    active_workers: Arc<AtomicUsize>,
}

impl WorkerReadiness {
    pub fn is_ready(&self) -> bool {
        self.active_workers.load(Ordering::Acquire) > 0
    }

    pub fn active_worker_count(&self) -> usize {
        self.active_workers.load(Ordering::Acquire)
    }
}

pub struct WorkerPool {
    stop: watch::Sender<bool>,
    workers: Vec<JoinHandle<()>>,
    readiness: WorkerReadiness,
    shutdown_timeout: Duration,
}

impl WorkerPool {
    pub fn start(
        repository: WorkflowRepository,
        handlers: StepHandlerRegistry,
        config: ExecutionConfig,
    ) -> Result<Self, WorkerPoolError> {
        if !valid_config(&config) {
            return Err(WorkerPoolError::InvalidConfig);
        }

        let (stop, _) = watch::channel(false);
        let readiness = WorkerReadiness::default();
        let mut workers = Vec::with_capacity(config.concurrency);
        readiness
            .active_workers
            .store(config.concurrency, Ordering::Release);
        for index in 0..config.concurrency {
            let mut stop_receiver = stop.subscribe();
            let worker_repository = repository.clone();
            let worker_handlers = handlers.clone();
            let worker_config = config.clone();
            let worker_readiness = readiness.clone();
            let worker_id = WorkerId::new();
            workers.push(tokio::spawn(async move {
                let _activity = WorkerActivity::new(worker_readiness);
                info!(worker_id = %worker_id, worker_index = index, "worker.started");
                worker_loop(
                    worker_id,
                    worker_repository,
                    worker_handlers,
                    worker_config,
                    &mut stop_receiver,
                )
                .await;
                info!(worker_id = %worker_id, worker_index = index, "worker.stopped");
            }));
        }
        Ok(Self {
            stop,
            workers,
            readiness,
            shutdown_timeout: config.shutdown_timeout,
        })
    }

    pub fn readiness(&self) -> WorkerReadiness {
        self.readiness.clone()
    }

    pub fn shutdown_sender(&self) -> watch::Sender<bool> {
        self.stop.clone()
    }

    pub async fn shutdown(mut self) -> bool {
        self.stop.send_replace(true);
        let joined = timeout(self.shutdown_timeout, async {
            for worker in &mut self.workers {
                let _ = worker.await;
            }
        })
        .await;
        if joined.is_ok() {
            return true;
        }
        warn!(
            timeout_ms = self.shutdown_timeout.as_millis(),
            "worker.shutdown.deadline_exceeded"
        );
        for worker in &self.workers {
            worker.abort();
        }
        for worker in &mut self.workers {
            let _ = worker.await;
        }
        false
    }
}

struct WorkerActivity(WorkerReadiness);

impl WorkerActivity {
    fn new(readiness: WorkerReadiness) -> Self {
        Self(readiness)
    }
}

impl Drop for WorkerActivity {
    fn drop(&mut self) {
        self.0.active_workers.fetch_sub(1, Ordering::AcqRel);
    }
}

async fn worker_loop(
    worker_id: WorkerId,
    repository: WorkflowRepository,
    handlers: StepHandlerRegistry,
    config: ExecutionConfig,
    stop: &mut watch::Receiver<bool>,
) {
    loop {
        if *stop.borrow() {
            break;
        }
        match repository
            .claim_next_step(worker_id, config.lease_duration)
            .await
        {
            Ok(Some(claim)) => {
                if *stop.borrow() {
                    break;
                }
                execute_claim(&repository, &handlers, &config, &claim).await;
            }
            Ok(None) => {}
            Err(failure) => {
                warn!(worker_id = %worker_id, error_code = %failure, "worker.claim_failed");
            }
        }
        if wait_for_poll(stop, config.poll_interval).await {
            break;
        }
    }
}

async fn wait_for_poll(stop: &mut watch::Receiver<bool>, duration: Duration) -> bool {
    tokio::select! {
        _ = sleep(duration) => false,
        changed = stop.changed() => changed.is_err() || *stop.borrow(),
    }
}

async fn execute_claim(
    repository: &WorkflowRepository,
    handlers: &StepHandlerRegistry,
    config: &ExecutionConfig,
    claim: &ClaimedStep,
) {
    let Some(handler_id) = claim.handler_id.as_deref() else {
        fail_claim(
            repository,
            claim,
            AttemptStatus::Failed,
            "handler_not_found",
        )
        .await;
        return;
    };
    if !handlers.contains(handler_id) {
        fail_claim(
            repository,
            claim,
            AttemptStatus::Failed,
            "handler_not_found",
        )
        .await;
        return;
    }

    let handlers = handlers.clone();
    let input = claim.input.clone().unwrap_or(Value::Null);
    let handler_identifier = handler_id.to_owned();
    let mut handler = AbortOnDrop::new(tokio::spawn(async move {
        handlers.execute(&handler_identifier, input).await
    }));
    let deadline = sleep(config.handler_timeout);
    tokio::pin!(deadline);
    let mut heartbeats = interval(config.heartbeat_interval);
    heartbeats.tick().await;

    loop {
        tokio::select! {
            result = &mut handler.handle => {
                match result {
                    Ok(Ok(output)) => match repository.complete_step(claim, output).await {
                        Ok(_) => debug!(step_id = %claim.step_id, attempt_number = claim.attempt_number, "worker.step_completed"),
                        Err(PersistenceError::PayloadTooLarge) => {
                            fail_claim(repository, claim, AttemptStatus::Failed, "invalid_output").await;
                        }
                        Err(PersistenceError::LeaseLost) => warn!(step_id = %claim.step_id, "worker.result_rejected_after_lease_loss"),
                        Err(failure) => warn!(step_id = %claim.step_id, error_code = %failure, "worker.result_commit_failed"),
                    },
                    Ok(Err(handler_error)) => {
                        fail_claim(repository, claim, AttemptStatus::Failed, handler_error.code()).await;
                    }
                    Err(join_error) if join_error.is_panic() => {
                        fail_claim(repository, claim, AttemptStatus::Failed, "handler_panicked").await;
                    }
                    Err(_) => {
                        fail_claim(repository, claim, AttemptStatus::Failed, "handler_cancelled").await;
                    }
                }
                return;
            }
            _ = &mut deadline => {
                handler.abort().await;
                fail_claim(repository, claim, AttemptStatus::TimedOut, "handler_timeout").await;
                return;
            }
            _ = heartbeats.tick() => {
                match repository.renew_lease(claim, config.lease_duration).await {
                    Ok(expiry) => debug!(step_id = %claim.step_id, lease_expires_at = %expiry, "worker.lease_renewed"),
                    Err(PersistenceError::LeaseLost) => {
                        handler.abort().await;
                        warn!(step_id = %claim.step_id, "worker.lease_lost");
                        return;
                    }
                    Err(failure) => {
                        handler.abort().await;
                        warn!(step_id = %claim.step_id, error_code = %failure, "worker.heartbeat_failed");
                        return;
                    }
                }
            }
        }
    }
}

async fn fail_claim(
    repository: &WorkflowRepository,
    claim: &ClaimedStep,
    status: AttemptStatus,
    error_code: &str,
) {
    match repository.fail_step(claim, status, error_code).await {
        Ok(()) => error!(step_id = %claim.step_id, error_code, "worker.step_failed"),
        Err(PersistenceError::LeaseLost) => {
            warn!(step_id = %claim.step_id, "worker.failure_rejected_after_lease_loss");
        }
        Err(failure) => {
            warn!(step_id = %claim.step_id, error_code = %failure, "worker.failure_commit_failed")
        }
    }
}

struct AbortOnDrop<T> {
    handle: JoinHandle<T>,
}

impl<T> AbortOnDrop<T> {
    fn new(handle: JoinHandle<T>) -> Self {
        Self { handle }
    }

    async fn abort(&mut self) {
        self.handle.abort();
        let _ = (&mut self.handle).await;
    }
}

impl<T> Deref for AbortOnDrop<T> {
    type Target = JoinHandle<T>;

    fn deref(&self) -> &Self::Target {
        &self.handle
    }
}

impl<T> DerefMut for AbortOnDrop<T> {
    fn deref_mut(&mut self) -> &mut Self::Target {
        &mut self.handle
    }
}

impl<T> Drop for AbortOnDrop<T> {
    fn drop(&mut self) {
        self.handle.abort();
    }
}

fn valid_config(config: &ExecutionConfig) -> bool {
    (1..=64).contains(&config.concurrency)
        && (Duration::from_millis(20)..=Duration::from_millis(5_000))
            .contains(&config.poll_interval)
        && (Duration::from_secs(3)..=Duration::from_secs(600)).contains(&config.lease_duration)
        && (Duration::from_secs(1)..=Duration::from_secs(199)).contains(&config.heartbeat_interval)
        && config.heartbeat_interval.saturating_mul(3) < config.lease_duration
        && (Duration::from_secs(1)..=Duration::from_secs(3_600)).contains(&config.handler_timeout)
        && (Duration::from_secs(1)..=Duration::from_secs(300)).contains(&config.shutdown_timeout)
}
