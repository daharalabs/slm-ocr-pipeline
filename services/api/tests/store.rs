//! The job store against a real Valkey: documents, job records, what a full
//! server does, and the connection pool.

mod support;

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::net::TcpStream;
use std::time::{Duration, Instant};

use axum::http::StatusCode;
use redis::AsyncCommands;
use slm_ocr_api::problem::Problem;
use slm_ocr_api::store::{
    DocumentStore, JobId, JobRecord, JobState, JobStore, MAX_DOCUMENT_BYTES, RecordTime, StoreError,
};
use support::{Valkey, config};
use tokio::task::JoinSet;

const DAY: Duration = Duration::from_hours(24);

fn store(valkey: &Valkey, overrides: &[(&str, &str)]) -> JobStore {
    JobStore::new(&config(&valkey.url(), overrides)).unwrap()
}

/// Bytes of every value, so that a text encoding could not pass.
fn document(length: usize) -> Vec<u8> {
    (0..=u8::MAX).cycle().take(length).collect()
}

fn time(text: &str) -> RecordTime {
    RecordTime::parse(text).unwrap()
}

#[tokio::test]
async fn a_document_reads_back_byte_for_byte_and_expires() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(&valkey, &[("API_JOB_TTL", "600")]);
    let documents = store.documents();
    let mut server = valkey.connection().await;
    let job_id = JobId::random();
    let bytes = document(MAX_DOCUMENT_BYTES);

    documents
        .put(&job_id, &bytes, Duration::from_secs(600))
        .await
        .unwrap();

    assert_eq!(documents.get(&job_id).await.unwrap(), Some(bytes));
    let key = format!("slm-ocr:job:{job_id}:document");
    // No encoding: the value is as long as the document, 10 MiB exactly.
    let length: usize = server.strlen(&key).await.unwrap();
    assert_eq!(length, 10_485_760);
    let ttl: i64 = server.ttl(&key).await.unwrap();
    assert!((1..=600).contains(&ttl), "{ttl}");

    documents.delete(&job_id).await.unwrap();
    assert_eq!(documents.get(&job_id).await.unwrap(), None);
}

#[tokio::test]
async fn a_document_over_10_mib_is_refused_and_nothing_is_stored() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(&valkey, &[]);
    let job_id = JobId::random();

    let error = store
        .documents()
        .put(&job_id, &document(10_485_761), DAY)
        .await
        .unwrap_err();

    assert!(
        matches!(error, StoreError::DocumentTooLarge { size: 10_485_761 }),
        "{error:?}"
    );
    let mut server = valkey.connection().await;
    let keys: Vec<String> = server.keys("*").await.unwrap();
    assert!(keys.is_empty(), "{keys:?}");
    assert_eq!(
        Problem::for_job(&job_id, &error).status(),
        StatusCode::PAYLOAD_TOO_LARGE
    );
}

#[tokio::test]
async fn an_enqueued_job_has_a_queued_record_and_a_stream_entry_that_expire_together() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(&valkey, &[("API_JOB_TTL", "600")]);
    let mut server = valkey.connection().await;
    let job_id = JobId::random();

    store
        .enqueue(&job_id, time("2026-12-24T10:11:12.345Z"))
        .await
        .unwrap();

    let key = format!("slm-ocr:job:{job_id}");
    // The layout of docs/job-store.md, written out.
    let fields: HashMap<String, String> = server.hgetall(&key).await.unwrap();
    assert_eq!(
        fields,
        HashMap::from([
            ("status".to_owned(), "queued".to_owned()),
            (
                "created_at".to_owned(),
                "2026-12-24T10:11:12.345Z".to_owned()
            ),
        ])
    );
    let ttl: i64 = server.ttl(&key).await.unwrap();
    assert!((1..=600).contains(&ttl), "{ttl}");
    let entries: redis::streams::StreamRangeReply =
        server.xrange_all("slm-ocr:jobs").await.unwrap();
    assert_eq!(entries.ids.len(), 1);
    assert_eq!(entries.ids[0].map.len(), 1);
    assert_eq!(
        entries.ids[0].get::<String>("job_id"),
        Some(job_id.to_string())
    );

    assert_eq!(
        store.record(&job_id).await.unwrap(),
        Some(JobRecord {
            created_at: time("2026-12-24T10:11:12.345Z"),
            state: JobState::Queued,
        })
    );
}

