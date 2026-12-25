//! Liveness and readiness, which are outside the contract.

use std::time::Duration;

use axum::extract::State;
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};

use crate::App;
use crate::problem::Problem;
use crate::store::{JobStore, StoreError};

/// The longest readiness waits for the job store, pool wait and all.
const READINESS_LIMIT: Duration = Duration::from_secs(1);

/// Why the job store is not ready for the API.
#[derive(Debug, thiserror::Error)]
pub enum NotReady {
    /// The server did not answer within the limit.
    #[error("the job store did not answer within {READINESS_LIMIT:?}")]
    TooSlow,
    /// The server could not be asked, or refused.
    #[error(transparent)]
    Store(#[from] StoreError),
}

/// Liveness: the process is up and serving requests.
pub(crate) async fn healthz() -> StatusCode {
    StatusCode::OK
}

/// Readiness: the job store answers and has the workers' consumer group.
pub(crate) async fn readyz(State(App { store, metrics }): State<App>) -> Response {
    match check(&store).await {
        Ok(()) => StatusCode::OK.into_response(),
        Err(error) => {
            metrics.not_ready(&error);
            tracing::warn!(error = %error, "not ready");
            Problem::service_unavailable("Job storage cannot be reached. Try again later.")
                .into_response()
        }
    }
}

/// Ask the job store to answer, and create the workers' consumer group if it is
/// not there, as after a server comes back empty. The API also does this once at
/// startup.
///
/// # Errors
///
/// The job store did not answer in time, or could not be used.
pub async fn check(store: &JobStore) -> Result<(), NotReady> {
    let checked = async {
        store.ping().await?;
        if store.ensure_group().await? {
            tracing::info!("created the workers' consumer group");
        }
        Ok::<(), StoreError>(())
    };
    tokio::time::timeout(READINESS_LIMIT, checked)
        .await
        .map_err(|_| NotReady::TooSlow)?
        .map_err(NotReady::Store)
}
