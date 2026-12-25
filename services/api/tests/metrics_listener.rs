//! What a client of the metrics listener can ask of it, and hold of it. It
//! needs no job store: the gauges are then left out.

mod support;

use std::net::SocketAddr;
use std::time::{Duration, Instant};

use slm_ocr_api::metrics::{self, Metrics};
use slm_ocr_api::store::JobStore;
use support::http::{Answer, get};
use support::{config, free_port};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

/// A metrics listener whose job store is at `url`.
async fn listener_with(url: &str) -> SocketAddr {
    let store = JobStore::new(&config(url, &[])).unwrap();
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    tokio::spawn(metrics::serve(listener, Metrics::new(), store));
    address
}

async fn listener() -> SocketAddr {
    listener_with(&format!("redis://127.0.0.1:{}", free_port())).await
}

/// A listener whose job store takes connections and answers nothing, so that
/// a scrape waits its full second for it. Keep what this returns.
async fn listener_that_waits() -> (SocketAddr, TcpListener) {
    let silent = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("redis://{}", silent.local_addr().unwrap());
    (listener_with(&url).await, silent)
}

/// The answer to `request`, sent as it is.
async fn ask(address: SocketAddr, request: &str) -> Answer {
    let mut stream = TcpStream::connect(address).await.unwrap();
    stream.write_all(request.as_bytes()).await.unwrap();
    Answer::read(&mut stream).await
}

/// How long until the listener closes `stream`, and what it sent first.
async fn closed(stream: &mut TcpStream) -> (Duration, Vec<u8>) {
    let asked = Instant::now();
    let mut answer = Vec::new();
    // A reset closes it too.
    let _ = tokio::time::timeout(Duration::from_secs(10), stream.read_to_end(&mut answer))
        .await
        .expect("the connection is still open after 10 s");
    (asked.elapsed(), answer)
}

#[tokio::test]
async fn only_get_of_the_metrics_is_answered() {
    let address = listener().await;
    assert_eq!(get(address, "/metrics").await.status, 200);
    assert_eq!(get(address, "/metrics?name=any").await.status, 200);
    for path in ["/", "/healthz", "/v1/jobs", "/metrics/"] {
        assert_eq!(get(address, path).await.status, 404, "{path}");
    }
    for method in ["POST", "PUT", "DELETE", "HEAD"] {
        let request =
            format!("{method} /metrics HTTP/1.1\r\nHost: api\r\nContent-Length: 0\r\n\r\n");

        let answer = ask(address, &request).await;

        assert_eq!(answer.status, 405, "{method}");
        assert_eq!(answer.header("allow"), Some("GET"), "{method}");
    }
}

#[tokio::test]
async fn an_answer_to_head_has_no_body() {
    let address = listener().await;
    for path in ["/metrics", "/nowhere"] {
        let answer = ask(
            address,
            &format!("HEAD {path} HTTP/1.1\r\nHost: api\r\n\r\n"),
        )
        .await;

        assert_eq!(answer.body, b"", "{path}");
    }
}

#[tokio::test]
async fn a_connection_takes_one_request() {
    let address = listener().await;
    // No `Connection: close` from the client: the listener closes all the same.
    let request = "GET /metrics HTTP/1.1\r\nHost: api\r\n\r\n";

    let answer = ask(address, &format!("{request}{request}")).await;

    assert_eq!(answer.status, 200);
    assert_eq!(answer.header("connection"), Some("close"));
    let length: usize = answer.header("content-length").unwrap().parse().unwrap();
    assert_eq!(answer.body.len(), length, "a second answer followed");
}

#[tokio::test]
async fn a_request_that_does_not_arrive_is_given_up() {
    let address = listener().await;
    for head in ["", "GET /metrics HTTP/1.1\r\nHost:"] {
        let mut stream = TcpStream::connect(address).await.unwrap();
        stream.write_all(head.as_bytes()).await.unwrap();

        let (took, _) = closed(&mut stream).await;

        assert!(
            took > Duration::from_millis(500) && took < Duration::from_millis(2500),
            "{head:?}: {took:?}"
        );
    }
}

#[tokio::test]
async fn a_body_that_does_not_arrive_holds_no_connection() {
    let address = listener().await;
    let mut stream = TcpStream::connect(address).await.unwrap();
    let head = "GET /metrics HTTP/1.1\r\nHost: api\r\nContent-Length: 100\r\n\r\n";
    stream.write_all(head.as_bytes()).await.unwrap();

    let (took, _) = closed(&mut stream).await;

    assert!(took < Duration::from_secs(5), "{took:?}");
}

#[tokio::test]
async fn a_head_over_16_kib_is_not_read() {
    let address = listener().await;
    let mut stream = TcpStream::connect(address).await.unwrap();
    let long = "x".repeat(20_000);
    let head = format!("GET /metrics HTTP/1.1\r\nHost: api\r\nLong: {long}\r\n\r\n");
    // The listener may close before all of it is sent.
    let _ = stream.write_all(head.as_bytes()).await;

    let (_, answer) = closed(&mut stream).await;

    let answer = String::from_utf8_lossy(&answer);
    assert!(
        answer.is_empty() || answer.starts_with("HTTP/1.1 431 "),
        "{answer}"
    );
    assert_eq!(get(address, "/metrics").await.status, 200);
}

#[tokio::test]
async fn past_32_open_connections_the_oldest_that_has_asked_nothing_is_closed() {
    let address = listener().await;
    let mut silent = Vec::new();
    for _ in 0..32 {
        silent.push(TcpStream::connect(address).await.unwrap());
    }

    let asked = Instant::now();
    assert_eq!(get(address, "/metrics").await.status, 200);

    let (took, answer) = closed(&mut silent[0]).await;
    assert_eq!(answer, b"");
    // Well before the second that it had to send its request.
    assert!(
        asked.elapsed() < Duration::from_millis(600),
        "{took:?} {:?}",
        asked.elapsed()
    );
    // The last still has its own time.
    let mut last = silent.pop().unwrap();
    last.write_all(b"GET /metrics HTTP/1.1\r\nHost: api\r\n\r\n")
        .await
        .unwrap();
    assert_eq!(Answer::read(&mut last).await.status, 200);
}

#[tokio::test]
async fn a_scrape_in_progress_is_not_closed_for_silent_connections() {
    let (address, _job_store) = listener_that_waits().await;
    let scrape = tokio::spawn(async move { get(address, "/metrics").await });
    tokio::time::sleep(Duration::from_millis(100)).await;

    let mut silent = Vec::new();
    for _ in 0..40 {
        silent.push(TcpStream::connect(address).await.unwrap());
    }
    closed(&mut silent[0]).await;

    assert!(!scrape.is_finished(), "the scrape did not wait");
    assert_eq!(scrape.await.unwrap().status, 200);
}

#[tokio::test]
async fn the_connections_of_a_stopped_listener_are_closed() {
    let store = JobStore::new(&config("redis://127.0.0.1:1", &[])).unwrap();
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let serving = tokio::spawn(metrics::serve(listener, Metrics::new(), store));
    let mut open = TcpStream::connect(address).await.unwrap();
    assert_eq!(get(address, "/metrics").await.status, 200);

    serving.abort();

    let (took, _) = closed(&mut open).await;
    assert!(took < Duration::from_millis(500), "{took:?}");
    assert!(TcpStream::connect(address).await.is_err());
}
