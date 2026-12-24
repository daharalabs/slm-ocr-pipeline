//! A job's ID and record, and the record as the fields of a hash.

use std::collections::HashMap;
use std::fmt;

use jiff::Timestamp;
use serde::{Serialize, Serializer};
use uuid::Uuid;

/// The only error code a failed job carries.
pub(crate) const PROCESSING_FAILED: &str = "processing_failed";

/// A job's ID: one or more of the letters A to Z, digits, `_` and `-`, as the
/// contract's pattern has it, so that it cannot reach another job's keys.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct JobId(String);

impl JobId {
    /// A new ID: a random UUID, which cannot be guessed.
    #[must_use]
    pub fn random() -> Self {
        Self(Uuid::new_v4().hyphenated().to_string())
    }

    /// The ID `text`, or `None` if it does not match the contract's pattern.
    #[must_use]
    pub fn parse(text: &str) -> Option<Self> {
        let allowed = |byte: u8| byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-';
        (!text.is_empty() && text.bytes().all(allowed)).then(|| Self(text.to_owned()))
    }

    /// The ID as text.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Display for JobId {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(&self.0)
    }
}

/// A time as a record holds it: RFC 3339 in UTC, to the millisecond, ending in
/// `Z`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct RecordTime(Timestamp);

impl RecordTime {
    /// The time now.
    #[must_use]
    pub fn now() -> Self {
        Self::to_the_millisecond(Timestamp::now())
    }

    /// The time `text` names, or `None` if it is not an RFC 3339 time ending in
    /// `Z`. What is finer than a millisecond is dropped.
    #[must_use]
    pub fn parse(text: &str) -> Option<Self> {
        if !text.ends_with('Z') {
            return None;
        }
        text.parse().ok().map(Self::to_the_millisecond)
    }

    fn to_the_millisecond(time: Timestamp) -> Self {
        // A time's own millisecond is always in range.
        Self(Timestamp::from_millisecond(time.as_millisecond()).unwrap_or(time))
    }
}

impl Serialize for RecordTime {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.collect_str(self)
    }
}

impl fmt::Display for RecordTime {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(formatter, "{:.3}", self.0)
    }
}

/// A job record.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct JobRecord {
    /// When the document was accepted. The API writes it.
    pub created_at: RecordTime,
    /// The job's status, with what that status has.
    pub state: JobState,
}

/// A job's status, and the members the contract gives a job in that status.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum JobState {
    /// Waiting to be worked on.
    Queued,
    /// Being worked on.
    Running {
        /// When work began.
        started_at: RecordTime,
    },
    /// Finished, and no element failed.
    Succeeded {
        /// When work began.
        started_at: RecordTime,
        /// When the job finished.
        finished_at: RecordTime,
    },
    /// Finished, and at least one element failed.
    Partial {
        /// When work began.
        started_at: RecordTime,
        /// When the job finished.
        finished_at: RecordTime,
    },
    /// Finished without a result. The error's code is `processing_failed`.
    Failed {
        /// When work began; `None` for a job that failed before it ran.
        started_at: Option<RecordTime>,
        /// When the job finished.
        finished_at: RecordTime,
        /// Why, for people. Never empty.
        error_message: String,
    },
}

impl JobRecord {
    /// The job's status, as the contract names it.
    #[must_use]
    pub fn status(&self) -> &'static str {
        match self.state {
            JobState::Queued => "queued",
            JobState::Running { .. } => "running",
            JobState::Succeeded { .. } => "succeeded",
            JobState::Partial { .. } => "partial",
            JobState::Failed { .. } => "failed",
        }
    }

    /// The record as the fields of its hash. A field that does not apply is
    /// left out.
    #[must_use]
    pub fn to_fields(&self) -> Vec<(&'static str, String)> {
        let mut fields = vec![
            ("status", self.status().to_owned()),
            ("created_at", self.created_at.to_string()),
        ];
        match &self.state {
            JobState::Queued => {}
            JobState::Running { started_at } => {
                fields.push(("started_at", started_at.to_string()));
            }
            JobState::Succeeded {
                started_at,
                finished_at,
            }
            | JobState::Partial {
                started_at,
                finished_at,
            } => {
                fields.push(("started_at", started_at.to_string()));
                fields.push(("finished_at", finished_at.to_string()));
            }
            JobState::Failed {
                started_at,
                finished_at,
                error_message,
            } => {
                if let Some(started_at) = started_at {
                    fields.push(("started_at", started_at.to_string()));
                }
                fields.push(("finished_at", finished_at.to_string()));
                fields.push(("error_code", PROCESSING_FAILED.to_owned()));
                fields.push(("error_message", error_message.clone()));
            }
        }
        fields
    }

    /// The record in the fields of a hash, or why it is not one. A field this
    /// version does not know is ignored.
    pub(super) fn from_fields(fields: &HashMap<Vec<u8>, Vec<u8>>) -> Result<Self, String> {
        let fields = Fields(fields);
        let status = fields.required("status")?;
        let created_at = fields.required_time("created_at")?;
        let state = match status {
            "queued" => {
                fields.none_of(&["started_at", "finished_at", "error_code", "error_message"])?;
                JobState::Queued
            }
            "running" => {
                fields.none_of(&["finished_at", "error_code", "error_message"])?;
                JobState::Running {
                    started_at: fields.required_time("started_at")?,
                }
            }
            "succeeded" | "partial" => {
                fields.none_of(&["error_code", "error_message"])?;
                let started_at = fields.required_time("started_at")?;
                let finished_at = fields.required_time("finished_at")?;
                if status == "succeeded" {
                    JobState::Succeeded {
                        started_at,
                        finished_at,
                    }
                } else {
                    JobState::Partial {
                        started_at,
                        finished_at,
                    }
                }
            }
            "failed" => {
                let code = fields.required("error_code")?;
                if code != PROCESSING_FAILED {
                    return Err(format!("unknown error_code {code:?}"));
                }
                let error_message = fields.required("error_message")?;
                if error_message.is_empty() {
                    return Err("error_message is empty".to_owned());
                }
                JobState::Failed {
                    started_at: fields.time("started_at")?,
                    finished_at: fields.required_time("finished_at")?,
                    error_message: error_message.to_owned(),
                }
            }
            _ => return Err(format!("unknown status {status:?}")),
        };
        Ok(Self { created_at, state })
    }
}

struct Fields<'a>(&'a HashMap<Vec<u8>, Vec<u8>>);

impl<'a> Fields<'a> {
    fn text(&self, name: &str) -> Result<Option<&'a str>, String> {
        self.0
            .get(name.as_bytes())
            .map(|value| std::str::from_utf8(value).map_err(|_| format!("{name} is not UTF-8")))
            .transpose()
    }

    fn required(&self, name: &str) -> Result<&'a str, String> {
        self.text(name)?.ok_or_else(|| format!("{name} is missing"))
    }

    fn time(&self, name: &str) -> Result<Option<RecordTime>, String> {
        self.text(name)?
            .map(|text| {
                RecordTime::parse(text)
                    .ok_or_else(|| format!("{name} is not an RFC 3339 time ending in Z"))
            })
            .transpose()
    }

    fn required_time(&self, name: &str) -> Result<RecordTime, String> {
        self.time(name)?.ok_or_else(|| format!("{name} is missing"))
    }

    fn none_of(&self, names: &[&str]) -> Result<(), String> {
        match names
            .iter()
            .find(|name| self.0.contains_key(name.as_bytes()))
        {
            Some(name) => Err(format!("{name} does not belong to this status")),
            None => Ok(()),
        }
    }
}
