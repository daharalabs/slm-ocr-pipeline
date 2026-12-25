//! What the job store holds of the queue, and of its memory, as the metrics
//! show it (C105). Read when asked, on connections of their own, so that a
//! scrape takes none from the requests.

use std::time::Duration;

use redis::streams::StreamPendingReply;
use redis::{FromRedisValue, InfoDict, RedisResult, Value};

use super::admission::Memory;
use super::keys::GROUP;
use super::{JobStore, StoreError};

/// The longest a reading may take, getting a connection and all.
pub(super) const READING_LIMIT: Duration = Duration::from_secs(1);

/// One reading. What could not be read is `None`.
#[derive(Debug, Default)]
pub(crate) struct Queue {
    /// The jobs unfinished: the job stream's length.
    pub(crate) unfinished: Option<u64>,
    /// The entries of the job stream that a consumer holds.
    pub(crate) pending: Option<u64>,
    /// The dead-letter stream's length.
    pub(crate) dead_lettered: Option<u64>,
    /// The server's memory.
    pub(crate) memory: Option<Memory>,
}

impl Queue {
    /// Whether everything was read.
    pub(crate) fn is_complete(&self) -> bool {
        self.unfinished.is_some()
            && self.pending.is_some()
            && self.dead_lettered.is_some()
            && self.memory.is_some()
    }
}

impl JobStore {
    /// Read the queue and the memory, within [`READING_LIMIT`].
    ///
    /// Beside what was read comes why the rest, if any, was not: the first
    /// cause, for the log.
    pub(crate) async fn queue(&self) -> (Queue, Option<String>) {
        let mut queue = Queue::default();
        let read = tokio::time::timeout(READING_LIMIT, self.read_queue(&mut queue)).await;
        let failure = match read {
            Ok(read) => read.err().map(|error| error.to_string()),
            Err(_) => Some(format!(
                "the job store did not answer within {READING_LIMIT:?}"
            )),
        };
        (queue, failure)
    }

    /// Fill `queue` from one round trip, a failed read leaving its place empty
    /// and the others filled.
    async fn read_queue(&self, queue: &mut Queue) -> Result<(), StoreError> {
        let mut connection = self.readings.get().await?;
        let stream = self.keys.stream();
        let replies: Vec<RedisResult<Value>> = redis::pipe()
            .cmd("XLEN")
            .arg(&stream)
            .cmd("XPENDING")
            .arg(&stream)
            .arg(GROUP)
            .cmd("XLEN")
            .arg(self.keys.dead_letters())
            .cmd("INFO")
            .arg("memory")
            .ignore_errors()
            .query_async(&mut connection)
            .await?;
        let Ok([unfinished, pending, dead_lettered, memory]) = <[_; 4]>::try_from(replies) else {
            return Err(StoreError::Pool("a reply is missing".to_owned()));
        };
        let mut failure = None;
        queue.unfinished = read(unfinished, &mut failure);
        queue.pending = match pending {
            // With no stream, or no group, nothing is held by anyone.
            Err(error) if error.code() == Some("NOGROUP") => Some(0),
            pending => {
                read::<StreamPendingReply>(pending, &mut failure).map(|reply| reply.count() as u64)
            }
        };
        queue.dead_lettered = read(dead_lettered, &mut failure);
        queue.memory = read::<InfoDict>(memory, &mut failure).and_then(|info| {
            Memory::from_info(&info)
                .map_err(|error| failure.get_or_insert(error))
                .ok()
        });
        failure.map_or(Ok(()), Err)
    }
}

/// The reply as `T`, or `None` with why kept in `failure`.
fn read<T: FromRedisValue>(
    reply: RedisResult<Value>,
    failure: &mut Option<StoreError>,
) -> Option<T> {
    reply
        .and_then(|value| Ok(redis::from_redis_value(value)?))
        .map_err(|error| failure.get_or_insert(StoreError::Server(error)))
        .ok()
}
