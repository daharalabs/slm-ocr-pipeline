//! `docs/job-store.md` is what the worker follows, so it names every key the
//! code uses.

mod support;

use std::path::PathBuf;

use slm_ocr_api::store::JobStore;

/// The first cell of each row of the table under the heading `## Keys`.
fn listed_keys(document: &str) -> Vec<&str> {
    let section = document
        .split_once("\n## Keys\n")
        .expect("docs/job-store.md has no `## Keys` section")
        .1;
    let section = section.split("\n## ").next().unwrap();
    section
        .lines()
        .filter_map(|line| line.strip_prefix("| `")?.split_once('`'))
        .map(|(key, _)| key)
        .collect()
}

#[test]
fn the_key_list_names_every_key_the_code_uses() {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../docs/job-store.md");
    let document = std::fs::read_to_string(path).unwrap();
    let listed = listed_keys(&document);
    // The default prefix, which the page writes its keys with.
    let store = JobStore::new(&support::config("redis://127.0.0.1:6379", &[])).unwrap();

    let used = store.key_templates();

    assert_ne!(used, Vec::<String>::new());
    for key in used {
        assert!(listed.contains(&key.as_str()), "{key} is not in {listed:?}");
    }
}
