//! Errors as Problem Details (RFC 9457), with the contract's codes.

use axum::Json;
use axum::http::{StatusCode, header};
use axum::response::{IntoResponse, Response};
use serde::Serialize;

use crate::checks::{CheckError, Refusal};
use crate::store::{JobId, StoreError};

const CONTENT_TYPE: &str = "application/problem+json";

/// The contract's codes that the API answers with. A request outside the
/// contract gets no code.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ErrorCode {
    /// The request has no file part named `document`.
    MissingDocument,
    /// The request has more than one part named `document`.
    MultipleDocuments,
    /// The document is over 10 MiB.
    DocumentTooLarge,
    /// The document is not of a type the contract has.
    UnsupportedDocumentType,
    /// The document cannot be opened.
    UnreadableDocument,
    /// The document has more pages than the target accepts.
    TooManyPages,
    /// The API failed while answering.
    InternalError,
    /// No job has this ID, or it has expired.
    JobNotFound,
    /// The job is queued or running, so it has no result yet.
    JobNotFinished,
    /// The job failed, so it will never have a result.
    JobFailed,
    /// The API cannot answer now; the request can be repeated later.
    ServiceUnavailable,
}

impl ErrorCode {
    /// The code as the response holds it.
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::MissingDocument => "missing_document",
            Self::MultipleDocuments => "multiple_documents",
            Self::DocumentTooLarge => "document_too_large",
            Self::UnsupportedDocumentType => "unsupported_document_type",
            Self::UnreadableDocument => "unreadable_document",
            Self::TooManyPages => "too_many_pages",
            Self::InternalError => "internal_error",
            Self::JobNotFound => "job_not_found",
            Self::JobNotFinished => "job_not_finished",
            Self::JobFailed => "job_failed",
            Self::ServiceUnavailable => "service_unavailable",
        }
    }
}

/// The body of an error response.
#[derive(Debug, Serialize)]
pub struct Problem {
    #[serde(rename = "type", skip_serializing_if = "Option::is_none")]
    kind: Option<String>,
    title: &'static str,
    #[serde(serialize_with = "status_number")]
    status: StatusCode,
    detail: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    instance: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    code: Option<ErrorCode>,
}

#[expect(
    clippy::trivially_copy_pass_by_ref,
    reason = "serde passes a field by reference"
)]
fn status_number<S: serde::Serializer>(
    status: &StatusCode,
    serializer: S,
) -> Result<S::Ok, S::Error> {
    serializer.serialize_u16(status.as_u16())
}

impl Problem {
    fn new(status: StatusCode, code: Option<ErrorCode>, detail: &'static str) -> Self {
        Self {
            kind: None,
            title: title(status),
            status,
            detail,
            instance: None,
            code,
        }
    }

    /// 503 `service_unavailable`.
    #[must_use]
    pub fn service_unavailable(detail: &'static str) -> Self {
        Self::new(
            StatusCode::SERVICE_UNAVAILABLE,
            Some(ErrorCode::ServiceUnavailable),
            detail,
        )
    }

    /// 500 `internal_error`.
    #[must_use]
    pub fn internal_error() -> Self {
        Self::new(
            StatusCode::INTERNAL_SERVER_ERROR,
            Some(ErrorCode::InternalError),
            "The request could not be answered.",
        )
    }

    /// 400 `missing_document`, which a request that cannot be read as
    /// `multipart/form-data` is too.
    #[must_use]
    pub fn missing_document() -> Self {
        Self::new(
            StatusCode::BAD_REQUEST,
            Some(ErrorCode::MissingDocument),
            "The request has no file part named document.",
        )
    }

    /// 400 `multiple_documents`.
    #[must_use]
    pub fn multiple_documents() -> Self {
        Self::new(
            StatusCode::BAD_REQUEST,
            Some(ErrorCode::MultipleDocuments),
            "The request has more than one part named document.",
        )
    }

    /// 413 `document_too_large`.
    #[must_use]
    pub fn document_too_large() -> Self {
        Self::new(
            StatusCode::PAYLOAD_TOO_LARGE,
            Some(ErrorCode::DocumentTooLarge),
            "The document is over the limit of 10485760 bytes.",
        )
    }

