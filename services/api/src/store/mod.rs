//! The job store: its connections, the job record, the job stream, the storage
//! of documents and the readings for the metrics. `docs/job-store.md` lays it
//! out; the worker follows the same page.

mod admission;
mod documents;
mod keys;
mod queue;
mod record;

use std::collections::HashMap;
use std::time::Duration;

use deadpool_redis::{Connection, Manager, Pool, PoolError, Runtime};
use redis::AsyncConnectionConfig;
use redis::streams::StreamInfoGroupsReply;

use admission::Admission;
pub use documents::{DocumentStore, MAX_DOCUMENT_BYTES, RedisDocuments};
use keys::{GROUP, Keys};
pub(crate) use queue::Queue;
pub(crate) use record::PROCESSING_FAILED;
pub use record::{JobId, JobRecord, JobState, RecordTime};

use crate::config::Config;

/// The longest a new connection may take.
const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);

/// The longest the server may take to answer a command. The client's own default,
/// 0.5 s, is too short: writing a 10 MiB document took up to 1 s on a busy
/// development machine. This is for a server that has stopped answering;
/// readiness has a shorter limit of its own.
const RESPONSE_TIMEOUT: Duration = Duration::from_secs(30);

/// The longest the check of an idle connection may take before it is handed out
/// again. It is one `PING`; a connection that does not answer it is discarded.
const RECYCLE_TIMEOUT: Duration = Duration::from_secs(1);

/// The connections that the metrics' readings have, apart from the pool of the
/// requests: two, so that two scrapers at once do not wait for each other.
const READING_CONNECTIONS: usize = 2;

/// Why the job store could not do what was asked.
#[derive(Debug, thiserror::Error)]
pub enum StoreError {
    /// No connection was ready for as long as the pool may wait: every one
    /// stayed in use, or the server did not answer.
    #[error("no connection to the job store was ready in time")]
    PoolTimeout,
    /// The pool failed otherwise.
    #[error("the job store's pool failed: {0}")]
    Pool(String),
    /// The server could not be reached, did not answer, or refused the command,
    /// as a full server refuses a write.
    #[error("the job store did not do it: {0}")]
    Server(#[from] redis::RedisError),
    /// The server's memory is at or over the mark for new documents.
    #[error("the job store uses {used} of its {max} bytes, at or over the mark for new documents")]
    MemoryShort {
        /// The bytes in use, with those admitted since they were read.
        used: u64,
        /// The server's `maxmemory`.
        max: u64,
    },
    /// The server's memory could not be read, so no document is admitted.
    #[error("the job store's memory could not be read: {0}")]
    MemoryUnread(String),
    /// As many jobs are unfinished as may be, so no new one is taken.
    #[error("{unfinished} jobs are unfinished, at or over the limit of {limit}")]
    TooManyUnfinished {
        /// The job stream's length.
        unfinished: u64,
        /// `API_MAX_UNFINISHED`.
        limit: u64,
    },
    /// A job's record is not one the layout allows.
    #[error("the record of job {job_id} cannot be read: {reason}")]
    CorruptRecord {
        /// The job.
        job_id: JobId,
        /// What is wrong with the record.
        reason: String,
    },
    /// What is under a job's result key is not a result the layout allows.
    #[error("the result of job {job_id} cannot be read: {reason}")]
    CorruptResult {
        /// The job.
        job_id: JobId,
        /// What is wrong with the result.
        reason: String,
    },
    /// A document is over [`MAX_DOCUMENT_BYTES`].
    #[error("the document is {size} bytes, over the limit of {MAX_DOCUMENT_BYTES}")]
    DocumentTooLarge {
        /// Its size in bytes.
        size: usize,
    },
}

impl From<PoolError> for StoreError {
    fn from(error: PoolError) -> Self {
        match error {
            PoolError::Timeout(_) => Self::PoolTimeout,
            PoolError::Backend(error) => Self::Server(error),
            other => Self::Pool(other.to_string()),
        }
    }
}

/// A pool of connections to the job store.
#[derive(Debug, Clone)]
struct Connections {
    pool: Pool,
    /// The longest getting a connection may take, all told. The pool's own wait
    /// timeout covers only the wait for a free slot; after it come the check of
    /// an idle connection and, where that fails, the next one or a new one.
    limit: Duration,
}

impl Connections {
    /// At most `size` connections to the server that `config` names, each got
    /// within `limit`. None is opened yet.
    fn new(config: &Config, size: usize, limit: Duration) -> Result<Self, StoreError> {
        let manager = Manager::new_with_config(
            config.redis_url.expose(),
            AsyncConnectionConfig::new()
                .set_connection_timeout(Some(CONNECT_TIMEOUT))
                .set_response_timeout(Some(RESPONSE_TIMEOUT)),
        )?;
        let pool = Pool::builder(manager)
            .max_size(size)
            .wait_timeout(Some(limit))
            .create_timeout(Some(CONNECT_TIMEOUT))
            .recycle_timeout(Some(RECYCLE_TIMEOUT))
            .runtime(Runtime::Tokio1)
            .build()
            .map_err(|error| StoreError::Pool(error.to_string()))?;
        Ok(Self { pool, limit })
    }

