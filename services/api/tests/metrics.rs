//! The metrics listener's `/metrics`, over HTTP, against a real Valkey and the
//! project's checker.

mod support;

use std::net::SocketAddr;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use axum::Router;
use redis::AsyncCommands;
use redis::aio::MultiplexedConnection;
use redis::streams::{StreamPendingCountReply, StreamReadOptions, StreamReadReply};
use slm_ocr_api::checks::Checker;
use slm_ocr_api::health;
use slm_ocr_api::metrics::{self, Metrics};
use slm_ocr_api::store::JobStore;
use support::documents::{DOCUMENT_LIMIT, MULTIPART, Part, document, field, fixture, multipart};
use support::http::{Answer, get, post, post_head};
use support::scrape::Scrape;
use support::{Captured, Valkey, config, real_checker, scratch};
use tokio::io::AsyncWriteExt;
use tokio::net::{TcpListener, TcpStream};

const JOBS: &str = "/v1/jobs";

async fn listen() -> (TcpListener, SocketAddr) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    (listener, address)
}

/// The API on a port of its own, and its metrics on another.
struct Api {
    valkey: Valkey,
    address: SocketAddr,
    metrics: SocketAddr,
    store: JobStore,
    checker: PathBuf,
}

/// `None` without Docker or without the checker, so the test returns early.
async fn api() -> Option<Api> {
    api_with(&[]).await
}

async fn api_with(vars: &[(&str, &str)]) -> Option<Api> {
    let checker = real_checker()?;
    let valkey = Valkey::start().await?;
    let (address, metrics, store) = serve(&valkey.url(), vars).await;
    health::check(&store).await.unwrap();
    Some(Api {
        valkey,
        address,
        metrics,
        store,
        checker,
    })
}

/// An API on the server at `url`, with `vars`: its address, its metrics
/// listener's and its store.
async fn serve(url: &str, vars: &[(&str, &str)]) -> (SocketAddr, SocketAddr, JobStore) {
    let config = config(url, vars);
    let store = JobStore::new(&config).unwrap();
    let metrics = Metrics::new();
    let router: Router =
        slm_ocr_api::router(&config, store.clone(), Checker::new(&config), &metrics);
    let (listener, address) = listen().await;
    tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
    let (listener, metrics_address) = listen().await;
    tokio::spawn(metrics::serve(listener, metrics, store.clone()));
    (address, metrics_address, store)
}

impl Api {
    async fn submit(&self, parts: &[Part]) -> Answer {
        post(self.address, JOBS, MULTIPART, &multipart(parts)).await
    }

    /// Submit a document that is accepted, and its job's ID.
    async fn accepted(&self) -> String {
        let answer = self.submit(&[document(fixture("one-page.pdf"))]).await;
        assert_eq!(answer.status, 202);
        answer.json()["job_id"].as_str().unwrap().to_owned()
    }

    /// Another API, with `vars`, on the same server, its store empty of jobs.
    async fn another(&self, vars: &[(&str, &str)]) -> (SocketAddr, SocketAddr) {
        let () = redis::cmd("FLUSHALL")
            .query_async(&mut self.valkey.connection().await)
            .await
            .unwrap();
        let (address, metrics, store) = serve(&self.valkey.url(), vars).await;
        health::check(&store).await.unwrap();
        (address, metrics)
    }

    async fn scrape(&self) -> Scrape {
        Scrape::of(self.metrics, &self.checker).await
    }
}

/// How many requests for `operation` were answered with `status`.
fn requests(scrape: &Scrape, operation: &str, status: &str) -> Option<f64> {
    scrape.value(
        "slm_ocr_api_request_seconds_count",
        &[("operation", operation), ("status", status)],
    )
}

