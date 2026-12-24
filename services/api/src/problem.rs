//! Errors as Problem Details (RFC 9457), with the contract's codes.

use axum::Json;
use axum::http::{StatusCode, header};
use axum::response::{IntoResponse, Response};
use serde::Serialize;

use crate::store::{JobId, StoreError};

const CONTENT_TYPE: &str = "application/problem+json";

/// The contract's codes that the API answers with. A request outside the
/// contract gets no code.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ErrorCode {
    /// The document is over 10 MiB.
    DocumentTooLarge,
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
            Self::DocumentTooLarge => "document_too_large",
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

    /// 413 `document_too_large`.
    #[must_use]
    pub fn document_too_large() -> Self {
        Self::new(
            StatusCode::PAYLOAD_TOO_LARGE,
            Some(ErrorCode::DocumentTooLarge),
            "The document is over the limit of 10485760 bytes.",
        )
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
