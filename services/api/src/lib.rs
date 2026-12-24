//! The Kubernetes target's HTTP API. `docs/api.md` describes it.

pub mod checks;
pub mod config;
pub mod health;
pub mod logging;
pub mod problem;
mod read;
pub mod store;
mod submit;

use std::sync::Arc;

use axum::Router;
use axum::extract::DefaultBodyLimit;
use axum::routing::{get, post};
use tokio::sync::Semaphore;

use checks::Checker;
use config::Config;
use problem::Problem;
use store::JobStore;

/// Build the API's router, which judges documents with `checker`.
pub fn router(config: &Config, store: JobStore, checker: Checker) -> Router {
    let submissions = submit::Submissions {
        store: store.clone(),
        checker,
        turns: Arc::new(Semaphore::new(config.max_submissions)),
        turn_wait: config.submission_wait,
        body_timeout: config.body_timeout,
        idle_timeout: config.body_idle_timeout,
    };
    // The body limit is what bounds the memory one submission takes: no more of
    // a body than this is kept, however much is sent.
    let submit = post(submit::submit)
        .route_layer(DefaultBodyLimit::max(submit::BODY_ALLOWANCE))
        .with_state(submissions);
    Router::new()
        .route("/healthz", get(health::healthz))
        .route("/readyz", get(health::readyz))
        .route("/v1/jobs", submit)
        .route("/v1/jobs/{job_id}", get(read::job))
        .route("/v1/jobs/{job_id}/result", get(read::result))
        .fallback(async || Problem::not_found())
        .method_not_allowed_fallback(async || Problem::method_not_allowed())
        .with_state(store)
}
