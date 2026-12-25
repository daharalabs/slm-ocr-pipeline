//! `POST /v1/jobs`, over HTTP, against a real Valkey and the project's checker.

mod support;

use std::convert::Infallible;
use std::net::SocketAddr;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use axum::Router;
use axum::body::{Body, Bytes};
use axum::http::{Request, header};
use futures_util::stream;
use redis::AsyncCommands;
use slm_ocr_api::checks::Checker;
use slm_ocr_api::health;
use slm_ocr_api::metrics::Metrics;
use slm_ocr_api::store::JobStore;
use support::contract::assert_conforms;
use support::documents::{
    BODY_ALLOWANCE, DOCUMENT_LIMIT, MULTIPART, Part, disposed, document, field, file, fixture,
    multipart, pdf_of_pages, png_of_size,
};
use support::http::{Answer, get, post, post_chunked, post_head};
use support::{Captured, Valkey, config, free_port, make_large_documents, real_checker, scratch};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::oneshot;
use tower::ServiceExt;
use url::Url;

const JOBS: &str = "/v1/jobs";

/// The API's router, and the store it writes to.
fn router(url: &str, vars: &[(&str, &str)]) -> (Router, JobStore) {
    let config = config(url, vars);
    let store = JobStore::new(&config).unwrap();
    let checker = Checker::new(&config);
    let router = slm_ocr_api::router(&config, store.clone(), checker, &Metrics::new());
    (router, store)
}

async fn listen(router: Router) -> SocketAddr {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
    address
}

/// The API, served on a port of its own.
async fn serve(url: &str, vars: &[(&str, &str)]) -> (SocketAddr, JobStore) {
    let (router, store) = router(url, vars);
    (listen(router).await, store)
}

/// The API on a server of its own, with the workers' group there.
struct Api {
    valkey: Valkey,
    address: SocketAddr,
    store: JobStore,
}

/// `None` without Docker or without the checker, so the test returns early.
async fn api() -> Option<Api> {
    api_with(&[]).await
}

async fn api_with(vars: &[(&str, &str)]) -> Option<Api> {
    real_checker()?;
    let valkey = Valkey::start().await?;
    let (address, store) = serve(&valkey.url(), vars).await;
    health::check(&store).await.unwrap();
    Some(Api {
        valkey,
        address,
        store,
    })
}

impl Api {
    async fn submit(&self, parts: &[Part]) -> Answer {
        post(self.address, JOBS, MULTIPART, &multipart(parts)).await
    }

    async fn keys(&self) -> Vec<String> {
        let mut keys: Vec<String> = self.valkey.connection().await.keys("*").await.unwrap();
        keys.sort();
        keys
    }

    /// The job ID of each entry of the job stream.
    async fn entries(&self) -> Vec<String> {
        let reply: redis::streams::StreamRangeReply = self
            .valkey
            .connection()
            .await
            .xrange_all("slm-ocr:jobs")
            .await
            .unwrap();
        reply
            .ids
            .iter()
            .map(|entry| entry.get("job_id").unwrap())
            .collect()
    }

    /// Empty the server, as before the first submission.
    async fn clear(&self) {
        let () = redis::cmd("FLUSHALL")
            .query_async(&mut self.valkey.connection().await)
            .await
            .unwrap();
        health::check(&self.store).await.unwrap();
    }

    /// Hold `answer` to a refusal with `status` and `code`, and the store to
    /// holding nothing but the stream, empty.
    #[track_caller]
    fn assert_refused<'a>(
        &'a self,
        answer: &'a Answer,
        status: u16,
        code: &'a str,
    ) -> impl Future<Output = ()> + 'a {
        assert_problem(answer, status, code);
        async {
            assert_eq!(self.keys().await, ["slm-ocr:jobs"]);
            assert_eq!(self.entries().await, [""; 0]);
        }
    }

    /// Hold `answer` to an accepted submission of `document`, and the store to
    /// holding its job and nothing else. The job's ID.
    async fn assert_accepted(&self, answer: &Answer, document: &[u8]) -> String {
        assert_eq!(
            answer.status,
            202,
            "{}",
            String::from_utf8_lossy(&answer.body)
        );
        assert_conforms("post", JOBS, 202, answer.content_type(), &answer.body);
        let body = answer.json();
        let job_id = body["job_id"].as_str().unwrap().to_owned();
        assert_eq!(body["status"], "queued");
        assert_eq!(answer.header("location"), Some(&*format!("jobs/{job_id}")));

        let record = format!("slm-ocr:job:{job_id}");
        let stored = format!("{record}:document");
        assert_eq!(self.keys().await, [&record, &stored, "slm-ocr:jobs"]);
        assert_eq!(self.entries().await, std::slice::from_ref(&job_id));
        let mut server = self.valkey.connection().await;
        let length: usize = server.strlen(&stored).await.unwrap();
        assert_eq!(length, document.len());
        let status: String = server.hget(&record, "status").await.unwrap();
        assert_eq!(status, "queued");
        for key in [&record, &stored] {
            let ttl: i64 = server.ttl(key).await.unwrap();
            assert!((86_000..=86_400).contains(&ttl), "{key}: {ttl}");
        }
        job_id
    }
}

/// Panic unless `answer` is the contract's Problem Details `status` with `code`.
#[track_caller]
fn assert_problem(answer: &Answer, status: u16, code: &str) {
    let body = String::from_utf8_lossy(&answer.body);
    assert_eq!(answer.status, status, "{body}");
    assert_conforms("post", JOBS, status, answer.content_type(), &answer.body);
    assert_eq!(answer.json()["code"], code, "{body}");
}

