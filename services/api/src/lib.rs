//! The Kubernetes target's HTTP API. `docs/api.md` describes it.

pub mod checks;
pub mod config;
pub mod health;
pub mod logging;
pub mod problem;
mod read;
pub mod store;
mod submit;

use axum::Router;
use axum::extract::DefaultBodyLimit;
use axum::routing::{get, post};
use tower::limit::GlobalConcurrencyLimitLayer;

use checks::Checker;
use config::Config;
use problem::Problem;
use store::JobStore;

/// Build the API's router, which judges documents with `checker`.
pub fn router(config: &Config, store: JobStore, checker: Checker) -> Router {
    let submissions = submit::Submissions {
        store: store.clone(),
        checker,
        body_timeout: config.body_timeout,
    };
    // At most `API_MAX_SUBMISSIONS` at once, so that the memory that request
    // bodies take is bounded: a body is not read until its turn comes.
    let submit = post(submit::submit)
        .route_layer(DefaultBodyLimit::max(submit::BODY_ALLOWANCE))
        .route_layer(GlobalConcurrencyLimitLayer::new(config.max_submissions))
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
