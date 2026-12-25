//! Admission of new documents: refused while the server's memory is at or over
//! a share of its limit, `API_REDIS_HIGH_WATER`, so that new documents are
//! turned away before the server refuses writes.

use std::sync::Arc;
use std::time::{Duration, Instant};

use redis::InfoDict;
use tokio::sync::Mutex;

use super::{Connections, StoreError};

/// How long one reading of the server's memory is used.
const READING_LIFETIME: Duration = Duration::from_secs(1);

/// The server's memory, from `INFO memory`.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Memory {
    pub(crate) used: u64,
    /// 0 when the server has no limit.
    pub(crate) max: u64,
}

impl Memory {
    /// The memory that an answer of `INFO memory` says.
    pub(super) fn from_info(info: &InfoDict) -> Result<Self, StoreError> {
        let field = |name: &str| {
            info.get::<u64>(name)
                .ok_or_else(|| StoreError::MemoryUnread(format!("INFO memory has no {name}")))
        };
        Ok(Self {
            used: field("used_memory")?,
            max: field("maxmemory")?,
        })
    }
}

#[derive(Debug)]
struct Reading {
    taken: Instant,
    /// Why the server could not be asked, where it could not.
    memory: Result<Memory, String>,
    /// The memory of the documents admitted since, which the reading does not
    /// count.
    admitted: u64,
}

/// Shared by every clone of the store, so that one process reads the server's
/// memory once a second.
#[derive(Debug, Clone)]
pub(super) struct Admission {
    high_water: f64,
    reading: Arc<Mutex<Option<Reading>>>,
}

impl Admission {
    pub(super) fn new(high_water: f64) -> Self {
        Self {
            high_water,
            reading: Arc::default(),
        }
    }

    /// Admit a document of `size` bytes, or say why not.
    pub(super) async fn admit(
        &self,
        connections: &Connections,
        size: usize,
    ) -> Result<(), StoreError> {
        // Held while the server is asked, so that one caller asks and the
        // others use its answer.
        let mut reading = self.reading.lock().await;
        let reading = match &mut *reading {
            Some(last) if last.taken.elapsed() < READING_LIFETIME => last,
            stale => {
                let memory = read(connections).await.map_err(|error| error.to_string());
                // Dated from the answer, a failure too: those that waited for
                // it do not ask a server that does not answer, one by one.
                stale.insert(Reading {
                    taken: Instant::now(),
                    memory,
                    admitted: 0,
                })
            }
        };
        let memory = reading
            .memory
            .as_ref()
            .map_err(|reason| StoreError::MemoryUnread(reason.clone()))?;
        let used = memory.used.saturating_add(reading.admitted);
        if memory.max > 0 && reaches(used, memory.max, self.high_water) {
            return Err(StoreError::MemoryShort {
                used,
                max: memory.max,
            });
        }
        reading.admitted = reading.admitted.saturating_add(allocated(size));
        Ok(())
    }
}

/// The most the server's allocator takes for a value of `size` bytes: its size
/// classes are a quarter of a power of two apart, so a quarter more at worst.
fn allocated(size: usize) -> u64 {
    let size = size as u64;
    size.saturating_add(size / 4)
}

/// Whether `used` is at or over the share `high_water` of `max`.
#[expect(
    clippy::cast_precision_loss,
    reason = "exact to 2^53 bytes, far past any server's memory"
)]
fn reaches(used: u64, max: u64, high_water: f64) -> bool {
    used as f64 >= max as f64 * high_water
}

async fn read(connections: &Connections) -> Result<Memory, StoreError> {
    let mut connection = connections.get().await?;
    let info: InfoDict = redis::cmd("INFO")
        .arg("memory")
        .query_async(&mut connection)
        .await?;
    Memory::from_info(&info)
}
