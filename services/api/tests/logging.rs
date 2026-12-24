//! Logs are JSON lines, and a line about a job holds its ID.

mod support;

use redis::AsyncCommands;
use serde_json::Value;
use slm_ocr_api::problem::Problem;
use slm_ocr_api::store::{JobId, JobStore, RecordTime, StoreError};
use support::{Captured, Valkey, config};

#[tokio::test]
async fn a_line_about_a_job_is_one_json_object_holding_its_id() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = JobStore::new(&config(&valkey.url(), &[])).unwrap();
    let (queued, broken) = (JobId::random(), JobId::random());
    let _: () = valkey
        .connection()
        .await
        .hset(format!("slm-ocr:job:{broken}"), "status", "lost")
        .await
        .unwrap();
    let captured = Captured::default();
    let logs = captured.capture();

    store.enqueue(&queued, RecordTime::now()).await.unwrap();
    let _ = Problem::for_job(&broken, &store.record(&broken).await.unwrap_err());
    drop(logs);

    let text = captured.text();
    let lines = captured.lines();
    assert_eq!(lines.len(), 2, "{text}");
    assert_eq!(lines[0]["job_id"], queued.as_str());
    assert_eq!(lines[0]["level"], "INFO");
    assert_eq!(lines[1]["job_id"], broken.as_str());
    assert_eq!(lines[1]["level"], "ERROR");
}

#[test]
fn every_store_failure_is_logged_with_the_job_it_was_for() {
    let failures = [
        StoreError::PoolTimeout,
        StoreError::Pool("closed".to_owned()),
        StoreError::Server(redis::RedisError::from(std::io::Error::other("reset"))),
        StoreError::MemoryShort { used: 9, max: 10 },
        StoreError::TooManyUnfinished {
            unfinished: 100,
            limit: 100,
        },
        StoreError::MemoryUnread("no answer".to_owned()),
    ];
    for failure in failures {
        let job_id = JobId::random();
        let shown = failure.to_string();
        let captured = Captured::default();
        let logs = captured.capture();

        let problem = Problem::for_job(&job_id, &failure);
        drop(logs);

        assert_eq!(problem.code(), Some("service_unavailable"), "{shown}");
        let text = captured.text();
        let line: Value = serde_json::from_str(text.trim_end()).unwrap();
        assert_eq!(line["job_id"], job_id.as_str(), "{text}");
        assert_eq!(line["error"], shown, "{text}");
    }
}
