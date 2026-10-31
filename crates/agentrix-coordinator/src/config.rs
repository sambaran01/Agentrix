use std::{collections::HashMap, env, net::SocketAddr, str::FromStr, time::Duration};

use crate::execution::ExecutionConfig;
use crate::persistence::{DatabaseConfig, MigrationMode};
use crate::worker_auth::WorkerCredential;
use sqlx::postgres::PgConnectOptions;
use thiserror::Error;

const DEFAULT_BIND_ADDRESS: &str = "127.0.0.1:8080";
const DEFAULT_SERVICE_NAME: &str = "agentrix-coordinator";
const DEFAULT_SHUTDOWN_TIMEOUT_SECONDS: u64 = 30;
const MAX_SHUTDOWN_TIMEOUT_SECONDS: u64 = 300;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LogLevel {
    Trace,
    Debug,
    Info,
    Warn,
    Error,
}

impl LogLevel {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Trace => "trace",
            Self::Debug => "debug",
            Self::Info => "info",
            Self::Warn => "warn",
            Self::Error => "error",
        }
    }
}

impl FromStr for LogLevel {
    type Err = ConfigError;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value {
            "trace" => Ok(Self::Trace),
            "debug" => Ok(Self::Debug),
            "info" => Ok(Self::Info),
            "warn" => Ok(Self::Warn),
            "error" => Ok(Self::Error),
            _ => Err(ConfigError::invalid(
                "AGENTRIX_LOG_LEVEL",
                "trace, debug, info, warn, or error",
            )),
        }
    }
}

impl std::fmt::Display for LogLevel {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(self.as_str())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RuntimeEnvironment {
    Local,
    Development,
    Test,
    Production,
}

impl RuntimeEnvironment {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Local => "local",
            Self::Development => "development",
            Self::Test => "test",
            Self::Production => "production",
        }
    }
}

impl FromStr for RuntimeEnvironment {
    type Err = ConfigError;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value {
            "local" => Ok(Self::Local),
            "development" => Ok(Self::Development),
            "test" => Ok(Self::Test),
            "production" => Ok(Self::Production),
            _ => Err(ConfigError::invalid(
                "AGENTRIX_ENVIRONMENT",
                "local, development, test, or production",
            )),
        }
    }
}

impl std::fmt::Display for RuntimeEnvironment {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(self.as_str())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LogFormat {
    Pretty,
    Json,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PersistenceMode {
    Stateless,
    Postgres,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum WorkflowExecutionMode {
    Disabled,
    Enabled,
    Remote,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct WorkerControlConfig {
    pub enabled: bool,
    pub credential: Option<WorkerCredential>,
    pub credentials_by_worker: HashMap<uuid::Uuid, WorkerCredential>,
    pub heartbeat_interval: Duration,
    pub lease_duration: Duration,
    pub expiration_scan_interval: Duration,
    pub max_metadata_bytes: usize,
    pub python_handler_allowlist: Vec<String>,
}

impl Default for WorkerControlConfig {
    fn default() -> Self {
        Self {
            enabled: false,
            credential: None,
            credentials_by_worker: HashMap::new(),
            heartbeat_interval: Duration::from_secs(5),
            lease_duration: Duration::from_secs(30),
            expiration_scan_interval: Duration::from_secs(2),
            max_metadata_bytes: 4_096,
            python_handler_allowlist: Vec::new(),
        }
    }
}

impl FromStr for WorkflowExecutionMode {
    type Err = ConfigError;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value {
            "disabled" => Ok(Self::Disabled),
            "enabled" | "local" => Ok(Self::Enabled),
            "remote" => Ok(Self::Remote),
            _ => Err(ConfigError::invalid(
                "AGENTRIX_EXECUTION_MODE",
                "disabled, enabled (local), or remote",
            )),
        }
    }
}

impl FromStr for PersistenceMode {
    type Err = ConfigError;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value {
            "stateless" => Ok(Self::Stateless),
            "postgres" => Ok(Self::Postgres),
            _ => Err(ConfigError::invalid(
                "AGENTRIX_PERSISTENCE_MODE",
                "stateless or postgres",
            )),
        }
    }
}

impl LogFormat {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Pretty => "pretty",
            Self::Json => "json",
        }
    }
}

