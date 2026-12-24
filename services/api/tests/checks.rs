//! The API's check of a document: each runs the checker in a process of its own,
//! and every way that process can end is a verdict or an error (task 7.3).

mod support;

#[cfg(target_os = "linux")]
use support::make_large_documents;

use std::collections::{BTreeMap, HashMap};
use std::env::VarError;
use std::fmt::Write as _;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant};

use axum::http::StatusCode;
use serde_json::{Value, json};
use slm_ocr_api::checks::{CheckError, Checker, Refusal, Verdict};
use slm_ocr_api::config::Config;
use slm_ocr_api::problem::Problem;
use support::{real_checker, root, scratch};

fn config(vars: &[(&str, &str)]) -> Config {
    let vars: HashMap<&str, &str> = vars.iter().copied().collect();
    Config::from_vars(|name| {
        vars.get(name)
            .map(|value| (*value).to_owned())
            .ok_or(VarError::NotPresent)
    })
    .unwrap()
}

/// The API's checker, running `program`, with `vars` for the rest.
fn checker(program: &Path, vars: &[(&str, &str)]) -> Checker {
    let program = program.to_str().unwrap();
    let mut all = vec![("API_CHECKER", program)];
    all.extend_from_slice(vars);
    Checker::new(&config(&all))
}

/// The verdict as the table of verdicts writes it, without its message.
fn as_in_the_table(verdict: &Verdict) -> Value {
    match verdict {
        Verdict::Accepted { pages } => json!({"verdict": "accepted", "pages": pages}),
        Verdict::Refused { code, .. } => json!({"verdict": code.code()}),
    }
}

/// A PDF of this many blank pages.
fn pdf_of_pages(pages: usize) -> Vec<u8> {
    let kids: Vec<String> = (0..pages).map(|page| format!("{} 0 R", 3 + page)).collect();
    let mut objects = vec![
        "<< /Type /Catalog /Pages 2 0 R >>".to_owned(),
        format!(
            "<< /Type /Pages /Kids [{}] /Count {pages} >>",
            kids.join(" ")
        ),
    ];
    objects.extend(std::iter::repeat_n(
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 200] >>".to_owned(),
        pages,
    ));
    let mut pdf = "%PDF-1.7\n".to_owned();
    let mut offsets = Vec::new();
    for (number, object) in objects.iter().enumerate() {
        offsets.push(pdf.len());
        writeln!(pdf, "{} 0 obj\n{object}\nendobj", number + 1).unwrap();
    }
    let table = pdf.len();
    let size = objects.len() + 1;
    writeln!(pdf, "xref\n0 {size}\n0000000000 65535 f ").unwrap();
    for offset in offsets {
        writeln!(pdf, "{offset:010} 00000 n ").unwrap();
    }
    writeln!(
        pdf,
        "trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{table}\n%%EOF"
    )
    .unwrap();
    pdf.into_bytes()
}

#[tokio::test]
async fn every_document_in_the_table_gets_its_verdict() {
    let Some(program) = real_checker() else {
        return;
    };
    let checker = checker(&program, &[]);
    let table: BTreeMap<String, Value> = serde_json::from_slice(
        &std::fs::read(root().join("services/api/tests/verdicts.json")).unwrap(),
    )
    .unwrap();
    assert!(
        table.len() >= 30,
        "the table holds {} documents",
        table.len()
    );

    let mut wrong = Vec::new();
    for (name, expected) in &table {
        let document = std::fs::read(root().join(name)).unwrap();
        let verdict = checker.check(&document).await.unwrap();
        if as_in_the_table(&verdict) != *expected {
            wrong.push(format!("{name}: {verdict:?}, not {expected}"));
        }
    }

    assert!(wrong.is_empty(), "{wrong:#?}");
}

#[tokio::test]
async fn a_pdf_over_the_page_limit_is_too_many_pages() {
    let Some(program) = real_checker() else {
        return;
    };
    for (vars, limit) in [(&[][..], 500), (&[("API_PAGE_LIMIT", "3")][..], 3)] {
        let checker = checker(&program, vars);

        let at_the_limit = checker.check(&pdf_of_pages(limit)).await.unwrap();
        let over_it = checker.check(&pdf_of_pages(limit + 1)).await.unwrap();

        assert_eq!(
            at_the_limit,
            Verdict::Accepted {
                pages: u32::try_from(limit).unwrap()
            }
        );
        assert!(
            matches!(
                over_it,
                Verdict::Refused {
                    code: Refusal::TooManyPages,
                    ..
                }
            ),
            "{over_it:?}"
        );
    }
}

