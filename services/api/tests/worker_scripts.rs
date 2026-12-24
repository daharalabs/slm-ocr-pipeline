//! The worker's scripts that start and finish a job, in
//! `services/worker/src/slm_ocr_worker/lua/`, as `docs/job-store.md` has a
//! worker use them, on a server that is full.

mod support;

use std::time::Duration;

use redis::aio::MultiplexedConnection;
use redis::streams::{StreamInfoGroupsReply, StreamReadOptions, StreamReadReply};
use redis::{AsyncCommands, RedisResult};
use slm_ocr_api::store::{DocumentStore, JobId, JobRecord, JobState, JobStore, RecordTime};
use support::{Valkey, config};

const START: &str = include_str!("../../worker/src/slm_ocr_worker/lua/start_job.lua");
const FINISH: &str = include_str!("../../worker/src/slm_ocr_worker/lua/finish_job.lua");
const CREATED: &str = "2026-12-24T10:00:00.000Z";
const STARTED: &str = "2026-12-24T10:00:01.000Z";
const ENDED: &str = "2026-12-24T10:00:09.000Z";
const RESULT: &str = r#"{"pages":[]}"#;

fn time(text: &str) -> RecordTime {
    RecordTime::parse(text).unwrap()
}

/// A store whose server has the group, and a connection of the worker's own.
struct Worker {
    store: JobStore,
    server: MultiplexedConnection,
}

impl Worker {
    async fn new(valkey: &Valkey) -> Self {
        let store = JobStore::new(&config(&valkey.url(), &[])).unwrap();
        store.ensure_group().await.unwrap();
        Self {
            store,
            server: valkey.connection().await,
        }
    }

    /// Submit a job, as the API does.
    async fn submit(&self) -> JobId {
        let job_id = JobId::random();
        self.store
            .documents()
            .put(&job_id, b"%PDF-", Duration::from_mins(10))
            .await
            .unwrap();
        self.store.enqueue(&job_id, time(CREATED)).await.unwrap();
        job_id
    }

    /// Read the next entry of the stream as `consumer`: its ID.
    async fn take(&mut self, consumer: &str) -> String {
        let reply: StreamReadReply = self
            .server
            .xread_options(
                &["slm-ocr:jobs"],
                &[">"],
                &StreamReadOptions::default()
                    .group("workers", consumer)
                    .count(1),
            )
            .await
            .unwrap();
        reply.keys[0].ids[0].id.clone()
    }

    async fn start(&mut self, job_id: &JobId, entry: &str) -> RedisResult<String> {
        redis::cmd("EVAL")
            .arg(START)
            .arg(2)
            .arg(format!("slm-ocr:job:{job_id}"))
            .arg("slm-ocr:jobs")
            .arg("workers")
            .arg(entry)
            .arg(STARTED)
            .query_async(&mut self.server)
            .await
    }

    /// Finish the job as `status`: `detail` is the result's JSON, or why it
    /// failed.
    async fn finish(
        &mut self,
        job_id: &JobId,
        entry: &str,
        status: &str,
        detail: &str,
    ) -> RedisResult<String> {
        redis::cmd("EVAL")
            .arg(FINISH)
            .arg(4)
            .arg(format!("slm-ocr:job:{job_id}"))
            .arg(format!("slm-ocr:job:{job_id}:document"))
            .arg(format!("slm-ocr:job:{job_id}:result"))
            .arg("slm-ocr:jobs")
            .arg("workers")
            .arg(entry)
            .arg(600)
            .arg(status)
            .arg(ENDED)
            .arg(detail)
            .query_async(&mut self.server)
            .await
    }

    async fn record(&self, job_id: &JobId) -> Option<JobState> {
        let record = self.store.record(job_id).await.unwrap();
        record.map(|JobRecord { state, .. }| state)
    }

    /// The entries in the stream, those of them delivered and unacknowledged,
    /// and the group's lag.
    async fn group(&mut self) -> (usize, usize, Option<usize>) {
        let length = self.server.xlen("slm-ocr:jobs").await.unwrap();
        let reply: StreamInfoGroupsReply = self.server.xinfo_groups("slm-ocr:jobs").await.unwrap();
        (length, reply.groups[0].pending, reply.groups[0].lag)
    }

    async fn has(&mut self, key: String) -> bool {
        self.server.exists(key).await.unwrap()
    }

    /// Lower the server's limit under what it already uses.
    async fn fill_the_server(&mut self) {
        let () = redis::cmd("CONFIG")
            .arg("SET")
            .arg("maxmemory")
            .arg("1mb")
            .query_async(&mut self.server)
            .await
            .unwrap();
        let refused: RedisResult<()> = self.server.set("probe", "x").await;
        assert_eq!(refused.unwrap_err().code(), Some("OOM"));
    }
}