impl FromStr for LogFormat {
    type Err = ConfigError;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value {
            "pretty" => Ok(Self::Pretty),
            "json" => Ok(Self::Json),
            _ => Err(ConfigError::invalid(
                "AGENTRIX_LOG_FORMAT",
                "pretty or json",
            )),
        }
    }
}

impl std::fmt::Display for LogFormat {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(self.as_str())
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AppConfig {
    pub http_bind_address: SocketAddr,
    pub service_name: String,
    pub log_level: LogLevel,
    pub runtime_environment: RuntimeEnvironment,
    pub shutdown_timeout: Duration,
    pub log_format: LogFormat,
    pub persistence_mode: PersistenceMode,
    pub database: Option<DatabaseConfig>,
    pub execution_mode: WorkflowExecutionMode,
    pub execution: ExecutionConfig,
    pub worker_control: WorkerControlConfig,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            http_bind_address: DEFAULT_BIND_ADDRESS
                .parse()
                .expect("static default bind address is valid"),
            service_name: DEFAULT_SERVICE_NAME.to_owned(),
            log_level: LogLevel::Info,
            runtime_environment: RuntimeEnvironment::Local,
            shutdown_timeout: Duration::from_secs(DEFAULT_SHUTDOWN_TIMEOUT_SECONDS),
            log_format: LogFormat::Pretty,
            persistence_mode: PersistenceMode::Stateless,
            database: None,
            execution_mode: WorkflowExecutionMode::Disabled,
            execution: ExecutionConfig::default(),
            worker_control: WorkerControlConfig::default(),
        }
    }
}

impl AppConfig {
    pub fn from_env() -> Result<Self, ConfigError> {
        Self::from_pairs(env::vars())
    }

