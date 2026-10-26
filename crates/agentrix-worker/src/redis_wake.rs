//! Optional Redis Stream wake hints. HTTP claims and PostgreSQL fencing remain authoritative.

use std::time::Duration;

use redis::{AsyncConnectionConfig, Client, ConnectionAddr, streams::StreamReadReply};
use tokio::{sync::watch, task::JoinHandle, time::timeout};
use tracing::debug;
use tracing::warn;

const STREAM: &str = "agentrix:work:wake:v1";
const READ_COUNT: usize = 16;
const BLOCK_MS: u64 = 1_000;
const CONNECTION_TIMEOUT: Duration = Duration::from_secs(1);
const RESPONSE_TIMEOUT: Duration = Duration::from_millis(BLOCK_MS + 1_000);
const COMMAND_TIMEOUT: Duration = Duration::from_millis(BLOCK_MS + 2_000);
const RECONNECT_DELAY: Duration = Duration::from_secs(1);

fn redis_connection_config() -> AsyncConnectionConfig {
    AsyncConnectionConfig::new()
        .set_connection_timeout(Some(CONNECTION_TIMEOUT))
        .set_response_timeout(Some(RESPONSE_TIMEOUT))
}

#[derive(Debug, PartialEq)]
enum ReadOutcome<T> {
    Entries(T),
    Idle,
    Unavailable,
}

fn classify_read<T, E>(
    outcome: Result<Result<Option<T>, E>, tokio::time::error::Elapsed>,
) -> ReadOutcome<T> {
    match outcome {
        Ok(Ok(Some(reply))) => ReadOutcome::Entries(reply),
        Ok(Ok(None)) => ReadOutcome::Idle,
        Ok(Err(_)) | Err(_) => ReadOutcome::Unavailable,
    }
}

pub fn start(
    url: &str,
    mut shutdown: watch::Receiver<bool>,
) -> anyhow::Result<(watch::Receiver<u64>, JoinHandle<()>)> {
    let client = local_client(url)?;
    let endpoint = match client.get_connection_info().addr() {
        ConnectionAddr::Tcp(host, port) => format!("{host}:{port}"),
        _ => "unsupported loopback Redis address".to_owned(),
    };
    let connection_config = redis_connection_config();
    let (sender, receiver) = watch::channel(0_u64);
    let task = tokio::spawn(async move {
        let mut last_id = "$".to_owned();
        let mut sequence = 0_u64;
        let mut readiness_sequence = 0_u64;
        let mut unavailable = false;
        debug!(redis_endpoint = %endpoint, "worker.redis_hint_consumer_started");
        loop {
            if *shutdown.borrow() {
                break;
            }
            let read = async {
                let mut connection = client
                    .get_multiplexed_async_connection_with_config(&connection_config)
                    .await?;
                redis::cmd("XREAD")
                    .arg("COUNT")
                    .arg(READ_COUNT)
                    .arg("BLOCK")
                    .arg(BLOCK_MS)
                    .arg("STREAMS")
                    .arg(STREAM)
                    .arg(&last_id)
                    .query_async::<Option<StreamReadReply>>(&mut connection)
                    .await
            };
            let outcome = tokio::select! {
                changed = shutdown.changed() => {
                    if changed.is_err() || *shutdown.borrow() { break; }
                    continue;
                }
                outcome = timeout(COMMAND_TIMEOUT, read) => outcome,
            };
            let read_error = match &outcome {
                Ok(Err(error)) => Some(error.to_string()),
                Err(_) => Some("Redis read timed out".to_owned()),
                Ok(Ok(_)) => None,
            };
            match classify_read(outcome) {
                ReadOutcome::Entries(reply) => {
                    readiness_sequence = readiness_sequence.wrapping_add(1);
                    debug!(readiness_sequence, "worker.redis_hint_consumer_ready");
                    if unavailable {
                        debug!("worker.redis_hint_consumer_recovered");
                    }
                    unavailable = false;
                    if let Some(id) = reply.keys.iter().flat_map(|key| key.ids.iter()).last() {
                        last_id.clone_from(&id.id);
                        sequence = sequence.wrapping_add(1);
                        for consumed in reply.keys.iter().flat_map(|key| key.ids.iter()) {
                            debug!(
                                stream_id = %consumed.id,
                                hint_sequence = sequence,
                                "worker.redis_hint_consumed"
                            );
                        }
                        sender.send_replace(sequence);
                    }
                }
                // A nil XREAD response means the BLOCK interval elapsed without
                // a hint. This is healthy idle time, not a Redis outage.
                ReadOutcome::Idle => {
                    readiness_sequence = readiness_sequence.wrapping_add(1);
                    debug!(readiness_sequence, "worker.redis_hint_consumer_ready");
                    if unavailable {
                        debug!("worker.redis_hint_consumer_recovered");
                    }
                    unavailable = false;
                }
                ReadOutcome::Unavailable => {
                    debug!(
                        redis_endpoint = %endpoint,
                        error = read_error.as_deref().unwrap_or("unknown Redis read error"),
                        "worker.redis_hint_consumer_retry_failed"
                    );
                    if !unavailable {
                        warn!(
                            error = read_error.as_deref().unwrap_or("unknown Redis read error"),
                            "Redis wake hints unavailable; timed HTTP claims remain active"
                        );
                        unavailable = true;
                    }
                    last_id = "$".to_owned();
                    tokio::select! {
                        changed = shutdown.changed() => {
                            if changed.is_err() || *shutdown.borrow() { break; }
                        }
                        _ = tokio::time::sleep(RECONNECT_DELAY) => {}
                    }
                }
            }
        }
    });
    Ok((receiver, task))
}

fn local_client(url: &str) -> anyhow::Result<Client> {
    let invalid = || anyhow::anyhow!("AGENTRIX_REDIS_URL must use redis:// on loopback");
    if !url.starts_with("redis://") {
        return Err(invalid());
    }
    let client = Client::open(url).map_err(|_| invalid())?;
    match client.get_connection_info().addr() {
        ConnectionAddr::Tcp(host, _)
            if matches!(host.as_str(), "127.0.0.1" | "::1")
                || host.eq_ignore_ascii_case("localhost") =>
        {
            Ok(client)
        }
        _ => Err(invalid()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn invalid_url_is_redacted() {
        let (_, shutdown) = watch::channel(false);
        let error = match start("not a redis URL with secret", shutdown) {
            Err(error) => error,
            Ok(_) => panic!("invalid URL must fail"),
        };
        assert_eq!(
            error.to_string(),
            "AGENTRIX_REDIS_URL must use redis:// on loopback"
        );
        assert!(local_client("redis://remote.example:6379/").is_err());
        assert!(local_client("rediss://127.0.0.1:6379/").is_err());
        assert!(local_client("redis://[::1]:6379/").is_ok());
    }

    #[test]
    fn redis_block_timeout_is_a_healthy_idle_response() {
        assert_eq!(classify_read::<(), ()>(Ok(Ok(None))), ReadOutcome::Idle);
        assert_eq!(
            classify_read::<(), ()>(Ok(Err(()))),
            ReadOutcome::Unavailable
        );
    }

    #[test]
    fn redis_response_timeout_exceeds_block_interval_and_is_bounded() {
        assert!(RESPONSE_TIMEOUT > Duration::from_millis(BLOCK_MS));
        assert!(COMMAND_TIMEOUT > RESPONSE_TIMEOUT);
        assert!(COMMAND_TIMEOUT <= Duration::from_secs(3));
    }
}