#[tokio::test]
async fn every_queued_job_stays_in_the_stream() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(&valkey, &[]);
    let jobs: Vec<String> = (0..5).map(|_| JobId::random().to_string()).collect();

    for job_id in &jobs {
        let job_id = JobId::parse(job_id).unwrap();
        store.enqueue(&job_id, RecordTime::now()).await.unwrap();
    }

    // Nothing trims the stream: a trimmed entry is a job that is never run.
    let entries: redis::streams::StreamRangeReply = valkey
        .connection()
        .await
        .xrange_all("slm-ocr:jobs")
        .await
        .unwrap();
    let queued: Vec<String> = entries
        .ids
        .iter()
        .map(|entry| entry.get("job_id").unwrap())
        .collect();
    assert_eq!(queued, jobs);
}

/// The commands the server runs, as `MONITOR` reports them.
struct Monitor(BufReader<TcpStream>);

impl Monitor {
    fn start(valkey: &Valkey) -> Self {
        let address = valkey.url().replace("redis://", "");
        let mut stream = TcpStream::connect(address).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(30)))
            .unwrap();
        stream.write_all(b"MONITOR\r\n").unwrap();
        let mut monitor = Self(BufReader::new(stream));
        assert_eq!(monitor.line(), "+OK");
        monitor
    }

    fn line(&mut self) -> String {
        let mut line = String::new();
        self.0.read_line(&mut line).unwrap();
        line.trim_end().to_owned()
    }

    /// Each command seen before the one that holds `marker`, as the client that
    /// sent it and the command's name.
    fn commands_until(&mut self, marker: &str) -> Vec<(String, String)> {
        let mut commands = Vec::new();
        loop {
            // As in `+1.5 [0 127.0.0.1:5000] "HSET" "key"`.
            let line = self.line();
            if line.contains(marker) {
                return commands;
            }
            let (before, after) = line.split_once("] \"").unwrap();
            let client = before.rsplit(' ').next().unwrap().to_owned();
            let name = after.split('"').next().unwrap().to_uppercase();
            commands.push((client, name));
        }
    }
}

#[tokio::test]
async fn a_job_is_queued_in_one_transaction() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(&valkey, &[]);
    let mut server = valkey.connection().await;
    let mut monitor = Monitor::start(&valkey);

    store
        .enqueue(&JobId::random(), RecordTime::now())
        .await
        .unwrap();
    let () = redis::cmd("ECHO")
        .arg("enqueued")
        .query_async(&mut server)
        .await
        .unwrap();

    let commands = monitor.commands_until("enqueued");
    let (client, _) = commands
        .iter()
        .find(|(_, name)| name == "XADD")
        .expect("no XADD was seen");
    let sent: Vec<&str> = commands
        .iter()
        .filter(|(sender, _)| sender == client)
        .map(|(_, name)| name.as_str())
        .collect();
    let start = sent
        .iter()
        .position(|name| *name == "MULTI")
        .unwrap_or_else(|| panic!("no MULTI: {sent:?}"));
    assert_eq!(
        sent[start..],
        ["MULTI", "HSET", "EXPIRE", "XADD", "EXEC"],
        "{sent:?}"
    );
}

#[tokio::test]
async fn a_command_that_fails_inside_the_transaction_does_not_undo_the_others() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(&valkey, &[]);
    let mut server = valkey.connection().await;
    let _: () = server.set("slm-ocr:jobs", "not a stream").await.unwrap();
    let job_id = JobId::random();

    let error = store.enqueue(&job_id, RecordTime::now()).await.unwrap_err();

    assert!(error.to_string().contains("WRONGTYPE"), "{error}");
    let record = store.record(&job_id).await.unwrap().unwrap();
    assert_eq!(record.state, JobState::Queued);
}

#[tokio::test]
async fn a_record_in_each_state_reads_back_field_by_field() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(&valkey, &[]);
    let mut server = valkey.connection().await;
    let created_at = time("2026-12-24T10:00:00.000Z");
    let started_at = time("2026-12-24T10:00:01.500Z");
    let finished_at = time("2026-12-24T10:00:09.007Z");
    let states = [
        JobState::Queued,
        JobState::Running { started_at },
        JobState::Succeeded {
            started_at,
            finished_at,
        },
        JobState::Partial {
            started_at,
            finished_at,
        },
        JobState::Failed {
            started_at: Some(started_at),
            finished_at,
            error_message: "no page could be read".to_owned(),
        },
        JobState::Failed {
            started_at: None,
            finished_at,
            error_message: "the document expired".to_owned(),
        },
    ];

    for state in states {
        let record = JobRecord { created_at, state };
        let job_id = JobId::random();
        let _: () = server
            .hset_multiple(format!("slm-ocr:job:{job_id}"), &record.to_fields())
            .await
            .unwrap();

        assert_eq!(store.record(&job_id).await.unwrap(), Some(record));
    }
}