    pub fn from_pairs<K, V>(pairs: impl IntoIterator<Item = (K, V)>) -> Result<Self, ConfigError>
    where
        K: AsRef<str>,
        V: AsRef<str>,
    {
        let pairs: Vec<(String, String)> = pairs
            .into_iter()
            .map(|(key, value)| (key.as_ref().to_owned(), value.as_ref().to_owned()))
            .collect();
        let mut config = Self::default();
        let mut persistence_mode_was_set = false;
        let mut database_url = None;
        let mut database_pool_size = 16;
        let mut database_connection_timeout = 5;
        let mut database_operation_timeout = 10;
        let mut migration_mode = MigrationMode::Apply;
        let mut worker_concurrency = 4;
        let mut worker_poll_interval_ms = 250;
        let mut workflow_lease_seconds = 30;
        let mut workflow_heartbeat_seconds = 5;
        let mut step_handler_timeout_seconds = 300;
        let mut worker_control_enabled = false;
        let mut worker_auth_token = None;
        let mut worker_auth_tokens_json = None;
        let mut worker_heartbeat_seconds = 5;
        let mut worker_lease_seconds = 30;
        let mut worker_expiration_scan_seconds = 2;
        let mut worker_max_metadata_bytes = 4_096;
        let mut python_handler_allowlist = Vec::new();

        for (key, value) in pairs {
            match key.as_str() {
                "AGENTRIX_HTTP_ADDR" => {
                    config.http_bind_address = value.parse().map_err(|_| {
                        ConfigError::invalid("AGENTRIX_HTTP_ADDR", "a valid IP address and port")
                    })?;
                }
                "AGENTRIX_SERVICE_NAME" => {
                    config.service_name = value.to_owned();
                }
                "AGENTRIX_LOG_LEVEL" => config.log_level = value.parse()?,
                "AGENTRIX_ENVIRONMENT" => config.runtime_environment = value.parse()?,
                "AGENTRIX_SHUTDOWN_TIMEOUT_SECS" => {
                    let seconds = value.parse::<u64>().map_err(|_| {
                        ConfigError::invalid(
                            "AGENTRIX_SHUTDOWN_TIMEOUT_SECS",
                            "an integer from 1 through 300",
                        )
                    })?;
                    if !(1..=MAX_SHUTDOWN_TIMEOUT_SECONDS).contains(&seconds) {
                        return Err(ConfigError::invalid(
                            "AGENTRIX_SHUTDOWN_TIMEOUT_SECS",
                            "an integer from 1 through 300",
                        ));
                    }
                    config.shutdown_timeout = Duration::from_secs(seconds);
                }
                "AGENTRIX_LOG_FORMAT" => config.log_format = value.parse()?,
                "AGENTRIX_PERSISTENCE_MODE" => {
                    persistence_mode_was_set = true;
                    config.persistence_mode = value.parse()?;
                }
                "AGENTRIX_DATABASE_URL" => database_url = Some(value),
                "AGENTRIX_DATABASE_POOL_SIZE" => {
                    database_pool_size =
                        parse_bounded_integer(&value, "AGENTRIX_DATABASE_POOL_SIZE", 1, 100)?;
                }
                "AGENTRIX_DATABASE_CONNECT_TIMEOUT_SECS" => {
                    database_connection_timeout = parse_bounded_integer(
                        &value,
                        "AGENTRIX_DATABASE_CONNECT_TIMEOUT_SECS",
                        1,
                        300,
                    )?;
                }
                "AGENTRIX_DATABASE_OPERATION_TIMEOUT_SECS" => {
                    database_operation_timeout = parse_bounded_integer(
                        &value,
                        "AGENTRIX_DATABASE_OPERATION_TIMEOUT_SECS",
                        1,
                        300,
                    )?;
                }
                "AGENTRIX_DATABASE_MIGRATION_MODE" => {
                    migration_mode = match value.as_str() {
                        "apply" => MigrationMode::Apply,
                        "verify" => MigrationMode::Verify,
                        _ => {
                            return Err(ConfigError::invalid(
                                "AGENTRIX_DATABASE_MIGRATION_MODE",
                                "apply or verify",
                            ));
                        }
                    };
                }
                "AGENTRIX_EXECUTION_MODE" => config.execution_mode = value.parse()?,
                "AGENTRIX_WORKER_CONCURRENCY" => {
                    worker_concurrency =
                        parse_bounded_integer(&value, "AGENTRIX_WORKER_CONCURRENCY", 1, 64)?;
                }
                "AGENTRIX_WORKER_POLL_INTERVAL_MS" => {
                    worker_poll_interval_ms = parse_bounded_integer(
                        &value,
                        "AGENTRIX_WORKER_POLL_INTERVAL_MS",
                        20,
                        5_000,
                    )?;
                }
                "AGENTRIX_WORKFLOW_LEASE_SECS" => {
                    workflow_lease_seconds =
                        parse_bounded_integer(&value, "AGENTRIX_WORKFLOW_LEASE_SECS", 3, 600)?;
                }
                "AGENTRIX_WORKFLOW_HEARTBEAT_SECS" => {
                    workflow_heartbeat_seconds =
                        parse_bounded_integer(&value, "AGENTRIX_WORKFLOW_HEARTBEAT_SECS", 1, 199)?;
                }
                "AGENTRIX_STEP_HANDLER_TIMEOUT_SECS" => {
                    step_handler_timeout_seconds = parse_bounded_integer(
                        &value,
                        "AGENTRIX_STEP_HANDLER_TIMEOUT_SECS",
                        1,
                        3_600,
                    )?;
                }
                "AGENTRIX_WORKER_CONTROL_PLANE" => {
                    worker_control_enabled = match value.as_str() {
                        "enabled" => true,
                        "disabled" => false,
                        _ => {
                            return Err(ConfigError::invalid(
                                "AGENTRIX_WORKER_CONTROL_PLANE",
                                "enabled or disabled",
                            ));
                        }
                    };
                }
                "AGENTRIX_WORKER_AUTH_TOKEN" => worker_auth_token = Some(value),
                "AGENTRIX_WORKER_AUTH_TOKENS_JSON" => worker_auth_tokens_json = Some(value),
                "AGENTRIX_WORKER_HEARTBEAT_SECS" => {
                    worker_heartbeat_seconds =
                        parse_bounded_integer(&value, "AGENTRIX_WORKER_HEARTBEAT_SECS", 1, 199)?;
                }
                "AGENTRIX_WORKER_LEASE_SECS" => {
                    worker_lease_seconds =
                        parse_bounded_integer(&value, "AGENTRIX_WORKER_LEASE_SECS", 3, 600)?;
                }
                "AGENTRIX_WORKER_EXPIRATION_SCAN_SECS" => {
                    worker_expiration_scan_seconds = parse_bounded_integer(
                        &value,
                        "AGENTRIX_WORKER_EXPIRATION_SCAN_SECS",
                        1,
                        60,
                    )?;
                }
                "AGENTRIX_WORKER_MAX_METADATA_BYTES" => {
                    worker_max_metadata_bytes = parse_bounded_integer(
                        &value,
                        "AGENTRIX_WORKER_MAX_METADATA_BYTES",
                        256,
                        16_384,
                    )?;
                }
                "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST" => {
                    python_handler_allowlist = value
                        .split(',')
                        .filter(|identifier| !identifier.is_empty())
                        .map(str::to_owned)
                        .collect();
                }
                _ => {}
            }
        }

        config.execution = ExecutionConfig {
            concurrency: worker_concurrency as usize,
            poll_interval: Duration::from_millis(worker_poll_interval_ms),
            lease_duration: Duration::from_secs(workflow_lease_seconds),
            heartbeat_interval: Duration::from_secs(workflow_heartbeat_seconds),
            handler_timeout: Duration::from_secs(step_handler_timeout_seconds),
            shutdown_timeout: config.shutdown_timeout,
        };

        if worker_auth_token.is_some() && worker_auth_tokens_json.is_some() {
            return Err(ConfigError::invalid(
                "AGENTRIX_WORKER_AUTH_TOKENS_JSON",
                "configure either the legacy shared token or per-worker tokens, not both",
            ));
        }
        let credential = match (worker_control_enabled, worker_auth_token) {
            (false, None) => None,
            (false, Some(_)) => {
                return Err(ConfigError::invalid(
                    "AGENTRIX_WORKER_AUTH_TOKEN",
                    "unset unless AGENTRIX_WORKER_CONTROL_PLANE=enabled",
                ));
            }
            (true, None) if worker_auth_tokens_json.is_some() => None,
            (true, None) => {
                return Err(ConfigError::invalid(
                    "AGENTRIX_WORKER_AUTH_TOKEN",
                    "a high-entropy token of at least 32 bytes",
                ));
            }
            (true, Some(token)) => {
                if token.len() < 32
                    || token.len() > 4_096
                    || !token.is_ascii()
                    || token.chars().any(char::is_whitespace)
                    || token.chars().any(char::is_control)
                {
                    return Err(ConfigError::invalid(
                        "AGENTRIX_WORKER_AUTH_TOKEN",
                        "a visible ASCII token of 32 through 4096 bytes without whitespace",
                    ));
                }
                Some(WorkerCredential::from_token(&token))
            }
        };
        let credentials_by_worker = match (worker_control_enabled, worker_auth_tokens_json) {
            (false, None) => HashMap::new(),
            (false, Some(_)) => {
                return Err(ConfigError::invalid(
                    "AGENTRIX_WORKER_AUTH_TOKENS_JSON",
                    "unset unless AGENTRIX_WORKER_CONTROL_PLANE=enabled",
                ));
            }
            (true, None) => HashMap::new(),
            (true, Some(raw)) => parse_worker_auth_tokens(&raw)?,
        };
        config.worker_control = WorkerControlConfig {
            enabled: worker_control_enabled,
            credential,
            credentials_by_worker,
            heartbeat_interval: Duration::from_secs(worker_heartbeat_seconds),
            lease_duration: Duration::from_secs(worker_lease_seconds),
            expiration_scan_interval: Duration::from_secs(worker_expiration_scan_seconds),
            max_metadata_bytes: worker_max_metadata_bytes as usize,
            python_handler_allowlist,
        };

        match (
            config.persistence_mode,
            persistence_mode_was_set,
            database_url,
        ) {
            (PersistenceMode::Stateless, false, Some(_)) => {
                return Err(ConfigError::invalid(
                    "AGENTRIX_PERSISTENCE_MODE",
                    "postgres when AGENTRIX_DATABASE_URL is set",
                ));
            }
            (PersistenceMode::Stateless, true, Some(_)) => {
                return Err(ConfigError::invalid(
                    "AGENTRIX_DATABASE_URL",
                    "unset when persistence mode is stateless",
                ));
            }
            (PersistenceMode::Stateless, _, None) => {}
            (PersistenceMode::Postgres, _, None) => {
                return Err(ConfigError::invalid(
                    "AGENTRIX_DATABASE_URL",
                    "a PostgreSQL connection URL when persistence mode is postgres",
                ));
            }
            (PersistenceMode::Postgres, _, Some(connection_url)) => {
                config.database = Some(DatabaseConfig {
                    connection_url,
                    pool_size: database_pool_size as u32,
                    connection_timeout: Duration::from_secs(database_connection_timeout),
                    operation_timeout: Duration::from_secs(database_operation_timeout),
                    migration_mode,
                });
            }
        }

        config.validate()?;
        Ok(config)
    }

