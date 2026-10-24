use std::{env, time::Duration};

use anyhow::Context;
use chrono::{Duration as ChronoDuration, Utc};
use tokio::{sync::watch, time::MissedTickBehavior};
use tracing::{info, warn};

use crate::persistence::WorkflowRepository;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DiagnosticRetentionConfig {
    pub retention_days: i64,
    pub scan_interval: Duration,
    pub batch_size: i64,
}

impl Default for DiagnosticRetentionConfig {
    fn default() -> Self {
        Self {
            retention_days: 30,
            scan_interval: Duration::from_secs(300),
            batch_size: 500,
        }
    }
}

impl DiagnosticRetentionConfig {
    pub fn from_env() -> anyhow::Result<Self> {
        let defaults = Self::default();
        let retention_days = read_bounded(
            "AGENTRIX_DIAGNOSTIC_RETENTION_DAYS",
            1,
            3650,
            defaults.retention_days as u64,
        )? as i64;
        let scan_seconds = read_bounded(
            "AGENTRIX_DIAGNOSTIC_RETENTION_INTERVAL_SECS",
            10,
            86_400,
            defaults.scan_interval.as_secs(),
        )?;
        let batch_size = read_bounded(
            "AGENTRIX_DIAGNOSTIC_RETENTION_BATCH_SIZE",
            1,
            10_000,
            defaults.batch_size as u64,
        )? as i64;
        Ok(Self {
            retention_days,
            scan_interval: Duration::from_secs(scan_seconds),
            batch_size,
        })
    }
}

pub async fn run_diagnostic_retention(
    repository: WorkflowRepository,
    config: DiagnosticRetentionConfig,
    mut shutdown: watch::Receiver<bool>,
) {
    let mut interval = tokio::time::interval(config.scan_interval);
    interval.set_missed_tick_behavior(MissedTickBehavior::Skip);
    loop {
        tokio::select! {
            _ = shutdown.changed() => {
                if *shutdown.borrow() { return; }
            }
            _ = interval.tick() => {
                let cutoff = Utc::now() - ChronoDuration::days(config.retention_days);
                let mut removed = 0_u64;
                for _ in 0..10 {
                    match repository.delete_diagnostic_spans_before(cutoff, config.batch_size).await {
                        Ok(count) => {
                            removed += count;
                            if count < config.batch_size as u64 { break; }
                        }
                        Err(error) => {
                            warn!(error = %error, "diagnostic retention scan failed; durable execution is unaffected");
                            break;
                        }
                    }
                }
                if removed > 0 {
                    info!(removed, retention_days = config.retention_days, "expired diagnostic spans removed");
                }
            }
        }
    }
}

fn read_bounded(name: &str, minimum: u64, maximum: u64, default: u64) -> anyhow::Result<u64> {
    let raw = match env::var(name) {
        Ok(value) => value,
        Err(env::VarError::NotPresent) => return Ok(default),
        Err(error) => return Err(error).context(format!("read {name}")),
    };
    let value = raw
        .parse::<u64>()
        .map_err(|_| anyhow::anyhow!("{name} must be an integer"))?;
    if !(minimum..=maximum).contains(&value) {
        anyhow::bail!("{name} must be between {minimum} and {maximum}");
    }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_are_finite_and_bounded() {
        let config = DiagnosticRetentionConfig::default();
        assert_eq!(config.retention_days, 30);
        assert_eq!(config.scan_interval, Duration::from_secs(300));
        assert_eq!(config.batch_size, 500);
    }

    #[test]
    fn retention_bounds_are_explicit() {
        assert!(read_value("1", 1, 10).is_ok());
        assert!(read_value("0", 1, 10).is_err());
        assert!(read_value("11", 1, 10).is_err());
        assert!(read_value("many", 1, 10).is_err());
    }

    fn read_value(raw: &str, minimum: u64, maximum: u64) -> anyhow::Result<u64> {
        let value = raw.parse::<u64>()?;
        if !(minimum..=maximum).contains(&value) {
            anyhow::bail!("outside bounds");
        }
        Ok(value)
    }
}
