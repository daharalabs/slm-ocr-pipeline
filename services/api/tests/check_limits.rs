//! The checker at its limits, as the API runs it by default, and what a check
//! costs (task 7.3). One test in a test program of its own, so that nothing else
//! runs while it measures. It writes its measurements to standard error.
//!
//! With `SLM_OCR_MEASURE_AT_ONCE=1`, as in CI, it also runs as many checks of
//! each image at once as the API does by default, one for each CPU. That is opt
//! in, as each holds up to about 1.75 GiB.

mod support;

use std::env::VarError;
use std::io::Write;
use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, Instant};

use slm_ocr_api::checks::{Checker, Refusal, Verdict};
use slm_ocr_api::config::Config;
use support::{make_large_documents, real_checker, root, scratch};
use tokio::task::JoinSet;

/// The images at the pixel limit that cost the most to check.
const WORST: [&str; 7] = [
    "rgb-at-limit.png",
    "rgb-at-limit.jpg",
    "rgba16-square.png",
    "rgba16-wide.png",
    "rgba16-tall.png",
    "cmyk-progressive.jpg",
    "grey16-transparent.png",
];

#[tokio::test]
async fn the_worst_images_are_accepted_within_the_default_limits() {
    let Some(program) = real_checker() else {
        return;
    };
    // Every setting its default: the time limit, the page limit and, on Linux,
    // the cap on the address space.
    let config = Config::from_vars(|name| match name {
        "API_CHECKER" => Ok(program.to_str().unwrap().to_owned()),
        _ => Err(VarError::NotPresent),
    })
    .unwrap();
    let checker = Checker::new(&config);

    cost_of_a_check(&checker).await;

    let directory = scratch();
    make_large_documents(&program, &directory, &[]);
    let mut times = Vec::new();
    for name in WORST {
        let document = std::fs::read(directory.join(name)).unwrap();
        let started = Instant::now();

        let verdict = checker.check(&document).await.unwrap();

        assert_eq!(verdict, Verdict::Accepted { pages: 1 }, "{name}");
        times.push((started.elapsed(), name));
    }
    if std::env::var("SLM_OCR_MEASURE_AT_ONCE").is_ok_and(|value| value == "1") {
        checks_at_once(&checker, config.max_checks, &directory).await;
    }
    for name in ["rgb-1026x87211.png", "rgb-9460x9459.png"] {
        let document = std::fs::read(directory.join(name)).unwrap();

        let verdict = checker.check(&document).await.unwrap();

        assert!(
            matches!(
                &verdict,
                Verdict::Refused { code: Refusal::UnreadableDocument, message }
                    if message.ends_with("more than 89478485")
            ),
            "{name}: {verdict:?}"
        );
    }
    std::fs::remove_dir_all(directory).unwrap();

    times.sort_by(|a, b| b.cmp(a));
    // Written directly, so that CI's log keeps the measurement.
    for (time, name) in times {
        let _ = writeln!(
            std::io::stderr(),
            "measured: check of {name} took {time:.2?}"
        );
    }
}

/// `at_once` checks of each of the worst images at once, each of which is still
/// accepted. It writes what the slowest of each took.
async fn checks_at_once(checker: &Checker, at_once: usize, directory: &Path) {
    for name in WORST {
        let document = Arc::new(std::fs::read(directory.join(name)).unwrap());
        let mut checks = JoinSet::new();
        for _ in 0..at_once {
            let (checker, document) = (checker.clone(), Arc::clone(&document));
            checks.spawn(async move {
                let started = Instant::now();
                let verdict = checker.check(&document).await.unwrap();
                (started.elapsed(), verdict)
            });
        }
        let mut slowest = Duration::ZERO;
        for (took, verdict) in checks.join_all().await {
            assert_eq!(verdict, Verdict::Accepted { pages: 1 }, "{name}");
            slowest = slowest.max(took);
        }
        // Written directly, so that CI's log keeps the measurement.
        let _ = writeln!(
            std::io::stderr(),
            "measured: {at_once} checks of {name} at once: the slowest took {slowest:.2?}"
        );
    }
}

/// The cost of a process per check: spawn, start Python, import, open.
async fn cost_of_a_check(checker: &Checker) {
    let document = std::fs::read(root().join("contracts/examples/documents/one-page.pdf")).unwrap();
    // Once first, so that the files are cached and the bytecode compiled.
    checker.check(&document).await.unwrap();
    let mut times = Vec::new();

    for _ in 0..50 {
        let started = Instant::now();
        let verdict = checker.check(&document).await.unwrap();
        times.push(started.elapsed());
        assert_eq!(verdict, Verdict::Accepted { pages: 1 });
    }

    times.sort();
    // Written directly, so that CI's log keeps the measurement.
    let _ = writeln!(
        std::io::stderr(),
        "measured: 50 checks of one-page.pdf: median {:.1?}, p90 {:.1?}, max {:.1?}",
        (times[24] + times[25]) / 2,
        times[44],
        times[49]
    );
}