    async fn get(&self) -> Result<Connection, StoreError> {
        match tokio::time::timeout(self.limit, self.pool.get()).await {
            Ok(connection) => Ok(connection?),
            Err(_) => Err(StoreError::PoolTimeout),
        }
    }
}

/// What a failed read of one of the job's keys means: a key of the wrong type
/// is stored data that cannot be read, which no retry will change. `corrupt`
/// says which data that is.
fn unreadable(error: redis::RedisError, corrupt: impl FnOnce() -> StoreError) -> StoreError {
    if error.code() == Some("WRONGTYPE") {
        corrupt()
    } else {
        StoreError::Server(error)
    }
}

fn corrupt(job_id: &JobId, reason: String) -> StoreError {
    StoreError::CorruptRecord {
        job_id: job_id.clone(),
        reason,
    }
}

/// The job store.
#[derive(Debug, Clone)]
pub struct JobStore {
    /// The one pool of the requests (R6).
    connections: Connections,
    /// The metrics' own.
    readings: Connections,
    keys: Keys,
    job_ttl: Duration,
    admission: Admission,
    max_unfinished: u64,
}

impl JobStore {
    /// The store that `config` describes. No connection is opened yet.
    ///
    /// # Errors
    ///
    /// The URL or the pool's settings cannot be used.
    pub fn new(config: &Config) -> Result<Self, StoreError> {
        Ok(Self {
            connections: Connections::new(
                config,
                config.redis_pool_size,
                config.redis_pool_timeout,
            )?,
            readings: Connections::new(config, READING_CONNECTIONS, queue::READING_LIMIT)?,
            keys: Keys::new(config.key_prefix.clone()),
            job_ttl: config.job_ttl,
            admission: Admission::new(config.redis_high_water),
            max_unfinished: config.max_unfinished.into(),
        })
    }

    /// A connection from the pool, returned to it when dropped.
    ///
    /// # Errors
    ///
    /// None became free in time, or a new one could not be opened.
    pub async fn connection(&self) -> Result<Connection, StoreError> {
        self.connections.get().await
    }

    /// The storage of documents, in the same server and the same pool.
    #[must_use]
    pub fn documents(&self) -> RedisDocuments {
        RedisDocuments {
            connections: self.connections.clone(),
            keys: self.keys.clone(),
            admission: self.admission.clone(),
        }
    }

    /// Every kind of key the store uses, as `<prefix>:job:<job_id>` and the
    /// like.
    #[must_use]
    pub fn key_templates(&self) -> Vec<String> {
        self.keys.templates()
    }

    /// Take `document` as the new job `job_id` (C34): the document first,
    /// through the storage of documents, then the record and the stream entry
    /// together, each key of the job with its expiry. Nothing is written when as
    /// many jobs are unfinished as may be (C90).
    ///
    /// # Errors
    ///
    /// Too many jobs are unfinished, or their number could not be read, or the
    /// document or the job could not be written, as [`DocumentStore::put`]
    /// and [`JobStore::enqueue`] say. A document that was written is then left
    /// to expire.
    pub async fn submit(&self, job_id: &JobId, document: &[u8]) -> Result<(), StoreError> {
        self.room_for_a_job().await?;
        self.documents().put(job_id, document, self.job_ttl).await?;
        self.enqueue(job_id, RecordTime::now()).await
    }

    /// Refuse a new job when the jobs unfinished, which are the entries of the
    /// job stream, are at or over `API_MAX_UNFINISHED`. The number is read for
    /// each submission, so it is never stale; but the check and the write are
    /// not one step, so submissions in progress at once can all pass it.
    /// `XLEN` is a read, which a server over its `maxmemory` still answers.
    async fn room_for_a_job(&self) -> Result<(), StoreError> {
        let mut connection = self.connections.get().await?;
        let unfinished: u64 = redis::cmd("XLEN")
            .arg(self.keys.stream())
            .query_async(&mut connection)
            .await?;
        if unfinished >= self.max_unfinished {
            return Err(StoreError::TooManyUnfinished {
                unfinished,
                limit: self.max_unfinished,
            });
        }
        Ok(())
    }

