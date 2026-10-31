use std::future::pending;

use agentrix_coordinator::{
    app::{build_router_with_execution_and_redis, build_router_with_repository},
    config::{AppConfig, PersistenceMode, WorkflowExecutionMode},
    execution::{WorkerPool, reference_handlers},
    lifecycle::{ShutdownOutcome, serve_with_shutdown},
    logging::initialize_tracing,
    operator_auth::GeneratedOperatorCredential,
    persistence::{MigrationMode, WorkflowRepository, create_pool},
    redis_wake::RedisWakePublisher,
    retention::{DiagnosticRetentionConfig, run_diagnostic_retention},
    worker_registry::{WorkerRegistry, run_expiration_scanner},
};
use anyhow::Context;
use tokio::{net::TcpListener, signal, sync::watch, time::timeout};
use tracing::{error, info, warn};

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    if let Some(command) = operator_credential_command()? {
        return run_operator_credential_command(command).await;
    }

    let config = AppConfig::from_env()?;
    config.validate()?;
    let telemetry = initialize_tracing(&config)?;

    let repository = match (&config.persistence_mode, &config.database) {
        (PersistenceMode::Stateless, None) => None,
        (PersistenceMode::Postgres, Some(database_config)) => {
            let pool = create_pool(database_config)
                .await
                .context("connect to required PostgreSQL persistence")?;
            let repository = WorkflowRepository::new(pool);
            match database_config.migration_mode {
                MigrationMode::Apply => repository
                    .apply_migrations()
                    .await
                    .context("apply PostgreSQL migrations")?,
                MigrationMode::Verify => repository
                    .verify_migrations()
                    .await
                    .context("verify PostgreSQL migrations")?,
            }
            repository
                .ping()
                .await
                .context("check required PostgreSQL persistence")?;
            Some(repository)
        }
        _ => anyhow::bail!("invalid persistence configuration"),
    };

    let listener = TcpListener::bind(config.http_bind_address)
        .await
        .with_context(|| format!("bind coordinator on {}", config.http_bind_address))?;
    let local_address = listener
        .local_addr()
        .context("read coordinator listener address")?;

    let mut worker_pool = None;
    let mut handler_registry = None;
    let mut worker_readiness = None;
    if config.execution_mode != WorkflowExecutionMode::Disabled {
        let handlers = reference_handlers().context("register built-in Rust step handlers")?;
        let repository = repository
            .clone()
            .context("execution mode requires PostgreSQL persistence")?;
        if config.execution_mode == WorkflowExecutionMode::Enabled {
            let mut execution_config = config.execution.clone();
            execution_config.shutdown_timeout = config.shutdown_timeout;
            let pool = WorkerPool::start(repository, handlers.clone(), execution_config)
                .context("start bounded PostgreSQL workflow workers")?;
            worker_readiness = Some(pool.readiness());
            worker_pool = Some(pool);
        } else {
            worker_readiness = Some(Default::default());
        }
        handler_registry = Some(handlers);
    }

    let (worker_control_shutdown, worker_control_receiver) = watch::channel(false);
    let mut expiration_scanner = None;
    let retention_config = DiagnosticRetentionConfig::from_env()?;
    let mut retention_scanner = repository.as_ref().map(|repository| {
        tokio::spawn(run_diagnostic_retention(
            repository.clone(),
            retention_config,
            worker_control_receiver.clone(),
        ))
    });
    if config.worker_control.enabled {
        let repository = repository
            .as_ref()
            .context("worker control plane requires PostgreSQL persistence")?;
        let registry = WorkerRegistry::new(
            repository.pool().clone(),
            config.worker_control.heartbeat_interval,
            config.worker_control.lease_duration,
            config.worker_control.max_metadata_bytes,
            config
                .worker_control
                .credential
                .as_ref()
                .map(agentrix_coordinator::worker_auth::WorkerCredential::fingerprint)
                .or_else(|| {
                    config
                        .worker_control
                        .credentials_by_worker
                        .values()
                        .next()
                        .map(agentrix_coordinator::worker_auth::WorkerCredential::fingerprint)
                })
                .expect("validated worker-control configuration requires authentication"),
        );
        expiration_scanner = Some(tokio::spawn(run_expiration_scanner(
            registry,
            config.worker_control.expiration_scan_interval,
            worker_control_receiver,
        )));
    }

    info!(
        service = %config.service_name,
        bind_address = %local_address,
        environment = %config.runtime_environment,
        "coordinator.started"
    );

    let shutdown_timeout = config.shutdown_timeout;
    let (redis_wake, redis_task) = match std::env::var("AGENTRIX_REDIS_URL") {
        Ok(url) => {
            let (publisher, task) = RedisWakePublisher::start(&url)?;
            (Some(publisher), Some(task))
        }
        Err(std::env::VarError::NotPresent) => (None, None),
        Err(_) => anyhow::bail!("invalid AGENTRIX_REDIS_URL"),
    };
    let service_name = config.service_name.clone();
    let worker_shutdown = worker_pool.as_ref().map(WorkerPool::shutdown_sender);
    let worker_control_shutdown_signal = worker_control_shutdown.clone();
    let shutdown_signal = async move {
        shutdown_signal().await;
        worker_control_shutdown_signal.send_replace(true);
        if let Some(sender) = worker_shutdown {
            sender.send_replace(true);
        }
    };
    let app = match (handler_registry, worker_readiness) {
        (Some(handlers), Some(readiness)) => build_router_with_execution_and_redis(
            config.clone(),
            repository.clone(),
            handlers,
            readiness,
            redis_wake,
        ),
        _ => build_router_with_repository(config, repository),
    };
    let result = serve_with_shutdown(listener, app, shutdown_signal, shutdown_timeout).await;
    if let Some(task) = redis_task {
        task.abort();
    }

    worker_control_shutdown.send_replace(true);
    if let Some(scanner) = retention_scanner.take()
        && timeout(shutdown_timeout, scanner).await.is_err()
    {
        warn!("diagnostic retention scanner exceeded shutdown deadline");
    }
    if let Some(scanner) = expiration_scanner {
        if timeout(shutdown_timeout, scanner).await.is_err() {
            warn!("worker expiration scanner exceeded shutdown deadline");
        }
    }

    if let Some(pool) = worker_pool {
        if !pool.shutdown().await {
            warn!("worker shutdown exceeded its deadline; unfinished leases will expire");
        }
    }

    let shutdown_result = match result {
        Ok(ShutdownOutcome::Graceful) => {
            info!(service = %service_name, "coordinator.stopped");
            Ok(())
        }
        Ok(ShutdownOutcome::DeadlineExceeded) => {
            warn!(
                service = %service_name,
                timeout_seconds = shutdown_timeout.as_secs(),
                "coordinator.stopped_after_shutdown_deadline"
            );
            Ok(())
        }
        Err(error) => {
            error!(error = %error, "coordinator server failed");
            Err(error).context("serve coordinator")
        }
    };
    telemetry.shutdown();
    shutdown_result
}

