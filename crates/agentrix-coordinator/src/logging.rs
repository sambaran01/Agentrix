use anyhow::Context;
use tracing_subscriber::{EnvFilter, fmt, prelude::*};

use crate::config::{AppConfig, LogFormat};

pub fn initialize_tracing(config: &AppConfig) -> anyhow::Result<()> {
    let filter =
        EnvFilter::try_new(config.log_level.as_str()).context("build configured tracing filter")?;
    let registry = tracing_subscriber::registry().with(filter);

    match config.log_format {
        LogFormat::Pretty => registry
            .with(fmt::layer().pretty())
            .try_init()
            .context("initialize human-readable tracing output"),
        LogFormat::Json => registry
            .with(fmt::layer().json())
            .try_init()
            .context("initialize JSON tracing output"),
    }
}
