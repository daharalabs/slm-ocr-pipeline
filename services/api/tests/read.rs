//! `GET /v1/jobs/{job_id}` and `.../result`, against a real Valkey, on records
//! written as `docs/job-store.md` describes them.

mod support;

use std::path::PathBuf;
use std::time::Duration;

use axum::body::{Body, to_bytes};
use axum::http::{Request, StatusCode, header};
use redis::AsyncCommands;
use serde_json::{Value, json};
use slm_ocr_api::checks::Checker;
use slm_ocr_api::metrics::Metrics;
use slm_ocr_api::store::{DocumentStore, JobId, JobStore, MAX_DOCUMENT_BYTES, RecordTime};
use support::contract::{assert_conforms, violations};
use support::{Captured, Monitor, Valkey, config};
use tower::ServiceExt;

const CREATED: &str = "2026-12-24T10:00:00.000Z";
const STARTED: &str = "2026-12-24T10:00:01.500Z";
const FINISHED: &str = "2026-12-24T10:00:09.007Z";

const JOB: &str = "/v1/jobs/{job_id}";
const RESULT: &str = "/v1/jobs/{job_id}/result";

/// What the API answered.
struct Answer {
    status: StatusCode,
    content_type: String,
    body: Vec<u8>,
}

impl Answer {
    fn json(&self) -> Value {
        serde_json::from_slice(&self.body).unwrap()
    }

    /// Hold the answer to what the contract says of `GET template`.
    #[track_caller]
    fn conforms(&self, template: &str) {
        assert_conforms(
            "get",
            template,
            self.status.as_u16(),
            &self.content_type,
            &self.body,
        );
    }
}

async fn get(store: &JobStore, path: &str) -> Answer {
    let request = Request::get(path).body(Body::empty()).unwrap();
    let config = config("redis://127.0.0.1:16379", &[]);
    let checker = Checker::new(&config);
    let response = slm_ocr_api::router(&config, store.clone(), checker, &Metrics::new())
        .oneshot(request)
        .await
        .unwrap();
    let status = response.status();
    let content_type = response
        .headers()
        .get(header::CONTENT_TYPE)
        .map_or_else(String::new, |value| value.to_str().unwrap().to_owned());
    let body = to_bytes(response.into_body(), usize::MAX)
        .await
        .unwrap()
        .to_vec();
    Answer {
        status,
        content_type,
        body,
    }
}

/// A server and the API's store on it.
async fn server() -> Option<(Valkey, JobStore)> {
    let valkey = Valkey::start().await?;
    let store = JobStore::new(&config(&valkey.url(), &[])).unwrap();
    Some((valkey, store))
}

/// Write `fields` as a new job's record.
async fn record(valkey: &Valkey, fields: &[(&str, &str)]) -> JobId {
    let job_id = JobId::random();
    let _: () = valkey
        .connection()
        .await
        .hset_multiple(format!("slm-ocr:job:{job_id}"), fields)
        .await
        .unwrap();
    job_id
}

