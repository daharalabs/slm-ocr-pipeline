//! Logs: one JSON object a line, its fields at the top, so that a line about a
//! job holds `job_id` (D24).

use tracing::Subscriber;
use tracing_subscriber::fmt::MakeWriter;

/// A subscriber that writes what is logged at `info` and above to `writer`.
pub fn subscriber<W>(writer: W) -> impl Subscriber + Send + Sync
where
    W: for<'a> MakeWriter<'a> + Send + Sync + 'static,
{
    tracing_subscriber::fmt()
        .json()
        .flatten_event(true)
        .with_span_list(false)
        .with_max_level(tracing::Level::INFO)
        .with_writer(writer)
        .finish()
}
