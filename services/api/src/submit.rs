//! Submitting a document: `POST /v1/jobs` (C39). The request is read whole, the
//! document is checked, and then it is written to the job store and its job
//! queued. The first thing that fails decides the answer, in the contract's
//! order: one document (400), within 10 MiB (413), of an accepted type (415),
//! which can be opened and is within its limits (422).

use std::future::poll_fn;
use std::pin::Pin;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::task::{Context, Poll, ready};
use std::time::Duration;

use axum::Json;
use axum::body::{Body, BodyDataStream, Bytes};
use axum::extract::{FromRequest, Multipart, Request, State};
use axum::http::request::Parts;
use axum::http::{HeaderMap, HeaderName, StatusCode, header};
use futures_util::{StreamExt, stream};
use serde::Serialize;
use tokio::sync::Semaphore;
use tokio::time::Sleep;

use crate::checks::{Checker, Verdict};
use crate::problem::Problem;
use crate::store::{JobId, JobStore, MAX_DOCUMENT_BYTES};

/// The largest request body that is judged on its fields: 10 MiB + 64 KiB
/// (C14). A larger one is refused whatever it holds.
pub(crate) const BODY_ALLOWANCE: usize = MAX_DOCUMENT_BYTES + 64 * 1024;

/// What a submission needs.
#[derive(Debug, Clone)]
pub(crate) struct Submissions {
    pub(crate) store: JobStore,
    pub(crate) checker: Checker,
    /// `API_MAX_SUBMISSIONS` turns. A submission holds one from before its body
    /// is read until it is answered, so that the memory that request bodies
    /// take is bounded.
    pub(crate) turns: Arc<Semaphore>,
    pub(crate) turn_wait: Duration,
    pub(crate) body_timeout: Duration,
    pub(crate) idle_timeout: Duration,
}

/// The contract's `JobAccepted`.
#[derive(Serialize)]
pub(crate) struct JobAccepted {
    job_id: String,
    status: &'static str,
}

/// `POST /v1/jobs`.
pub(crate) async fn submit(
    State(submissions): State<Submissions>,
    request: Request,
) -> Result<(StatusCode, [(HeaderName, String); 1], Json<JobAccepted>), Problem> {
    let (head, body) = request.into_parts();
    let incoming = Incoming::new(body, submissions.idle_timeout);
    let turn = tokio::time::timeout(submissions.turn_wait, submissions.turns.acquire()).await;
    let Ok(turn) = turn else {
        return Err(turn_away(&incoming, submissions.body_timeout).await);
    };
    // The semaphore is never closed.
    let _turn = turn.map_err(|_| Problem::internal_error())?;
    let document = read(head, &incoming, submissions.body_timeout).await?;
    let verdict = submissions
        .checker
        .check(&document)
        .await
        .map_err(|error| Problem::for_check(&error))?;
    if let Verdict::Refused { code, message } = verdict {
        // The pipeline's messages say what is wrong with a document, and hold
        // nothing of what is in it.
        tracing::info!(code = code.code(), reason = %message, "a document was refused");
        return Err(Problem::refused(code));
    }
    let job_id = JobId::random();
    let writing = Writing(Some(&job_id));
    let written = submissions.store.submit(&job_id, &document).await;
    writing.ended();
    written.map_err(|error| Problem::for_job(&job_id, &error))?;
    // Relative, so that it resolves to the status URL under any path prefix that
    // a gateway adds (C40).
    let location = format!("jobs/{job_id}");
    let accepted = JobAccepted {
        job_id: job_id.as_str().to_owned(),
        status: "queued",
    };
    Ok((
        StatusCode::ACCEPTED,
        [(header::LOCATION, location)],
        Json(accepted),
    ))
}

/// A job that is being written. A request that is dropped here, because its
/// client has left or the API is stopping, may have queued the job, so its ID
/// is logged (D24).
struct Writing<'a>(Option<&'a JobId>);

impl Writing<'_> {
    /// The write has ended, one way or the other, and is logged where it did.
    fn ended(mut self) {
        self.0 = None;
    }
}

impl Drop for Writing<'_> {
    fn drop(&mut self) {
        if let Some(job_id) = self.0 {
            tracing::warn!(job_id = %job_id, "the request ended while its job was being written");
        }
    }
}

/// The answer to a submission that got no turn. Its body is read and dropped
/// first, within the same limits as any other, so that a client that is still
/// sending can read the answer.
async fn turn_away(incoming: &Incoming, within: Duration) -> Problem {
    tracing::warn!("a submission was turned away: too many are in progress");
    // However the reading ends, the answer is the same.
    let _ = tokio::time::timeout(within, incoming.read_to_end()).await;
    Problem::service_unavailable("Too many documents are being submitted. Try again later.")
}

/// The document of the request with this head and body, which has `within` to
/// arrive.
///
/// The body is read to its end before anything is answered, whatever is wrong
/// with it, so that a client that is still sending can read the answer.
async fn read(head: Parts, incoming: &Incoming, within: Duration) -> Result<Vec<u8>, Problem> {
    let request = Request::from_parts(head, incoming.lend());
    let arrived = tokio::time::timeout(within, async {
        let parsed = parse(request).await;
        // What the parser left: after the closing boundary, or all that follows
        // what it could not read.
        let rest = incoming.read_to_end().await;
        (parsed, rest)
    })
    .await;
    if incoming.received() > BODY_ALLOWANCE {
        return Err(Problem::document_too_large());
    }
    match arrived {
        Ok((parsed, Ok(()))) => parsed,
        // Cut short, or too slow, which is treated the same.
        Ok((_, Err(_))) | Err(_) => Err(Problem::missing_document()),
    }
}