#[tokio::test]
async fn a_document_of_an_accepted_type_gets_a_queued_job() {
    let Some(api) = api().await else {
        return;
    };
    for name in ["one-page.pdf", "image.png", "image.jpg", "png-named.pdf"] {
        api.clear().await;
        let bytes = fixture(name);

        let answer = api.submit(&[document(bytes.clone())]).await;

        api.assert_accepted(&answer, &bytes).await;
    }
}

#[tokio::test]
async fn the_type_is_judged_by_content_not_by_name_or_media_type() {
    let Some(api) = api().await else {
        return;
    };
    for (name, filename, media_type) in [
        ("one-page.pdf", "notes.txt", "text/plain"),
        ("image.png", "scan.pdf", "application/pdf"),
        ("image.jpg", "no-extension", "application/octet-stream"),
        ("image.jpg", "", "image/png"),
        // A tab, the one control character a header may hold, and UTF-8.
        ("image.png", "scan\t\u{e9}.png", "image/png"),
        // Encrypted with an owner password only, which opens without one.
        ("encrypted-owner-only.pdf", "locked.pdf", "application/pdf"),
    ] {
        api.clear().await;
        let bytes = fixture(name);

        let part = document(bytes.clone()).declared(filename, media_type);
        let answer = api.submit(&[part]).await;

        api.assert_accepted(&answer, &bytes).await;
    }
}

/// A file part is one with a `filename` parameter, its name in any case
/// (RFC 9110, section 5.6.6). A quoted string may hold any byte from 0x80 up
/// (section 5.6.4), so the file name need not be UTF-8: one in Latin-1 makes a
/// file part like any other.
#[tokio::test]
async fn a_part_with_a_filename_parameter_is_a_file() {
    let Some(api) = api().await else {
        return;
    };
    let bytes = fixture("image.png");
    for parameters in [
        // `é` in Latin-1.
        &b"; filename=\"scan\xe9.png\""[..],
        b"; filename=\"\x80\xff\"",
        // Behind a quoted quote and a `;` of the name's own.
        b"; filename=\"a \\\"scan\\\"; \xe9.png\"",
        // With a `=` of its own.
        b"; filename=\"a=b\xe9.png\"",
        // Unquoted, as some older clients send it.
        b"; filename=scan\xe9.png",
        b"; note=\"\xe9\" ; filename = \"scan.png\"",
        // Ending in an escaped backslash, which leaves the last quote to close
        // the string.
        b"; filename=\"dir\\\\\"",
        b"; filename=\"dir\xe9\\\\\"",
        // After the extended form of the same parameter.
        b"; filename*=UTF-8''scan.png; filename=\"scan.png\"",
        b"; filename*=UTF-8''scan.png; filename=\"scan\xe9.png\"",
        b"; FileName=\"scan.png\"",
        // With a space before the next parameter.
        b"; filename=\"scan.png\" ; note=x",
    ] {
        api.clear().await;
        let part = field("document", bytes.clone()).with_parameters(parameters);

        let answer = api.submit(&[part]).await;

        api.assert_accepted(&answer, &bytes).await;
    }
}

#[tokio::test]
async fn other_fields_are_ignored() {
    let Some(api) = api().await else {
        return;
    };
    let bytes = fixture("image.png");
    for others in [
        vec![field("comment", "ignored")],
        vec![file("attachment", fixture("text-named.pdf"), "other.txt")],
        // Larger than the 1 MiB that some multipart parsers allow a field.
        vec![field("padding", vec![b'x'; 2 * 1024 * 1024])],
    ] {
        api.clear().await;
        let mut parts = others;
        parts.push(document(bytes.clone()));

        let answer = api.submit(&parts).await;

        api.assert_accepted(&answer, &bytes).await;
    }
}

#[tokio::test]
async fn a_document_of_10_mib_in_a_body_of_up_to_10_mib_and_64_kib_is_accepted() {
    let Some(api) = api().await else {
        return;
    };
    let bytes = png_of_size(DOCUMENT_LIMIT);

    let answer = api.submit(&[document(bytes.clone())]).await;

    api.assert_accepted(&answer, &bytes).await;

    api.clear().await;
    let without_padding = multipart(&[field("padding", ""), document(bytes.clone())]);
    let padding = field(
        "padding",
        vec![b'x'; BODY_ALLOWANCE - without_padding.len()],
    );
    let body = multipart(&[padding, document(bytes.clone())]);
    assert_eq!(body.len(), 10_551_296);

    let answer = post(api.address, JOBS, MULTIPART, &body).await;

    api.assert_accepted(&answer, &bytes).await;
}

#[tokio::test]
async fn a_document_over_10_mib_is_too_large() {
    let Some(api) = api().await else {
        return;
    };
    for bytes in [
        png_of_size(DOCUMENT_LIMIT + 1),
        // The size is judged before the type.
        vec![0; DOCUMENT_LIMIT + 1],
        // Over the body's allowance, so refused whatever it holds. The client
        // sends all of it and then reads the answer.
        png_of_size(DOCUMENT_LIMIT + 1024 * 1024),
        vec![0; 64 * 1024 * 1024],
    ] {
        let answer = api.submit(&[document(bytes)]).await;

        api.assert_refused(&answer, 413, "document_too_large").await;
    }
}