#[tokio::test]
async fn a_record_written_as_the_layout_says_is_read() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(&valkey, &[]);
    let mut server = valkey.connection().await;
    let job_id = JobId::random();
    let _: () = server
        .hset_multiple(
            format!("slm-ocr:job:{job_id}"),
            &[
                ("status", "failed"),
                ("created_at", "2026-12-24T10:00:00.000Z"),
                ("finished_at", "2026-12-24T10:00:09.007Z"),
                ("error_code", "processing_failed"),
                ("error_message", "the document expired"),
            ],
        )
        .await
        .unwrap();

    assert_eq!(
        store.record(&job_id).await.unwrap(),
        Some(JobRecord {
            created_at: time("2026-12-24T10:00:00.000Z"),
            state: JobState::Failed {
                started_at: None,
                finished_at: time("2026-12-24T10:00:09.007Z"),
                error_message: "the document expired".to_owned(),
            },
        })
    );
}

#[tokio::test]
async fn a_job_without_a_record_is_none() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };

    let record = store(&valkey, &[]).record(&JobId::random()).await.unwrap();

    assert_eq!(record, None);
}

#[tokio::test]
async fn a_record_that_cannot_be_read_is_an_error_and_not_a_job() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(&valkey, &[]);
    let mut server = valkey.connection().await;
    let at = "2026-12-24T10:00:00.000Z";
    let records: [&[(&str, &str)]; 9] = [
        &[("status", "done"), ("created_at", at)],
        &[("status", "queued")],
        &[("created_at", at)],
        &[("status", "queued"), ("created_at", "yesterday")],
        &[
            ("status", "queued"),
            ("created_at", "2026-12-24T11:00:00.000+01:00"),
        ],
        &[("status", "running"), ("created_at", at)],
        &[
            ("status", "succeeded"),
            ("created_at", at),
            ("started_at", at),
        ],
        &[
            ("status", "queued"),
            ("created_at", at),
            ("finished_at", at),
        ],
        &[
            ("status", "failed"),
            ("created_at", at),
            ("finished_at", at),
            ("error_code", "out_of_luck"),
            ("error_message", "?"),
        ],
    ];

    for fields in records {
        let job_id = JobId::random();
        let _: () = server
            .hset_multiple(format!("slm-ocr:job:{job_id}"), fields)
            .await
            .unwrap();

        let error = store.record(&job_id).await.unwrap_err();

        assert!(
            matches!(error, StoreError::CorruptRecord { .. }),
            "{fields:?}: {error:?}"
        );
        assert!(error.to_string().contains(&job_id.to_string()), "{error}");
        assert_eq!(
            Problem::for_job(&job_id, &error).status(),
            StatusCode::INTERNAL_SERVER_ERROR
        );
    }

    // A key of the wrong type is no job either.
    let job_id = JobId::random();
    let _: () = server
        .set(format!("slm-ocr:job:{job_id}"), "queued")
        .await
        .unwrap();
    let error = store.record(&job_id).await.unwrap_err();
    assert!(
        matches!(error, StoreError::CorruptRecord { .. }),
        "{error:?}"
    );
}

#[tokio::test]
async fn every_key_starts_with_the_configured_prefix() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(&valkey, &[("API_KEY_PREFIX", "other")]);
    let job_id = JobId::random();

    store.documents().put(&job_id, b"%PDF-", DAY).await.unwrap();
    store.enqueue(&job_id, RecordTime::now()).await.unwrap();

    let mut server = valkey.connection().await;
    let mut keys: Vec<String> = server.keys("*").await.unwrap();
    keys.sort();
    assert_eq!(
        keys,
        [
            format!("other:job:{job_id}"),
            format!("other:job:{job_id}:document"),
            "other:jobs".to_owned(),
        ]
    );
}

async fn setting(valkey: &Valkey, name: &str) -> String {
    let mut server = valkey.connection().await;
    let values: HashMap<String, String> = redis::cmd("CONFIG")
        .arg("GET")
        .arg(name)
        .query_async(&mut server)
        .await
        .unwrap();
    values[name].clone()
}

#[tokio::test]
async fn the_compose_service_is_bounded_and_evicts_nothing() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };

    assert_eq!(setting(&valkey, "maxmemory-policy").await, "noeviction");
    assert_eq!(setting(&valkey, "maxmemory").await, "536870912");
}

/// Fields of `INFO memory`.
async fn memory(server: &mut redis::aio::MultiplexedConnection, field: &str) -> u64 {
    let info: redis::InfoDict = redis::cmd("INFO")
        .arg("memory")
        .query_async(server)
        .await
        .unwrap();
    info.get(field).unwrap()
}

