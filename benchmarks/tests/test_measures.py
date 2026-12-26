"""Tests of the figures of a throughput run (C122), from made-up completions and
samples whose answers are worked out by hand."""

import pytest

from slm_ocr_bench import measures
from slm_ocr_bench.results import Window


def test_the_window_opens_at_the_20th_completion_and_closes_at_300_less_c() -> None:
    # 300 completions, one a second, out of order; 32 in flight at most.
    completions = [float(second) for second in range(300, 0, -1)]

    window = measures.window_of(completions, in_flight=32)

    # The 20th is at 20 s and the 268th at 268 s: 248 pages in 248 s.
    assert window == Window(
        first_completion=20, last_completion=268, pages=248, seconds=248.0
    )
    assert measures.in_window(completions, window) == [
        index for index, at in enumerate(completions) if 20 < at <= 268
    ]


@pytest.mark.parametrize(("pages", "enough"), [(152, True), (151, False)])
def test_a_window_of_fewer_than_100_pages_is_refused(pages: int, enough: bool) -> None:
    # With 32 in flight, the window holds the pages less 32 and less 20.
    assert measures.window_pages(pages, in_flight=32) == pages - 52
    if enough:
        measures.check_window(pages, in_flight=32)
    else:
        with pytest.raises(measures.MeasureError, match=r"99 pages.*at least 100"):
            measures.check_window(pages, in_flight=32)


def test_percentiles_are_the_nearest_rank_of_the_values() -> None:
    # Of 1 to 200 s: the 100th, the 180th and the 198th.
    found = measures.percentiles([float(value) for value in range(200, 0, -1)])

    assert (found.p50, found.p90, found.p99) == (100.0, 180.0, 198.0)
    one = measures.percentiles([3.0])
    assert (one.p50, one.p90, one.p99) == (3.0, 3.0, 3.0)


def sample(running: float, waiting: float) -> measures.Sample:
    return measures.Sample(at=0.0, running=running, waiting=waiting)


def test_the_engine_is_saturated_if_it_was_full_or_queued_in_90_percent() -> None:
    # 9 of 10: a request waiting, or the running count at max_num_seqs.
    samples = [sample(8, 1)] * 5 + [sample(8, 0)] * 3 + [sample(2, 3), sample(7, 0)]

    found = measures.saturation(
        samples, max_num_seqs=8, in_flight=9, expected_samples=12
    )

    assert (found.samples, found.max_num_seqs) == (10, 8)
    assert found.expected_samples == 12
    # 9 requests at the engine, running and waiting, in 5 of the 10.
    assert found.share_at_stated_concurrency == 0.5
    assert (found.share_saturated, found.saturated) == (0.9, True)
    assert found.running.model_dump() == {
        "min": 2.0,
        "mean": 7.3,
        "p50": 8.0,
        "p90": 8.0,
        "max": 8.0,
    }
    assert found.waiting.model_dump() == {
        "min": 0.0,
        "mean": 0.8,
        "p50": 1.0,
        "p90": 1.0,
        "max": 3.0,
    }

    below = measures.saturation(
        [*samples, sample(7, 0)], max_num_seqs=8, in_flight=9, expected_samples=11
    )

    assert (below.share_saturated, below.saturated) == (9 / 11, False)


def test_a_run_below_the_engine_s_capacity_says_that_it_could_not_fill_it() -> None:
    samples = [sample(4, 0)] * 2 + [sample(2, 0)]

    def held(max_num_seqs: int, in_flight: int) -> str | None:
        found = measures.saturation(
            samples,
            max_num_seqs=max_num_seqs,
            in_flight=in_flight,
            expected_samples=3,
        )
        return measures.below_capacity(found, in_flight=in_flight)

    assert held(8, 4) == (
        "the stated concurrency, 4, is below the engine's max_num_seqs, 8, so it "
        "could not be full; that many requests were at the engine in 66% of samples"
    )
    # The engine could have been filled, or was.
    assert held(8, 8) is None
    assert held(2, 1) is None


def test_the_busy_seconds_are_those_of_the_window_in_which_any_call_ran() -> None:
    # In any order: two calls that overlap (11 to 14), one inside another, one
    # over each end of the window from 10 to 20, and one outside it.
    calls = [(12, 14), (11, 13), (16, 18), (16.5, 17), (8, 10.5), (19, 23), (21, 22)]

    # 10 to 10.5, 11 to 14, 16 to 18 and 19 to 20.
    assert measures.busy_seconds(calls, opens=10, closes=20) == 0.5 + 3 + 2 + 1
    assert measures.busy_seconds([], opens=10, closes=20) == 0


def test_a_window_that_lasted_no_time_gives_no_figure() -> None:
    with pytest.raises(measures.MeasureError, match="lasted no time"):
        measures.window_of([1.0] * 152, in_flight=32)