#[tokio::test]
async fn a_body_over_the_allowance_is_too_large_whatever_it_holds() {
    let Some(api) = api().await else {
        return;
    };
    let large = vec![b'x'; BODY_ALLOWANCE + 1];
    let pdf = fixture("one-page.pdf");
    let mut epilogue = multipart(&[document(pdf.clone())]);
    epilogue.extend_from_slice(&large);
    for body in [
        // Two documents, no document, and one that ends before the rest.
        multipart(&[document(pdf.clone()), document(large.clone())]),
        multipart(&[field("padding", large.clone())]),
        epilogue,
        // Not multipart from its first byte.
        large.clone(),
    ] {
        let answer = post(api.address, JOBS, MULTIPART, &body).await;

        api.assert_refused(&answer, 413, "document_too_large").await;

        // The same without its length announced.
        let answer = post_chunked(api.address, JOBS, MULTIPART, &body).await;

        api.assert_refused(&answer, 413, "document_too_large").await;
    }
}

#[tokio::test]
async fn a_document_of_no_accepted_type_is_unsupported() {
    let Some(api) = api().await else {
        return;
    };
    for bytes in [
        fixture("text-named.pdf"),
        fixture("bytes-before-signature.pdf"),
        Vec::new(),
        // A signature is matched whole, not by its first bytes.
        b"%PDF 1.7\n".to_vec(),
        b"\x89PNG\n\n".to_vec(),
    ] {
        let part = document(bytes).declared("document.pdf", "application/pdf");

        let answer = api.submit(&[part]).await;

        api.assert_refused(&answer, 415, "unsupported_document_type")
            .await;
    }
}

#[tokio::test]
async fn a_document_that_cannot_be_opened_is_unreadable() {
    let Some(api) = api().await else {
        return;
    };
    for name in [
        "truncated.png",
        "truncated.jpg",
        "no-structure.pdf",
        "encrypted.pdf",
    ] {
        let answer = api.submit(&[document(fixture(name))]).await;

        api.assert_refused(&answer, 422, "unreadable_document")
            .await;
    }
}

#[tokio::test]
async fn an_image_at_the_pixel_limit_is_accepted_and_one_pixel_over_is_not() {
    let Some(api) = api().await else {
        return;
    };
    let directory = scratch();
    // 89,478,485 pixels and one more, in files of a few hundred kilobytes.
    let names = ["rgb-at-limit.png", "rgb-1026x87211.png"];
    make_large_documents(&real_checker().unwrap(), &directory, &names);
    let [at, over] = names.map(|name| std::fs::read(directory.join(name)).unwrap());

    let answer = api.submit(&[document(at.clone())]).await;
    api.assert_accepted(&answer, &at).await;

    api.clear().await;
    let answer = api.submit(&[document(over)]).await;
    api.assert_refused(&answer, 422, "unreadable_document")
        .await;
}

#[tokio::test]
async fn a_pdf_over_the_page_limit_has_too_many_pages() {
    let Some(api) = api().await else {
        return;
    };
    let most = pdf_of_pages(500);

    let answer = api.submit(&[document(most.clone())]).await;
    api.assert_accepted(&answer, &most).await;

    api.clear().await;
    let answer = api.submit(&[document(pdf_of_pages(501))]).await;
    api.assert_refused(&answer, 422, "too_many_pages").await;
}

#[tokio::test]
async fn a_request_without_a_document_file_part_is_missing_a_document() {
    let Some(api) = api().await else {
        return;
    };
    let pdf = fixture("one-page.pdf");
    let whole = multipart(&[document(pdf.clone())]);
    for (body, content_type) in [
        (multipart(&[]), MULTIPART),
        (multipart(&[file("file", pdf.clone(), "a.pdf")]), MULTIPART),
        // A field, not a file.
        (multipart(&[field("document", pdf.clone())]), MULTIPART),
        (pdf.clone(), "application/pdf"),
        (Vec::new(), "application/json"),
        (b"not multipart at all".to_vec(), MULTIPART),
        (whole.clone(), "multipart/form-data"),
        // Cut before its closing boundary.
        (whole[..whole.len() - 10].to_vec(), MULTIPART),
        // Over the multipart extractor's own default of 2 MB.
        (vec![b'x'; 3 * 1024 * 1024], "application/octet-stream"),
    ] {
        let answer = post(api.address, JOBS, content_type, &body).await;

        api.assert_refused(&answer, 400, "missing_document").await;
    }
}

#[tokio::test]
async fn a_part_without_a_filename_parameter_is_a_field() {
    let Some(api) = api().await else {
        return;
    };
    for parameters in [
        &b"; note=\"\xe9\""[..],
        // Inside a quoted value, so no parameter of its own.
        b"; note=\"x filename=y\"",
        b"; note=\"; filename=\xe9\"",
        // The same, after an escaped quote, which does not end the value.
        b"; note=\"\\\"; filename=\xe9\"",
        // Another parameter, which RFC 7578 (section 4.2) rules out here.
        b"; filename*=UTF-8''scan.png",
        b"; filename*=\"\xe9\"",
        // No value, and values whose quoted string does not end.
        b"; filename; note=\xe9",
        b"; filename=\"scan\xe9.png",
        b"; filename= \"scan.png",
    ] {
        let part = field("document", fixture("one-page.pdf")).with_parameters(parameters);

        let answer = api.submit(&[part]).await;

        api.assert_refused(&answer, 400, "missing_document").await;
    }
}

/// Which part is `document` is for its `name` parameter to say, and for no
/// text that another parameter's value holds.
#[tokio::test]
async fn a_name_inside_another_parameter_s_value_names_no_part() {
    let Some(api) = api().await else {
        return;
    };
    let pdf = fixture("one-page.pdf");
    let other = disposed(
        b"; note=\"x name=document y\"; name=\"other\"; filename=\"a.pdf\"",
        pdf.clone(),
    );

    let answer = api.submit(std::slice::from_ref(&other)).await;
    api.assert_refused(&answer, 400, "missing_document").await;

    // Nor does it count as a second document.
    let answer = api.submit(&[other, document(pdf.clone())]).await;
    api.assert_accepted(&answer, &pdf).await;
}

