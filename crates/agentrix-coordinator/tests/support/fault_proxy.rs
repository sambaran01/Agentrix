use std::{
    future::pending,
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    time::Duration,
};

use axum::{
    Router,
    body::{Body, to_bytes},
    extract::State,
    http::{Request, Response, StatusCode},
    routing::any,
};
use reqwest::{Client, header::HeaderMap};
use tokio::{net::TcpListener, task::JoinHandle, time::sleep};

#[derive(Clone, Copy, Default)]
pub struct FaultPlan {
    pub lose_first_registration_ack: bool,
    pub lose_first_assigned_claim_response: bool,
    pub fail_first_task_heartbeat: bool,
    pub hold_first_task_heartbeat: bool,
    pub lose_first_result_ack: bool,
    pub fail_diagnostic_uploads: bool,
}

#[derive(Clone, Copy, Debug, Default)]
pub struct FaultCounts {
    pub registrations: usize,
    pub registration_heartbeats: usize,
    pub claims: usize,
    pub task_heartbeats: usize,
    pub results: usize,
    pub diagnostic_uploads: usize,
    pub registration_ack_losses: usize,
    pub registration_acks_forwarded: usize,
    pub assigned_claim_response_losses: usize,
    pub task_heartbeat_interruptions: usize,
    pub held_task_heartbeats: usize,
    pub result_ack_losses: usize,
    pub result_acks_forwarded: usize,
    pub diagnostic_upload_failures: usize,
}

pub struct FaultProxy {
    pub url: String,
    state: Arc<ProxyState>,
    server: JoinHandle<()>,
}

impl FaultProxy {
    pub async fn start(upstream: &str, plan: FaultPlan) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0")
            .await
            .expect("bind fault proxy to loopback");
        let address = listener.local_addr().expect("read fault proxy address");
        let state = Arc::new(ProxyState::new(upstream.to_owned(), plan));
        let app = Router::new()
            .fallback(any(forward_request))
            .with_state(Arc::clone(&state));
        let server = tokio::spawn(async move {
            let _ = axum::serve(listener, app).await;
        });