#[tokio::test]
async fn a_job_can_be_started_and_finished_on_a_server_that_refuses_writes() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let mut worker = Worker::new(&valkey).await;
    let (ran, expired) = (worker.submit().await, worker.submit().await);
    worker.fill_the_server().await;
    // A transaction would not do: the server refuses its `SET` as it is queued,
    // and discards the `DEL` with it.
    let document = format!("slm-ocr:job:{ran}:document");
    let transaction: RedisResult<()> = redis::pipe()
        .atomic()
        .set(format!("slm-ocr:job:{ran}:result"), RESULT)
        .del(&document)
        .query_async(&mut worker.server)
        .await;
    assert_eq!(transaction.unwrap_err().code(), Some("EXECABORT"));
    assert!(worker.has(document).await);

    let entry = worker.take("w1").await;
    assert_eq!(worker.start(&ran, &entry).await.unwrap(), "running");
    assert_eq!(
        worker.record(&ran).await,
        Some(JobState::Running {
            started_at: time(STARTED)
        })
    );
    let ended = worker.finish(&ran, &entry, "succeeded", RESULT).await;
    assert_eq!(ended.unwrap(), "succeeded");

    assert_eq!(
        worker.record(&ran).await,
        Some(JobState::Succeeded {
            started_at: time(STARTED),
            finished_at: time(ENDED),
        })
    );
    let result: String = worker
        .server
        .get(format!("slm-ocr:job:{ran}:result"))
        .await
        .unwrap();
    assert_eq!(result, RESULT);
    for key in [
        format!("slm-ocr:job:{ran}"),
        format!("slm-ocr:job:{ran}:result"),
    ] {
        let ttl: i64 = worker.server.ttl(&key).await.unwrap();
        assert!((1..=600).contains(&ttl), "{key}: {ttl}");
    }
    assert!(!worker.has(format!("slm-ocr:job:{ran}:document")).await);

    // A job whose document expired fails straight from the queue.
    let entry = worker.take("w1").await;
    let why = "the document expired";
    let ended = worker.finish(&expired, &entry, "failed", why).await;
    assert_eq!(ended.unwrap(), "failed");
    assert_eq!(
        worker.record(&expired).await,
        Some(JobState::Failed {
            started_at: None,
            finished_at: time(ENDED),
            error_message: why.to_owned(),
        })
    );
    assert!(!worker.has(format!("slm-ocr:job:{expired}:result")).await);
    assert_eq!(worker.group().await, (0, 0, Some(0)));
}

#[tokio::test]
async fn a_script_writes_only_an_allowed_transition_of_a_job_that_is_there() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let mut worker = Worker::new(&valkey).await;
    let (finished, gone) = (worker.submit().await, worker.submit().await);
    let entry = worker.take("w1").await;

    // Not from the queue, and not to a status that does not finish a job.
    for status in ["succeeded", "partial", "queued", "running"] {
        worker
            .finish(&finished, &entry, status, RESULT)
            .await
            .unwrap_err();
    }
    assert_eq!(worker.record(&finished).await, Some(JobState::Queued));
    assert_eq!(worker.group().await, (2, 1, Some(1)));

    // A job handed over while it runs keeps its start.
    worker.start(&finished, &entry).await.unwrap();
    assert_eq!(worker.start(&finished, &entry).await.unwrap(), "running");
    worker
        .finish(&finished, &entry, "partial", RESULT)
        .await
        .unwrap();
    let done = JobState::Partial {
        started_at: time(STARTED),
        finished_at: time(ENDED),
    };

    // Handed over again once finished: nothing is written.
    assert_eq!(worker.start(&finished, &entry).await.unwrap(), "partial");
    let again = worker.finish(&finished, &entry, "failed", "again").await;
    assert_eq!(again.unwrap(), "partial");
    assert_eq!(worker.record(&finished).await, Some(done));

    // A record that expired is not made again, and its entry goes.
    let () = worker
        .server
        .del(format!("slm-ocr:job:{gone}"))
        .await
        .unwrap();
    let entry = worker.take("w1").await;
    assert_eq!(worker.start(&gone, &entry).await.unwrap(), "gone");
    let ended = worker.finish(&gone, &entry, "failed", "late").await;
    assert_eq!(ended.unwrap(), "gone");
    assert!(!worker.has(format!("slm-ocr:job:{gone}")).await);
    assert_eq!(worker.group().await, (0, 0, Some(0)));
}

#[tokio::test]
async fn the_groups_lag_is_unknown_once_jobs_finish_out_of_order() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let mut worker = Worker::new(&valkey).await;
    let mut jobs = Vec::new();
    for _ in 0..5 {
        jobs.push(worker.submit().await);
    }
    let first = worker.take("a").await;
    let second = worker.take("b").await;
    assert_eq!(worker.group().await, (5, 2, Some(3)));

    // The second worker finishes first.
    worker.start(&jobs[1], &second).await.unwrap();
    worker
        .finish(&jobs[1], &second, "succeeded", RESULT)
        .await
        .unwrap();

    // The lag is now null, while the jobs waiting are still the entries less
    // the pending ones: 3, and 4 after one more.
    assert_eq!(worker.group().await, (4, 1, None));
    worker.submit().await;
    assert_eq!(worker.group().await, (5, 1, None));
    drop(first);
}