#[tokio::test]
async fn requests_are_counted_by_operation_and_status() {
    let Some(api) = api().await else {
        return;
    };
    let job = api.accepted().await;
    let status_read = format!("/v1/jobs/{job}");
    for (path, status) in [
        (&*status_read, 200),
        (&*status_read, 200),
        (&format!("{status_read}/result"), 409),
        ("/v1/jobs/never-made", 404),
        ("/v1/jobs/never-made/result", 404),
        ("/healthz", 200),
        ("/readyz", 200),
        ("/no/such/path/at-all", 404),
        ("/metrics", 404),
        // A path of the contract, with a method it does not have.
        (JOBS, 405),
    ] {
        assert_eq!(get(api.address, path).await.status, status, "{path}");
    }

    let scrape = api.scrape().await;

    for (operation, status, count) in [
        ("submitDocument", "202", 1.0),
        ("getJob", "200", 2.0),
        ("getJob", "404", 1.0),
        ("getJobResult", "409", 1.0),
        ("getJobResult", "404", 1.0),
        ("healthz", "200", 1.0),
        ("readyz", "200", 1.0),
        ("other", "404", 2.0),
        ("other", "405", 1.0),
    ] {
        assert_eq!(
            requests(&scrape, operation, status),
            Some(count),
            "{operation} {status}\n{}",
            scrape.text
        );
    }
    assert_eq!(scrape.families["slm_ocr_api_request_seconds"], "histogram");
    let seconds = scrape
        .value(
            "slm_ocr_api_request_seconds_sum",
            &[("operation", "submitDocument"), ("status", "202")],
        )
        .unwrap();
    // A submission starts a checker's process.
    assert!(seconds > 0.0 && seconds < 60.0, "{seconds}");
    // Nothing of a request is in a label.
    assert!(!scrape.text.contains(&job), "{}", scrape.text);
    assert!(!scrape.text.contains("never-made"), "{}", scrape.text);
    assert!(!scrape.text.contains("at-all"), "{}", scrape.text);
}

/// Every reason a submission is refused for.
const REASONS: [&str; 12] = [
    "document_too_large",
    "internal_error",
    "job_store_unavailable",
    "memory_high_water",
    "missing_document",
    "multiple_documents",
    "no_turn",
    "no_verdict",
    "too_many_pages",
    "unfinished_limit",
    "unreadable_document",
    "unsupported_document_type",
];

/// Hold the counts of refused submissions to one for each of `refused`, and
/// none for any other reason.
#[track_caller]
fn assert_refusals(scrape: &Scrape, refused: &[&str]) {
    for reason in REASONS {
        let expected = refused.iter().filter(|refused| **refused == reason).count();
        let counted = scrape.value(
            "slm_ocr_api_submissions_refused_total",
            &[("reason", reason)],
        );
        assert_eq!(
            counted,
            Some(f64::from(u32::try_from(expected).unwrap())),
            "{reason}\n{}",
            scrape.text
        );
    }
    assert_eq!(scrape.values_of("reason"), REASONS);
}

#[tokio::test]
async fn refused_documents_are_counted_by_their_code() {
    let Some(api) = api_with(&[("API_PAGE_LIMIT", "1")]).await else {
        return;
    };
    assert_refusals(&api.scrape().await, &[]);
    let too_large = vec![b'x'; DOCUMENT_LIMIT + 1];
    for (parts, status) in [
        (vec![field("other", "text")], 400),
        (vec![document(fixture("one-page.pdf")); 2], 400),
        (vec![document(too_large)], 413),
        (vec![document(b"plain text".to_vec())], 415),
        (vec![document(b"%PDF-1.7\nand no more".to_vec())], 422),
        (vec![document(fixture("two-page-text.pdf"))], 422),
    ] {
        assert_eq!(api.submit(&parts).await.status, status);
    }

    let scrape = api.scrape().await;

    assert_refusals(
        &scrape,
        &[
            "missing_document",
            "multiple_documents",
            "document_too_large",
            "unsupported_document_type",
            "unreadable_document",
            "too_many_pages",
        ],
    );
    assert_eq!(
        scrape.families["slm_ocr_api_submissions_refused"],
        "counter"
    );
}

#[tokio::test]
async fn a_full_job_store_is_counted_by_which_of_its_limits_refused() {
    let Some(api) = api_with(&[("API_MAX_UNFINISHED", "1")]).await else {
        return;
    };
    api.accepted().await;
    let parts = [document(fixture("one-page.pdf"))];
    assert_eq!(api.submit(&parts).await.status, 503);

    assert_refusals(&api.scrape().await, &["unfinished_limit"]);

    // Any server holds more than this share of its 512 MiB.
    let (address, metrics) = api.another(&[("API_REDIS_HIGH_WATER", "0.000001")]).await;
    let refused = post(address, JOBS, MULTIPART, &multipart(&parts)).await;
    assert_eq!(refused.status, 503);

    let scrape = Scrape::of(metrics, &api.checker).await;
    assert_refusals(&scrape, &["memory_high_water"]);
}