    pub fn validate(&self) -> Result<(), ConfigError> {
        if !self.http_bind_address.ip().is_loopback() {
            return Err(ConfigError::invalid(
                "AGENTRIX_HTTP_ADDR",
                "a loopback IP address and port; coordinator APIs remain loopback-only",
            ));
        }

        let name = self.service_name.trim();
        if name.is_empty()
            || name.chars().count() > 128
            || name.chars().any(char::is_control)
            || name != self.service_name
        {
            return Err(ConfigError::invalid(
                "AGENTRIX_SERVICE_NAME",
                "a non-empty service name up to 128 characters without control characters",
            ));
        }

        let seconds = self.shutdown_timeout.as_secs();
        if !(1..=MAX_SHUTDOWN_TIMEOUT_SECONDS).contains(&seconds)
            || self.shutdown_timeout.subsec_nanos() != 0
        {
            return Err(ConfigError::invalid(
                "AGENTRIX_SHUTDOWN_TIMEOUT_SECS",
                "an integer from 1 through 300",
            ));
        }

        match (self.persistence_mode, self.database.as_ref()) {
            (PersistenceMode::Stateless, None) => {}
            (PersistenceMode::Stateless, Some(_)) => {
                return Err(ConfigError::invalid(
                    "AGENTRIX_DATABASE_URL",
                    "unset when persistence mode is stateless",
                ));
            }
            (PersistenceMode::Postgres, None) => {
                return Err(ConfigError::invalid(
                    "AGENTRIX_DATABASE_URL",
                    "a PostgreSQL connection URL when persistence mode is postgres",
                ));
            }
            (PersistenceMode::Postgres, Some(database)) => {
                if database.connection_url.trim().is_empty()
                    || PgConnectOptions::from_str(&database.connection_url).is_err()
                {
                    return Err(ConfigError::invalid(
                        "AGENTRIX_DATABASE_URL",
                        "a valid PostgreSQL connection URL",
                    ));
                }
                if !(1..=100).contains(&database.pool_size) {
                    return Err(ConfigError::invalid(
                        "AGENTRIX_DATABASE_POOL_SIZE",
                        "an integer from 1 through 100",
                    ));
                }
                for (variable, timeout) in [
                    (
                        "AGENTRIX_DATABASE_CONNECT_TIMEOUT_SECS",
                        database.connection_timeout,
                    ),
                    (
                        "AGENTRIX_DATABASE_OPERATION_TIMEOUT_SECS",
                        database.operation_timeout,
                    ),
                ] {
                    if !(1..=300).contains(&timeout.as_secs()) || timeout.subsec_nanos() != 0 {
                        return Err(ConfigError::invalid(
                            variable,
                            "an integer from 1 through 300",
                        ));
                    }
                }
            }
        }

        if self.execution_mode != WorkflowExecutionMode::Disabled
            && self.persistence_mode != PersistenceMode::Postgres
        {
            return Err(ConfigError::invalid(
                "AGENTRIX_EXECUTION_MODE",
                "disabled unless AGENTRIX_PERSISTENCE_MODE=postgres",
            ));
        }
        if self.execution_mode == WorkflowExecutionMode::Remote && !self.worker_control.enabled {
            return Err(ConfigError::invalid(
                "AGENTRIX_EXECUTION_MODE",
                "remote requires AGENTRIX_WORKER_CONTROL_PLANE=enabled",
            ));
        }
        if self.worker_control.enabled {
            if self.persistence_mode != PersistenceMode::Postgres {
                return Err(ConfigError::invalid(
                    "AGENTRIX_WORKER_CONTROL_PLANE",
                    "enabled only when AGENTRIX_PERSISTENCE_MODE=postgres",
                ));
            }
            if self.worker_control.credential.is_none()
                && self.worker_control.credentials_by_worker.is_empty()
            {
                return Err(ConfigError::invalid(
                    "AGENTRIX_WORKER_AUTH_TOKENS_JSON",
                    "a high-entropy shared token or a map of worker IDs to unique tokens",
                ));
            }
        } else if self.worker_control.credential.is_some()
            || !self.worker_control.credentials_by_worker.is_empty()
        {
            return Err(ConfigError::invalid(
                "AGENTRIX_WORKER_AUTH_TOKEN",
                "worker credentials must be unset unless AGENTRIX_WORKER_CONTROL_PLANE=enabled",
            ));
        }
        let python_handlers = &self.worker_control.python_handler_allowlist;
        if python_handlers.len() > 128
            || python_handlers.iter().any(|identifier| {
                !identifier.starts_with("python.") || !valid_handler_identifier(identifier)
            })
            || {
                let mut sorted = python_handlers.clone();
                sorted.sort_unstable();
                sorted.dedup();
                sorted.len() != python_handlers.len()
            }
        {
            return Err(ConfigError::invalid(
                "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST",
                "up to 128 unique python.* handler identifiers",
            ));
        }
        if !python_handlers.is_empty()
            && (self.execution_mode != WorkflowExecutionMode::Remote
                || !self.worker_control.enabled)
        {
            return Err(ConfigError::invalid(
                "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST",
                "remote execution with the authenticated worker control plane enabled",
            ));
        }
        if !(1..=199).contains(&self.worker_control.heartbeat_interval.as_secs())
            || self.worker_control.heartbeat_interval.subsec_nanos() != 0
            || !(3..=600).contains(&self.worker_control.lease_duration.as_secs())
            || self.worker_control.lease_duration.subsec_nanos() != 0
            || self
                .worker_control
                .heartbeat_interval
                .as_secs()
                .saturating_mul(3)
                >= self.worker_control.lease_duration.as_secs()
        {
            return Err(ConfigError::invalid(
                "AGENTRIX_WORKER_HEARTBEAT_SECS",
                "a bounded interval less than one third of AGENTRIX_WORKER_LEASE_SECS",
            ));
        }
        if !(1..=60).contains(&self.worker_control.expiration_scan_interval.as_secs())
            || self.worker_control.expiration_scan_interval.subsec_nanos() != 0
        {
            return Err(ConfigError::invalid(
                "AGENTRIX_WORKER_EXPIRATION_SCAN_SECS",
                "an integer from 1 through 60",
            ));
        }
        if !(256..=16_384).contains(&self.worker_control.max_metadata_bytes) {
            return Err(ConfigError::invalid(
                "AGENTRIX_WORKER_MAX_METADATA_BYTES",
                "an integer from 256 through 16384",
            ));
        }
        if !(1..=64).contains(&self.execution.concurrency)
            || !(20..=5_000).contains(&self.execution.poll_interval.as_millis())
            || !(3..=600).contains(&self.execution.lease_duration.as_secs())
            || self.execution.lease_duration.subsec_nanos() != 0
            || !(1..=199).contains(&self.execution.heartbeat_interval.as_secs())
            || self.execution.heartbeat_interval.subsec_nanos() != 0
            || self
                .execution
                .heartbeat_interval
                .as_secs()
                .saturating_mul(3)
                >= self.execution.lease_duration.as_secs()
            || !(1..=3_600).contains(&self.execution.handler_timeout.as_secs())
            || self.execution.handler_timeout.subsec_nanos() != 0
        {
            return Err(ConfigError::invalid(
                "AGENTRIX_WORKFLOW_LEASE_SECS",
                "bounded worker settings with heartbeat interval less than one third of the lease",
            ));
        }
        Ok(())
    }
}

