//! The router without a job store: liveness, and requests outside the contract.

mod support;

use axum::body::{Body, to_bytes};
use axum::http::{Request, StatusCode, header};
use axum::response::Response;
use slm_ocr_api::store::JobStore;
use tower::ServiceExt;

/// The answer of an API whose job store is not there.
async fn send(request: Request<Body>) -> Response {
    let url = format!("redis://127.0.0.1:{}", support::free_port());
    let store = JobStore::new(&support::config(&url, &[])).unwrap();
    slm_ocr_api::router(store).oneshot(request).await.unwrap()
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
    for (request, status, title) in [
        (Request::get("/nothing"), StatusCode::NOT_FOUND, "Not Found"),
        (
            Request::post("/healthz"),
            StatusCode::METHOD_NOT_ALLOWED,
            "Method Not Allowed",
        ),
    ] {
        let response = send(request.body(Body::empty()).unwrap()).await;

        assert_eq!(response.status(), status);
        assert_eq!(
            response.headers()[header::CONTENT_TYPE],
            "application/problem+json"
        );
        if status == StatusCode::METHOD_NOT_ALLOWED {
            assert_eq!(response.headers()[header::ALLOW], "GET,HEAD");
        }
        let body = to_bytes(response.into_body(), 4096).await.unwrap();
        let problem: serde_json::Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(problem["status"], status.as_u16());
        assert_eq!(problem["title"], title);
        assert_eq!(problem.get("code"), None);
    }
}