#[derive(Clone, Copy)]
enum OperatorCredentialCommand {
    Setup,
    Rotate,
}

fn operator_credential_command() -> anyhow::Result<Option<OperatorCredentialCommand>> {
    let mut arguments = std::env::args_os().skip(1);
    let Some(command) = arguments.next() else {
        return Ok(None);
    };
    if command != "operator-credential" {
        anyhow::bail!(
            "unexpected command; use `agentrix-coordinator operator-credential setup|rotate`"
        );
    }
    let action = arguments
        .next()
        .ok_or_else(|| anyhow::anyhow!("expected `setup` or `rotate`"))?;
    if arguments.next().is_some() {
        anyhow::bail!(
            "unexpected arguments; use `agentrix-coordinator operator-credential setup|rotate`"
        );
    }
    match action.to_str() {
        Some("setup") => Ok(Some(OperatorCredentialCommand::Setup)),
        Some("rotate") => Ok(Some(OperatorCredentialCommand::Rotate)),
        _ => anyhow::bail!("expected `setup` or `rotate`"),
    }
}

async fn run_operator_credential_command(command: OperatorCredentialCommand) -> anyhow::Result<()> {
    let config = AppConfig::from_env()?;
    config.validate()?;
    if config.persistence_mode != PersistenceMode::Postgres {
        anyhow::bail!("operator credential management requires PostgreSQL persistence");
    }
    let database = config
        .database
        .as_ref()
        .context("operator credential management requires PostgreSQL persistence")?;
    let pool = create_pool(database)
        .await
        .context("connect to required PostgreSQL persistence")?;
    let repository = WorkflowRepository::new(pool);
    repository
        .apply_migrations()
        .await
        .context("apply PostgreSQL migrations")?;

    let credential = GeneratedOperatorCredential::generate();
    let credential_id = credential.credential_id();
    let verifier = credential.verifier();
    match command {
        OperatorCredentialCommand::Setup => {
            // The repository operation is an atomic create-if-absent, avoiding
            // two racing setup commands invalidating the token printed by one.
            repository
                .provision_operator_authority(credential_id, verifier)
                .await
                .context("provision local operator authority")?;
        }
        OperatorCredentialCommand::Rotate => {
            repository
                .rotate_operator_authority(credential_id, verifier)
                .await
                .context("rotate local operator authority")?;
        }
    }
    repository.close().await;
    let token = credential.into_token();

    println!(
        "Local operator credential {}. Save this token now; it will not be shown again:\n{}",
        match command {
            OperatorCredentialCommand::Setup => "configured",
            OperatorCredentialCommand::Rotate => "rotated",
        },
        token
    );
    Ok(())
}

async fn shutdown_signal() {
    #[cfg(unix)]
    {
        let ctrl_c = async {
            if let Err(error) = signal::ctrl_c().await {
                warn!(error = %error, "could not register Ctrl+C handler");
                pending::<()>().await;
            }
        };
        let terminate = async {
            match signal::unix::signal(signal::unix::SignalKind::terminate()) {
                Ok(mut signal) => {
                    signal.recv().await;
                }
                Err(error) => {
                    warn!(error = %error, "could not register SIGTERM handler");
                    pending::<()>().await;
                }
            }
        };

        tokio::select! {
            _ = ctrl_c => info!("shutdown signal received: Ctrl+C"),
            _ = terminate => info!("shutdown signal received: SIGTERM"),
        }
    }

    #[cfg(not(unix))]
    {
        if let Err(error) = signal::ctrl_c().await {
            warn!(error = %error, "could not register Ctrl+C handler");
            pending::<()>().await;
        }
        info!("shutdown signal received: Ctrl+C");
    }
}
