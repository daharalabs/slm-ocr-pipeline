//! Serve the API on `API_LISTEN_ADDR`, or `127.0.0.1:8080` when it is unset.

const DEFAULT_LISTEN_ADDR: &str = "127.0.0.1:8080";

#[tokio::main]
async fn main() -> std::io::Result<()> {
    let addr = std::env::var("API_LISTEN_ADDR").unwrap_or_else(|_| DEFAULT_LISTEN_ADDR.to_owned());
    let listener = tokio::net::TcpListener::bind(&addr).await?;
    axum::serve(listener, slm_ocr_api::router()).await
}