/// The part's `name` parameter is found whatever comes before it, and its own
/// name is matched in any case (RFC 9110, section 5.6.6).
#[tokio::test]
async fn the_name_parameter_is_found_in_any_case_and_any_place() {
    let Some(api) = api().await else {
        return;
    };
    let bytes = fixture("image.png");
    for parameters in [
        &b"; filename=\"x name=y\"; name=\"document\""[..],
        b"; Name=\"document\"; filename=\"a.png\"",
        // Without quotes.
        b"; NAME=document; filename=a.png",
        // A quoted pair stands for its second byte (RFC 9110, section 5.6.4).
        b"; name=\"docu\\ment\"; filename=\"a.png\"",
        // Sent twice, which RFC 7578 does not provide for: the last one counts,
        // as for the in-memory implementation.
        b"; name=\"other\"; name=\"document\"; filename=\"a.png\"",
    ] {
        api.clear().await;
        let part = disposed(parameters, bytes.clone());

        let answer = api.submit(&[part]).await;

        api.assert_accepted(&answer, &bytes).await;
    }
}

#[tokio::test]
async fn a_part_whose_name_parameter_says_something_else_is_not_the_document() {
    let Some(api) = api().await else {
        return;
    };
    for parameters in [
        // The value is matched in its own case.
        &b"; name=\"Document\""[..],
        b"; name=\"document\"; name=\"other\"",
        // Another parameter, which RFC 7578 (section 4.2) rules out here.
        b"; name*=UTF-8''document",
        // Quoted strings that do not end where the value does, the second
        // because its last quote is escaped.
        b"; name=\"document",
        b"; name=\"document\\\"",
        b"; name=\"document\" x",
        b"; name=\"docu\"ment\"",
        // The last name counts even when it cannot be read.
        b"; name=\"document\"; name=\"other",
        // `name*` is another parameter, whatever its value.
        b"; name*=document",
    ] {
        let part =
            disposed(b"; filename=\"a.pdf\"", fixture("one-page.pdf")).with_parameters(parameters);

        let answer = api.submit(&[part]).await;

        api.assert_refused(&answer, 400, "missing_document").await;
    }
}

#[tokio::test]
async fn a_file_name_that_is_not_utf_8_is_neither_logged_nor_echoed() {
    let Some(api) = api().await else {
        return;
    };
    let name = &b"; filename=\"private-\xe9-ledger\""[..];
    // One that gets a job, and one that is refused with a logged reason.
    for (document, status) in [("one-page.pdf", 202), ("text-named.pdf", 415)] {
        api.clear().await;
        let captured = Captured::default();
        let logs = captured.capture();
        let part = field("document", fixture(document)).with_parameters(name);

        let answer = api.submit(&[part]).await;

        drop(logs);
        assert_eq!(answer.status, status);
        assert_ne!(captured.text(), "");
        let body = String::from_utf8_lossy(&answer.body);
        let said = format!("{}{body}{:?}", captured.text(), answer.headers);
        for part in ["private", "ledger"] {
            assert!(!said.contains(part), "{said}");
        }
    }
}

/// The contract lets a target answer 400 `missing_document` to a request with a
/// part header that HTTP does not allow, and the API's multipart parser reads
/// none that holds a control character other than the tab, whichever part it is
/// of.
#[tokio::test]
async fn a_control_character_in_a_part_header_is_refused_as_the_contract_permits() {
    let Some(api) = api().await else {
        return;
    };
    let pdf = fixture("one-page.pdf");
    let named = |filename| document(pdf.clone()).declared(filename, "application/pdf");
    for parts in [
        vec![field("a\u{13}b", "null"), document(pdf.clone())],
        vec![named("scan\u{13}.pdf")],
        vec![named("scan\u{1b}.pdf")],
        vec![named("scan\u{7f}.pdf")],
    ] {
        let answer = api.submit(&parts).await;

        api.assert_refused(&answer, 400, "missing_document").await;
    }
}

/// The contract lets a target refuse a part with more headers than it accepts.
/// The API's multipart parser reads 32, as `docs/api.md` says.
#[tokio::test]
async fn a_part_with_more_than_32_headers_is_refused_as_the_contract_permits() {
    let Some(api) = api().await else {
        return;
    };
    let bytes = fixture("one-page.pdf");
    // `Content-Disposition`, `Content-Type` and `more` others, written in after
    // the first.
    let with = |more: usize| {
        let others = "\r\nX-Other: 1".repeat(more);
        document(bytes.clone()).with_parameters(others.as_bytes())
    };

    let answer = api.submit(&[with(31)]).await;
    api.assert_refused(&answer, 400, "missing_document").await;

    let answer = api.submit(&[with(30)]).await;
    api.assert_accepted(&answer, &bytes).await;
}

#[tokio::test]
async fn more_than_one_part_named_document_is_refused() {
    let Some(api) = api().await else {
        return;
    };
    let pdf = fixture("one-page.pdf");
    for parts in [
        [document(pdf.clone()), document(pdf.clone())],
        [document(pdf.clone()), field("document", "a plain field")],
        [field("document", "a plain field"), document(pdf.clone())],
        [field("document", "one"), field("document", "two")],
        // The number of documents is judged before what they are.
        [document("text"), document("text")],
        // And before their size.
        [
            document(png_of_size(DOCUMENT_LIMIT + 1)),
            document(pdf.clone()),
        ],
    ] {
        let answer = api.submit(&parts).await;

        api.assert_refused(&answer, 400, "multiple_documents").await;
    }
}