/// The content of the one file part named `document`. Every part is read, and
/// the others are dropped.
async fn parse(request: Request) -> Result<Vec<u8>, Problem> {
    let unreadable = |_| Problem::missing_document();
    let mut parts = Multipart::from_request(request, &())
        .await
        .map_err(|_| Problem::missing_document())?;
    let mut named = 0_usize;
    let mut document = None;
    while let Some(mut part) = parts.next_field().await.map_err(unreadable)? {
        let is_named = part.name() == Some("document");
        named += usize::from(is_named);
        let is_file = part.file_name().is_some() || has_file_name_outside_utf_8(part.headers());
        // Room for all a part can hold, so that the document is never copied to
        // a larger one as it arrives.
        let mut kept =
            (is_named && named == 1 && is_file).then(|| Vec::with_capacity(BODY_ALLOWANCE));
        while let Some(chunk) = part.chunk().await.map_err(unreadable)? {
            if let Some(kept) = &mut kept {
                kept.extend_from_slice(&chunk);
            }
        }
        document = document.or(kept);
    }
    if named > 1 {
        return Err(Problem::multiple_documents());
    }
    let document = document.ok_or_else(Problem::missing_document)?;
    if document.len() > MAX_DOCUMENT_BYTES {
        return Err(Problem::document_too_large());
    }
    Ok(document)
}

/// Whether a part with these headers has a `filename` in a
/// `Content-Disposition` that is not UTF-8. `multer` gives no file name for
/// one, although a quoted string may hold any byte from 0x80 up (RFC 9110,
/// section 5.6.4). The name is only looked for, never read.
fn has_file_name_outside_utf_8(headers: &HeaderMap) -> bool {
    headers
        .get(header::CONTENT_DISPOSITION)
        .is_some_and(|disposition| {
            let disposition = disposition.as_bytes();
            std::str::from_utf8(disposition).is_err() && has_file_name(disposition)
        })
}

/// Whether a `Content-Disposition` value has a `filename` parameter.
fn has_file_name(disposition: &[u8]) -> bool {
    let (mut quoted, mut escaped) = (false, false);
    // Parted at each `;` that is not in a quoted string.
    let mut parameters = disposition.split(|&byte| {
        if escaped {
            escaped = false;
        } else if quoted && byte == b'\\' {
            escaped = true;
        } else if byte == b'"' {
            quoted = !quoted;
        }
        byte == b';' && !quoted
    });
    parameters.any(|parameter| {
        let mut halves = parameter.splitn(2, |&byte| byte == b'=');
        let name = halves.next().map(<[u8]>::trim_ascii);
        let value = halves.next().map(<[u8]>::trim_ascii);
        // A value that opens a quoted string has to end it.
        name == Some(b"filename")
            && value.is_some_and(|value| {
                value
                    .strip_prefix(b"\"")
                    .is_none_or(|string| string.ends_with(b"\""))
            })
    })
}

/// The request's body, lent to the multipart parser and counted, so that what
/// the parser leaves unread can still be read once it is gone. It is given up
/// for good once none of it has arrived for the idle limit.
#[derive(Clone)]
struct Incoming(Arc<Mutex<Received>>);

struct Received {
    data: BodyDataStream,
    bytes: usize,
    idle: Duration,
    /// Runs while the next chunk is waited for.
    waiting: Option<Pin<Box<Sleep>>>,
    stalled: bool,
}

/// Why a body that was given up cannot be read.
#[derive(Debug, thiserror::Error)]
#[error("no part of the request body arrived within the idle limit")]
struct Stalled;

impl Incoming {
    fn new(body: Body, idle: Duration) -> Self {
        Self(Arc::new(Mutex::new(Received {
            data: body.into_data_stream(),
            bytes: 0,
            idle,
            waiting: None,
            stalled: false,
        })))
    }

    fn lock(&self) -> MutexGuard<'_, Received> {
        // Nothing that holds it can panic, and only one task uses it.
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn poll_chunk(&self, context: &mut Context<'_>) -> Poll<Option<Result<Bytes, axum::Error>>> {
        let mut received = self.lock();
        let received = &mut *received;
        if !received.stalled {
            if let Poll::Ready(next) = received.data.poll_next_unpin(context) {
                received.waiting = None;
                if let Some(Ok(chunk)) = &next {
                    received.bytes = received.bytes.saturating_add(chunk.len());
                }
                return Poll::Ready(next);
            }
            let idle = received.idle;
            let waiting = received
                .waiting
                .get_or_insert_with(|| Box::pin(tokio::time::sleep(idle)));
            ready!(waiting.as_mut().poll(context));
            received.stalled = true;
        }
        Poll::Ready(Some(Err(axum::Error::new(Stalled))))
    }

    /// The body, as a request has it.
    fn lend(&self) -> Body {
        let incoming = self.clone();
        Body::from_stream(stream::poll_fn(move |context| incoming.poll_chunk(context)))
    }

    /// Read and drop what is left of the body.
    async fn read_to_end(&self) -> Result<(), axum::Error> {
        while let Some(chunk) = poll_fn(|context| self.poll_chunk(context)).await {
            chunk?;
        }
        Ok(())
    }

    /// The bytes that have arrived.
    fn received(&self) -> usize {
        self.lock().bytes
    }
}