    /// What the client is told when the check refuses its document: 413, 415 or
    /// 422 with the refusal's code.
    #[must_use]
    pub fn refused(refusal: Refusal) -> Self {
        let unprocessable =
            |code, detail| Self::new(StatusCode::UNPROCESSABLE_ENTITY, Some(code), detail);
        match refusal {
            Refusal::DocumentTooLarge => Self::document_too_large(),
            Refusal::UnsupportedDocumentType => Self::new(
                StatusCode::UNSUPPORTED_MEDIA_TYPE,
                Some(ErrorCode::UnsupportedDocumentType),
                "The document is not a PDF, a PNG or a JPEG.",
            ),
            Refusal::UnreadableDocument => unprocessable(
                ErrorCode::UnreadableDocument,
                "The document cannot be opened.",
            ),
            Refusal::TooManyPages => unprocessable(
                ErrorCode::TooManyPages,
                "The document has more pages than are accepted.",
            ),
        }
    }

    /// What the client is told when a check gives no verdict: 503, as the
    /// document is not at fault. The cause goes to the log only.
    #[must_use]
    pub fn for_check(error: &CheckError) -> Self {
        tracing::error!(error = %error, "a document could not be checked");
        Self::service_unavailable("The document cannot be checked. Try again later.")
    }

    /// 404 `job_not_found`.
    #[must_use]
    pub fn job_not_found() -> Self {
        Self::new(
            StatusCode::NOT_FOUND,
            Some(ErrorCode::JobNotFound),
            "No job has this ID, or it has expired.",
        )
    }

    /// 409 `job_not_finished`.
    #[must_use]
    pub fn job_not_finished(detail: &'static str) -> Self {
        Self::new(
            StatusCode::CONFLICT,
            Some(ErrorCode::JobNotFinished),
            detail,
        )
    }

    /// 409 `job_failed`.
    #[must_use]
    pub fn job_failed() -> Self {
        Self::new(
            StatusCode::CONFLICT,
            Some(ErrorCode::JobFailed),
            "The job failed and has no result. Its status read carries the error.",
        )
    }

    /// What the client is told when the job store fails on job `job_id`. The
    /// cause goes to the log only, on a line that names the job. There is no
    /// conversion without the job, so that none can be left out.
    #[must_use]
    pub fn for_job(job_id: &JobId, error: &StoreError) -> Self {
        match error {
            StoreError::CorruptRecord { .. } => {
                tracing::error!(job_id = %job_id, error = %error, "the job record cannot be read");
                Self::internal_error()
            }
            StoreError::CorruptResult { .. } => {
                tracing::error!(job_id = %job_id, error = %error, "the job's result cannot be read");
                Self::internal_error()
            }
            StoreError::DocumentTooLarge { .. } => Self::document_too_large(),
            StoreError::TooManyUnfinished { .. } => {
                tracing::warn!(job_id = %job_id, error = %error, "too many jobs are unfinished");
                Self::service_unavailable("Too many jobs are unfinished. Try again later.")
            }
            StoreError::MemoryShort { .. } => {
                tracing::warn!(job_id = %job_id, error = %error, "the job store is full");
                Self::service_unavailable("Job storage is full. Try again later.")
            }
            StoreError::PoolTimeout
            | StoreError::Pool(_)
            | StoreError::Server(_)
            | StoreError::MemoryUnread(_) => {
                tracing::warn!(job_id = %job_id, error = %error, "the job store is unavailable");
                Self::service_unavailable("Job storage cannot be reached. Try again later.")
            }
        }
    }

    /// 404 for a path the contract does not have.
    #[must_use]
    pub fn not_found() -> Self {
        Self::new(StatusCode::NOT_FOUND, None, "No such path.")
    }

    /// 405 for a method the path does not have.
    #[must_use]
    pub fn method_not_allowed() -> Self {
        Self::new(
            StatusCode::METHOD_NOT_ALLOWED,
            None,
            "The path does not have this method.",
        )
    }

    /// The response's status.
    #[must_use]
    pub fn status(&self) -> StatusCode {
        self.status
    }

    /// The contract's code, if the answer has one.
    #[must_use]
    pub fn code(&self) -> Option<&'static str> {
        self.code.map(ErrorCode::as_str)
    }
}

/// The reason phrase of `status`, with the names RFC 9110 gives 413 and 422.
fn title(status: StatusCode) -> &'static str {
    match status {
        StatusCode::PAYLOAD_TOO_LARGE => "Content Too Large",
        StatusCode::UNPROCESSABLE_ENTITY => "Unprocessable Content",
        _ => status.canonical_reason().unwrap_or("Error"),
    }
}

impl IntoResponse for Problem {
    fn into_response(self) -> Response {
        (
            self.status,
            [(header::CONTENT_TYPE, CONTENT_TYPE)],
            Json(self),
        )
            .into_response()
    }
}
