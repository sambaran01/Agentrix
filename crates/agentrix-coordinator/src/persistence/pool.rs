use std::{str::FromStr, time::Duration};

use sqlx::{
    ConnectOptions, PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};

use super::PersistenceError;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MigrationMode {
    Apply,
    Verify,
}

#[derive(Clone, PartialEq, Eq)]
pub struct DatabaseConfig {
    pub connection_url: String,
    pub pool_size: u32,
    pub connection_timeout: Duration,
    pub operation_timeout: Duration,
    pub migration_mode: MigrationMode,
}

impl std::fmt::Debug for DatabaseConfig {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("DatabaseConfig")
            .field("connection_url", &"[REDACTED]")
            .field("pool_size", &self.pool_size)
            .field("connection_timeout", &self.connection_timeout)
            .field("operation_timeout", &self.operation_timeout)
            .field("migration_mode", &self.migration_mode)
            .finish()
    }
}

pub async fn create_pool(config: &DatabaseConfig) -> Result<PgPool, PersistenceError> {
    let options = PgConnectOptions::from_str(&config.connection_url)
        .map_err(|_| PersistenceError::Database)?
        .options([(
            "statement_timeout",
            format!("{}ms", config.operation_timeout.as_millis()),
        )])
        .disable_statement_logging();
    PgPoolOptions::new()
        .max_connections(config.pool_size)
        .acquire_timeout(config.connection_timeout)
        .connect_with(options)
        .await
        .map_err(Into::into)
}