    /// Queue a job: write its record, with its expiry, and add it to the job
    /// stream, in one transaction. The document is written first, through
    /// [`DocumentStore::put`], so that a job in the stream has one. Memory is
    /// not checked here: the submission was admitted with its document.
    ///
    /// # Errors
    ///
    /// The server could not be reached or refused the write. A refusal while the
    /// commands are queued, as a full server's (`OOM`), discards the whole
    /// transaction, and then there is neither a record nor an entry. Other
    /// errors promise less: a command that fails while the transaction runs does
    /// not undo the others, and a reply lost after `EXEC` leaves the job queued.
    pub async fn enqueue(&self, job_id: &JobId, created_at: RecordTime) -> Result<(), StoreError> {
        let record = JobRecord {
            created_at,
            state: JobState::Queued,
        };
        let key = self.keys.record(job_id);
        let mut connection = self.connections.get().await?;
        let () = redis::pipe()
            .atomic()
            .cmd("HSET")
            .arg(&key)
            .arg(record.to_fields())
            .ignore()
            .cmd("EXPIRE")
            .arg(&key)
            .arg(self.job_ttl.as_secs())
            .ignore()
            .cmd("XADD")
            .arg(self.keys.stream())
            .arg("*")
            .arg("job_id")
            .arg(job_id.as_str())
            .ignore()
            .query_async(&mut connection)
            .await?;
        tracing::info!(job_id = %job_id, "the job is queued");
        Ok(())
    }

    /// The job's record, or `None` if there is none or it has expired. Only the
    /// record's key is read.
    ///
    /// # Errors
    ///
    /// The server could not be reached, or what is there is not a job record.
    pub async fn record(&self, job_id: &JobId) -> Result<Option<JobRecord>, StoreError> {
        let mut connection = self.connections.get().await?;
        let fields: HashMap<Vec<u8>, Vec<u8>> = redis::cmd("HGETALL")
            .arg(self.keys.record(job_id))
            .query_async(&mut connection)
            .await
            .map_err(|error| {
                unreadable(error, || {
                    corrupt(job_id, "the key does not hold a hash".to_owned())
                })
            })?;
        if fields.is_empty() {
            return Ok(None);
        }
        JobRecord::from_fields(&fields)
            .map(Some)
            .map_err(|reason| corrupt(job_id, reason))
    }

    /// The job's result, as the worker wrote it, or `None` if there is none or
    /// it has expired.
    ///
    /// # Errors
    ///
    /// The server could not be reached, or what is there is not a string.
    pub async fn result(&self, job_id: &JobId) -> Result<Option<Vec<u8>>, StoreError> {
        let mut connection = self.connections.get().await?;
        redis::cmd("GET")
            .arg(self.keys.result(job_id))
            .query_async(&mut connection)
            .await
            .map_err(|error| {
                unreadable(error, || StoreError::CorruptResult {
                    job_id: job_id.clone(),
                    reason: "the result key does not hold a string".to_owned(),
                })
            })
    }

    /// Ask the server to answer.
    ///
    /// # Errors
    ///
    /// It did not.
    pub async fn ping(&self) -> Result<(), StoreError> {
        let mut connection = self.connections.get().await?;
        let () = redis::cmd("PING").query_async(&mut connection).await?;
        Ok(())
    }

    /// Create the workers' consumer group, from the start of the stream, if it is
    /// not there; `true` when this created it. It looks first, because a full
    /// server refuses `XGROUP CREATE` even when the group exists.
    ///
    /// # Errors
    ///
    /// The server could not be reached or refused to create the group.
    pub async fn ensure_group(&self) -> Result<bool, StoreError> {
        let stream = self.keys.stream();
        let mut connection = self.connections.get().await?;
        let groups = redis::cmd("XINFO")
            .arg("GROUPS")
            .arg(&stream)
            .query_async::<StreamInfoGroupsReply>(&mut connection)
            .await;
        match groups {
            Ok(reply) if reply.groups.iter().any(|group| group.name == GROUP) => {
                return Ok(false);
            }
            Ok(_) => {}
            // There is no stream yet.
            Err(error) if error.detail().is_some_and(|d| d.contains("no such key")) => {}
            Err(error) => return Err(error.into()),
        }
        let created = redis::cmd("XGROUP")
            .arg("CREATE")
            .arg(&stream)
            .arg(GROUP)
            // From the start, so that entries added before are delivered.
            .arg("0")
            .arg("MKSTREAM")
            .query_async::<()>(&mut connection)
            .await;
        match created {
            Ok(()) => Ok(true),
            // Another process created it in between.
            Err(error) if error.code() == Some("BUSYGROUP") => Ok(false),
            Err(error) => Err(error.into()),
        }
    }
}