fn valid_handler_identifier(identifier: &str) -> bool {
    !identifier.is_empty()
        && identifier.len() <= 64
        && identifier.is_ascii()
        && identifier.bytes().all(|byte| {
            byte.is_ascii_lowercase() || byte.is_ascii_digit() || b"._-".contains(&byte)
        })
        && identifier
            .as_bytes()
            .first()
            .is_some_and(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit())
}

fn parse_bounded_integer(
    value: &str,
    variable: &'static str,
    minimum: u64,
    maximum: u64,
) -> Result<u64, ConfigError> {
    let parsed = value
        .parse::<u64>()
        .map_err(|_| ConfigError::invalid(variable, "a valid bounded integer"))?;
    if !(minimum..=maximum).contains(&parsed) {
        return Err(ConfigError::invalid(variable, "a valid bounded integer"));
    }
    Ok(parsed)
}

fn parse_worker_auth_tokens(
    raw: &str,
) -> Result<HashMap<uuid::Uuid, WorkerCredential>, ConfigError> {
    let invalid = || {
        ConfigError::invalid(
            "AGENTRIX_WORKER_AUTH_TOKENS_JSON",
            "a JSON object mapping canonical worker UUIDs to unique high-entropy tokens",
        )
    };
    let entries: std::collections::BTreeMap<String, String> =
        serde_json::from_str(raw).map_err(|_| invalid())?;
    if entries.is_empty() || entries.len() > 128 {
        return Err(invalid());
    }
    let mut credentials = HashMap::with_capacity(entries.len());
    let mut fingerprints = std::collections::HashSet::with_capacity(entries.len());
    for (worker_id, token) in entries {
        let id = uuid::Uuid::parse_str(&worker_id).map_err(|_| invalid())?;
        if id.to_string() != worker_id
            || token.len() < 32
            || token.len() > 4_096
            || !token.is_ascii()
            || token
                .chars()
                .any(|character| character.is_whitespace() || character.is_control())
        {
            return Err(invalid());
        }
        let credential = WorkerCredential::from_token(&token);
        if !fingerprints.insert(credential.fingerprint()) {
            return Err(invalid());
        }
        credentials.insert(id, credential);
    }
    Ok(credentials)
}