/// The one log line at `level` or worse that names a job.
fn line_about_a_job(captured: &Captured) -> serde_json::Value {
    let mut lines = captured.lines();
    lines.retain(|line| line["job_id"].is_string() && line["level"] != "INFO");
    assert_eq!(lines.len(), 1, "{}", captured.text());
    lines.remove(0)
}

async fn set_maxmemory(valkey: &Valkey, limit: &str) {
    let () = redis::cmd("CONFIG")
        .arg("SET")
        .arg("maxmemory")
        .arg(limit)
        .query_async(&mut valkey.connection().await)
        .await
        .unwrap();
}

#[tokio::test]
async fn a_write_the_server_refuses_is_unavailable_and_queues_nothing() {
    // The API itself turns nothing away before the server does.
    let Some(api) = api_with(&[("API_REDIS_HIGH_WATER", "1")]).await else {
        return;
    };
    // Below what the document needs.
    set_maxmemory(&api.valkey, "8mb").await;
    let captured = Captured::default();
    let logs = captured.capture();

    let answer = api.submit(&[document(png_of_size(DOCUMENT_LIMIT))]).await;

    drop(logs);
    api.assert_refused(&answer, 503, "service_unavailable")
        .await;
    let line = line_about_a_job(&captured);
    assert!(line["error"].as_str().unwrap().contains("OOM"), "{line}");
}

#[tokio::test]
async fn a_server_short_of_memory_takes_no_new_document() {
    let Some(api) = api().await else {
        return;
    };
    set_maxmemory(&api.valkey, "1mb").await;

    let answer = api.submit(&[document(fixture("one-page.pdf"))]).await;

    api.assert_refused(&answer, 503, "service_unavailable")
        .await;
}

#[tokio::test]
async fn a_submission_at_the_limit_on_unfinished_jobs_is_unavailable_and_writes_nothing() {
    let Some(api) = api_with(&[("API_MAX_UNFINISHED", "2")]).await else {
        return;
    };
    let pdf = fixture("one-page.pdf");
    // One below the limit is accepted, the last of them too.
    for _ in 0..2 {
        let answer = api.submit(&[document(pdf.clone())]).await;
        assert_eq!(answer.status, 202);
    }
    let (keys, entries) = (api.keys().await, api.entries().await);
    assert_eq!(entries.len(), 2);

    let answer = api.submit(&[document(pdf.clone())]).await;

    assert_problem(&answer, 503, "service_unavailable");
    assert_eq!(
        answer.json()["detail"],
        "Too many jobs are unfinished. Try again later."
    );
    // No document, record or entry.
    assert_eq!(api.keys().await, keys);
    assert_eq!(api.entries().await, entries);

    // A worker finishes a job, deleting its entry, and there is room again at
    // once: the stream's length is read for each submission.
    let mut server = api.valkey.connection().await;
    let first: redis::streams::StreamRangeReply = server
        .xrange_count("slm-ocr:jobs", "-", "+", 1)
        .await
        .unwrap();
    let removed: usize = server
        .xdel("slm-ocr:jobs", &[&first.ids[0].id])
        .await
        .unwrap();
    assert_eq!(removed, 1);

    let answer = api.submit(&[document(pdf)]).await;

    assert_eq!(answer.status, 202);
    assert_eq!(api.entries().await.len(), 2);
}

/// `XLEN` is a read, which a full server still answers, so a full server says
/// which of the two keeps the document out.
#[tokio::test]
async fn a_server_over_its_maxmemory_still_answers_how_many_jobs_are_unfinished() {
    let Some(api) = api_with(&[("API_MAX_UNFINISHED", "1")]).await else {
        return;
    };
    let pdf = fixture("one-page.pdf");
    assert_eq!(api.submit(&[document(pdf.clone())]).await.status, 202);
    set_maxmemory(&api.valkey, "1mb").await;
    let captured = Captured::default();
    let logs = captured.capture();

    let answer = api.submit(&[document(pdf.clone())]).await;

    drop(logs);
    assert_problem(&answer, 503, "service_unavailable");
    assert_eq!(
        answer.json()["detail"],
        "Too many jobs are unfinished. Try again later."
    );
    let line = line_about_a_job(&captured);
    assert_eq!(line["level"], "WARN", "{line}");
    assert_eq!(line["message"], "too many jobs are unfinished", "{line}");
    assert_eq!(
        line["error"], "1 jobs are unfinished, at or over the limit of 1",
        "{line}"
    );

    // Below the limit, the server's memory is what refuses.
    let (address, _store) = serve(&api.valkey.url(), &[("API_MAX_UNFINISHED", "2")]).await;
    let answer = post(address, JOBS, MULTIPART, &multipart(&[document(pdf)])).await;

    assert_problem(&answer, 503, "service_unavailable");
    assert_eq!(
        answer.json()["detail"],
        "Job storage is full. Try again later."
    );
    assert_eq!(api.entries().await.len(), 1);
}

