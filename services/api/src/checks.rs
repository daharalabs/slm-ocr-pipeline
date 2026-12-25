//! The check of a **document**. Each one runs the **checker**, `API_CHECKER`, in
//! a process of its own, so that the API itself never parses a document (C36 and
//! C37 of the milestone 7 breakdown). The checker judges with the pipeline's own
//! code, and `docs/api.md` describes what its answers, and its failures to
//! answer, come to.

use std::io;
use std::process::{ExitStatus, Stdio};
use std::sync::Arc;
use std::time::Duration;

use serde::Deserialize;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWriteExt};
use tokio::process::{Child, Command};
use tokio::sync::Semaphore;

use crate::config::Config;
use crate::metrics::Metrics;

/// The address space the checker may use, on Linux (C36).
const ADDRESS_SPACE: u64 = 2 * 1024 * 1024 * 1024;

/// The most a checker may answer. A verdict is one short line.
const MAX_ANSWER: u64 = 64 * 1024;

/// A PDF of one blank page, for the check at startup.
const PROBE: &[u8] = b"\
    %PDF-1.7\n\
    1 0 obj\n\
    << /Type /Catalog /Pages 2 0 R >>\n\
    endobj\n\
    2 0 obj\n\
    << /Type /Pages /Kids [3 0 R] /Count 1 >>\n\
    endobj\n\
    3 0 obj\n\
    << /Type /Page /Parent 2 0 R /MediaBox [0 0 72 72] >>\n\
    endobj\n\
    xref\n\
    0 4\n\
    0000000000 65535 f \n\
    0000000009 00000 n \n\
    0000000058 00000 n \n\
    0000000115 00000 n \n\
    trailer\n\
    << /Size 4 /Root 1 0 R >>\n\
    startxref\n\
    184\n\
    %%EOF\n";

/// Why a document is refused: the contract's code.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refusal {
    /// Over 10 MiB.
    DocumentTooLarge,
    /// Not a PDF, a PNG or a JPEG.
    UnsupportedDocumentType,
    /// It cannot be opened, or not within what a check may use.
    UnreadableDocument,
    /// A PDF with more pages than the page limit.
    TooManyPages,
}

impl Refusal {
    /// The contract's code.
    #[must_use]
    pub fn code(self) -> &'static str {
        match self {
            Self::DocumentTooLarge => "document_too_large",
            Self::UnsupportedDocumentType => "unsupported_document_type",
            Self::UnreadableDocument => "unreadable_document",
            Self::TooManyPages => "too_many_pages",
        }
    }
}

/// What a check says of a document.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Verdict {
    /// The document can be parsed.
    Accepted {
        /// Its pages.
        pages: u32,
    },
    /// The document is refused.
    Refused {
        /// With which code.
        code: Refusal,
        /// What is wrong with it, for a log.
        message: String,
    },
}

/// A check that gave no verdict, which says nothing about the document: the
/// deployment is at fault.
#[derive(Debug, thiserror::Error)]
pub enum CheckError {
    /// The program could not be run.
    #[error("the checker {program:?} could not be started: {source}")]
    Start {
        /// `API_CHECKER`.
        program: String,
        /// Why not.
        source: io::Error,
    },
    /// It ran, and could not be read from or waited for.
    #[error("the checker {program:?} could not be heard: {source}")]
    Lost {
        /// `API_CHECKER`.
        program: String,
        /// Why not.
        source: io::Error,
    },
    /// A signal ended it that neither its own cap on CPU time nor a crash
    /// sends, as the SIGKILL of an out-of-memory killer.
    #[error("the checker {program:?} was ended by signal {signal}, from outside it")]
    Killed {
        /// `API_CHECKER`.
        program: String,
        /// The signal's number.
        signal: i32,
    },
    /// It ended of its own accord and did not succeed.
    #[error("the checker {program:?} ended with {status}, without a verdict")]
    NoVerdict {
        /// `API_CHECKER`.
        program: String,
        /// How it ended.
        status: ExitStatus,
    },
    /// It succeeded and answered something else.
    #[error("the checker {program:?} answered something that is not a verdict")]
    NotAVerdict {
        /// `API_CHECKER`.
        program: String,
    },
}

/// The check at startup failed.
#[derive(Debug, thiserror::Error)]
#[error("API_CHECKER: the check of a built-in PDF failed: {0}")]
pub struct ProbeError(String);

/// The verdict as the checker writes it.
#[derive(Deserialize)]
#[serde(tag = "verdict", rename_all = "snake_case")]
enum Answer {
    Accepted { pages: u32 },
    DocumentTooLarge { message: String },
    UnsupportedDocumentType { message: String },
    UnreadableDocument { message: String },
    TooManyPages { message: String },
}

