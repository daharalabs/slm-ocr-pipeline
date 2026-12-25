//! The router without a job store: liveness, and requests outside the contract.

mod support;

use axum::body::{Body, to_bytes};
use axum::http::{Request, StatusCode, header};
use axum::response::Response;
use slm_ocr_api::checks::Checker;
use slm_ocr_api::metrics::Metrics;
use slm_ocr_api::store::JobStore;
use tower::ServiceExt;

/// The answer of an API whose job store is not there.
async fn send(request: Request<Body>) -> Response {
    let url = format!("redis://127.0.0.1:{}", support::free_port());
    let config = support::config(&url, &[]);
    let store = JobStore::new(&config).unwrap();
    let router = slm_ocr_api::router(&config, store, Checker::new(&config), &Metrics::new());
    router.oneshot(request).await.unwrap()
}

#[tokio::test]
async fn healthz_answers_200_whatever_the_job_store_does() {
    let response = send(Request::get("/healthz").body(Body::empty()).unwrap()).await;

    assert_eq!(response.status(), StatusCode::OK);
}

#[tokio::test]
async fn readyz_answers_503_problem_details_without_a_job_store() {
    let response = send(Request::get("/readyz").body(Body::empty()).unwrap()).await;

    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(
        response.headers()[header::CONTENT_TYPE],
        "application/problem+json"
    );
    let body = to_bytes(response.into_body(), 4096).await.unwrap();
    let problem: serde_json::Value = serde_json::from_slice(&body).unwrap();
    assert_eq!(
        problem,
        serde_json::json!({
            "title": "Service Unavailable",
            "status": 503,
            "detail": "Job storage cannot be reached. Try again later.",
            "code": "service_unavailable",
        })
    );
}

#[tokio::test]
async fn an_unknown_path_or_method_is_a_problem_without_a_code() {
    for (request, status, title, allowed) in [
        (
            Request::get("/nothing"),
            StatusCode::NOT_FOUND,
            "Not Found",
            None,
        ),
        (
            Request::post("/healthz"),
            StatusCode::METHOD_NOT_ALLOWED,
            "Method Not Allowed",
            Some("GET,HEAD"),
        ),
        (
            Request::get("/v1/jobs"),
            StatusCode::METHOD_NOT_ALLOWED,
            "Method Not Allowed",
            Some("POST"),
        ),
    ] {
        let response = send(request.body(Body::empty()).unwrap()).await;

        assert_eq!(response.status(), status);
        assert_eq!(
            response.headers()[header::CONTENT_TYPE],
            "application/problem+json"
        );
        let allow = response.headers().get(header::ALLOW);
        assert_eq!(allow.map(|value| value.to_str().unwrap()), allowed);
        let body = to_bytes(response.into_body(), 4096).await.unwrap();
        let problem: serde_json::Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(problem["status"], status.as_u16());
        assert_eq!(problem["title"], title);
        assert_eq!(problem.get("code"), None);
    }
}
