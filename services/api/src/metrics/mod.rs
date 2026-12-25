//! The API's metrics (C105), all named `slm_ocr_api_…`, in the `OpenMetrics` text
//! format, served by a listener of their own. `docs/api.md` describes each.
//!
//! No label takes its value from a job or a document: each has a fixed set of
//! values.

mod listener;

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use axum::extract::{MatchedPath, Request, State};
use axum::http::Method;
use axum::middleware::Next;
use axum::response::Response;
use prometheus_client::encoding::EncodeLabelSet;
use prometheus_client::encoding::text::{encode_eof, encode_registry};
use prometheus_client::metrics::counter::Counter;
use prometheus_client::metrics::family::Family;
use prometheus_client::metrics::gauge::{ConstGauge, Gauge};
use prometheus_client::metrics::histogram::Histogram;
use prometheus_client::registry::{Registry, Unit};
use tokio::time::Instant;

use crate::checks::{CheckError, Verdict};
use crate::health::NotReady;
use crate::store::{Queue, StoreError};

pub use listener::serve;

/// Seconds. A read takes milliseconds; a submission, its check and, at worst,
/// the body's time limit.
const REQUEST_BUCKETS: [f64; 13] = [
    0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0,
];

/// Seconds. A check starts a process of Python, and `API_CHECK_TIMEOUT` ends one
/// after 10 s by default.
const CHECK_BUCKETS: [f64; 9] = [0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 60.0];

// Why a submission is refused, besides the contract's codes for a document that
// is at fault: each of these is a 503 `service_unavailable`, but for the last.
pub(crate) const NO_TURN: &str = "no_turn";
pub(crate) const NO_VERDICT: &str = "no_verdict";
const UNFINISHED_LIMIT: &str = "unfinished_limit";
const MEMORY_HIGH_WATER: &str = "memory_high_water";
const JOB_STORE_UNAVAILABLE: &str = "job_store_unavailable";
pub(crate) const INTERNAL_ERROR: &str = "internal_error";

/// Every value of the `reason` label.
const REASONS: [&str; 12] = [
    "missing_document",
    "multiple_documents",
    "document_too_large",
    "unsupported_document_type",
    "unreadable_document",
    "too_many_pages",
    NO_TURN,
    NO_VERDICT,
    UNFINISHED_LIMIT,
    MEMORY_HIGH_WATER,
    JOB_STORE_UNAVAILABLE,
    INTERNAL_ERROR,
];

/// Every value of the `verdict` label.
const VERDICTS: [&str; 6] = [
    "accepted",
    "document_too_large",
    "unsupported_document_type",
    "unreadable_document",
    "too_many_pages",
    NO_VERDICT,
];

/// Every value of the `kind` label of the job store's errors.
const ERROR_KINDS: [&str; 8] = [
    "pool_timeout",
    "pool",
    "connection",
    "timeout",
    "reply",
    "memory_unread",
    "corrupt_record",
    "corrupt_result",
];

#[derive(Debug, Clone, Hash, PartialEq, Eq, EncodeLabelSet)]
struct VerdictLabel {
    verdict: &'static str,
}

#[derive(Debug, Clone, Hash, PartialEq, Eq, EncodeLabelSet)]
struct ReasonLabel {
    reason: &'static str,
}

#[derive(Debug, Clone, Hash, PartialEq, Eq, EncodeLabelSet)]
struct RequestLabels {
    operation: &'static str,
    status: u16,
}

#[derive(Debug, Clone, Hash, PartialEq, Eq, EncodeLabelSet)]
struct KindLabel {
    kind: &'static str,
}

/// What the API counts and times. Clones share the counts.
#[derive(Debug, Clone)]
pub struct Metrics(Arc<Kept>);

#[derive(Debug)]
struct Kept {
    registry: Registry,
    requests: Family<RequestLabels, Histogram>,
    refused: Family<ReasonLabel, Counter>,
    submitting: Gauge,
    checks: Family<VerdictLabel, Histogram>,
    checking: Gauge,
    store_errors: Family<KindLabel, Counter>,
    /// The warning that a scrape could not read the job store.
    unread: Mutex<Seldom>,
}

impl Default for Metrics {
    fn default() -> Self {
        Self::new()
    }
}