#[derive(Debug, Error, PartialEq, Eq)]
pub enum ConfigError {
    #[error("invalid value for {variable}; expected {expected}")]
    InvalidValue {
        variable: &'static str,
        expected: &'static str,
    },
}

impl ConfigError {
    fn invalid(variable: &'static str, expected: &'static str) -> Self {
        Self::InvalidValue { variable, expected }
    }
}

#[cfg(test)]
mod persistence_tests {
    use super::{AppConfig, PersistenceMode, WorkflowExecutionMode};

    #[test]
    fn stateless_mode_remains_the_default() {
        let config = AppConfig::from_pairs(std::iter::empty::<(String, String)>()).unwrap();
        assert_eq!(config.persistence_mode, PersistenceMode::Stateless);
        assert!(config.database.is_none());
    }

    #[test]
    fn database_url_requires_explicit_persistent_mode() {
        let error = AppConfig::from_pairs([(
            "AGENTRIX_DATABASE_URL",
            "postgres://user:password@localhost/agentrix".to_owned(),
        )])
        .unwrap_err();
        assert!(error.to_string().contains("AGENTRIX_PERSISTENCE_MODE"));
        assert!(!error.to_string().contains("password"));
    }

    #[test]
    fn persistent_mode_requires_database_url() {
        let error = AppConfig::from_pairs([("AGENTRIX_PERSISTENCE_MODE", "postgres".to_owned())])
            .unwrap_err();
        assert!(error.to_string().contains("AGENTRIX_DATABASE_URL"));
    }

