//! Reading `/metrics` as a scraper does, with the Prometheus project's own
//! `OpenMetrics` parser, which the project's Python environment holds.

use std::collections::BTreeMap;
use std::io::Write;
use std::net::SocketAddr;
use std::path::Path;
use std::process::{Command, Stdio};

use serde_json::Value;

use super::http::get;

/// What `prometheus_client` parses of the exposition on standard input: each
/// family's name and type, and each sample. It raises on anything that is not
/// `OpenMetrics`.
const PARSE: &str = "
import json, sys
from prometheus_client.openmetrics.parser import text_string_to_metric_families

families = list(text_string_to_metric_families(sys.stdin.read()))
json.dump(
    {
        'families': {family.name: family.type for family in families},
        'samples': [
            [sample.name, dict(sample.labels), float(sample.value)]
            for family in families
            for sample in family.samples
        ],
    },
    sys.stdout,
)
";

/// One sample of an exposition.
#[derive(Debug)]
pub struct Sample {
    pub name: String,
    pub labels: BTreeMap<String, String>,
    pub value: f64,
}

/// One answer of `/metrics`, parsed.
#[derive(Debug)]
pub struct Scrape {
    /// Each family's type, by its name.
    pub families: BTreeMap<String, String>,
    pub samples: Vec<Sample>,
    /// The exposition as it came.
    pub text: String,
}

impl Scrape {
    /// Scrape `address`, and parse the answer with the Python beside `checker`.
    pub async fn of(address: SocketAddr, checker: &Path) -> Self {
        let answer = get(address, "/metrics").await;
        let text = String::from_utf8(answer.body.clone()).unwrap();
        assert_eq!(answer.status, 200, "{text}");
        assert_eq!(
            answer.content_type(),
            "application/openmetrics-text; version=1.0.0; charset=utf-8"
        );
        Self::parse(text, checker)
    }

    fn parse(text: String, checker: &Path) -> Self {
        let python = checker.with_file_name(format!("python{}", std::env::consts::EXE_SUFFIX));
        let mut parser = Command::new(python)
            .args(["-I", "-c", PARSE])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        parser
            .stdin
            .take()
            .unwrap()
            .write_all(text.as_bytes())
            .unwrap();
        let parsed = parser.wait_with_output().unwrap();
        assert!(
            parsed.status.success(),
            "not OpenMetrics: {}\n{text}",
            String::from_utf8_lossy(&parsed.stderr)
        );
        let parsed: Value = serde_json::from_slice(&parsed.stdout).unwrap();
        Self {
            families: serde_json::from_value(parsed["families"].clone()).unwrap(),
            samples: parsed["samples"]
                .as_array()
                .unwrap()
                .iter()
                .map(|sample| Sample {
                    name: serde_json::from_value(sample[0].clone()).unwrap(),
                    labels: serde_json::from_value(sample[1].clone()).unwrap(),
                    value: sample[2].as_f64().unwrap(),
                })
                .collect(),
            text,
        }
    }

    /// The value of the one sample named `name` with exactly `labels`, or `None`
    /// if there is none.
    pub fn value(&self, name: &str, labels: &[(&str, &str)]) -> Option<f64> {
        let labels: BTreeMap<String, String> = labels
            .iter()
            .map(|(label, value)| ((*label).to_owned(), (*value).to_owned()))
            .collect();
        let mut found = self
            .samples
            .iter()
            .filter(|sample| sample.name == name && sample.labels == labels);
        let value = found.next().map(|sample| sample.value);
        assert!(found.next().is_none(), "{name} {labels:?} is there twice");
        value
    }

    /// Every value a label of this name takes, in any sample.
    pub fn values_of(&self, label: &str) -> Vec<&str> {
        let mut values: Vec<&str> = self
            .samples
            .iter()
            .filter_map(|sample| sample.labels.get(label).map(String::as_str))
            .collect();
        values.sort_unstable();
        values.dedup();
        values
    }
}