impl Metrics {
    /// Metrics with nothing counted yet.
    #[must_use]
    pub fn new() -> Self {
        let mut registry = Registry::with_prefix("slm_ocr_api");
        let requests = Family::<RequestLabels, Histogram>::new_with_constructor(|| {
            Histogram::new(REQUEST_BUCKETS)
        });
        registry.register_with_unit(
            "request",
            "Seconds from a request's head arriving to its answer, by operation and status",
            Unit::Seconds,
            requests.clone(),
        );
        let refused = Family::<ReasonLabel, Counter>::default();
        registry.register(
            "submissions_refused",
            "Submissions answered without a job, by why",
            refused.clone(),
        );
        // Each is there from the start, so that its first increase is seen.
        for reason in REASONS {
            drop(refused.get_or_create(&ReasonLabel { reason }));
        }
        let submitting = Gauge::default();
        registry.register(
            "submissions_in_progress",
            "Submissions that have a turn now, of the API_MAX_SUBMISSIONS there are",
            submitting.clone(),
        );
        let checks = Family::<VerdictLabel, Histogram>::new_with_constructor(|| {
            Histogram::new(CHECK_BUCKETS)
        });
        registry.register_with_unit(
            "check",
            "Seconds from a check of a document starting its checker to its verdict",
            Unit::Seconds,
            checks.clone(),
        );
        for verdict in VERDICTS {
            drop(checks.get_or_create(&VerdictLabel { verdict }));
        }
        let checking = Gauge::default();
        registry.register(
            "checks_in_progress",
            "Checkers running now, of the API_MAX_CHECKS there may be",
            checking.clone(),
        );
        let store_errors = Family::<KindLabel, Counter>::default();
        registry.register(
            "job_store_errors",
            "Errors from the job store met in answering a request, by kind",
            store_errors.clone(),
        );
        for kind in ERROR_KINDS {
            drop(store_errors.get_or_create(&KindLabel { kind }));
        }
        Self(Arc::new(Kept {
            registry,
            requests,
            refused,
            submitting,
            checks,
            checking,
            store_errors,
            unread: Mutex::default(),
        }))
    }

    fn request(&self, operation: &'static str, status: u16, took: Duration) {
        self.0
            .requests
            .get_or_create(&RequestLabels { operation, status })
            .observe(took.as_secs_f64());
    }

    pub(crate) fn submission_refused(&self, reason: &'static str) {
        self.0.refused.get_or_create(&ReasonLabel { reason }).inc();
    }

    /// Count a submission as in progress until what this returns is dropped.
    pub(crate) fn submitting(&self) -> InProgress {
        InProgress::new(&self.0.submitting)
    }

    /// Time a check from now, and count it as in progress until what this
    /// returns is dropped.
    pub(crate) fn checking(&self) -> Checking {
        Checking {
            started: Instant::now(),
            checks: self.0.checks.clone(),
            _in_progress: InProgress::new(&self.0.checking),
        }
    }

    /// Count an error from the job store that a request met.
    pub(crate) fn store_failed(&self, error: &StoreError) {
        if let Some(kind) = error_kind(error) {
            self.count_store_error(kind);
        }
    }

    /// Count why readiness found the job store not ready.
    pub(crate) fn not_ready(&self, why: &NotReady) {
        match why {
            NotReady::TooSlow => self.count_store_error("timeout"),
            NotReady::Store(error) => self.store_failed(error),
        }
    }

    fn count_store_error(&self, kind: &'static str) {
        self.0.store_errors.get_or_create(&KindLabel { kind }).inc();
    }

    /// Say why a scrape could not read all of the job store, seldom.
    fn queue_unread(&self, why: &str) {
        let due = self
            .0
            .unread
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .is_due();
        if due {
            tracing::warn!(error = %why, "the job store could not be read for the metrics");
        }
    }

    /// The exposition: what this process has counted, and `queue`, as just
    /// read. What was not read is left out.
    fn render(&self, queue: &Queue) -> String {
        let mut text = String::new();
        // Writing to a string does not fail.
        let _ = encode_registry(&mut text, &self.0.registry);
        let _ = encode_registry(&mut text, &queue_registry(queue));
        let _ = encode_eof(&mut text);
        text
    }
}