    #[test]
    fn database_settings_are_bounded_and_url_debug_is_redacted() {
        let config = AppConfig::from_pairs([
            ("AGENTRIX_PERSISTENCE_MODE", "postgres".to_owned()),
            (
                "AGENTRIX_DATABASE_URL",
                "postgres://user:private-token@127.0.0.1/agentrix".to_owned(),
            ),
            ("AGENTRIX_DATABASE_POOL_SIZE", "12".to_owned()),
            ("AGENTRIX_DATABASE_MIGRATION_MODE", "verify".to_owned()),
        ])
        .unwrap();
        let debug = format!("{config:?}");
        assert!(!debug.contains("private-token"));
        assert!(debug.contains("[REDACTED]"));
        assert_eq!(config.database.unwrap().pool_size, 12);
    }

    #[test]
    fn database_configuration_rejects_out_of_range_pool_sizes() {
        let error = AppConfig::from_pairs([
            ("AGENTRIX_PERSISTENCE_MODE", "postgres".to_owned()),
            (
                "AGENTRIX_DATABASE_URL",
                "postgres://localhost/agentrix".to_owned(),
            ),
            ("AGENTRIX_DATABASE_POOL_SIZE", "101".to_owned()),
        ])
        .unwrap_err();
        assert!(error.to_string().contains("AGENTRIX_DATABASE_POOL_SIZE"));
    }

