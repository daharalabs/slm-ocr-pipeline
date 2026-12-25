"""The figures of a **throughput** run (C122), from when each page completed and
what the engine said of its requests.

The **window** opens at the 20th page's completion (the first 20 are warm-up)
and closes at the completion of page N - c, in completion order, where N is the
pages of the run and c the most pages the system keeps in flight. That leaves
out the drain, when fewer are in flight. A percentile is the nearest rank: the
value at rank ceil(q x n / 100) of the n values in order.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from slm_ocr_bench.results import Distribution, Percentiles, Saturation, Window

WARM_UP_PAGES = 20
MIN_WINDOW_PAGES = 100
# The engine counts as saturated if it was full or queued in this share of the
# samples.
_SATURATED_PERCENT = 90


class MeasureError(Exception):
    """A run that gives no figure."""


def window_pages(pages: int, *, in_flight: int) -> int:
    """The pages the window holds, of a run of ``pages``."""
    return pages - in_flight - WARM_UP_PAGES


def check_window(pages: int, *, in_flight: int) -> None:
    """Refuse a run whose window would hold too few pages."""
    held = window_pages(pages, in_flight=in_flight)
    if held < MIN_WINDOW_PAGES:
        raise MeasureError(
            f"the window of {pages} pages with {in_flight} in flight holds "
            f"{max(held, 0)} pages, after {WARM_UP_PAGES} of warm-up: a throughput "
            f"run needs at least {MIN_WINDOW_PAGES}"
        )


def window_of(completions: Sequence[float], *, in_flight: int) -> Window:
    """The window over ``completions``, when each page completed, in any
    order."""
    check_window(len(completions), in_flight=in_flight)
    ordered = sorted(completions)
    last = len(ordered) - in_flight
    seconds = ordered[last - 1] - ordered[WARM_UP_PAGES - 1]
    if seconds <= 0:
        raise MeasureError("the window lasted no time")
    return Window(
        first_completion=WARM_UP_PAGES,
        last_completion=last,
        pages=last - WARM_UP_PAGES,
        seconds=seconds,
    )


def in_window(completions: Sequence[float], window: Window) -> list[int]:
    """The indices of the pages that completed inside ``window``, the one that
    closes it among them and the one that opens it not."""
    order = sorted(range(len(completions)), key=completions.__getitem__)
    return sorted(order[window.first_completion : window.last_completion])


def busy_seconds(
    calls: Sequence[tuple[float, float]], *, opens: float, closes: float
) -> float:
    """The seconds from ``opens`` to ``closes`` during which any of ``calls``,
    each from its start to its end, was running: time two of them share counts
    once."""
    seconds, counted_to = 0.0, opens
    for start, end in sorted(calls):
        start, end = max(start, counted_to), min(end, closes)
        if end > start:
            seconds += end - start
            counted_to = end
    return seconds


def _nearest_rank(ordered: Sequence[float], percent: int) -> float:
    # ceil(percent x n / 100), in whole numbers.
    rank = -(-percent * len(ordered) // 100)
    return ordered[rank - 1]


def percentiles(values: Sequence[float]) -> Percentiles:
    ordered = sorted(values)
    return Percentiles(
        p50=_nearest_rank(ordered, 50),
        p90=_nearest_rank(ordered, 90),
        p99=_nearest_rank(ordered, 99),
    )


def _distribution(values: Sequence[float]) -> Distribution:
    ordered = sorted(values)
    return Distribution(
        min=ordered[0],
        mean=sum(ordered) / len(ordered),
        p50=_nearest_rank(ordered, 50),
        p90=_nearest_rank(ordered, 90),
        max=ordered[-1],
    )


@dataclass(frozen=True)
class Sample:
    """What the engine said at one moment."""

    at: float
    running: float
    waiting: float


def saturation(
    samples: Sequence[Sample],
    *,
    max_num_seqs: int,
    in_flight: int,
    expected_samples: int,
) -> Saturation:
    """The distribution of the engine's requests over ``samples``, and whether it
    was saturated: a request waiting, or as many running as it takes. With
    ``in_flight``, the most the system keeps at the engine, so is the share in
    which that many were there."""
    full = sum(
        sample.waiting > 0 or sample.running >= max_num_seqs for sample in samples
    )
    all_there = sum(sample.running + sample.waiting >= in_flight for sample in samples)
    return Saturation(
        samples=len(samples),
        expected_samples=expected_samples,
        share_at_stated_concurrency=all_there / len(samples),
        max_num_seqs=max_num_seqs,
        share_saturated=full / len(samples),
        # In whole numbers, so that 9 of 10 is 90%.
        saturated=full * 100 >= len(samples) * _SATURATED_PERCENT,
        running=_distribution([sample.running for sample in samples]),
        waiting=_distribution([sample.waiting for sample in samples]),
    )


def percent(share: float) -> int:
    """A share in whole per cent, rounded down, so that 89.6% does not read as
    the 90% saturation takes."""
    return math.floor(share * 100 + 1e-9)


def below_capacity(saturation: Saturation, *, in_flight: int) -> str | None:
    """Why the engine of a run that was not saturated could not have been full,
    if it could not: the system keeps fewer requests in flight than it runs at
    once. ``None`` of a saturated run, or one that could have filled it."""
    if saturation.saturated or saturation.max_num_seqs <= in_flight:
        return None
    return (
        f"the stated concurrency, {in_flight}, is below the engine's max_num_seqs, "
        f"{saturation.max_num_seqs}, so it could not be full; that many requests "
        "were at the engine in "
        f"{percent(saturation.share_at_stated_concurrency)}% of samples"
    )
