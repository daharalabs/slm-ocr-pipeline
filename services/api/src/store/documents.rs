//! The storage interface for documents (D8), and its Redis backend.

use std::future::Future;
use std::time::Duration;

use super::admission::Admission;
use super::keys::Keys;
use super::record::JobId;
use super::{Connections, StoreError};

/// The most bytes a document may have: 10 MiB.
pub const MAX_DOCUMENT_BYTES: usize = 10 * 1024 * 1024;

/// Where documents are kept, one for each job. A backend keeps the bytes as they
/// are given.
pub trait DocumentStore {
    /// Keep `document` for the job, for `expiry`: whole seconds, at least one.
    /// This is the first write of a submission, so a backend refuses it here
    /// when there is no room for a new job.
    fn put(
        &self,
        job_id: &JobId,
        document: &[u8],
        expiry: Duration,
    ) -> impl Future<Output = Result<(), StoreError>> + Send;

    /// The job's document, or `None` if there is none or it has expired.
    fn get(
        &self,
        job_id: &JobId,
    ) -> impl Future<Output = Result<Option<Vec<u8>>, StoreError>> + Send;

    /// Remove the job's document, if there is one.
    fn delete(&self, job_id: &JobId) -> impl Future<Output = Result<(), StoreError>> + Send;
}

/// Documents as raw bytes in the job store's server (R5).
#[derive(Debug, Clone)]
pub struct RedisDocuments {
    pub(super) connections: Connections,
    pub(super) keys: Keys,
    pub(super) admission: Admission,
}

impl DocumentStore for RedisDocuments {
    async fn put(
        &self,
        job_id: &JobId,
        document: &[u8],
        expiry: Duration,
    ) -> Result<(), StoreError> {
        if document.len() > MAX_DOCUMENT_BYTES {
            return Err(StoreError::DocumentTooLarge {
                size: document.len(),
            });
        }
        self.admission
            .admit(&self.connections, document.len())
            .await?;
        let mut connection = self.connections.get().await?;
        let () = redis::cmd("SET")
            .arg(self.keys.document(job_id))
            .arg(document)
            .arg("EX")
            .arg(expiry.as_secs())
            .query_async(&mut connection)
            .await?;
        Ok(())
    }

    async fn get(&self, job_id: &JobId) -> Result<Option<Vec<u8>>, StoreError> {
        let mut connection = self.connections.get().await?;
        Ok(redis::cmd("GET")
            .arg(self.keys.document(job_id))
            .query_async(&mut connection)
            .await?)
    }

    async fn delete(&self, job_id: &JobId) -> Result<(), StoreError> {
        let mut connection = self.connections.get().await?;
        let () = redis::cmd("DEL")
            .arg(self.keys.document(job_id))
            .query_async(&mut connection)
            .await?;
        Ok(())
    }
}