/// The gauges of one reading of the job store.
fn queue_registry(queue: &Queue) -> Registry {
    let mut registry = Registry::with_prefix("slm_ocr_api");
    let mut gauge = |name: &str, help: &str, unit: Option<Unit>, value: Option<u64>| {
        let Some(value) = value else { return };
        let metric = ConstGauge::new(value);
        match unit {
            Some(unit) => registry.register_with_unit(name, help, unit, metric),
            None => registry.register(name, help, metric),
        }
    };
    gauge(
        "jobs_unfinished",
        "Jobs unfinished, which are the entries of the job stream",
        None,
        queue.unfinished,
    );
    gauge(
        "jobs_pending",
        "Jobs that a worker has taken and not finished",
        None,
        queue.pending,
    );
    gauge(
        "jobs_waiting",
        "Jobs unfinished that no worker has taken",
        None,
        // Read one after the other, so a job can have come or gone between them.
        queue
            .unfinished
            .zip(queue.pending)
            .map(|(unfinished, pending)| unfinished.saturating_sub(pending)),
    );
    gauge(
        "dead_letter_entries",
        "Entries of the dead-letter stream: jobs given up on",
        None,
        queue.dead_lettered,
    );
    gauge(
        "job_store_used_memory",
        "The job store's used_memory",
        Some(Unit::Bytes),
        queue.memory.map(|memory| memory.used),
    );
    gauge(
        "job_store_max_memory",
        "The job store's maxmemory, 0 for no limit",
        Some(Unit::Bytes),
        queue.memory.map(|memory| memory.max),
    );
    gauge(
        "job_store_up",
        "Whether this scrape read all it asked of the job store: 1 or 0",
        None,
        Some(u64::from(queue.is_complete())),
    );
    registry
}

/// A check that has started. One that is dropped before it ends, as when its
/// client goes away, has no verdict and is not counted.
pub(crate) struct Checking {
    started: Instant,
    checks: Family<VerdictLabel, Histogram>,
    _in_progress: InProgress,
}

impl Checking {
    pub(crate) fn ended(self, check: &Result<Verdict, CheckError>) {
        let verdict = match check {
            Ok(Verdict::Accepted { .. }) => "accepted",
            Ok(Verdict::Refused { code, .. }) => code.code(),
            Err(_) => NO_VERDICT,
        };
        self.checks
            .get_or_create(&VerdictLabel { verdict })
            .observe(self.started.elapsed().as_secs_f64());
    }
}

/// Counted in a gauge until dropped, however the work ends.
pub(crate) struct InProgress(Gauge);

impl InProgress {
    fn new(gauge: &Gauge) -> Self {
        gauge.inc();
        Self(gauge.clone())
    }
}

impl Drop for InProgress {
    fn drop(&mut self) {
        self.0.dec();
    }
}

/// How often a warning is logged, at most, for what can happen as often as
/// clients or scrapes come.
const SAY_AGAIN: Duration = Duration::from_secs(60);

/// When such a warning was last logged.
#[derive(Debug, Default)]
struct Seldom(Option<Instant>);

impl Seldom {
    /// Whether to log it now.
    fn is_due(&mut self) -> bool {
        let due = self.0.is_none_or(|said| said.elapsed() >= SAY_AGAIN);
        if due {
            self.0 = Some(Instant::now());
        }
        due
    }
}

/// Why a submission that the job store did not take was refused.
pub(crate) fn refusal_by_the_store(error: &StoreError) -> &'static str {
    match error {
        StoreError::TooManyUnfinished { .. } => UNFINISHED_LIMIT,
        StoreError::MemoryShort { .. } => MEMORY_HIGH_WATER,
        StoreError::DocumentTooLarge { .. } => "document_too_large",
        StoreError::PoolTimeout
        | StoreError::Pool(_)
        | StoreError::Server(_)
        | StoreError::MemoryUnread(_) => JOB_STORE_UNAVAILABLE,
        StoreError::CorruptRecord { .. } | StoreError::CorruptResult { .. } => INTERNAL_ERROR,
    }
}

/// The kind of the job store's error, or `None` for what is a limit at work and
/// no error.
fn error_kind(error: &StoreError) -> Option<&'static str> {
    Some(match error {
        StoreError::PoolTimeout => "pool_timeout",
        StoreError::Pool(_) => "pool",
        // A time-out is one of the errors of input and output too.
        StoreError::Server(error) if error.is_timeout() => "timeout",
        StoreError::Server(error) if error.is_io_error() => "connection",
        // The server answered, and with an error.
        StoreError::Server(_) => "reply",
        StoreError::MemoryUnread(_) => "memory_unread",
        StoreError::CorruptRecord { .. } => "corrupt_record",
        StoreError::CorruptResult { .. } => "corrupt_result",
        StoreError::TooManyUnfinished { .. }
        | StoreError::MemoryShort { .. }
        | StoreError::DocumentTooLarge { .. } => return None,
    })
}