#[tokio::test]
async fn the_status_of_a_job_in_each_state_has_the_members_that_apply() {
    let Some((valkey, store)) = server().await else {
        return;
    };
    let queued = [("status", "queued"), ("created_at", CREATED)];
    let running = [
        ("status", "running"),
        ("created_at", CREATED),
        ("started_at", STARTED),
    ];
    let succeeded = [
        ("status", "succeeded"),
        ("created_at", CREATED),
        ("started_at", STARTED),
        ("finished_at", FINISHED),
    ];
    let partial = [
        ("status", "partial"),
        ("created_at", CREATED),
        ("started_at", STARTED),
        ("finished_at", FINISHED),
    ];
    let failed = [
        ("status", "failed"),
        ("created_at", CREATED),
        ("started_at", STARTED),
        ("finished_at", FINISHED),
        ("error_code", "processing_failed"),
        ("error_message", "no page could be read"),
    ];
    // A job can fail before it ever runs.
    let failed_queued = [
        ("status", "failed"),
        ("created_at", CREATED),
        ("finished_at", FINISHED),
        ("error_code", "processing_failed"),
        ("error_message", "the document expired"),
    ];
    let error = |message: &str| json!({"code": "processing_failed", "message": message});

    for (fields, expected) in [
        (
            &queued[..],
            json!({"status": "queued", "created_at": CREATED}),
        ),
        (
            &running[..],
            json!({"status": "running", "created_at": CREATED, "started_at": STARTED}),
        ),
        (
            &succeeded[..],
            json!({
                "status": "succeeded", "created_at": CREATED,
                "started_at": STARTED, "finished_at": FINISHED,
            }),
        ),
        (
            &partial[..],
            json!({
                "status": "partial", "created_at": CREATED,
                "started_at": STARTED, "finished_at": FINISHED,
            }),
        ),
        (
            &failed[..],
            json!({
                "status": "failed", "created_at": CREATED, "started_at": STARTED,
                "finished_at": FINISHED, "error": error("no page could be read"),
            }),
        ),
        (
            &failed_queued[..],
            json!({
                "status": "failed", "created_at": CREATED,
                "finished_at": FINISHED, "error": error("the document expired"),
            }),
        ),
    ] {
        let job_id = record(&valkey, fields).await;
        let mut expected = expected;
        expected["job_id"] = json!(job_id.as_str());

        let answer = get(&store, &format!("/v1/jobs/{job_id}")).await;

        assert_eq!(answer.status, StatusCode::OK);
        assert_eq!(answer.content_type, "application/json");
        assert_eq!(answer.json(), expected);
        answer.conforms(JOB);
    }
}

/// Panic unless `answer` is the Problem Details `status` with `code`, as the
/// contract has it for `GET template`.
#[track_caller]
fn assert_problem(answer: &Answer, template: &str, status: StatusCode, code: &str) {
    assert_eq!(answer.status, status);
    assert_eq!(answer.content_type, "application/problem+json");
    assert_eq!(answer.json()["code"], code, "{}", answer.json());
    answer.conforms(template);
}

/// Let the key be gone, as one whose expiry has passed is.
async fn expire(valkey: &Valkey, key: &str) {
    let mut server = valkey.connection().await;
    let set: bool = server.pexpire(key, 1).await.unwrap();
    assert!(set, "{key} was not there");
    tokio::time::sleep(Duration::from_millis(20)).await;
    let exists: bool = server.exists(key).await.unwrap();
    assert!(!exists, "{key} did not expire");
}

/// The check these tests rely on, shown to refuse what the contract does not
/// allow.
#[test]
fn the_contract_check_refuses_what_the_contract_does_not_allow() {
    let breaks = |template: &str, body: &Value| {
        !violations(
            "get",
            template,
            200,
            "application/json",
            body.to_string().as_bytes(),
        )
        .is_empty()
    };
    let queued = json!({"job_id": "a", "status": "queued", "created_at": CREATED});
    assert!(!breaks(JOB, &queued));
    for (member, value) in [
        ("started_at", json!(STARTED)),
        ("error", Value::Null),
        ("extra", json!(1)),
        ("created_at", json!("2026-13-45T99:00:00Z")),
        ("created_at", json!("2026-12-24T10:00:00+00:00")),
    ] {
        let mut wrong = queued.clone();
        wrong[member] = value;
        assert!(breaks(JOB, &wrong), "{wrong} passed");
    }
    // The result has a schema of its own, in another file.
    assert!(breaks(RESULT, &json!({"pages": []})));
}

#[tokio::test]
async fn an_unknown_or_expired_job_is_not_found() {
    let Some((valkey, store)) = server().await else {
        return;
    };
    let expired = record(&valkey, &[("status", "queued"), ("created_at", CREATED)]).await;
    expire(&valkey, &format!("slm-ocr:job:{expired}")).await;

    for job_id in [JobId::random(), expired] {
        let answer = get(&store, &format!("/v1/jobs/{job_id}")).await;

        assert_problem(&answer, JOB, StatusCode::NOT_FOUND, "job_not_found");
    }
}