#[cfg(target_os = "linux")]
#[tokio::test]
async fn an_image_that_needs_more_than_the_address_space_cap_is_unreadable() {
    let Some(program) = real_checker() else {
        return;
    };
    let directory = scratch();
    make_large_documents(&program, &directory, &["rgba16-square.png"]);
    let document = std::fs::read(directory.join("rgba16-square.png")).unwrap();
    std::fs::remove_dir_all(directory).unwrap();
    let capped = checker(&program, &[]).with_address_space(512 * 1024 * 1024);

    let verdict = capped.check(&document).await.unwrap();

    // The checker's own verdict: it was not killed.
    assert!(
        matches!(
            &verdict,
            Verdict::Refused { code: Refusal::UnreadableDocument, message }
                if message.contains("memory")
        ),
        "{verdict:?}"
    );
    // With the default cap the same image is accepted.
    let verdict = checker(&program, &[]).check(&document).await.unwrap();
    assert_eq!(verdict, Verdict::Accepted { pages: 1 });
}

#[test]
fn a_refusal_is_answered_with_the_contracts_status() {
    for (refusal, status) in [
        (Refusal::DocumentTooLarge, StatusCode::PAYLOAD_TOO_LARGE),
        (
            Refusal::UnsupportedDocumentType,
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
        ),
        (
            Refusal::UnreadableDocument,
            StatusCode::UNPROCESSABLE_ENTITY,
        ),
        (Refusal::TooManyPages, StatusCode::UNPROCESSABLE_ENTITY),
    ] {
        let problem = Problem::refused(refusal);

        assert_eq!(problem.status(), status, "{refusal:?}");
        assert_eq!(problem.code(), Some(refusal.code()), "{refusal:?}");
    }
}

/// The ways a checker can end, played by the programs in `tests/checkers`.
#[cfg(unix)]
mod stand_ins {
    use super::*;
    use support::exists;

    /// The stand-in `name`, linked into a directory of its own, where it leaves
    /// what it records.
    fn stand_in(name: &str) -> PathBuf {
        let link = scratch().join(name);
        let script = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/checkers")
            .join(name);
        std::os::unix::fs::symlink(script, &link).unwrap();
        link
    }

    /// The stand-in that dies by the signal `name`.
    fn killed_by(name: &str) -> PathBuf {
        let link = scratch().join(format!("killed-by-{name}"));
        let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/checkers/killed-by");
        std::os::unix::fs::symlink(script, &link).unwrap();
        link
    }