/// The contract's operation that a request is for, or `healthz`, `readyz` or
/// `other`: a fixed set, whatever the request holds.
fn operation(method: &Method, matched: Option<&str>) -> &'static str {
    let read = *method == Method::GET || *method == Method::HEAD;
    match matched {
        Some("/v1/jobs") if *method == Method::POST => "submitDocument",
        Some("/v1/jobs/{job_id}") if read => "getJob",
        Some("/v1/jobs/{job_id}/result") if read => "getJobResult",
        Some("/healthz") if read => "healthz",
        Some("/readyz") if read => "readyz",
        _ => "other",
    }
}

/// Count and time each request. One that is dropped before it is answered, as
/// when its client goes away, is not counted.
pub(crate) async fn count_requests(
    State(metrics): State<Metrics>,
    request: Request,
    next: Next,
) -> Response {
    let matched = request.extensions().get::<MatchedPath>();
    let operation = operation(request.method(), matched.map(MatchedPath::as_str));
    let arrived = Instant::now();
    let response = next.run(request).await;
    metrics.request(operation, response.status().as_u16(), arrived.elapsed());
    response
}

#[cfg(test)]
mod tests {
    use std::io;

    use redis::{ErrorKind, RedisError};

    use super::*;
    use crate::store::JobId;

    #[test]
    fn a_refusal_by_a_limit_is_no_error_of_the_job_store() {
        for refusal in [
            StoreError::TooManyUnfinished {
                unfinished: 2,
                limit: 2,
            },
            StoreError::MemoryShort { used: 9, max: 10 },
            StoreError::DocumentTooLarge { size: 10_485_761 },
        ] {
            assert_eq!(error_kind(&refusal), None, "{refusal}");
        }
    }

    #[test]
    fn each_error_of_the_job_store_has_its_kind() {
        let server = |error: RedisError| StoreError::Server(error);
        let io = |kind| server(io::Error::from(kind).into());
        for (error, kind) in [
            (StoreError::PoolTimeout, "pool_timeout"),
            (StoreError::Pool("closed".to_owned()), "pool"),
            (io(io::ErrorKind::ConnectionRefused), "connection"),
            // A time-out is an error of input and output too.
            (io(io::ErrorKind::TimedOut), "timeout"),
            (server((ErrorKind::Extension, "NOPERM").into()), "reply"),
            (
                StoreError::MemoryUnread("no INFO".to_owned()),
                "memory_unread",
            ),
            (
                StoreError::CorruptRecord {
                    job_id: JobId::random(),
                    reason: "no state".to_owned(),
                },
                "corrupt_record",
            ),
            (
                StoreError::CorruptResult {
                    job_id: JobId::random(),
                    reason: "not a string".to_owned(),
                },
                "corrupt_result",
            ),
        ] {
            assert_eq!(error_kind(&error), Some(kind), "{error}");
        }
    }

    #[test]
    fn a_request_is_counted_under_the_operation_it_is_for() {
        let job = "/v1/jobs/{job_id}";
        let result = "/v1/jobs/{job_id}/result";
        for (method, path, name) in [
            (Method::POST, Some("/v1/jobs"), "submitDocument"),
            (Method::GET, Some(job), "getJob"),
            (Method::HEAD, Some(job), "getJob"),
            (Method::GET, Some(result), "getJobResult"),
            (Method::HEAD, Some(result), "getJobResult"),
            (Method::GET, Some("/healthz"), "healthz"),
            (Method::HEAD, Some("/healthz"), "healthz"),
            (Method::GET, Some("/readyz"), "readyz"),
            (Method::HEAD, Some("/readyz"), "readyz"),
            // Another method on a path, and a path there is not.
            (Method::GET, Some("/v1/jobs"), "other"),
            (Method::HEAD, Some("/v1/jobs"), "other"),
            (Method::POST, Some(job), "other"),
            (Method::DELETE, Some("/healthz"), "other"),
            (Method::GET, None, "other"),
        ] {
            assert_eq!(operation(&method, path), name, "{method} {path:?}");
        }
    }
}