/// The document is written outside the transaction, so it stays when the
/// transaction is refused, and expires (C34).
#[tokio::test]
async fn a_transaction_the_server_refuses_leaves_only_a_document_that_expires() {
    let Some(api) = api().await else {
        return;
    };
    // A user that may not add to a stream, so the server refuses the
    // transaction as its commands are queued.
    let () = redis::cmd("ACL")
        .arg("SETUSER")
        .arg("api")
        .arg(&["on", ">secret", "~*", "&*", "+@all", "-xadd"])
        .query_async(&mut api.valkey.connection().await)
        .await
        .unwrap();
    let url = api.valkey.url().replace("redis://", "redis://api:secret@");
    let (address, _store) = serve(&url, &[]).await;

    let body = multipart(&[document(fixture("one-page.pdf"))]);
    let answer = post(address, JOBS, MULTIPART, &body).await;

    assert_problem(&answer, 503, "service_unavailable");
    let keys = api.keys().await;
    let [document_key, stream] = keys.as_slice() else {
        panic!("{keys:?}");
    };
    assert!(document_key.ends_with(":document"), "{keys:?}");
    assert_eq!(stream, "slm-ocr:jobs");
    assert_eq!(api.entries().await, [""; 0]);
    let ttl: i64 = api
        .valkey
        .connection()
        .await
        .ttl(document_key)
        .await
        .unwrap();
    assert!((86_000..=86_400).contains(&ttl), "{ttl}");
}

#[tokio::test]
async fn with_no_job_store_to_reach_a_submission_is_unavailable() {
    if real_checker().is_none() {
        return;
    }
    let url = format!("redis://127.0.0.1:{}", free_port());
    let (address, _store) = serve(&url, &[]).await;

    let body = multipart(&[document(fixture("one-page.pdf"))]);
    let answer = post(address, JOBS, MULTIPART, &body).await;

    assert_problem(&answer, 503, "service_unavailable");
}

#[tokio::test]
async fn a_wait_for_a_connection_that_runs_out_is_unavailable() {
    let vars = [
        ("API_REDIS_POOL_SIZE", "1"),
        ("API_REDIS_POOL_TIMEOUT", "1"),
    ];
    let Some(api) = api_with(&vars).await else {
        return;
    };
    let held = api.store.connection().await.unwrap();

    let answer = api.submit(&[document(fixture("one-page.pdf"))]).await;

    drop(held);
    api.assert_refused(&answer, 503, "service_unavailable")
        .await;
}

#[tokio::test]
async fn a_queued_job_is_logged_with_its_id_and_nothing_of_the_document() {
    let Some(api) = api().await else {
        return;
    };
    let captured = Captured::default();
    let logs = captured.capture();
    let bytes = fixture("one-page.pdf");

    let answer = api.submit(&[document(bytes.clone())]).await;

    drop(logs);
    let job_id = api.assert_accepted(&answer, &bytes).await;
    let lines = captured.lines();
    assert!(
        lines.iter().any(|line| line["job_id"] == job_id.as_str()
            && line["message"] == "the job is queued"),
        "{}",
        captured.text()
    );
    assert!(!captured.text().contains("%PDF"), "{}", captured.text());
}

#[tokio::test]
async fn a_refused_document_is_logged_without_any_of_its_content() {
    let Some(api) = api().await else {
        return;
    };
    // Refused by its signature, and by the check of what follows one.
    for (bytes, status, code) in [
        (fixture("text-named.pdf"), 415, "unsupported_document_type"),
        (
            b"%PDF-1.7\nWords that only this document has.\n".to_vec(),
            422,
            "unreadable_document",
        ),
    ] {
        let captured = Captured::default();
        let logs = captured.capture();

        let answer = api.submit(&[document(bytes.clone())]).await;

        drop(logs);
        api.assert_refused(&answer, status, code).await;
        let lines = captured.lines();
        assert!(
            lines
                .iter()
                .any(|line| line["message"] == "a document was refused" && line["code"] == code),
            "{}",
            captured.text()
        );
        // Each value as it was logged, before JSON escaped it.
        let logged: Vec<&str> = lines
            .iter()
            .flat_map(|line| line.as_object().unwrap().values())
            .filter_map(serde_json::Value::as_str)
            .collect();
        let content = String::from_utf8(bytes).unwrap();
        // Any sixteen bytes of the document in a row.
        for part in content.as_bytes().windows(16) {
            let part = std::str::from_utf8(part).unwrap();
            assert!(
                !logged.iter().any(|value| value.contains(part)),
                "{part:?} is logged: {}",
                captured.text()
            );
        }
    }
}

#[tokio::test]
async fn a_read_is_answered_while_a_submission_holds_the_only_turn() {
    let Some(api) = api_with(&[("API_MAX_SUBMISSIONS", "1")]).await else {
        return;
    };
    let pdf = fixture("one-page.pdf");
    let body = multipart(&[document(pdf.clone())]);
    let answer = api.submit(&[document(pdf.clone())]).await;
    let job_id = api.assert_accepted(&answer, &pdf).await;
    // Held for the idle limit, 10 s.
    let mut stalled = stall(api.address, &body, 20).await;
    tokio::time::sleep(Duration::from_millis(200)).await;

    let path = format!("{JOBS}/{job_id}");
    let read = tokio::time::timeout(Duration::from_secs(5), get(api.address, &path))
        .await
        .expect("the read waited for the stalled submission");

    assert_eq!(read.status, 200);
    // Nothing for the stalled one yet: it still holds its turn.
    let mut byte = [0];
    let early = tokio::time::timeout(Duration::from_millis(100), stalled.read(&mut byte)).await;
    assert!(early.is_err(), "the stall had ended: {early:?}");
}

/// Wait until the server holds a client's command back.
async fn a_command_is_held(valkey: &Valkey) {
    let mut server = valkey.connection().await;
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        let info: redis::InfoDict = redis::cmd("INFO")
            .arg("clients")
            .query_async(&mut server)
            .await
            .unwrap();
        if info.get::<u32>("blocked_clients") == Some(1) {
            return;
        }
        assert!(Instant::now() < deadline, "no command was held");
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
}

