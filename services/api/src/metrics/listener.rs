//! The listener that serves `/metrics`, and nothing else.
//!
//! It serves a scraper, so it takes one request on a connection and closes it.
//! What a client can make it read is bounded, how long it may take too, and how
//! many connections are open at once: each holds a file descriptor, and the
//! requests and the checkers need theirs.

use std::collections::VecDeque;
use std::convert::Infallible;
use std::io;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use axum::body::Body;
use axum::http::{HeaderValue, Method, Request, Response, StatusCode, header};
use hyper::body::Incoming;
use hyper::server::conn::http1;
use hyper::service::service_fn;
use hyper_util::rt::{TokioIo, TokioTimer};
use tokio::io::{AsyncRead, AsyncWrite};
use tokio::net::TcpListener;
use tokio::task::{AbortHandle, JoinSet};

use super::{Metrics, Seldom};
use crate::store::JobStore;

const CONTENT_TYPE: &str = "application/openmetrics-text; version=1.0.0; charset=utf-8";

/// How long a client has to send its request's line and headers.
const HEAD_LIMIT: Duration = Duration::from_secs(1);

/// The longest a connection lasts, all told: the request, the reading of the job
/// store (1 s at most) and the answer.
const CONNECTION_LIMIT: Duration = Duration::from_secs(3);

/// The longest request line and headers together, in bytes.
const MAX_HEAD: usize = 16 * 1024;

/// A scraper needs very few connections. At this many, one is closed for a newer
/// one: the oldest whose request has not arrived, or, when all have asked, the
/// oldest. So a scraper that sends its request at once gets in ahead of silent
/// connections; one that is slow to send it can be closed as they are.
const MAX_OPEN: usize = 32;

/// An open connection.
struct Open {
    task: AbortHandle,
    /// Whether its request has arrived.
    asked: Arc<AtomicBool>,
}

/// Serve `metrics`, and the queue as `store` has it, on `listener` until the
/// future is dropped, which closes every connection.
pub async fn serve(listener: TcpListener, metrics: Metrics, store: JobStore) {
    let mut connections = JoinSet::new();
    // The oldest first.
    let mut open = VecDeque::<Open>::new();
    let mut crowded = Seldom::default();
    let mut unaccepted = Seldom::default();
    loop {
        let accepted = tokio::select! {
            accepted = listener.accept() => accepted,
            Some(_) = connections.join_next() => continue,
        };
        let stream = match accepted {
            Ok((stream, _)) => stream,
            // The client gave the connection up before it was taken.
            Err(error) if is_the_client_s(&error) => continue,
            // As for want of descriptors or memory: tried again after a while.
            Err(error) => {
                if unaccepted.is_due() {
                    tracing::warn!(error = %error, "a connection for metrics could not be accepted");
                }
                tokio::time::sleep(Duration::from_secs(1)).await;
                continue;
            }
        };
        open.retain(|connection| !connection.task.is_finished());
        if open.len() >= MAX_OPEN {
            let silent = open
                .iter()
                .position(|connection| !connection.asked.load(Ordering::Relaxed));
            if let Some(closed) = open.remove(silent.unwrap_or(0)) {
                closed.task.abort();
            }
            if crowded.is_due() {
                tracing::warn!(
                    "more than {MAX_OPEN} connections for metrics are open, so some are closed"
                );
            }
        }
        let asked = Arc::new(AtomicBool::new(false));
        let task = connections.spawn(converse(
            stream,
            metrics.clone(),
            store.clone(),
            Arc::clone(&asked),
        ));
        open.push_back(Open { task, asked });
    }
}

/// Answer the one request of a connection, noting in `asked` that it arrived.
async fn converse(
    stream: impl AsyncRead + AsyncWrite + Unpin,
    metrics: Metrics,
    store: JobStore,
    asked: Arc<AtomicBool>,
) {
    let service = service_fn(move |request: Request<Incoming>| {
        asked.store(true, Ordering::Relaxed);
        let (metrics, store) = (metrics.clone(), store.clone());
        async move { Ok::<_, Infallible>(answer(&request, &metrics, &store).await) }
    });
    let connection = http1::Builder::new()
        .timer(TokioTimer::new())
        .header_read_timeout(HEAD_LIMIT)
        .max_buf_size(MAX_HEAD)
        .keep_alive(false)
        .serve_connection(TokioIo::new(stream), service);
    // A client that was too slow, went away or sent no HTTP is nothing to tell
    // of.
    let _ = tokio::time::timeout(CONNECTION_LIMIT, connection).await;
}

/// The metrics for a `GET /metrics`, and no other answer. A `HEAD` is answered
/// without the body, which hyper leaves off.
async fn answer(
    request: &Request<Incoming>,
    metrics: &Metrics,
    store: &JobStore,
) -> Response<Body> {
    if request.uri().path() != "/metrics" {
        return plain(StatusCode::NOT_FOUND);
    }
    if request.method() != Method::GET {
        let mut answer = plain(StatusCode::METHOD_NOT_ALLOWED);
        answer
            .headers_mut()
            .insert(header::ALLOW, HeaderValue::from_static("GET"));
        return answer;
    }
    let (queue, failure) = store.queue().await;
    if let Some(failure) = failure {
        metrics.queue_unread(&failure);
    }
    let mut answer = Response::new(Body::from(metrics.render(&queue)));
    answer
        .headers_mut()
        .insert(header::CONTENT_TYPE, HeaderValue::from_static(CONTENT_TYPE));
    answer
}

fn plain(status: StatusCode) -> Response<Body> {
    let mut answer = Response::new(Body::from(format!("{status}\n")));
    *answer.status_mut() = status;
    answer
}

fn is_the_client_s(error: &io::Error) -> bool {
    use io::ErrorKind::{ConnectionAborted, ConnectionRefused, ConnectionReset};

    matches!(
        error.kind(),
        ConnectionAborted | ConnectionRefused | ConnectionReset
    )
}

#[cfg(test)]
mod tests {
    use std::env::VarError;

    use tokio::io::AsyncWriteExt;
    use tokio::time::Instant;

    use super::*;
    use crate::config::Config;

    // No socket shows this, as the answer is too small to block one's write.
    #[tokio::test]
    async fn a_connection_whose_answer_is_not_read_is_closed_at_its_limit() {
        let config = Config::from_vars(|name| match name {
            // Nothing listens there.
            "API_REDIS_URL" => Ok("redis://127.0.0.1:1".to_owned()),
            _ => Err(VarError::NotPresent),
        })
        .unwrap();
        let store = JobStore::new(&config).unwrap();
        // It holds 64 bytes each way, and the client reads none.
        let (mut client, server) = tokio::io::duplex(64);
        let started = Instant::now();
        let conversation = tokio::spawn(converse(server, Metrics::new(), store, Arc::default()));

        client
            .write_all(b"GET /metrics HTTP/1.1\r\n\r\n")
            .await
            .unwrap();

        tokio::time::timeout(Duration::from_secs(10), conversation)
            .await
            .expect("still open after 10 s")
            .unwrap();
        // The limit closed it, and nothing before that.
        assert!(started.elapsed() >= CONNECTION_LIMIT);
    }
}
