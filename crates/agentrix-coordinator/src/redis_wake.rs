//! Best-effort Redis Stream wake hints. PostgreSQL claims remain authoritative.

use std::time::Duration;

use redis::{Client, ConnectionAddr};
use tokio::{sync::mpsc, task::JoinHandle, time::timeout};
use tracing::warn;

pub const STREAM: &str = "agentrix:work:wake:v1";
// Wake hints are interchangeable; one pending hint is enough during an outage.
const QUEUE_CAPACITY: usize = 1;
const STREAM_MAXLEN: usize = 1_024;
const COMMAND_TIMEOUT: Duration = Duration::from_millis(500);

#[derive(Clone)]
pub struct RedisWakePublisher(mpsc::Sender<()>);

impl RedisWakePublisher {
    pub fn start(url: &str) -> anyhow::Result<(Self, JoinHandle<()>)> {
        let client = local_client(url)?;
        let (sender, mut receiver) = mpsc::channel(QUEUE_CAPACITY);
        let task = tokio::spawn(async move {
            while receiver.recv().await.is_some() {
                let send = async {
                    let mut connection = client.get_multiplexed_async_connection().await?;
                    redis::cmd("XADD")
                        .arg(STREAM)
                        .arg("MAXLEN")
                        .arg(STREAM_MAXLEN)
                        .arg("*")
                        .arg("kind")
                        .arg("wake")
                        .query_async::<String>(&mut connection)
                        .await
                };
                if !matches!(timeout(COMMAND_TIMEOUT, send).await, Ok(Ok(_))) {
                    warn!("Redis wake hint unavailable; PostgreSQL polling remains active");
                }
            }
        });
        Ok((Self(sender), task))
    }

    pub fn notify(&self) {
        // Dropping hints under pressure is safe: workers retain timed PostgreSQL claims.
        let _ = self.0.try_send(());
    }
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
    async fn invalid_url_fails_without_leaking_it() {
        let error = match RedisWakePublisher::start("not a redis URL with secret") {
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

    #[tokio::test]
    async fn unavailable_redis_cannot_block_hint_submission() {
        let (publisher, task) = RedisWakePublisher::start("redis://127.0.0.1:1/").unwrap();
        assert_eq!(publisher.0.max_capacity(), 1);
        for _ in 0..(QUEUE_CAPACITY * 2) {
            publisher.notify();
        }
        task.abort();
    }

    #[test]
    fn full_wake_queue_drops_extra_notifications_without_blocking() {
        let (sender, mut receiver) = mpsc::channel(QUEUE_CAPACITY);
        let publisher = RedisWakePublisher(sender);

        publisher.notify();
        assert_eq!(publisher.0.capacity(), 0);

        publisher.notify();
        assert_eq!(publisher.0.capacity(), 0);
        assert!(receiver.try_recv().is_ok());
        assert!(receiver.try_recv().is_err());
    }
}