#[tokio::test]
async fn a_client_that_leaves_while_its_job_is_written_leaves_the_job_s_id_in_the_log() {
    let Some(api) = api().await else {
        return;
    };
    // The server holds writes back, so the submission waits in its first one.
    let () = redis::cmd("CLIENT")
        .arg(&["PAUSE", "60000", "WRITE"])
        .query_async(&mut api.valkey.connection().await)
        .await
        .unwrap();
    let body = multipart(&[document(fixture("one-page.pdf"))]);
    let captured = Captured::default();
    let logs = captured.capture();
    let client = stall(api.address, &body, body.len()).await;
    a_command_is_held(&api.valkey).await;

    drop(client);

    let deadline = Instant::now() + Duration::from_secs(5);
    while captured.text().is_empty() && Instant::now() < deadline {
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    drop(logs);
    let line = line_about_a_job(&captured);
    let job_id = line["job_id"].as_str().unwrap();
    uuid::Uuid::parse_str(job_id).unwrap();
    assert_eq!(
        line["message"],
        "the request ended while its job was being written"
    );
}

/// A submission of `body`, for a router that is not served.
fn request(body: Body) -> Request<Body> {
    Request::post(JOBS)
        .header(header::CONTENT_TYPE, MULTIPART)
        .body(body)
        .unwrap()
}

// The stand-in checker is a shell script.
#[cfg(unix)]
#[tokio::test]
async fn a_second_submission_is_not_read_until_the_first_has_been_answered() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    // A checker that takes two seconds, so that the first submission is still
    // in progress well after its body has arrived.
    let program = scratch().join("slow");
    let script = format!("{}/tests/checkers/slow", env!("CARGO_MANIFEST_DIR"));
    std::os::unix::fs::symlink(script, &program).unwrap();
    let vars = [
        ("API_MAX_SUBMISSIONS", "1"),
        // One check at a time, as the stand-in needs. A check's slot holds no
        // body back: only the bound on submissions does.
        ("API_MAX_CHECKS", "1"),
        ("API_CHECKER", program.to_str().unwrap()),
    ];
    let (router, _store) = router(&valkey.url(), &vars);
    let body = Bytes::from(multipart(&[document(fixture("one-page.pdf"))]));
    let answered = Arc::new(AtomicBool::new(false));

    let (arrive, gate) = oneshot::channel::<()>();
    let (reading, started) = oneshot::channel();
    let first = {
        let (router, body, answered) = (router.clone(), body.clone(), answered.clone());
        let body = Body::from_stream(stream::once(async move {
            reading.send(()).unwrap();
            gate.await.unwrap();
            Ok::<_, Infallible>(body)
        }));
        tokio::spawn(async move {
            let response = router.oneshot(request(body)).await.unwrap();
            answered.store(true, Ordering::SeqCst);
            response.status()
        })
    };
    started.await.unwrap();

    // Says, when its body is first read, whether the first has been answered.
    let (read_after, seen) = oneshot::channel();
    let second = {
        let answered = answered.clone();
        let body = Body::from_stream(stream::once(async move {
            read_after.send(answered.load(Ordering::SeqCst)).unwrap();
            Ok::<_, Infallible>(body)
        }));
        tokio::spawn(async move { router.oneshot(request(body)).await.unwrap().status() })
    };
    tokio::time::sleep(Duration::from_millis(300)).await;
    arrive.send(()).unwrap();

    assert_eq!(first.await.unwrap(), 202);
    assert_eq!(second.await.unwrap(), 202);
    assert!(seen.await.unwrap(), "read before the first was answered");
}

#[tokio::test]
async fn a_body_that_stops_arriving_is_missing_a_document_and_frees_its_turn() {
    let vars = [("API_BODY_TIMEOUT", "1"), ("API_MAX_SUBMISSIONS", "1")];
    let Some(api) = api_with(&vars).await else {
        return;
    };
    let body = multipart(&[document(fixture("one-page.pdf"))]);
    let mut stalled = TcpStream::connect(api.address).await.unwrap();
    let head = post_head(JOBS, MULTIPART, body.len());
    let started = Instant::now();
    stalled.write_all(head.as_bytes()).await.unwrap();
    stalled.write_all(&body[..body.len() / 2]).await.unwrap();
    // So that it is being read when the next one arrives.
    tokio::time::sleep(Duration::from_millis(200)).await;
    let next = {
        let (address, body) = (api.address, body.clone());
        tokio::spawn(async move { (post(address, JOBS, MULTIPART, &body).await, Instant::now()) })
    };

    let answer = Answer::read(&mut stalled).await;

    assert_problem(&answer, 400, "missing_document");
    let waited = started.elapsed();
    assert!(waited >= Duration::from_secs(1), "{waited:?}");
    assert!(waited < Duration::from_secs(10), "{waited:?}");
    let (answer, then) = next.await.unwrap();
    // It had its turn only once the stalled one was given up, a whole time
    // limit after that one began.
    let turn = then - started;
    assert!(turn >= Duration::from_secs(1), "{turn:?}");
    api.assert_accepted(&answer, &fixture("one-page.pdf")).await;
}

#[tokio::test]
async fn a_body_that_stops_over_the_allowance_is_too_large() {
    let Some(api) = api_with(&[("API_BODY_TIMEOUT", "1")]).await else {
        return;
    };
    let mut stalled = TcpStream::connect(api.address).await.unwrap();
    let head = post_head(JOBS, MULTIPART, 2 * BODY_ALLOWANCE);
    stalled.write_all(head.as_bytes()).await.unwrap();
    stalled
        .write_all(&vec![b'x'; BODY_ALLOWANCE + 1])
        .await
        .unwrap();

    let answer = Answer::read(&mut stalled).await;

    api.assert_refused(&answer, 413, "document_too_large").await;
}

