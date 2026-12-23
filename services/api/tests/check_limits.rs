//! The checker at its limits, as the API runs it by default, and what a check
//! costs (task 7.3). One test in a test program of its own, so that nothing else
//! runs while it measures. It writes its measurements to standard error.

mod support;

use std::env::VarError;
use std::io::Write;
use std::time::Instant;

use slm_ocr_api::checks::{Checker, Refusal, Verdict};
use slm_ocr_api::config::Config;
use support::{make_large_documents, real_checker, root, scratch};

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
    for name in [
        "rgb-at-limit.png",
        "rgb-at-limit.jpg",
        "rgba16-square.png",
        "rgba16-wide.png",
        "rgba16-tall.png",
        "cmyk-progressive.jpg",
        "grey16-transparent.png",
    ] {
        let document = std::fs::read(directory.join(name)).unwrap();
        let started = Instant::now();

        let verdict = checker.check(&document).await.unwrap();

        assert_eq!(verdict, Verdict::Accepted { pages: 1 }, "{name}");
        times.push((started.elapsed(), name));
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