#[tokio::test]
async fn a_submission_with_no_turn_is_counted() {
    let Some(api) = api_with(&[("API_MAX_SUBMISSIONS", "1"), ("API_SUBMISSION_WAIT", "1")]).await
    else {
        return;
    };
    // A body that does not end holds the one turn.
    let mut holding = TcpStream::connect(api.address).await.unwrap();
    let head = post_head(JOBS, MULTIPART, 1000);
    holding.write_all(head.as_bytes()).await.unwrap();
    wait_for(&api, "slm_ocr_api_submissions_in_progress", 1.0).await;

    let refused = api.submit(&[document(fixture("one-page.pdf"))]).await;

    assert_eq!(refused.status, 503);
    assert_refusals(&api.scrape().await, &["no_turn"]);
    drop(holding);
    // The turn is given back.
    wait_for(&api, "slm_ocr_api_submissions_in_progress", 0.0).await;
}

#[cfg(unix)]
#[tokio::test]
async fn a_check_with_no_verdict_is_counted() {
    let checker = format!(
        "{}/tests/checkers/exits-without-verdict",
        env!("CARGO_MANIFEST_DIR")
    );
    let Some(api) = api_with(&[("API_CHECKER", &checker)]).await else {
        return;
    };

    let refused = api.submit(&[document(fixture("one-page.pdf"))]).await;

    assert_eq!(refused.status, 503);
    assert_refusals(&api.scrape().await, &["no_verdict"]);
}

#[tokio::test]
async fn a_submission_the_job_store_cannot_take_is_counted() {
    let Some(api) = api().await else {
        return;
    };
    api.valkey.stop();

    let refused = api.submit(&[document(fixture("one-page.pdf"))]).await;

    assert_eq!(refused.status, 503);
    assert_refusals(&api.scrape().await, &["job_store_unavailable"]);
}

