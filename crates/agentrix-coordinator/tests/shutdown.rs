use std::{io, sync::Arc, time::Duration};

use agentrix_coordinator::lifecycle::{ShutdownOutcome, serve_with_shutdown};
use axum::{Router, extract::State, routing::get};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::{TcpListener, TcpStream},
    sync::{Notify, oneshot},
    time::timeout,
};

#[derive(Clone)]
struct Gate {
    started: Arc<Notify>,
    release: Arc<Notify>,
}

async fn held_response(State(gate): State<Gate>) -> &'static str {
    gate.started.notify_one();
    gate.release.notified().await;
    "completed"
}

#[tokio::test]
async fn graceful_shutdown_waits_for_active_request_within_bound() -> io::Result<()> {
    let listener = TcpListener::bind("127.0.0.1:0").await?;
    let address = listener.local_addr()?;
    let gate = Gate {
        started: Arc::new(Notify::new()),
        release: Arc::new(Notify::new()),
    };
    let router = Router::new()
        .route("/held", get(held_response))
        .with_state(gate.clone());
    let (shutdown_tx, shutdown_rx) = oneshot::channel();
    let server = tokio::spawn(serve_with_shutdown(
        listener,
        router,
        async move {
            let _ = shutdown_rx.await;
        },
        Duration::from_secs(5),
    ));

    let mut client = TcpStream::connect(address).await?;
    client
        .write_all(b"GET /held HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
        .await?;
    timeout(Duration::from_secs(5), gate.started.notified())
        .await
        .expect("request handler started");
    shutdown_tx
        .send(())
        .expect("server is waiting for shutdown");
    gate.release.notify_one();

    let mut response = Vec::new();
    let _ = timeout(Duration::from_secs(5), client.read_to_end(&mut response))
        .await
        .expect("response completes before shutdown deadline")?;
    let outcome = timeout(Duration::from_secs(5), server)
        .await
        .expect("server shuts down within bound")
        .expect("server task joins")?;

    assert_eq!(outcome, ShutdownOutcome::Graceful);
    assert!(String::from_utf8_lossy(&response).contains("completed"));
    Ok(())
}