    /// Wait for `process` to be gone: the runtime reaps a killed child in its
    /// own time. One that stays is killed here, so that a failure leaves none.
    async fn assert_gone(process: &str) {
        let deadline = Instant::now() + Duration::from_secs(5);
        while exists(process) {
            if Instant::now() >= deadline {
                let _ = Command::new("kill").args(["-KILL", process]).status();
                panic!("the checker is still running");
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    }

    fn assert_unreadable(verdict: &Verdict) {
        assert!(
            matches!(
                verdict,
                Verdict::Refused {
                    code: Refusal::UnreadableDocument,
                    ..
                }
            ),
            "{verdict:?}"
        );
    }

    #[tokio::test]
    async fn a_check_out_of_time_is_unreadable_and_its_process_is_gone() {
        let program = stand_in("never-ends");
        let checker = checker(&program, &[("API_CHECK_TIMEOUT", "1")]);
        // More than a pipe holds, so that it is still being written.
        let document = vec![0; 1024 * 1024];
        let started = Instant::now();

        let verdict = checker.check(&document).await.unwrap();

        let took = started.elapsed();
        assert_unreadable(&verdict);
        assert!(took >= Duration::from_secs(1), "{took:?}");
        assert!(took < Duration::from_secs(2), "{took:?}");
        let process = std::fs::read_to_string(program.with_file_name("pid")).unwrap();
        assert!(!exists(process.trim()), "the checker is still running");
    }

    // As when a client goes away: the slot is free again at once, so the
    // checker must not run on beside the next one.
    #[tokio::test]
    async fn a_check_that_is_dropped_leaves_no_process() {
        let program = stand_in("never-ends");
        let checker = checker(&program, &[]);
        let process_file = program.with_file_name("pid");
        // The process ID, once the stand-in has written the whole of it.
        let started = async {
            loop {
                match std::fs::read_to_string(&process_file) {
                    Ok(process) if process.ends_with('\n') => return process,
                    _ => tokio::time::sleep(Duration::from_millis(10)).await,
                }
            }
        };

        // The check is dropped as soon as its checker runs.
        let process = tokio::select! {
            verdict = checker.check(b"a document") => panic!("the check ended: {verdict:?}"),
            process = started => process,
        };

        assert_gone(process.trim()).await;
    }

    // The cap on its CPU time, and the crashes a fault in a parser ends in.
    #[tokio::test]
    async fn a_checker_ended_by_its_cpu_cap_or_a_crash_refuses_the_document() {
        for signal in ["XCPU", "SEGV", "BUS", "ABRT", "FPE", "ILL", "TRAP"] {
            let checker = checker(&killed_by(signal), &[]);

            let verdict = checker.check(b"a document").await;

            assert!(
                matches!(
                    verdict,
                    Ok(Verdict::Refused {
                        code: Refusal::UnreadableDocument,
                        ..
                    })
                ),
                "SIG{signal}: {verdict:?}"
            );
        }
    }

    // As an out-of-memory killer's SIGKILL: it says nothing about the document.
    #[tokio::test]
    async fn a_checker_ended_by_another_signal_is_the_service_s_fault() {
        for signal in ["KILL", "TERM"] {
            let checker = checker(&killed_by(signal), &[]);

            let error = checker.check(b"a document").await.expect_err("a verdict");

            assert!(matches!(error, CheckError::Killed { .. }), "{error:?}");
            let problem = Problem::for_check(&error);
            assert_eq!(problem.status(), StatusCode::SERVICE_UNAVAILABLE, "{error}");
            assert_eq!(problem.code(), Some("service_unavailable"), "{error}");
        }
    }

    #[tokio::test]
    async fn a_checker_that_gives_no_verdict_is_the_service_s_fault() {
        for program in [
            PathBuf::from("/no/such/checker"),
            Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/checkers/README.md"),
            stand_in("exits-without-verdict"),
            stand_in("fails-after-a-verdict"),
            stand_in("answers-something-else"),
            stand_in("answers-an-unknown-verdict"),
            stand_in("answers-without-end"),
        ] {
            let checker = checker(&program, &[]);

            let error = checker.check(b"a document").await.expect_err("a verdict");

            let problem = Problem::for_check(&error);
            assert_eq!(problem.status(), StatusCode::SERVICE_UNAVAILABLE, "{error}");
            assert_eq!(problem.code(), Some("service_unavailable"), "{error}");
        }
    }

    #[tokio::test]
    async fn a_failure_to_start_names_the_program() {
        let checker = checker(Path::new("/no/such/checker"), &[]);

        let error = checker.check(b"a document").await.expect_err("a verdict");

        assert!(matches!(error, CheckError::Start { .. }), "{error:?}");
        assert!(error.to_string().contains("/no/such/checker"), "{error}");
    }

    #[tokio::test]
    async fn a_checker_need_not_read_all_it_is_sent() {
        let checker = checker(&stand_in("accepts"), &[]);

        let verdict = checker.check(&vec![0; 1024 * 1024]).await.unwrap();

        assert_eq!(verdict, Verdict::Accepted { pages: 1 });
    }

    #[tokio::test]
    async fn the_checker_is_given_the_page_limit_and_the_caps() {
        let program = stand_in("records-its-options");
        let checker = checker(
            &program,
            &[("API_PAGE_LIMIT", "7"), ("API_CHECK_TIMEOUT", "3")],
        );

        checker.check(b"a document").await.unwrap();

        let options = std::fs::read_to_string(program.with_file_name("options")).unwrap();
        assert_eq!(
            options.trim(),
            "--page-limit 7 --cpu-seconds 3 --address-space 2147483648"
        );
    }

    // So that Ctrl-C, or a signal to the API's group, does not refuse the
    // documents of the requests still in flight.
    #[tokio::test]
    async fn the_checker_is_out_of_the_api_s_process_group() {
        let checker = checker(&stand_in("leads-its-process-group"), &[]);

        let verdict = checker.check(b"a document").await.unwrap();

        assert_eq!(verdict, Verdict::Accepted { pages: 1 });
    }

    #[tokio::test]
    async fn a_check_waits_for_a_slot_and_its_time_starts_when_it_does() {
        // Each check takes two seconds, and the limit is three.
        let checker = checker(
            &stand_in("slow"),
            &[("API_MAX_CHECKS", "1"), ("API_CHECK_TIMEOUT", "3")],
        );
        let started = Instant::now();

        let (first, second) = tokio::join!(checker.check(b"one"), checker.check(b"two"));

        // The slow checker fails if two of it run at once.
        assert_eq!(first.unwrap(), Verdict::Accepted { pages: 1 });
        assert_eq!(second.unwrap(), Verdict::Accepted { pages: 1 });
        let took = started.elapsed();
        assert!(took >= Duration::from_secs(4), "{took:?}");
    }

    #[tokio::test]
    async fn the_startup_check_fails_without_a_verdict_and_names_the_variable() {
        for program in [
            PathBuf::from("/no/such/checker"),
            stand_in("exits-without-verdict"),
            stand_in("answers-something-else"),
            killed_by("SEGV"),
            killed_by("KILL"),
        ] {
            let checker = checker(&program, &[]);

            let error = checker.probe().await.expect_err("the checker passed");

            assert!(error.to_string().starts_with("API_CHECKER: "), "{error}");
        }
    }
}

#[tokio::test]
async fn the_startup_check_passes_with_the_real_checker() {
    let Some(program) = real_checker() else {
        return;
    };

    checker(&program, &[]).probe().await.unwrap();
}