        Self {
            url: format!("http://{address}"),
            state,
            server,
        }
    }

    pub fn counts(&self) -> FaultCounts {
        self.state.counts()
    }

    pub async fn wait_for_task_heartbeat(&self) {
        tokio::time::timeout(Duration::from_secs(10), async {
            while self.state.task_heartbeats.load(Ordering::Relaxed) == 0 {
                sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .expect("worker sends a task lease heartbeat through the proxy");
    }
}

impl Drop for FaultProxy {
    fn drop(&mut self) {
        self.server.abort();
    }
}

struct ProxyState {
    upstream: String,
    client: Client,
    plan: FaultPlan,
    registrations: AtomicUsize,
    registration_heartbeats: AtomicUsize,
    claims: AtomicUsize,
    task_heartbeats: AtomicUsize,
    results: AtomicUsize,
    diagnostic_uploads: AtomicUsize,
    registration_ack_losses: AtomicUsize,
    registration_acks_forwarded: AtomicUsize,
    assigned_claim_response_losses: AtomicUsize,
    task_heartbeat_interruptions: AtomicUsize,
    held_task_heartbeats: AtomicUsize,
    result_ack_losses: AtomicUsize,
    result_acks_forwarded: AtomicUsize,
    diagnostic_upload_failures: AtomicUsize,
    registration_ack_lost: AtomicBool,
    assigned_claim_response_lost: AtomicBool,
    task_heartbeat_failed: AtomicBool,
    task_heartbeat_held: AtomicBool,
    result_ack_lost: AtomicBool,
}

impl ProxyState {
    fn new(upstream: String, plan: FaultPlan) -> Self {
        Self {
            upstream,
            client: Client::builder()
                .timeout(Duration::from_secs(5))
                .no_proxy()
                .build()
                .expect("build fault proxy client"),
            plan,
            registrations: AtomicUsize::new(0),
            registration_heartbeats: AtomicUsize::new(0),
            claims: AtomicUsize::new(0),
            task_heartbeats: AtomicUsize::new(0),
            results: AtomicUsize::new(0),
            diagnostic_uploads: AtomicUsize::new(0),
            registration_ack_losses: AtomicUsize::new(0),
            registration_acks_forwarded: AtomicUsize::new(0),
            assigned_claim_response_losses: AtomicUsize::new(0),
            task_heartbeat_interruptions: AtomicUsize::new(0),
            held_task_heartbeats: AtomicUsize::new(0),
            result_ack_losses: AtomicUsize::new(0),
            result_acks_forwarded: AtomicUsize::new(0),
            diagnostic_upload_failures: AtomicUsize::new(0),
            registration_ack_lost: AtomicBool::new(false),
            assigned_claim_response_lost: AtomicBool::new(false),
            task_heartbeat_failed: AtomicBool::new(false),
            task_heartbeat_held: AtomicBool::new(false),
            result_ack_lost: AtomicBool::new(false),
        }
    }

    fn counts(&self) -> FaultCounts {
        FaultCounts {
            registrations: self.registrations.load(Ordering::Relaxed),
            registration_heartbeats: self.registration_heartbeats.load(Ordering::Relaxed),
            claims: self.claims.load(Ordering::Relaxed),
            task_heartbeats: self.task_heartbeats.load(Ordering::Relaxed),
            results: self.results.load(Ordering::Relaxed),
            diagnostic_uploads: self.diagnostic_uploads.load(Ordering::Relaxed),
            registration_ack_losses: self.registration_ack_losses.load(Ordering::Relaxed),
            registration_acks_forwarded: self.registration_acks_forwarded.load(Ordering::Relaxed),
            assigned_claim_response_losses: self
                .assigned_claim_response_losses
                .load(Ordering::Relaxed),
            task_heartbeat_interruptions: self.task_heartbeat_interruptions.load(Ordering::Relaxed),
            held_task_heartbeats: self.held_task_heartbeats.load(Ordering::Relaxed),
            result_ack_losses: self.result_ack_losses.load(Ordering::Relaxed),
            result_acks_forwarded: self.result_acks_forwarded.load(Ordering::Relaxed),
            diagnostic_upload_failures: self.diagnostic_upload_failures.load(Ordering::Relaxed),
        }
    }
}

struct ForwardedResponse {
    status: StatusCode,
    headers: HeaderMap,
    body: Vec<u8>,
}

async fn forward_request(
    State(state): State<Arc<ProxyState>>,
    request: Request<Body>,
) -> Response<Body> {
    let path_and_query = request.uri().path_and_query().map_or_else(
        || request.uri().path().to_owned(),
        |value| value.as_str().to_owned(),
    );
    let path = request.uri().path().to_owned();
    let (parts, body) = request.into_parts();
    let body = match to_bytes(body, 4 * 1024 * 1024).await {
        Ok(body) => body,
        Err(_) => return text_response(StatusCode::BAD_REQUEST, "request body too large"),
    };

    if path.ends_with("/diagnostics") {
        state.diagnostic_uploads.fetch_add(1, Ordering::Relaxed);
        if state.plan.fail_diagnostic_uploads {
            state
                .diagnostic_upload_failures
                .fetch_add(1, Ordering::Relaxed);
            return text_response(
                StatusCode::SERVICE_UNAVAILABLE,
                "diagnostic upload dropped by test proxy",
            );
        }
    }
    if path.ends_with("/tasks/claim") {
        state.claims.fetch_add(1, Ordering::Relaxed);
    }
    if path.contains("/tasks/") && path.ends_with("/heartbeat") {
        state.task_heartbeats.fetch_add(1, Ordering::Relaxed);
        if state.plan.fail_first_task_heartbeat && first(&state.task_heartbeat_failed) {
            state
                .task_heartbeat_interruptions
                .fetch_add(1, Ordering::Relaxed);
            return text_response(
                StatusCode::SERVICE_UNAVAILABLE,
                "lease renewal interrupted by test proxy",
            );
        }
        if state.plan.hold_first_task_heartbeat && first(&state.task_heartbeat_held) {
            state.held_task_heartbeats.fetch_add(1, Ordering::Relaxed);
            // The worker test kills the process while this real HTTP request is in flight.
            tokio::select! {
                () = pending::<()>() => {}
                () = sleep(Duration::from_secs(3)) => {}
            }
            return text_response(
                StatusCode::GATEWAY_TIMEOUT,
                "lease renewal held by test proxy",
            );
        }
    }
    if path.ends_with("/heartbeat") && !path.contains("/tasks/") {
        state
            .registration_heartbeats
            .fetch_add(1, Ordering::Relaxed);
    }
    if path.ends_with("/result") {
        state.results.fetch_add(1, Ordering::Relaxed);
    }
    if path.ends_with("/register") {
        state.registrations.fetch_add(1, Ordering::Relaxed);
    }

    let mut builder = state
        .client
        .request(parts.method, format!("{}{path_and_query}", state.upstream));
    for (name, value) in &parts.headers {
        if name != axum::http::header::HOST
            && name != axum::http::header::CONTENT_LENGTH
            && name != axum::http::header::CONNECTION
        {
            builder = builder.header(name, value);
        }
    }
    let response = match builder.body(body.clone()).send().await {
        Ok(response) => ForwardedResponse {
            status: response.status(),
            headers: response.headers().clone(),
            body: match response.bytes().await {
                Ok(body) => body.to_vec(),
                Err(_) => {
                    return text_response(StatusCode::BAD_GATEWAY, "upstream response body lost");
                }
            },
        },
        Err(_) => return text_response(StatusCode::BAD_GATEWAY, "coordinator request failed"),
    };

    let lose_ack = if path.ends_with("/register") {
        response.status.is_success()
            && state.plan.lose_first_registration_ack
            && first(&state.registration_ack_lost)
    } else if path.ends_with("/tasks/claim") {
        let assigned = serde_json::from_slice::<serde_json::Value>(&response.body)
            .ok()
            .is_some_and(|body| body["status"] == "assigned");
        assigned
            && state.plan.lose_first_assigned_claim_response
            && first(&state.assigned_claim_response_lost)
    } else if path.ends_with("/result") {
        response.status.is_success()
            && state.plan.lose_first_result_ack
            && first(&state.result_ack_lost)
    } else {
        false
    };
    if lose_ack {
        if path.ends_with("/register") {
            state
                .registration_ack_losses
                .fetch_add(1, Ordering::Relaxed);
        } else if path.ends_with("/tasks/claim") {
            state
                .assigned_claim_response_losses
                .fetch_add(1, Ordering::Relaxed);
        } else if path.ends_with("/result") {
            state.result_ack_losses.fetch_add(1, Ordering::Relaxed);
        }
        // The coordinator has already sent a successful response; withhold it long enough for
        // the real worker's bounded request timeout to fire, then release the proxy handler.
        sleep(Duration::from_secs(3)).await;
        return text_response(
            StatusCode::GATEWAY_TIMEOUT,
            "acknowledgment lost by test proxy",
        );
    }

    if response.status.is_success() && path.ends_with("/register") {
        state
            .registration_acks_forwarded
            .fetch_add(1, Ordering::Relaxed);
    }
    if response.status.is_success() && path.ends_with("/result") {
        state.result_acks_forwarded.fetch_add(1, Ordering::Relaxed);
    }

    response_to_http(response)
}

fn first(flag: &AtomicBool) -> bool {
    flag.compare_exchange(false, true, Ordering::SeqCst, Ordering::Relaxed)
        .is_ok()
}

fn response_to_http(response: ForwardedResponse) -> Response<Body> {
    let mut builder = Response::builder().status(response.status);
    for (name, value) in &response.headers {
        if name != axum::http::header::CONNECTION
            && name != axum::http::header::TRANSFER_ENCODING
            && name != axum::http::header::CONTENT_LENGTH
        {
            builder = builder.header(name, value);
        }
    }
    builder
        .body(Body::from(response.body))
        .unwrap_or_else(|_| text_response(StatusCode::BAD_GATEWAY, "invalid upstream response"))
}

fn text_response(status: StatusCode, message: &'static str) -> Response<Body> {
    Response::builder()
        .status(status)
        .header(axum::http::header::CONTENT_TYPE, "text/plain")
        .body(Body::from(message))
        .expect("build proxy fault response")
}