    #[test]
    fn direct_persistent_configuration_fails_without_database() {
        let config = AppConfig {
            persistence_mode: PersistenceMode::Postgres,
            ..AppConfig::default()
        };
        let error = config.validate().unwrap_err();
        assert!(error.to_string().contains("AGENTRIX_DATABASE_URL"));
    }

    #[test]
    fn execution_mode_is_disabled_by_default_and_requires_postgres() {
        let config = AppConfig::from_pairs(std::iter::empty::<(String, String)>()).unwrap();
        assert_eq!(config.execution_mode, WorkflowExecutionMode::Disabled);

        let error =
            AppConfig::from_pairs([("AGENTRIX_EXECUTION_MODE", "enabled".to_owned())]).unwrap_err();
        assert!(
            error
                .to_string()
                .contains("AGENTRIX_PERSISTENCE_MODE=postgres")
        );
    }

    #[test]
    fn enabled_execution_requires_postgres_and_validates_lease_settings() {
        let config = AppConfig::from_pairs([
            ("AGENTRIX_PERSISTENCE_MODE", "postgres".to_owned()),
            (
                "AGENTRIX_DATABASE_URL",
                "postgres://localhost/agentrix".to_owned(),
            ),
            ("AGENTRIX_EXECUTION_MODE", "enabled".to_owned()),
            ("AGENTRIX_WORKER_CONCURRENCY", "8".to_owned()),
            ("AGENTRIX_WORKFLOW_LEASE_SECS", "30".to_owned()),
            ("AGENTRIX_WORKFLOW_HEARTBEAT_SECS", "5".to_owned()),
        ])
        .unwrap();
        assert_eq!(config.execution_mode, WorkflowExecutionMode::Enabled);
        assert_eq!(config.execution.concurrency, 8);

        let error = AppConfig::from_pairs([
            ("AGENTRIX_PERSISTENCE_MODE", "postgres".to_owned()),
            (
                "AGENTRIX_DATABASE_URL",
                "postgres://localhost/agentrix".to_owned(),
            ),
            ("AGENTRIX_EXECUTION_MODE", "enabled".to_owned()),
            ("AGENTRIX_WORKFLOW_LEASE_SECS", "9".to_owned()),
            ("AGENTRIX_WORKFLOW_HEARTBEAT_SECS", "3".to_owned()),
        ])
        .unwrap_err();
        assert!(error.to_string().contains("AGENTRIX_WORKFLOW_LEASE_SECS"));
    }

    #[test]
    fn python_worker_allowlist_is_explicit_and_remote_only() {
        let config = AppConfig::from_pairs([
            ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
            ("AGENTRIX_DATABASE_URL", "postgres://localhost/agentrix"),
            ("AGENTRIX_EXECUTION_MODE", "remote"),
            ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
            (
                "AGENTRIX_WORKER_AUTH_TOKEN",
                "a-long-worker-token-with-at-least-32-bytes",
            ),
            (
                "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST",
                "python.agent.echo,python.agent.graph",
            ),
        ])
        .unwrap();
        assert_eq!(
            config.worker_control.python_handler_allowlist,
            vec!["python.agent.echo", "python.agent.graph"]
        );
        assert!(
            AppConfig::from_pairs([(
                "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST",
                "python.agent.echo",
            )])
            .is_err()
        );
        assert!(
            AppConfig::from_pairs([
                ("AGENTRIX_PERSISTENCE_MODE", "postgres"),
                ("AGENTRIX_DATABASE_URL", "postgres://localhost/agentrix"),
                ("AGENTRIX_EXECUTION_MODE", "remote"),
                ("AGENTRIX_WORKER_CONTROL_PLANE", "enabled"),
                (
                    "AGENTRIX_WORKER_AUTH_TOKEN",
                    "a-long-worker-token-with-at-least-32-bytes",
                ),
                (
                    "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST",
                    "python.agent.echo,python.agent.echo",
                ),
            ])
            .is_err()
        );
    }
}
