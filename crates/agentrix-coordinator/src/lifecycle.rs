use std::{
    future::{Future, IntoFuture},
    io,
    time::Duration,
};

use axum::Router;
use tokio::{net::TcpListener, sync::oneshot, time::timeout};
use tracing::{info, warn};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ShutdownOutcome {
    Graceful,
    DeadlineExceeded,
}

pub async fn serve_with_shutdown<F>(
    listener: TcpListener,
    app: Router,
    shutdown_signal: F,
    shutdown_timeout: Duration,
) -> io::Result<ShutdownOutcome>
where
    F: Future<Output = ()> + Send + 'static,
{
    let (shutdown_tx, shutdown_rx) = oneshot::channel();
    let server = axum::serve(listener, app)
        .with_graceful_shutdown(async move {
            let _ = shutdown_rx.await;
        })
        .into_future();
    tokio::pin!(server);

    tokio::select! {
        result = &mut server => {
            result?;
            Ok(ShutdownOutcome::Graceful)
        }
        _ = shutdown_signal => {
            info!("coordinator.shutdown.started");
            let _ = shutdown_tx.send(());
            match timeout(shutdown_timeout, &mut server).await {
                Ok(result) => {
                    result?;
                    info!("coordinator.shutdown.completed");
                    Ok(ShutdownOutcome::Graceful)
                }
                Err(_) => {
                    warn!(timeout_seconds = shutdown_timeout.as_secs(), "coordinator.shutdown.deadline_exceeded");
                    Ok(ShutdownOutcome::DeadlineExceeded)
                }
            }
        }
    }
}