#[tokio::test]
async fn an_id_outside_the_pattern_is_not_found_without_asking_the_job_store() {
    // Nothing listens here, so a call to the store would be answered 503.
    let url = format!("redis://127.0.0.1:{}", support::free_port());
    let store = JobStore::new(&config(&url, &[])).unwrap();

    // A dot, a space, a colon, a slash and bytes that are not UTF-8.
    for id in ["a.b", "a%20b", "a%3Ab", "a%2Fb", "%FF"] {
        let status = get(&store, &format!("/v1/jobs/{id}")).await;
        let result = get(&store, &format!("/v1/jobs/{id}/result")).await;

        assert_problem(&status, JOB, StatusCode::NOT_FOUND, "job_not_found");
        assert_problem(&result, RESULT, StatusCode::NOT_FOUND, "job_not_found");
    }
}

/// A finished job's record with `status`, and `result` as its result.
async fn finished(valkey: &Valkey, status: &str, result: &[u8]) -> JobId {
    let job_id = record(
        valkey,
        &[
            ("status", status),
            ("created_at", CREATED),
            ("started_at", STARTED),
            ("finished_at", FINISHED),
        ],
    )
    .await;
    let _: () = valkey
        .connection()
        .await
        .set(format!("slm-ocr:job:{job_id}:result"), result)
        .await
        .unwrap();
    job_id
}

/// The bytes of a result of the contract's examples.
fn example_result(name: &str) -> Vec<u8> {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../contracts/examples/valid")
        .join(name);
    std::fs::read(path).unwrap()
}

#[tokio::test]
async fn the_result_of_a_succeeded_or_partial_job_is_the_stored_bytes() {
    let Some((valkey, store)) = server().await else {
        return;
    };
    for (status, example) in [
        ("succeeded", "two-stage-pdf.json"),
        ("partial", "partial-with-failed-elements.json"),
    ] {
        // Indented, with a final newline: writing the JSON again would differ.
        let stored = example_result(example);
        let job_id = finished(&valkey, status, &stored).await;

        let answer = get(&store, &format!("/v1/jobs/{job_id}/result")).await;

        assert_eq!(answer.status, StatusCode::OK);
        assert_eq!(answer.content_type, "application/json");
        assert!(answer.body == stored, "the bytes of {example} changed");
        answer.conforms(RESULT);
    }
}

#[tokio::test]
async fn a_job_without_a_result_is_a_conflict() {
    let Some((valkey, store)) = server().await else {
        return;
    };
    let queued = [("status", "queued"), ("created_at", CREATED)];
    let running = [
        ("status", "running"),
        ("created_at", CREATED),
        ("started_at", STARTED),
    ];
    let failed = [
        ("status", "failed"),
        ("created_at", CREATED),
        ("finished_at", FINISHED),
        ("error_code", "processing_failed"),
        ("error_message", "the document expired"),
    ];
    for (fields, code) in [
        (&queued[..], "job_not_finished"),
        (&running[..], "job_not_finished"),
        (&failed[..], "job_failed"),
    ] {
        let job_id = record(&valkey, fields).await;

        let answer = get(&store, &format!("/v1/jobs/{job_id}/result")).await;

        assert_problem(&answer, RESULT, StatusCode::CONFLICT, code);
    }
}

