//! The Kubernetes target's HTTP API.

use axum::Router;
use axum::http::StatusCode;
use axum::routing::get;

/// Build the API's router.
pub fn router() -> Router {
    Router::new().route("/healthz", get(healthz))
}

/// Liveness: the process is up and serving requests.
async fn healthz() -> StatusCode {
    StatusCode::OK
}
