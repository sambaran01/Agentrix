use anyhow::Context;
#[cfg(feature = "otel")]
use opentelemetry::trace::TracerProvider;
#[cfg(feature = "otel")]
use std::{env, time::Duration};
#[cfg(feature = "otel")]
use tracing::info;
#[cfg(feature = "otel")]
use tracing::warn;
#[cfg(feature = "otel")]
use tracing_subscriber::filter::filter_fn;
use tracing_subscriber::{EnvFilter, fmt, prelude::*};

use crate::config::{AppConfig, LogFormat};

#[cfg(feature = "otel")]
pub struct TelemetryGuard(opentelemetry_sdk::trace::SdkTracerProvider);

#[cfg(not(feature = "otel"))]
pub struct TelemetryGuard;

impl TelemetryGuard {
    pub fn shutdown(self) {
        #[cfg(feature = "otel")]
        if let Err(error) = self.0.force_flush() {
            warn!(error = %error, "OpenTelemetry flush failed; durable execution is unaffected");
        }
    }
}

pub fn initialize_tracing(config: &AppConfig) -> anyhow::Result<TelemetryGuard> {
    let filter =
        EnvFilter::try_new(config.log_level.as_str()).context("build configured tracing filter")?;
    let registry = tracing_subscriber::registry().with(filter);

    #[cfg(feature = "otel")]
    let provider = build_provider()?;
    #[cfg(feature = "otel")]
    let telemetry_layer = tracing_opentelemetry::layer()
        .with_tracer(provider.tracer("agentrix-coordinator"))
        .with_filter(filter_fn(|metadata| metadata.name() == "http.request"));
    #[cfg(feature = "otel")]
    let registry = registry.with(telemetry_layer);

    match config.log_format {
        LogFormat::Pretty => registry
            .with(fmt::layer().pretty())
            .try_init()
            .context("initialize human-readable tracing output")?,
        LogFormat::Json => registry
            .with(fmt::layer().json())
            .try_init()
            .context("initialize JSON tracing output")?,
    }
    #[cfg(feature = "otel")]
    return Ok(TelemetryGuard(provider));
    #[cfg(not(feature = "otel"))]
    Ok(TelemetryGuard)
}

#[cfg(feature = "otel")]
fn build_provider() -> anyhow::Result<opentelemetry_sdk::trace::SdkTracerProvider> {
    use opentelemetry_otlp::WithExportConfig;
    use opentelemetry_sdk::trace::{BatchConfigBuilder, BatchSpanProcessor};

    let exporter_mode = env::var("AGENTRIX_OTEL_EXPORTER").unwrap_or_else(|_| "none".to_owned());
    let mut builder = opentelemetry_sdk::trace::SdkTracerProvider::builder();
    match exporter_mode.as_str() {
        "none" => info!("OpenTelemetry exporter disabled"),
        "otlp" => {
            let endpoint = env::var("AGENTRIX_OTEL_ENDPOINT")
                .context("AGENTRIX_OTEL_ENDPOINT is required when exporter=otlp")?;
            if !valid_otlp_endpoint(&endpoint) {
                anyhow::bail!("AGENTRIX_OTEL_ENDPOINT must be a bounded HTTP(S) endpoint");
            }
            let queue_size = bounded_env("AGENTRIX_OTEL_MAX_QUEUE_SIZE", 2048, 16, 16_384)?;
            let batch_size = bounded_env("AGENTRIX_OTEL_MAX_BATCH_SIZE", 512, 1, queue_size)?;
            let timeout_seconds = bounded_env("AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS", 3, 1, 30)?;
            let exporter = opentelemetry_otlp::SpanExporter::builder()
                .with_http()
                .with_endpoint(endpoint)
                .with_timeout(Duration::from_secs(timeout_seconds as u64))
                .build()
                .context("configure OTLP span exporter")?;
            let batch_config = BatchConfigBuilder::default()
                .with_max_queue_size(queue_size)
                .with_max_export_batch_size(batch_size)
                .build();
            builder = builder.with_span_processor(
                BatchSpanProcessor::builder(exporter)
                    .with_batch_config(batch_config)
                    .build(),
            );
            info!("OpenTelemetry OTLP span exporter enabled");
        }
        _ => anyhow::bail!("AGENTRIX_OTEL_EXPORTER must be none or otlp"),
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
fn bounded_env(
    name: &str,
    default: usize,
    minimum: usize,
    maximum: usize,
) -> anyhow::Result<usize> {
    let raw = match env::var(name) {
        Ok(raw) => Some(raw),
        Err(env::VarError::NotPresent) => None,
        Err(error) => return Err(error).with_context(|| format!("read {name}")),
    };
    bounded_value(name, raw.as_deref(), default, minimum, maximum)
}

#[cfg(feature = "otel")]
fn bounded_value(
    name: &str,
    raw: Option<&str>,
    default: usize,
    minimum: usize,
    maximum: usize,
) -> anyhow::Result<usize> {
    let value = match raw {
        Some(raw) => raw
            .parse::<usize>()
            .with_context(|| format!("{name} must be an integer"))?,
        None => default,
    };
    if !(minimum..=maximum).contains(&value) {
        anyhow::bail!("{name} must be between {minimum} and {maximum}");
    }
    Ok(value)
}

#[cfg(all(test, feature = "otel"))]
mod tests {
    use super::{bounded_value, valid_otlp_endpoint};

    #[test]
    fn otlp_endpoints_reject_credentials_and_malformed_hosts() {
        assert!(valid_otlp_endpoint("http://127.0.0.1:4318/v1/traces"));
        assert!(valid_otlp_endpoint("https://collector.example:4318"));
        assert!(!valid_otlp_endpoint(
            "https://user:secret@collector.example"
        ));
        assert!(!valid_otlp_endpoint("http://"));
        assert!(!valid_otlp_endpoint(
            "http://collector.example?token=secret"
        ));
        assert!(!valid_otlp_endpoint(
            "http://collector.example/v1/traces?token=secret"
        ));
        assert!(!valid_otlp_endpoint(
            "http://collector.example/v1/traces#fragment"
        ));
    }

    #[test]
    fn otlp_batch_resources_are_bounded() {
        let queue = bounded_value("queue", Some("64"), 2048, 16, 16_384).unwrap();
        let batch = bounded_value("batch", Some("16"), 512, 1, queue).unwrap();
        let timeout = bounded_value("timeout", Some("2"), 3, 1, 30).unwrap();
        assert_eq!((queue, batch, timeout), (64, 16, 2));
        assert!(bounded_value("batch", Some("65"), 512, 1, queue).is_err());
        assert!(bounded_value("queue", Some("15"), 2048, 16, 16_384).is_err());
        assert!(bounded_value("timeout", Some("31"), 3, 1, 30).is_err());
    }
}