/// Scrape until the gauge `name` is `value`.
async fn wait_for(api: &Api, name: &str, value: f64) {
    let deadline = Instant::now() + Duration::from_secs(20);
    loop {
        let scrape = api.scrape().await;
        if scrape.value(name, &[]) == Some(value) {
            return;
        }
        assert!(
            Instant::now() < deadline,
            "{name} did not reach {value}\n{}",
            scrape.text
        );
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

/// Every verdict a check can have.
const VERDICTS: [&str; 6] = [
    "accepted",
    "document_too_large",
    "no_verdict",
    "too_many_pages",
    "unreadable_document",
    "unsupported_document_type",
];

fn checks(scrape: &Scrape, verdict: &str) -> Option<f64> {
    scrape.value("slm_ocr_api_check_seconds_count", &[("verdict", verdict)])
}

#[tokio::test]
async fn checks_are_counted_and_timed_by_verdict() {
    let Some(api) = api_with(&[("API_PAGE_LIMIT", "1")]).await else {
        return;
    };
    let before = api.scrape().await;
    for verdict in VERDICTS {
        assert_eq!(checks(&before, verdict), Some(0.0), "{verdict}");
    }
    assert_eq!(before.values_of("verdict"), VERDICTS);
    for bytes in [
        fixture("one-page.pdf"),
        fixture("image.png"),
        b"plain text".to_vec(),
        b"%PDF-1.7\nand no more".to_vec(),
        fixture("two-page-text.pdf"),
    ] {
        api.submit(&[document(bytes)]).await;
    }
    // Refused before there is anything to check.
    api.submit(&[field("other", "text")]).await;

    let scrape = api.scrape().await;

    for (verdict, count) in [
        ("accepted", 2.0),
        ("unsupported_document_type", 1.0),
        ("unreadable_document", 1.0),
        ("too_many_pages", 1.0),
        ("document_too_large", 0.0),
        ("no_verdict", 0.0),
    ] {
        assert_eq!(checks(&scrape, verdict), Some(count), "{verdict}");
    }
    assert_eq!(scrape.families["slm_ocr_api_check_seconds"], "histogram");
    let seconds = scrape
        .value("slm_ocr_api_check_seconds_sum", &[("verdict", "accepted")])
        .unwrap();
    // Two starts of the checker.
    assert!(seconds > 0.0 && seconds < 60.0, "{seconds}");
}

#[cfg(unix)]
#[tokio::test]
async fn a_check_in_progress_is_shown_until_it_ends() {
    let checker = stand_in("never-ends");
    let Some(api) = api_with(&[("API_CHECKER", &checker), ("API_CHECK_TIMEOUT", "3")]).await else {
        return;
    };
    assert_eq!(
        api.scrape()
            .await
            .value("slm_ocr_api_checks_in_progress", &[]),
        Some(0.0)
    );
    let address = api.address;
    let submission = tokio::spawn(async move {
        post(
            address,
            JOBS,
            MULTIPART,
            &multipart(&[document(fixture("one-page.pdf"))]),
        )
        .await
    });
    wait_for(&api, "slm_ocr_api_checks_in_progress", 1.0).await;
    let during = api.scrape().await;
    assert_eq!(
        during.value("slm_ocr_api_submissions_in_progress", &[]),
        Some(1.0)
    );

    assert_eq!(submission.await.unwrap().status, 422);

    let after = api.scrape().await;
    assert_eq!(
        after.value("slm_ocr_api_checks_in_progress", &[]),
        Some(0.0)
    );
    assert_eq!(
        after.value("slm_ocr_api_submissions_in_progress", &[]),
        Some(0.0)
    );
    assert_eq!(checks(&after, "unreadable_document"), Some(1.0));
    // The check lasted API_CHECK_TIMEOUT, and the request that made it no less.
    for (name, labels) in [
        (
            "slm_ocr_api_check_seconds_sum",
            &[("verdict", "unreadable_document")][..],
        ),
        (
            "slm_ocr_api_request_seconds_sum",
            &[("operation", "submitDocument"), ("status", "422")],
        ),
    ] {
        let seconds = after.value(name, labels).unwrap();
        assert!(seconds >= 3.0, "{name}: {seconds}");
    }
}

/// The stand-in checker `name` of `tests/checkers`, linked from a directory of
/// this test's own, where it may write.
#[cfg(unix)]
fn stand_in(name: &str) -> String {
    let link = scratch().join(name);
    let checker = format!("{}/tests/checkers/{name}", env!("CARGO_MANIFEST_DIR"));
    std::os::unix::fs::symlink(checker, &link).unwrap();
    link.to_str().unwrap().to_owned()
}

#[cfg(unix)]
#[tokio::test]
async fn a_check_whose_client_goes_away_is_no_longer_in_progress() {
    let checker = stand_in("never-ends");
    let Some(api) = api_with(&[("API_CHECKER", &checker), ("API_CHECK_TIMEOUT", "60")]).await
    else {
        return;
    };
    let body = multipart(&[document(fixture("one-page.pdf"))]);
    let mut client = TcpStream::connect(api.address).await.unwrap();
    let head = post_head(JOBS, MULTIPART, body.len());
    client.write_all(head.as_bytes()).await.unwrap();
    client.write_all(&body).await.unwrap();
    wait_for(&api, "slm_ocr_api_checks_in_progress", 1.0).await;

    drop(client);

    wait_for(&api, "slm_ocr_api_checks_in_progress", 0.0).await;
    wait_for(&api, "slm_ocr_api_submissions_in_progress", 0.0).await;
    // It gave no verdict, and none was waited for.
    let scrape = api.scrape().await;
    for verdict in VERDICTS {
        assert_eq!(checks(&scrape, verdict), Some(0.0), "{verdict}");
    }
}

/// Every kind of error from the job store.
const KINDS: [&str; 8] = [
    "connection",
    "corrupt_record",
    "corrupt_result",
    "memory_unread",
    "pool",
    "pool_timeout",
    "reply",
    "timeout",
];

/// Hold the counts of errors from the job store to `expected`, and to none of
/// any other kind.
#[track_caller]
fn assert_store_errors(scrape: &Scrape, expected: &[(&str, f64)]) {
    for kind in KINDS {
        let expected = expected
            .iter()
            .find(|(named, _)| *named == kind)
            .map_or(0.0, |(_, count)| *count);
        assert_eq!(
            scrape.value("slm_ocr_api_job_store_errors_total", &[("kind", kind)]),
            Some(expected),
            "{kind}\n{}",
            scrape.text
        );
    }
    assert_eq!(scrape.values_of("kind"), KINDS);
}

#[tokio::test]
async fn what_cannot_be_read_in_the_job_store_is_counted_by_kind() {
    let Some(api) = api().await else {
        return;
    };
    assert_store_errors(&api.scrape().await, &[]);
    let mut server = api.valkey.connection().await;
    let () = server
        .hset("slm-ocr:job:spoiled", "status", "bogus")
        .await
        .unwrap();
    let () = server
        .hset_multiple(
            "slm-ocr:job:done",
            &[
                ("status", "succeeded"),
                ("created_at", "2026-12-24T10:11:12.345Z"),
                ("started_at", "2026-12-24T10:11:12.345Z"),
                ("finished_at", "2026-12-24T10:11:12.345Z"),
            ],
        )
        .await
        .unwrap();
    let () = server
        .hset("slm-ocr:job:done:result", "not", "a string")
        .await
        .unwrap();

    assert_eq!(get(api.address, "/v1/jobs/spoiled").await.status, 500);
    assert_eq!(get(api.address, "/v1/jobs/done/result").await.status, 500);
    // A job stream that is no stream: the server refuses to say its length.
    let () = server.set("slm-ocr:jobs", "no stream").await.unwrap();
    let refused = api.submit(&[document(fixture("one-page.pdf"))]).await;
    assert_eq!(refused.status, 503);

    assert_store_errors(
        &api.scrape().await,
        &[
            ("corrupt_record", 1.0),
            ("corrupt_result", 1.0),
            ("reply", 1.0),
        ],
    );
}

#[tokio::test]
async fn memory_that_cannot_be_read_and_a_pool_with_no_free_connection_are_counted() {
    let Some(api) = api_with(&[
        ("API_REDIS_POOL_SIZE", "1"),
        ("API_REDIS_POOL_TIMEOUT", "1"),
    ])
    .await
    else {
        return;
    };
    let held = api.store.connection().await.unwrap();
    assert_eq!(get(api.address, "/v1/jobs/any").await.status, 503);
    drop(held);
    let () = redis::cmd("ACL")
        .arg(&["SETUSER", "default", "-info"])
        .query_async(&mut api.valkey.connection().await)
        .await
        .unwrap();
    let refused = api.submit(&[document(fixture("one-page.pdf"))]).await;
    assert_eq!(refused.status, 503);

    let scrape = api.scrape().await;

    assert_store_errors(&scrape, &[("pool_timeout", 1.0), ("memory_unread", 1.0)]);
    assert_refusals(&scrape, &["job_store_unavailable"]);
}

#[tokio::test]
async fn a_job_store_that_is_gone_is_counted_by_the_reads_and_by_readiness() {
    let Some(api) = api_with(&[("API_REDIS_POOL_TIMEOUT", "3")]).await else {
        return;
    };
    let paused = api.valkey.pause();
    assert_eq!(get(api.address, "/readyz").await.status, 503);
    drop(paused);
    assert_store_errors(&api.scrape().await, &[("timeout", 1.0)]);
    api.valkey.stop();

    assert_eq!(get(api.address, "/v1/jobs/any").await.status, 503);
    assert_eq!(get(api.address, "/readyz").await.status, 503);

    assert_store_errors(
        &api.scrape().await,
        &[("timeout", 1.0), ("connection", 2.0)],
    );
}

/// The gauges read from the job store when scraped.
const QUEUE_GAUGES: [&str; 6] = [
    "slm_ocr_api_jobs_unfinished",
    "slm_ocr_api_jobs_pending",
    "slm_ocr_api_jobs_waiting",
    "slm_ocr_api_dead_letter_entries",
    "slm_ocr_api_job_store_used_memory_bytes",
    "slm_ocr_api_job_store_max_memory_bytes",
];

fn gauge(scrape: &Scrape, name: &str) -> Option<f64> {
    scrape.value(name, &[])
}

/// Hold the four counts of the queue to these: unfinished, pending, waiting and
/// dead-lettered.
#[track_caller]
fn assert_queue(scrape: &Scrape, counts: [Option<f64>; 4]) {
    let shown: Vec<_> = QUEUE_GAUGES[..4]
        .iter()
        .map(|name| gauge(scrape, name))
        .collect();
    assert_eq!(shown, counts, "{}", scrape.text);
}

/// Have a consumer of the workers' group read `count` entries, and keep them.
async fn read_without_acknowledging(
    server: &mut MultiplexedConnection,
    stream: &str,
    count: usize,
) {
    let options = StreamReadOptions::default()
        .group("workers", "a-worker")
        .count(count);
    let read: StreamReadReply = server
        .xread_options(&[stream], &[">"], &options)
        .await
        .unwrap();
    assert_eq!(read.keys[0].ids.len(), count);
}

#[tokio::test]
async fn the_queue_is_read_from_the_job_store_at_each_scrape() {
    let Some(api) = api().await else {
        return;
    };
    let mut server = api.valkey.connection().await;
    let scrape = api.scrape().await;
    assert_queue(&scrape, [Some(0.0); 4]);
    assert_eq!(gauge(&scrape, "slm_ocr_api_job_store_up"), Some(1.0));
    for _ in 0..7 {
        api.accepted().await;
    }
    read_without_acknowledging(&mut server, "slm-ocr:jobs", 2).await;
    for _ in 0..3 {
        let () = server
            .xadd("slm-ocr:jobs:dead", "*", &[("job_id", "given-up")])
            .await
            .unwrap();
    }

    let scrape = api.scrape().await;

    assert_queue(&scrape, [Some(7.0), Some(2.0), Some(5.0), Some(3.0)]);
    assert_eq!(
        gauge(&scrape, "slm_ocr_api_job_store_max_memory_bytes"),
        // The 512 MiB that `compose.yaml` gives it.
        Some(536_870_912.0)
    );
    let used = gauge(&scrape, "slm_ocr_api_job_store_used_memory_bytes").unwrap();
    assert!(used > 100_000.0 && used < 536_870_912.0, "{used}");
    assert_eq!(gauge(&scrape, "slm_ocr_api_job_store_up"), Some(1.0));
    for name in QUEUE_GAUGES {
        assert_eq!(scrape.families[name], "gauge", "{name}");
    }

    // A job that is finished leaves the queue.
    let reply: StreamPendingCountReply = server
        .xpending_count("slm-ocr:jobs", "workers", "-", "+", 1)
        .await
        .unwrap();
    let id = &reply.ids[0].id;
    let () = server.xack("slm-ocr:jobs", "workers", &[id]).await.unwrap();
    let () = server.xdel("slm-ocr:jobs", &[id]).await.unwrap();

    assert_queue(
        &api.scrape().await,
        [Some(6.0), Some(1.0), Some(5.0), Some(3.0)],
    );
}

#[tokio::test]
async fn the_queue_is_the_one_under_the_api_s_key_prefix() {
    let Some(api) = api_with(&[("API_KEY_PREFIX", "other")]).await else {
        return;
    };
    let mut server = api.valkey.connection().await;
    for _ in 0..2 {
        api.accepted().await;
    }
    read_without_acknowledging(&mut server, "other:jobs", 1).await;
    let () = server
        .xadd("other:jobs:dead", "*", &[("job_id", "given-up")])
        .await
        .unwrap();

    assert_queue(
        &api.scrape().await,
        [Some(2.0), Some(1.0), Some(1.0), Some(1.0)],
    );
}

#[tokio::test]
async fn a_server_that_came_back_empty_has_an_empty_queue() {
    let Some(api) = api().await else {
        return;
    };
    let () = redis::cmd("FLUSHALL")
        .query_async(&mut api.valkey.connection().await)
        .await
        .unwrap();

    // With no stream and no group, before readiness makes them again.
    let scrape = api.scrape().await;

    assert_queue(&scrape, [Some(0.0); 4]);
    assert_eq!(gauge(&scrape, "slm_ocr_api_job_store_up"), Some(1.0));
}

#[tokio::test]
async fn a_read_that_fails_leaves_out_its_gauges_and_no_others() {
    let Some(api) = api().await else {
        return;
    };
    let mut server = api.valkey.connection().await;
    api.accepted().await;
    let () = server.set("slm-ocr:jobs:dead", "no stream").await.unwrap();

    let scrape = api.scrape().await;

    assert_queue(&scrape, [Some(1.0), Some(0.0), Some(1.0), None]);
    assert!(gauge(&scrape, "slm_ocr_api_job_store_used_memory_bytes").is_some());
    assert_eq!(gauge(&scrape, "slm_ocr_api_job_store_up"), Some(0.0));

    let () = server.del("slm-ocr:jobs:dead").await.unwrap();
    // As for a user of the job store that may not run this.
    let () = redis::cmd("ACL")
        .arg(&["SETUSER", "default", "-info"])
        .query_async(&mut server)
        .await
        .unwrap();

    let scrape = api.scrape().await;

    assert_queue(&scrape, [Some(1.0), Some(0.0), Some(1.0), Some(0.0)]);
    assert_eq!(
        gauge(&scrape, "slm_ocr_api_job_store_used_memory_bytes"),
        None
    );
    assert_eq!(
        gauge(&scrape, "slm_ocr_api_job_store_max_memory_bytes"),
        None
    );
    assert_eq!(gauge(&scrape, "slm_ocr_api_job_store_up"), Some(0.0));

    // As for a user of the job store that may not run this either.
    let () = redis::cmd("ACL")
        .arg(&["SETUSER", "default", "+info", "-xpending"])
        .query_async(&mut server)
        .await
        .unwrap();

    let scrape = api.scrape().await;

    assert_queue(&scrape, [Some(1.0), None, None, Some(0.0)]);
    assert!(gauge(&scrape, "slm_ocr_api_job_store_used_memory_bytes").is_some());
    assert_eq!(gauge(&scrape, "slm_ocr_api_job_store_up"), Some(0.0));
}

/// Scrape, and hold the answer to coming within 1.5 s with none of the job
/// store's gauges and `up` 0.
async fn assert_down(api: &Api) {
    let asked = Instant::now();
    let answer = get(api.metrics, "/metrics").await;
    let took = asked.elapsed();
    assert!(took < Duration::from_millis(1500), "{took:?}");
    assert_eq!(answer.status, 200);
    // Parsed after the time is taken, as the parser is a process of its own.
    let scrape = api.scrape().await;
    for name in QUEUE_GAUGES {
        assert_eq!(gauge(&scrape, name), None, "{name}");
    }
    assert_eq!(gauge(&scrape, "slm_ocr_api_job_store_up"), Some(0.0));
}

#[tokio::test]
async fn a_scrape_answers_in_time_without_a_job_store() {
    let Some(api) = api().await else {
        return;
    };
    api.accepted().await;

    // Frozen: its connections stay open, and nothing is answered.
    let paused = api.valkey.pause();
    assert_down(&api).await;
    // Once more, on whatever the first left in the pool.
    assert_down(&api).await;
    drop(paused);
    assert_eq!(
        gauge(&api.scrape().await, "slm_ocr_api_job_store_up"),
        Some(1.0)
    );

    api.valkey.stop();
    assert_down(&api).await;
    api.valkey.start_again().await;
    assert_eq!(
        gauge(&api.scrape().await, "slm_ocr_api_job_store_up"),
        Some(1.0)
    );
}

#[tokio::test]
async fn a_scrape_takes_no_connection_from_the_requests() {
    let Some(api) = api_with(&[("API_REDIS_POOL_SIZE", "1")]).await else {
        return;
    };
    // The one connection that requests have.
    let _held = api.store.connection().await.unwrap();

    let scrape = api.scrape().await;

    assert_eq!(gauge(&scrape, "slm_ocr_api_job_store_up"), Some(1.0));
}

#[tokio::test]
async fn a_scrape_that_waits_for_the_job_store_holds_up_no_request() {
    let Some(api) = api().await else {
        return;
    };
    let _paused = api.valkey.pause();
    let metrics = api.metrics;
    let scraping = tokio::spawn(async move { get(metrics, "/metrics").await });
    tokio::time::sleep(Duration::from_millis(100)).await;

    let asked = Instant::now();
    assert_eq!(get(api.address, "/healthz").await.status, 200);

    assert!(asked.elapsed() < Duration::from_millis(500));
    assert!(!scraping.is_finished(), "the scrape did not wait");
    assert_eq!(scraping.await.unwrap().status, 200);
}

#[tokio::test]
async fn why_a_scrape_could_not_read_the_job_store_is_logged_once_in_a_while() {
    let log = Captured::default();
    let _capture = log.capture();
    let Some(api) = api().await else {
        return;
    };
    let () = redis::cmd("ACL")
        .arg(&["SETUSER", "default", "-xpending"])
        .query_async(&mut api.valkey.connection().await)
        .await
        .unwrap();

    api.scrape().await;
    api.scrape().await;

    let warnings: Vec<_> = log
        .lines()
        .into_iter()
        .filter(|line| line["message"] == "the job store could not be read for the metrics")
        .collect();
    assert_eq!(warnings.len(), 1, "{}", log.text());
    assert_eq!(warnings[0]["level"], "WARN");
    // What an operator has to know: which permission is missing.
    let error = warnings[0]["error"].as_str().unwrap();
    assert!(
        error.contains("NoPerm") && error.contains("xpending"),
        "{error}"
    );
}
