"""The worker's metrics (C84), in a registry of its own, so that all it exports
is named ``slm_ocr_worker_…``. ``docs/worker.md`` describes each.

No label takes its value from a job or a document: each has a fixed set of
values, all of them there from the start.
"""

from collections.abc import Callable
from typing import Literal, get_args

from prometheus_client import (
    CONTENT_TYPE_PLAIN_0_0_4,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    disable_created_metrics,
    generate_latest,
)

from slm_ocr.pipeline.report import ParseReport, StageSeconds

# Without it every counter and histogram has a `…_created` series beside it.
disable_created_metrics()

Ending = Literal[
    "succeeded",
    "partial",
    "failed",
    "dead_lettered",
    "handed_back",
    "left_pending",
    "lost",
    "gone",
]
"""How the worker let go of an entry it took in hand."""

# The parse report's stages. ``total`` is the whole parse and no stage of it.
_STAGES = tuple(name for name in StageSeconds.model_fields if name != "total")

# Seconds. An attempt takes from a fraction of a second, for a job there is
# nothing to do about, to ``WORKER_JOB_TIMEOUT``, half an hour by default.
_ATTEMPT_BUCKETS = (0.1, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600, 1800)
# A stage is summed over pages and requests, from milliseconds to minutes.
_STAGE_BUCKETS = (0.005, 0.025, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 300, 1800)

CONTENT_TYPE = CONTENT_TYPE_PLAIN_0_0_4


class Metrics:
    """What one worker counts and times."""

    def __init__(self) -> None:
        registry = self._registry = CollectorRegistry()
        self._ended = Counter(
            "slm_ocr_worker_attempts_ended",
            "Entries of the job stream the worker took in hand and let go of, by "
            "how it let go of them.",
            ["ending"],
            registry=registry,
        )
        self._attempt_seconds = Histogram(
            "slm_ocr_worker_attempt_seconds",
            "Seconds from the worker taking an entry in hand to letting go of it.",
            ["ending"],
            registry=registry,
            buckets=_ATTEMPT_BUCKETS,
        )
        self._stage_seconds = Histogram(
            "slm_ocr_worker_stage_seconds",
            "Seconds a parse spent in each stage of the pipeline, as its parse "
            "report says.",
            ["stage"],
            registry=registry,
            buckets=_STAGE_BUCKETS,
        )
        for ending in get_args(Ending):
            self._ended.labels(ending)
            self._attempt_seconds.labels(ending)
        for stage in _STAGES:
            self._stage_seconds.labels(stage)
        self._running = Gauge(
            "slm_ocr_worker_attempts_running",
            "Entries the worker has in hand now.",
            registry=registry,
        )
        self._taken_back = Counter(
            "slm_ocr_worker_entries_taken_back",
            "Entries taken back from a worker that stopped touching them or that "
            "handed them back.",
            registry=registry,
        )
        self._pages = Counter(
            "slm_ocr_worker_pages",
            "Pages of the documents parsed, as the parse reports say.",
            registry=registry,
        )
        self._requests = Counter(
            "slm_ocr_worker_recognition_requests",
            "Regions, or whole pages, sent to the recogniser.",
            registry=registry,
        )
        self._retries = Counter(
            "slm_ocr_worker_recognition_retries",
            "Recognition requests sent again.",
            registry=registry,
        )
        self._entry_gone = Counter(
            "slm_ocr_worker_heartbeats_entry_gone",
            "Heartbeats that found the entry another consumer's, or gone.",
            registry=registry,
        )
        self._engine_ready = Gauge(
            "slm_ocr_worker_engine_ready",
            "Whether the engine's last answer to the readiness question was a "
            "success: 1 or 0.",
            registry=registry,
        )

    def attempt_ended(self, ending: Ending, seconds: float) -> None:
        self._ended.labels(ending).inc()
        self._attempt_seconds.labels(ending).observe(seconds)

    def parsed(self, report: ParseReport) -> None:
        """Count what one attempt's parse did, and time its stages."""
        for stage in _STAGES:
            self._stage_seconds.labels(stage).observe(getattr(report.seconds, stage))
        self._pages.inc(report.pages)
        self._requests.inc(report.recognition_requests)
        self._retries.inc(report.retries)

    def count_running(self, count: Callable[[], int]) -> None:
        """Have ``count`` answer how many attempts are running, when asked."""
        self._running.set_function(count)

    def entry_taken_back(self) -> None:
        self._taken_back.inc()

    def heartbeat_found_entry_gone(self) -> None:
        self._entry_gone.inc()

    def engine_answered(self, ready: bool) -> None:
        self._engine_ready.set(ready)

    def exposition(self) -> bytes:
        """Every metric, in the Prometheus text format."""
        return generate_latest(self._registry)
