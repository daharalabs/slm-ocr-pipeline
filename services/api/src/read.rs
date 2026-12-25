//! Reading a job: `GET /v1/jobs/{job_id}` and `.../result`. The status read reads
//! the job's record and nothing else, so that polling never moves a document; the
//! result read reads the record, then the result, and passes its bytes on as the
//! worker stored them.

use axum::Json;
use axum::extract::rejection::PathRejection;
use axum::extract::{Path, State};
use axum::http::header;
use axum::response::IntoResponse;
use serde::Serialize;

use crate::App;
use crate::problem::Problem;
use crate::store::{JobId, JobRecord, JobState, PROCESSING_FAILED, RecordTime, StoreError};

/// The path's `job_id`, or why the path gave none.
type JobIdInPath = Result<Path<String>, PathRejection>;

/// The contract's `Job`. A member that does not apply is left out.
#[derive(Serialize)]
pub(crate) struct Job {
    #[serde(rename = "job_id")]
    id: String,
    status: &'static str,
    created_at: RecordTime,
    #[serde(skip_serializing_if = "Option::is_none")]
    started_at: Option<RecordTime>,
    #[serde(skip_serializing_if = "Option::is_none")]
    finished_at: Option<RecordTime>,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<JobError>,
}

/// Why a job failed.
#[derive(Serialize)]
struct JobError {
    code: &'static str,
    message: String,
}

impl Job {
    fn new(job_id: &JobId, record: JobRecord) -> Self {
        let status = record.status();
        let (started_at, finished_at, error_message) = match record.state {
            JobState::Queued => (None, None, None),
            JobState::Running { started_at } => (Some(started_at), None, None),
            JobState::Succeeded {
                started_at,
                finished_at,
            }
            | JobState::Partial {
                started_at,
                finished_at,
            } => (Some(started_at), Some(finished_at), None),
            JobState::Failed {
                started_at,
                finished_at,
                error_message,
            } => (started_at, Some(finished_at), Some(error_message)),
        };
        Self {
            id: job_id.to_string(),
            status,
            created_at: record.created_at,
            started_at,
            finished_at,
            error: error_message.map(|message| JobError {
                code: PROCESSING_FAILED,
                message,
            }),
        }
    }
}

/// `GET /v1/jobs/{job_id}`.
pub(crate) async fn job(State(app): State<App>, path: JobIdInPath) -> Result<Json<Job>, Problem> {
    let (job_id, record) = find(&app, path).await?;
    Ok(Json(Job::new(&job_id, record)))
}

/// `GET /v1/jobs/{job_id}/result`.
pub(crate) async fn result(
    State(app): State<App>,
    path: JobIdInPath,
) -> Result<impl IntoResponse, Problem> {
    let (job_id, record) = find(&app, path).await?;
    match record.state {
        JobState::Queued => Err(Problem::job_not_finished(
            "The job is queued; its result is not ready.",
        )),
        JobState::Running { .. } => Err(Problem::job_not_finished(
            "The job is running; its result is not ready.",
        )),
        JobState::Failed { .. } => Err(Problem::job_failed()),
        JobState::Succeeded { .. } | JobState::Partial { .. } => {
            match app.store.result(&job_id).await {
                Ok(Some(result)) => Ok(([(header::CONTENT_TYPE, "application/json")], result)),
                Ok(None) => {
                    // The worker's script gives the record and the result the same
                    // expiry, so this is rare.
                    tracing::warn!(job_id = %job_id, "the job has finished and has no result");
                    Err(Problem::job_not_found())
                }
                Err(error) => Err(failed(&app, &job_id, &error)),
            }
        }
    }
}

/// The job the path names, with its record.
async fn find(app: &App, path: JobIdInPath) -> Result<(JobId, JobRecord), Problem> {
    // A path that cannot be a job's ID, one that is not UTF-8 among them, names
    // no job, and the store is not asked.
    let job_id = path
        .ok()
        .and_then(|Path(text)| JobId::parse(&text))
        .ok_or_else(Problem::job_not_found)?;
    match app.store.record(&job_id).await {
        Ok(Some(record)) => Ok((job_id, record)),
        Ok(None) => Err(Problem::job_not_found()),
        Err(error) => Err(failed(app, &job_id, &error)),
    }
}

/// Count the job store's failure on job `job_id`, and answer it.
fn failed(app: &App, job_id: &JobId, error: &StoreError) -> Problem {
    app.metrics.store_failed(error);
    Problem::for_job(job_id, error)
}