#[tokio::test]
async fn the_result_of_a_job_that_is_gone_is_not_found() {
    let Some((valkey, store)) = server().await else {
        return;
    };
    let stored = example_result("two-stage-pdf.json");
    let expired_job = finished(&valkey, "succeeded", &stored).await;
    expire(&valkey, &format!("slm-ocr:job:{expired_job}")).await;
    // The record outlives the result.
    let expired_result = finished(&valkey, "succeeded", &stored).await;
    expire(&valkey, &format!("slm-ocr:job:{expired_result}:result")).await;

    for job_id in [JobId::random(), expired_job] {
        let answer = get(&store, &format!("/v1/jobs/{job_id}/result")).await;

        assert_problem(&answer, RESULT, StatusCode::NOT_FOUND, "job_not_found");
    }
    // A finished job that has lost its result is also worth a warning.
    let (answer, line) = get_logged(&store, &format!("/v1/jobs/{expired_result}/result")).await;

    assert_problem(&answer, RESULT, StatusCode::NOT_FOUND, "job_not_found");
    assert_eq!(line["level"], "WARN", "{line}");
    assert_eq!(line["job_id"], expired_result.as_str(), "{line}");
}

#[tokio::test]
async fn with_the_job_store_stopped_both_reads_are_unavailable() {
    let Some((valkey, store)) = server().await else {
        return;
    };
    let job_id = finished(&valkey, "succeeded", &example_result("two-stage-pdf.json")).await;
    let status = format!("/v1/jobs/{job_id}");
    let result = format!("/v1/jobs/{job_id}/result");
    assert_eq!(get(&store, &status).await.status, StatusCode::OK);

    valkey.stop();

    for (path, template) in [(status, JOB), (result, RESULT)] {
        let answer = get(&store, &path).await;

        assert_problem(
            &answer,
            template,
            StatusCode::SERVICE_UNAVAILABLE,
            "service_unavailable",
        );
    }
}

/// The answer to `GET path`, and the one line it logged.
async fn get_logged(store: &JobStore, path: &str) -> (Answer, Value) {
    let captured = Captured::default();
    let logs = captured.capture();

    let answer = get(store, path).await;

    drop(logs);
    let mut lines = captured.lines();
    assert_eq!(lines.len(), 1, "{}", captured.text());
    (answer, lines.remove(0))
}

/// The log line of `GET path`, which answers 500 `internal_error`.
async fn internal_error(store: &JobStore, path: &str, template: &str) -> Value {
    let (answer, line) = get_logged(store, path).await;

    assert_problem(
        &answer,
        template,
        StatusCode::INTERNAL_SERVER_ERROR,
        "internal_error",
    );
    line
}

#[tokio::test]
async fn a_corrupt_record_is_an_internal_error_logged_with_the_job_id() {
    let Some((valkey, store)) = server().await else {
        return;
    };
    let lost = record(&valkey, &[("status", "lost"), ("created_at", CREATED)]).await;
    let not_a_hash = JobId::random();
    let _: () = valkey
        .connection()
        .await
        .set(format!("slm-ocr:job:{not_a_hash}"), "queued")
        .await
        .unwrap();

    for job_id in [lost, not_a_hash] {
        for (path, template) in [
            (format!("/v1/jobs/{job_id}"), JOB),
            (format!("/v1/jobs/{job_id}/result"), RESULT),
        ] {
            let line = internal_error(&store, &path, template).await;

            assert_eq!(line["level"], "ERROR", "{line}");
            assert_eq!(line["job_id"], job_id.as_str(), "{line}");
            assert_eq!(line["message"], "the job record cannot be read", "{line}");
        }
    }
}

#[tokio::test]
async fn a_result_that_is_not_a_string_is_an_internal_error() {
    let Some((valkey, store)) = server().await else {
        return;
    };
    let job_id = record(
        &valkey,
        &[
            ("status", "succeeded"),
            ("created_at", CREATED),
            ("started_at", STARTED),
            ("finished_at", FINISHED),
        ],
    )
    .await;
    let _: () = valkey
        .connection()
        .await
        .lpush(format!("slm-ocr:job:{job_id}:result"), "not a result")
        .await
        .unwrap();

    let line = internal_error(&store, &format!("/v1/jobs/{job_id}/result"), RESULT).await;

    assert_eq!(line["level"], "ERROR", "{line}");
    assert_eq!(line["job_id"], job_id.as_str(), "{line}");
    // The record is fine: the line must send its reader to the result.
    assert_eq!(line["message"], "the job's result cannot be read", "{line}");
    assert_eq!(
        line["error"],
        format!("the result of job {job_id} cannot be read: the result key does not hold a string"),
        "{line}"
    );
}

