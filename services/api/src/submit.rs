//! Submitting a document: `POST /v1/jobs` (C39). The request is read whole, the
//! document is checked, and then it is written to the job store and its job
//! queued. The first thing that fails decides the answer, in the contract's
//! order: one document (400), within 10 MiB (413), of an accepted type (415),
//! which can be opened and is within its limits (422).

use std::future::poll_fn;
use std::pin::Pin;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::task::{Context, Poll};
use std::time::Duration;

use axum::Json;
use axum::body::{Body, BodyDataStream, Bytes};
use axum::extract::{FromRequest, Multipart, Request, State};
use axum::http::{HeaderName, StatusCode, header};
use futures_util::{StreamExt, stream};
use serde::Serialize;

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
    pub(crate) body_timeout: Duration,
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
    let document = read(request, submissions.body_timeout).await?;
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
    submissions
        .store
        .submit(&job_id, &document)
        .await
        .map_err(|error| Problem::for_job(&job_id, &error))?;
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

/// The document of the request, whose body has `within` to arrive.
///
/// The body is read to its end before anything is answered, whatever is wrong
/// with it, so that a client that is still sending can read the answer.
async fn read(request: Request, within: Duration) -> Result<Vec<u8>, Problem> {
    let (head, body) = request.into_parts();
    let incoming = Incoming::new(body);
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
        let is_file = part.file_name().is_some();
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

/// The request's body, lent to the multipart parser and counted, so that what
/// the parser leaves unread can still be read once it is gone.
#[derive(Clone)]
struct Incoming(Arc<Mutex<Received>>);

struct Received {
    data: BodyDataStream,
    bytes: usize,
}

impl Incoming {
    fn new(body: Body) -> Self {
        let data = body.into_data_stream();
        Self(Arc::new(Mutex::new(Received { data, bytes: 0 })))
    }

    fn lock(&self) -> MutexGuard<'_, Received> {
        // Nothing that holds it can panic, and only one task uses it.
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn poll_chunk(&self, context: &mut Context<'_>) -> Poll<Option<Result<Bytes, axum::Error>>> {
        let mut received = self.lock();
        let next = Pin::new(&mut received.data).poll_next_unpin(context);
        if let Poll::Ready(Some(Ok(chunk))) = &next {
            received.bytes = received.bytes.saturating_add(chunk.len());
        }
        next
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