#[tokio::test]
async fn new_documents_are_refused_while_the_server_still_takes_writes() {
    let Some(valkey) = Valkey::start_with_maxmemory("16mb").await else {
        return;
    };
    let store = store(&valkey, &[]);
    let documents = store.documents();
    let mut server = valkey.connection().await;

    // One after another, well within the second a memory reading is kept.
    let mut admitted = Vec::new();
    let error = loop {
        assert!(admitted.len() < 16, "16 MiB were taken by a 16 MiB server");
        let job_id = JobId::random();
        match documents.put(&job_id, &document(1 << 20), DAY).await {
            Ok(()) => admitted.push(job_id),
            Err(error) => break error,
        }
    };

    assert!(matches!(error, StoreError::MemoryShort { .. }), "{error:?}");
    let problem = Problem::for_job(&JobId::random(), &error);
    assert_eq!(problem.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(problem.code(), Some("service_unavailable"));
    // The server itself has room left: it takes a plain write, and the jobs
    // whose documents it took can still be queued.
    assert!(memory(&mut server, "used_memory").await < 16 << 20);
    let () = server.set("probe", "x").await.unwrap();
    assert!(admitted.len() >= 4, "{}", admitted.len());
    for job_id in &admitted {
        store.enqueue(job_id, RecordTime::now()).await.unwrap();
    }
}

#[tokio::test]
async fn the_mark_is_the_configured_share_of_maxmemory_and_is_read_again() {
    let Some(valkey) = Valkey::start_with_maxmemory("16mb").await else {
        return;
    };
    let half = store(&valkey, &[("API_REDIS_HIGH_WATER", "0.5")]);
    let most = store(&valkey, &[]);
    let mut server = valkey.connection().await;
    half.documents()
        .put(&JobId::random(), b"%PDF-", DAY)
        .await
        .unwrap();

    // Past half of the limit, under four fifths of it, in pieces small enough
    // that the connection's own buffers stay small.
    for piece in 0..6 {
        let () = server
            .set(format!("filler:{piece}"), document(1 << 20))
            .await
            .unwrap();
    }
    let used = memory(&mut server, "used_memory").await;
    assert!((8 << 20..13 << 20).contains(&used), "{used}");
    tokio::time::sleep(Duration::from_millis(1100)).await;

    let error = half
        .documents()
        .put(&JobId::random(), b"%PDF-", DAY)
        .await
        .unwrap_err();
    assert!(matches!(error, StoreError::MemoryShort { .. }), "{error:?}");
    most.documents()
        .put(&JobId::random(), b"%PDF-", DAY)
        .await
        .unwrap();
}

#[tokio::test]
async fn a_server_without_a_memory_limit_is_not_checked() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let () = redis::cmd("CONFIG")
        .arg("SET")
        .arg("maxmemory")
        .arg("0")
        .query_async(&mut valkey.connection().await)
        .await
        .unwrap();
    let store = store(&valkey, &[("API_REDIS_HIGH_WATER", "0.000001")]);

    store
        .documents()
        .put(&JobId::random(), b"%PDF-", DAY)
        .await
        .unwrap();
}

#[tokio::test]
async fn the_server_is_asked_for_its_memory_at_most_once_a_second() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let documents = store(&valkey, &[]).documents();
    let mut server = valkey.connection().await;
    let () = redis::cmd("CONFIG")
        .arg("RESETSTAT")
        .query_async(&mut server)
        .await
        .unwrap();

    let started = Instant::now();
    for _ in 0..50 {
        documents
            .put(&JobId::random(), b"%PDF-", DAY)
            .await
            .unwrap();
    }
    let seconds = started.elapsed().as_secs();

    let stats: redis::InfoDict = redis::cmd("INFO")
        .arg("commandstats")
        .query_async(&mut server)
        .await
        .unwrap();
    // As in `calls=1,usec=20,...`.
    let line: String = stats.get("cmdstat_info").expect("INFO was never asked");
    let calls: u64 = line
        .strip_prefix("calls=")
        .and_then(|rest| rest.split(',').next())
        .unwrap()
        .parse()
        .unwrap();
    assert!((1..=1 + seconds).contains(&calls), "{calls} in {seconds} s");
}

