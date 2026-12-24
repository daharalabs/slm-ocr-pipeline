//! The Kubernetes target's HTTP API. `docs/api.md` describes it.

pub mod checks;
pub mod config;
pub mod health;
pub mod logging;
pub mod problem;
mod read;
pub mod store;

use axum::Router;
use axum::routing::get;

use problem::Problem;
use store::JobStore;

/// Build the API's router.
pub fn router(store: JobStore) -> Router {
    Router::new()
        .route("/healthz", get(health::healthz))
        .route("/readyz", get(health::readyz))
        .route("/v1/jobs/{job_id}", get(read::job))
        .route("/v1/jobs/{job_id}/result", get(read::result))
        .fallback(async || Problem::not_found())
        .method_not_allowed_fallback(async || Problem::method_not_allowed())
        .with_state(store)
}