impl From<Answer> for Verdict {
    fn from(answer: Answer) -> Self {
        let (code, message) = match answer {
            Answer::Accepted { pages } => return Self::Accepted { pages },
            Answer::DocumentTooLarge { message } => (Refusal::DocumentTooLarge, message),
            Answer::UnsupportedDocumentType { message } => {
                (Refusal::UnsupportedDocumentType, message)
            }
            Answer::UnreadableDocument { message } => (Refusal::UnreadableDocument, message),
            Answer::TooManyPages { message } => (Refusal::TooManyPages, message),
        };
        Self::Refused { code, message }
    }
}

/// Runs the checker, at most `API_MAX_CHECKS` of them at once. Clones share the
/// count.
#[derive(Debug, Clone)]
pub struct Checker {
    program: String,
    page_limit: u32,
    time_limit: Duration,
    address_space: u64,
    slots: Arc<Semaphore>,
    /// Where its checks are counted, if anywhere.
    metrics: Option<Metrics>,
}

impl Checker {
    /// The checker that `config` describes.
    #[must_use]
    pub fn new(config: &Config) -> Self {
        Self {
            program: config.checker.clone(),
            page_limit: config.page_limit,
            time_limit: config.check_timeout,
            address_space: ADDRESS_SPACE,
            slots: Arc::new(Semaphore::new(config.max_checks)),
            metrics: None,
        }
    }

    /// The same checker, whose checks `metrics` counts.
    pub(crate) fn counted_by(mut self, metrics: Metrics) -> Self {
        self.metrics = Some(metrics);
        self
    }

    /// The same checker with another cap on its address space than the default
    /// of 2 GiB.
    #[must_use]
    pub fn with_address_space(mut self, bytes: u64) -> Self {
        self.address_space = bytes;
        self
    }

    /// Judge `document`, once a slot is free. The time limit starts with the
    /// checker's process. A check that runs out of time, or whose process its
    /// cap on CPU time or a crash ends, refuses the document. Dropping the
    /// future kills the process, which is then waited for.
    ///
    /// # Errors
    ///
    /// The check gave no verdict, which is not the document's fault.
    ///
    /// # Panics
    ///
    /// Never: the semaphore of the slots is never closed, and the process is
    /// there until the check's end.
    pub async fn check(&self, document: &[u8]) -> Result<Verdict, CheckError> {
        let _slot = self.slots.acquire().await.expect("never closed");
        let checking = self.metrics.as_ref().map(Metrics::checking);
        let check = self.run(document).await;
        if let Some(checking) = checking {
            checking.ended(&check);
        }
        check
    }

    /// The check itself, in the slot it holds.
    async fn run(&self, document: &[u8]) -> Result<Verdict, CheckError> {
        let child = self.command().spawn().map_err(|source| CheckError::Start {
            program: self.program.clone(),
            source,
        })?;
        let mut process = Process(Some(child));
        let child = process.0.as_mut().expect("taken only when dropped");
        let Ok(ended) = tokio::time::timeout(self.time_limit, converse(child, document)).await
        else {
            // Waits too, so that no process is left.
            if let Err(error) = child.kill().await {
                tracing::warn!(error = %error, "the checker could not be killed");
            }
            tracing::warn!(limit = ?self.time_limit, "a check ran out of time");
            return Ok(unreadable(
                "the document was not checked within the time allowed",
            ));
        };
        let (status, answer) = ended.map_err(|source| CheckError::Lost {
            program: self.program.clone(),
            source,
        })?;
        self.judge(status, &answer)
    }

    /// Check a built-in PDF, so that a checker that cannot work stops the API at
    /// startup and does not wait for a client's document.
    ///
    /// # Errors
    ///
    /// The checker did not accept the PDF.
    pub async fn probe(&self) -> Result<(), ProbeError> {
        match self.check(PROBE).await {
            Ok(Verdict::Accepted { pages: 1 }) => Ok(()),
            Ok(verdict) => Err(ProbeError(format!(
                "{:?} answered {verdict:?}",
                self.program
            ))),
            Err(error) => Err(ProbeError(error.to_string())),
        }
    }

    fn command(&self) -> Command {
        let mut command = Command::new(&self.program);
        command
            .arg("--page-limit")
            .arg(self.page_limit.to_string())
            // It cannot have used more CPU time than the time limit, unless it is
            // left running, as when the API is killed.
            .arg("--cpu-seconds")
            .arg(self.time_limit.as_secs().max(1).to_string())
            .arg("--address-space")
            .arg(self.address_space.to_string())
            // The checker has no use for the job store, nor for its password.
            .env_remove("API_REDIS_URL")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            // Its traceback, when it has one, goes where the API's own would.
            .stderr(Stdio::inherit())
            .kill_on_drop(true);
        // Out of the API's process group, so that Ctrl-C, or a SIGTERM to the
        // group, on which the API drains, does not end the checks of the
        // requests still in flight. What is still running when the API exits
        // is dropped with it, and so killed.
        #[cfg(unix)]
        command.process_group(0);
        command
    }