#[tokio::test]
async fn a_full_server_refuses_the_write_and_keeps_what_it_has() {
    let Some(valkey) = Valkey::start_with_maxmemory("8mb").await else {
        return;
    };
    assert_eq!(setting(&valkey, "maxmemory").await, "8388608");
    let store = store(&valkey, &[]);
    let documents = store.documents();
    let mut server = valkey.connection().await;
    let kept = JobId::random();
    documents.put(&kept, &document(1024), DAY).await.unwrap();
    store.enqueue(&kept, RecordTime::now()).await.unwrap();

    let over: redis::RedisResult<()> = server.set("over", document(16 << 20)).await;
    assert_eq!(over.unwrap_err().code(), Some("OOM"));

    // The server is now over its limit. A queued job is not checked for memory,
    // so this is the server's own refusal of the whole transaction.
    let () = redis::cmd("CONFIG")
        .arg("SET")
        .arg("maxmemory")
        .arg("1mb")
        .query_async(&mut server)
        .await
        .unwrap();
    let late = JobId::random();
    let error = store.enqueue(&late, RecordTime::now()).await.unwrap_err();
    assert!(error.to_string().contains("OOM"), "{error}");
    let problem = Problem::for_job(&late, &error);
    assert_eq!(problem.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(problem.code(), Some("service_unavailable"));
    assert_eq!(store.record(&late).await.unwrap(), None);
    let entries: usize = server.xlen("slm-ocr:jobs").await.unwrap();
    assert_eq!(entries, 1);

    assert_eq!(documents.get(&kept).await.unwrap(), Some(document(1024)));
    assert!(store.record(&kept).await.unwrap().is_some());
}

/// The server's `total_connections_received`.
async fn connections_received(server: &mut redis::aio::MultiplexedConnection) -> u64 {
    let info: redis::InfoDict = redis::cmd("INFO")
        .arg("stats")
        .query_async(server)
        .await
        .unwrap();
    info.get("total_connections_received").unwrap()
}

#[tokio::test(flavor = "multi_thread")]
async fn operations_reuse_the_pooled_connections() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(&valkey, &[("API_REDIS_POOL_SIZE", "4")]);
    let mut server = valkey.connection().await;
    let before = connections_received(&mut server).await;

    for _ in 0..10 {
        let mut running = JoinSet::new();
        for _ in 0..20 {
            let store = store.clone();
            running.spawn(async move {
                let job_id = JobId::random();
                store.documents().put(&job_id, &document(4096), DAY).await
            });
        }
        while let Some(result) = running.join_next().await {
            result.unwrap().unwrap();
        }
    }

    let opened = connections_received(&mut server).await - before;
    assert!((1..=4).contains(&opened), "{opened} connections opened");
}

#[tokio::test]
async fn an_operation_that_gets_no_connection_in_time_fails_as_unavailable() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(
        &valkey,
        &[
            ("API_REDIS_POOL_SIZE", "2"),
            ("API_REDIS_POOL_TIMEOUT", "1"),
        ],
    );
    let _held = [
        store.connection().await.unwrap(),
        store.connection().await.unwrap(),
    ];

    let error = tokio::time::timeout(Duration::from_secs(5), store.record(&JobId::random()))
        .await
        .expect("the wait for a connection is not bounded")
        .unwrap_err();

    assert!(matches!(error, StoreError::PoolTimeout), "{error:?}");
    let problem = Problem::for_job(&JobId::random(), &error);
    assert_eq!(problem.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(problem.code(), Some("service_unavailable"));
}

#[tokio::test]
async fn a_server_that_stops_answering_is_waited_for_no_longer_than_the_pool_may() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let store = store(
        &valkey,
        &[
            ("API_REDIS_POOL_SIZE", "4"),
            ("API_REDIS_POOL_TIMEOUT", "2"),
        ],
    );
    // Four connections, open and idle.
    let mut warm = Vec::new();
    for _ in 0..4 {
        warm.push(store.connection().await.unwrap());
    }
    drop(warm);

    let paused = valkey.pause();
    let asked = Instant::now();
    let error = tokio::time::timeout(Duration::from_secs(20), store.record(&JobId::random()))
        .await
        .expect("the wait for a connection is not bounded")
        .unwrap_err();
    let took = asked.elapsed();

    assert!(matches!(error, StoreError::PoolTimeout), "{error:?}");
    // The pool's 2 s, and slack for a busy machine.
    assert!(took < Duration::from_secs(4), "{took:?}");
    drop(paused);
    assert_eq!(store.record(&JobId::random()).await.unwrap(), None);
}

#[tokio::test]
async fn an_unreachable_server_is_unavailable() {
    let url = format!("redis://127.0.0.1:{}", support::free_port());
    let store = JobStore::new(&config(&url, &[])).unwrap();

    let job_id = JobId::random();
    let error = store.record(&job_id).await.unwrap_err();

    assert_eq!(
        Problem::for_job(&job_id, &error).status(),
        StatusCode::SERVICE_UNAVAILABLE
    );
}
