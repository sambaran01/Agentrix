//! Optional Redis Stream wake hints. HTTP claims and PostgreSQL fencing remain authoritative.

use std::time::Duration;

use redis::{Client, ConnectionAddr, streams::StreamReadReply};
use tokio::{sync::watch, task::JoinHandle, time::timeout};
use tracing::warn;

const STREAM: &str = "agentrix:work:wake:v1";
const READ_COUNT: usize = 16;
const BLOCK_MS: u64 = 1_000;
const COMMAND_TIMEOUT: Duration = Duration::from_millis(1_500);
const RECONNECT_DELAY: Duration = Duration::from_secs(1);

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
    let (sender, receiver) = watch::channel(0_u64);
    let task = tokio::spawn(async move {
        let mut last_id = "$".to_owned();
        let mut sequence = 0_u64;
        let mut unavailable = false;
        loop {
            if *shutdown.borrow() {
                break;
            }
            let read = async {
                let mut connection = client.get_multiplexed_async_connection().await?;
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
            match classify_read(outcome) {
                ReadOutcome::Entries(reply) => {
                    unavailable = false;
                    if let Some(id) = reply.keys.iter().flat_map(|key| key.ids.iter()).last() {
                        last_id.clone_from(&id.id);
                        sequence = sequence.wrapping_add(1);
                        sender.send_replace(sequence);
                    }
                }
                // A nil XREAD response means the BLOCK interval elapsed without
                // a hint. This is healthy idle time, not a Redis outage.
                ReadOutcome::Idle => unavailable = false,
                ReadOutcome::Unavailable => {
                    if !unavailable {
                        warn!("Redis wake hints unavailable; timed HTTP claims remain active");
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
}
