//! The keys of the job store, as `docs/job-store.md` lays them out.

use super::record::JobId;

/// The consumer group the workers read the job stream through.
pub(super) const GROUP: &str = "workers";

/// The kinds of key the API uses. Every key it builds is one of these.
#[derive(Debug, Clone, Copy)]
enum Key {
    /// A job's record.
    Record,
    /// A job's document.
    Document,
    /// A job's result.
    Result,
    /// The job stream.
    Stream,
    /// The dead-letter stream, which the workers write.
    DeadLetters,
}

impl Key {
    const ALL: [Self; 5] = [
        Self::Record,
        Self::Document,
        Self::Result,
        Self::Stream,
        Self::DeadLetters,
    ];

    /// The key without its prefix, with `<job_id>` for the job's ID.
    fn template(self) -> &'static str {
        match self {
            Self::Record => "job:<job_id>",
            Self::Document => "job:<job_id>:document",
            Self::Result => "job:<job_id>:result",
            Self::Stream => "jobs",
            Self::DeadLetters => "jobs:dead",
        }
    }
}

#[derive(Debug, Clone)]
pub(super) struct Keys {
    prefix: String,
}

impl Keys {
    pub(super) fn new(prefix: String) -> Self {
        Self { prefix }
    }

    pub(super) fn record(&self, job_id: &JobId) -> String {
        self.of_job(Key::Record, job_id)
    }

    pub(super) fn document(&self, job_id: &JobId) -> String {
        self.of_job(Key::Document, job_id)
    }

    pub(super) fn result(&self, job_id: &JobId) -> String {
        self.of_job(Key::Result, job_id)
    }

    pub(super) fn stream(&self) -> String {
        self.named(Key::Stream)
    }

    pub(super) fn dead_letters(&self) -> String {
        self.named(Key::DeadLetters)
    }

    /// Every kind of key, as `<prefix>:job:<job_id>` and the like.
    pub(super) fn templates(&self) -> Vec<String> {
        Key::ALL.into_iter().map(|key| self.named(key)).collect()
    }

    fn named(&self, key: Key) -> String {
        format!("{}:{}", self.prefix, key.template())
    }

    fn of_job(&self, key: Key, job_id: &JobId) -> String {
        self.named(key).replace("<job_id>", job_id.as_str())
    }
}
