use axum::body::Body;
use axum::http::{Request, StatusCode};
use tower::ServiceExt;

#[tokio::test]
async fn healthz_answers_200() {
    let request = Request::get("/healthz").body(Body::empty()).unwrap();

    let response = slm_ocr_api::router().oneshot(request).await.unwrap();

    assert_eq!(response.status(), StatusCode::OK);
}
