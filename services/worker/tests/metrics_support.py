"""The worker's metrics as its tests read them: as a scraper does, from the
exposition, by names and values written out here."""

from http_support import samples
from slm_ocr_worker.metrics import Metrics

ENDINGS = [
    "succeeded",
    "partial",
    "failed",
    "dead_lettered",
    "handed_back",
    "left_pending",
    "lost",
    "gone",
]
STAGES = ["open", "triage", "rasterise", "layout", "crop", "recognise", "assemble"]


def read(metrics: Metrics, name: str, **labels: str) -> float:
    """The value of the sample ``slm_ocr_worker_<name>`` with ``labels``."""
    found = samples(metrics.exposition().decode())
    return found[(f"slm_ocr_worker_{name}", tuple(sorted(labels.items())))]


def ended(metrics: Metrics) -> dict[str, float]:
    """How many attempts ended each way, the ways none ended left out."""
    counts = {
        ending: read(metrics, "attempts_ended_total", ending=ending)
        for ending in ENDINGS
    }
    return {ending: count for ending, count in counts.items() if count}