/// Send the head of a submission of `body` and its first `sent` bytes, and no
/// more.
async fn stall(address: SocketAddr, body: &[u8], sent: usize) -> TcpStream {
    let mut stream = TcpStream::connect(address).await.unwrap();
    let head = post_head(JOBS, MULTIPART, body.len());
    stream.write_all(head.as_bytes()).await.unwrap();
    stream.write_all(&body[..sent]).await.unwrap();
    stream
}

#[tokio::test]
async fn a_body_that_trickles_is_given_up_at_the_idle_limit() {
    // The whole body has 60 s, so it is not that limit that ends it.
    let Some(api) = api_with(&[("API_BODY_IDLE_TIMEOUT", "1")]).await else {
        return;
    };
    let body = multipart(&[document(fixture("one-page.pdf"))]);
    let started = Instant::now();
    let mut stalled = stall(api.address, &body, 20).await;
    for byte in &body[20..23] {
        tokio::time::sleep(Duration::from_millis(300)).await;
        stalled.write_all(&[*byte]).await.unwrap();
    }

    let answer = Answer::read(&mut stalled).await;

    api.assert_refused(&answer, 400, "missing_document").await;
    let waited = started.elapsed();
    assert!(waited >= Duration::from_millis(1900), "{waited:?}");
    assert!(waited < Duration::from_secs(10), "{waited:?}");
}

#[tokio::test]
async fn a_body_that_keeps_arriving_may_take_longer_than_the_idle_limit() {
    let Some(api) = api_with(&[("API_BODY_IDLE_TIMEOUT", "1")]).await else {
        return;
    };
    let pdf = fixture("one-page.pdf");
    let body = multipart(&[document(pdf.clone())]);
    let mut stream = stall(api.address, &body, 0).await;
    let started = Instant::now();
    for piece in body.chunks(body.len().div_ceil(6)) {
        tokio::time::sleep(Duration::from_millis(300)).await;
        stream.write_all(piece).await.unwrap();
    }
    assert!(started.elapsed() > Duration::from_millis(1500));

    let answer = Answer::read(&mut stream).await;

    api.assert_accepted(&answer, &pdf).await;
}

#[tokio::test]
async fn a_submission_that_gets_no_turn_in_time_is_unavailable() {
    let vars = [("API_MAX_SUBMISSIONS", "1"), ("API_SUBMISSION_WAIT", "1")];
    let Some(api) = api_with(&vars).await else {
        return;
    };
    let small = multipart(&[document(fixture("one-page.pdf"))]);
    // Holds the only turn: the idle limit, 10 s, is far off.
    let _holder = stall(api.address, &small, small.len() / 2).await;
    tokio::time::sleep(Duration::from_millis(200)).await;
    let started = Instant::now();

    // Large enough that the client is still sending when its wait runs out, and
    // reads the answer only once it has sent it all.
    let answer = api.submit(&[document(png_of_size(DOCUMENT_LIMIT))]).await;

    api.assert_refused(&answer, 503, "service_unavailable")
        .await;
    assert_eq!(answer.header("retry-after"), None);
    let waited = started.elapsed();
    assert!(waited >= Duration::from_secs(1), "{waited:?}");
    assert!(waited < Duration::from_secs(5), "{waited:?}");
}

#[tokio::test]
async fn stalled_connections_delay_a_submission_by_the_idle_limit_at_most() {
    let vars = [("API_MAX_SUBMISSIONS", "2"), ("API_BODY_IDLE_TIMEOUT", "1")];
    let Some(api) = api_with(&vars).await else {
        return;
    };
    let pdf = fixture("one-page.pdf");
    let body = multipart(&[document(pdf.clone())]);
    // Three turns' worth of them ahead of the good submission. Without the idle
    // limit each pair holds its turns for `API_BODY_TIMEOUT`, 60 s.
    let mut stalled = Vec::new();
    for _ in 0..6 {
        stalled.push(stall(api.address, &body, 20).await);
    }
    tokio::time::sleep(Duration::from_millis(200)).await;
    let started = Instant::now();

    let answer = post(api.address, JOBS, MULTIPART, &body).await;

    api.assert_accepted(&answer, &pdf).await;
    let waited = started.elapsed();
    assert!(waited < Duration::from_secs(8), "{waited:?}");
}

#[tokio::test]
async fn location_resolves_to_the_job_s_status_under_any_path_prefix() {
    let Some(api) = api().await else {
        return;
    };
    // As behind a gateway that serves the API under a prefix.
    let (router, _store) = router(&api.valkey.url(), &[]);
    let prefixed = listen(Router::new().nest("/gateway/ocr", router)).await;
    let body = multipart(&[document(fixture("one-page.pdf"))]);
    let mut jobs = Vec::new();
    for (address, prefix) in [(api.address, ""), (prefixed, "/gateway/ocr")] {
        let path = format!("{prefix}{JOBS}");

        let answer = post(address, &path, MULTIPART, &body).await;

        assert_eq!(answer.status, 202);
        let job_id = answer.json()["job_id"].as_str().unwrap().to_owned();
        let posted = Url::parse(&format!("http://{address}{path}")).unwrap();
        let status = posted.join(answer.header("location").unwrap()).unwrap();
        assert_eq!(status.path(), format!("{path}/{job_id}"));
        let job = get(address, status.path()).await;
        assert_eq!(job.status, 200);
        assert_eq!(job.json()["job_id"], job_id.as_str());
        assert_eq!(job.json()["status"], "queued");
        jobs.push(job_id);
    }
    // Each submission has a job of its own.
    assert_ne!(jobs[0], jobs[1]);
    assert_eq!(api.entries().await, jobs);
}