/// Polling moves no result either, and only a finished job has one to move.
#[tokio::test]
async fn a_status_read_of_a_finished_job_never_reads_its_result() {
    let Some((valkey, store)) = server().await else {
        return;
    };
    let stored = example_result("two-stage-pdf.json");
    let mut jobs = Vec::new();
    for status in ["succeeded", "partial"] {
        jobs.push((status, finished(&valkey, status, &stored).await));
    }
    let mut monitor = Monitor::start(&valkey);

    for (status, job_id) in &jobs {
        let answer = get(&store, &format!("/v1/jobs/{job_id}")).await;
        assert_eq!(answer.json()["status"], *status);
    }

    let () = redis::cmd("ECHO")
        .arg("polled")
        .query_async(&mut valkey.connection().await)
        .await
        .unwrap();
    let seen = monitor.lines_until("\"polled\"");
    for (_, job_id) in &jobs {
        // The monitor saw the poll, so it would have seen a read of the result.
        let read = format!("\"HGETALL\" \"slm-ocr:job:{job_id}\"");
        assert!(seen.iter().any(|line| line.ends_with(&read)), "{seen:#?}");
        let result = format!("slm-ocr:job:{job_id}:result");
        assert!(
            !seen.iter().any(|line| line.contains(&result)),
            "{result} was named: {seen:#?}"
        );
    }
}

/// The server's `total_net_output_bytes`: all it has sent to every client.
async fn bytes_sent(server: &mut redis::aio::MultiplexedConnection) -> u64 {
    let info: redis::InfoDict = redis::cmd("INFO")
        .arg("stats")
        .query_async(server)
        .await
        .unwrap();
    info.get("total_net_output_bytes").unwrap()
}

/// The milestone's second exit evidence: `cargo test -p slm-ocr-api --test read
/// ten_mib -- --nocapture` prints what the server saw and sent.
#[tokio::test]
async fn twenty_status_reads_of_a_job_with_a_ten_mib_document_never_touch_it() {
    let Some((valkey, store)) = server().await else {
        return;
    };
    let job_id = JobId::random();
    store
        .documents()
        .put(
            &job_id,
            &vec![b'x'; MAX_DOCUMENT_BYTES],
            Duration::from_mins(10),
        )
        .await
        .unwrap();
    store.enqueue(&job_id, RecordTime::now()).await.unwrap();
    let mut server = valkey.connection().await;
    let mut monitor = Monitor::start(&valkey);
    let before = bytes_sent(&mut server).await;

    for _ in 0..20 {
        let answer = get(&store, &format!("/v1/jobs/{job_id}")).await;
        assert_eq!(answer.status, StatusCode::OK);
        assert_eq!(answer.json()["status"], "queued");
    }

    // Everything sent in between, the lines to the monitor included.
    let sent = bytes_sent(&mut server).await - before;
    let () = redis::cmd("ECHO")
        .arg("polled")
        .query_async(&mut server)
        .await
        .unwrap();
    let seen = monitor.lines_until("\"polled\"");
    println!("MONITOR saw {} commands:", seen.len());
    for line in &seen {
        println!("  {line}");
    }
    println!("total_net_output_bytes grew by {sent}");

    let read = format!("\"HGETALL\" \"slm-ocr:job:{job_id}\"");
    let reads = seen.iter().filter(|line| line.ends_with(&read)).count();
    assert_eq!(reads, 20, "{seen:#?}");
    for key in [":document", ":result"] {
        let key = format!("slm-ocr:job:{job_id}{key}");
        assert!(
            !seen.iter().any(|line| line.contains(&key)),
            "{key} was named: {seen:#?}"
        );
    }
    assert!(sent < 20_000, "the server sent {sent} bytes");
}
