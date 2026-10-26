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
pub struct RedisWakePublisher(mpsc::Sender<()>, Client);

impl RedisWakePublisher {
    pub fn start(url: &str) -> anyhow::Result<(Self, JoinHandle<()>)> {
        let client = local_client(url)?;
        let (sender, mut receiver) = mpsc::channel(QUEUE_CAPACITY);
        let health_client = client.clone();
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
        Ok((Self(sender, health_client), task))
    }

    pub fn notify(&self) {
        // Dropping hints under pressure is safe: workers retain timed PostgreSQL claims.
        let _ = self.0.try_send(());
    }

    /// Performs a bounded health probe against the same configured local Redis
    /// server used for best-effort wake hints. This probe never participates in
    /// claim authorization; PostgreSQL remains authoritative.
    pub async fn ping(&self) -> anyhow::Result<()> {
        let command = async {
            let mut connection = self.1.get_multiplexed_async_connection().await?;
            let response = redis::cmd("PING")
                .query_async::<String>(&mut connection)
                .await?;
            anyhow::ensure!(response == "PONG", "Redis health probe failed");
            Ok::<(), anyhow::Error>(())
        };
        match timeout(COMMAND_TIMEOUT, command).await {
            Ok(Ok(())) => Ok(()),
            Ok(Err(_)) => Err(anyhow::anyhow!("Redis health probe failed")),
            Err(_) => Err(anyhow::anyhow!("Redis health probe timed out")),
        }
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
        let client = Client::open("redis://127.0.0.1/").unwrap();
        let publisher = RedisWakePublisher(sender, client);

        publisher.notify();
        assert_eq!(publisher.0.capacity(), 0);

        publisher.notify();
        assert_eq!(publisher.0.capacity(), 0);
        assert!(receiver.try_recv().is_ok());
        assert!(receiver.try_recv().is_err());
    }

    #[tokio::test]
    async fn health_probe_is_bounded_and_does_not_leak_connection_details() {
        let (publisher, task) = RedisWakePublisher::start("redis://127.0.0.1:1/").unwrap();
        let error = publisher.ping().await.unwrap_err();
        assert!(matches!(
            error.to_string().as_str(),
            "Redis health probe failed" | "Redis health probe timed out"
        ));
        assert!(!error.to_string().contains("127.0.0.1"));
        task.abort();
    }
}