    fn judge(&self, status: ExitStatus, answer: &[u8]) -> Result<Verdict, CheckError> {
        let program = || self.program.clone();
        if let Some(signal) = signal_of(status) {
            if !is_the_document_s_doing(signal) {
                return Err(CheckError::Killed {
                    program: program(),
                    signal,
                });
            }
            tracing::warn!(signal, "a check was ended by a signal");
            return Ok(unreadable("checking the document ended the checker"));
        }
        if !status.success() {
            return Err(CheckError::NoVerdict {
                program: program(),
                status,
            });
        }
        serde_json::from_slice::<Answer>(answer)
            .map(Verdict::from)
            .map_err(|_| CheckError::NotAVerdict { program: program() })
    }
}

/// A checker's process. One whose check is given up, as when its client goes
/// away, is killed and then waited for. `kill_on_drop` kills it too, but on
/// Linux can leave it a zombie until another child of the API ends.
struct Process(Option<Child>);

impl Drop for Process {
    fn drop(&mut self) {
        // It has no ID once it has been waited for.
        let Some(mut child) = self.0.take().filter(|child| child.id().is_some()) else {
            return;
        };
        // Here, so that it is killed even if the task below never runs, as at
        // shutdown. It may have ended by itself already.
        let _ = child.start_kill();
        if let Ok(runtime) = tokio::runtime::Handle::try_current() {
            runtime.spawn(async move {
                if let Err(error) = child.wait().await {
                    tracing::warn!(error = %error, "the checker could not be waited for");
                }
            });
        }
    }
}

fn unreadable(message: &str) -> Verdict {
    Verdict::Refused {
        code: Refusal::UnreadableDocument,
        message: message.to_owned(),
    }
}

/// Send `document` to the checker, and hear it out: how it ended, and what it
/// answered, cut just past [`MAX_ANSWER`], which no verdict reaches.
async fn converse(child: &mut Child, document: &[u8]) -> io::Result<(ExitStatus, Vec<u8>)> {
    let (Some(mut stdin), Some(mut stdout)) = (child.stdin.take(), child.stdout.take()) else {
        return Err(io::Error::other("the checker has no pipes"));
    };
    let send = async move {
        // A checker may end before it has read everything, and then how it
        // ended says what happened, not this.
        let _ = stdin.write_all(document).await;
        // Closed, so that the checker sees where the document ends.
        drop(stdin);
    };
    let ((), answer) = tokio::join!(send, read_answer(&mut stdout));
    Ok((child.wait().await?, answer?))
}

/// Read `source` to its end, keeping it only as far as just past
/// [`MAX_ANSWER`], so that what a checker says is never held in memory whole.
async fn read_answer(source: &mut (impl AsyncRead + Unpin)) -> io::Result<Vec<u8>> {
    let mut answer = Vec::new();
    (&mut *source)
        .take(MAX_ANSWER + 1)
        .read_to_end(&mut answer)
        .await?;
    // Drained, so that a checker that says too much is not held by a full
    // pipe until it runs out of time.
    tokio::io::copy(source, &mut tokio::io::sink()).await?;
    Ok(answer)
}

/// The signal that ended the process, if one did.
#[cfg(unix)]
fn signal_of(status: ExitStatus) -> Option<i32> {
    std::os::unix::process::ExitStatusExt::signal(&status)
}

/// Windows, a development platform only, has no signals.
#[cfg(not(unix))]
fn signal_of(_: ExitStatus) -> Option<i32> {
    None
}

/// Whether the signal that ended a checker is the document's doing: SIGXCPU,
/// which the checker's cap on CPU time sends, or one a crash ends in, as a fault
/// in a parser does: SIGTRAP among them, which a crash trap raised inside a
/// decoder sends. Any other comes from outside, as the SIGKILL of an
/// out-of-memory killer does, and says nothing about the document.
#[cfg(unix)]
fn is_the_document_s_doing(signal: i32) -> bool {
    use libc::{SIGABRT, SIGBUS, SIGFPE, SIGILL, SIGSEGV, SIGTRAP, SIGXCPU};

    [SIGXCPU, SIGSEGV, SIGBUS, SIGABRT, SIGFPE, SIGILL, SIGTRAP].contains(&signal)
}

#[cfg(not(unix))]
fn is_the_document_s_doing(_: i32) -> bool {
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    // No verdict shows this, as more than a verdict is none at any length: it
    // is about the memory a checker can make the API hold.
    #[tokio::test]
    async fn an_answer_is_kept_only_just_past_the_longest_and_heard_to_its_end() {
        let mut source = tokio::io::repeat(b'x').take(1_000_000);

        let answer = read_answer(&mut source).await.unwrap();

        assert_eq!(answer.len(), 64 * 1024 + 1);
        assert_eq!(source.limit(), 0, "not all of it was taken from the pipe");
    }
}
