"""What the exit evidence's figures are read from, and how it watches for
restarts (task 9.8 of ``plans/milestone-09-kubernetes.md``), without a
cluster."""

import json
import threading
from collections.abc import Callable

import pytest

from exit_timeline import Sample, Timeline, handed_back_by_scale_down, timeline
from kind_support import without_restarts


def _sample(at: float, workers: tuple[int, int], engines: tuple[int, int]) -> Sample:
    """The replicas asked for and ready, at ``at``."""
    return Sample(
        at,
        replicas={"worker": workers[0], "engine": engines[0]},
        ready={"worker": workers[1], "engine": engines[1]},
    )


SAMPLES = [
    _sample(0.0, (0, 0), (0, 0)),
    _sample(2.0, (1, 0), (1, 0)),
    _sample(4.0, (1, 0), (1, 1)),
    _sample(6.0, (1, 1), (1, 1)),
    _sample(8.0, (2, 1), (2, 1)),
    _sample(10.0, (2, 2), (2, 2)),
    _sample(12.0, (1, 1), (2, 2)),
    _sample(14.0, (0, 0), (1, 1)),
    _sample(16.0, (0, 0), (0, 0)),
]


def test_the_timeline_is_the_first_time_of_each_change() -> None:
    assert timeline(SAMPLES, jobs_ended=11.0) == Timeline(
        engine_ready=4.0,
        worker_ready=6.0,
        most_workers=2,
        most_workers_at=8.0,
        most_workers_ready=2,
        most_engines=2,
        most_engines_at=8.0,
        jobs_ended=11.0,
        workers_none=14.0,
        engine_none=16.0,
    )


def test_a_cluster_that_never_went_back_to_none_has_no_timeline() -> None:
    with pytest.raises(AssertionError, match="worker"):
        timeline(SAMPLES[:6], jobs_ended=11.0)


def _log(*lines: tuple[str, str | None]) -> str:
    written: list[str] = []
    for message, job_id in lines:
        line = {"message": message}
        if job_id is not None:
            line["job_id"] = job_id
        written.append(json.dumps(line))
    return "\n".join(written)


STOPPING = ("stopping: no more jobs are taken", None)
HANDED_BACK = "the job was handed back"


def test_a_hand_back_counts_when_its_worker_had_been_told_to_stop() -> None:
    logs = [
        # Handed back for an engine that was not ready, not for a scale-down.
        _log((HANDED_BACK, "a"), STOPPING, (HANDED_BACK, "b")),
        _log((HANDED_BACK, "c"), ("the job is succeeded", "d")),
        _log(STOPPING, (HANDED_BACK, "e"), (HANDED_BACK, "f")),
    ]
    assert handed_back_by_scale_down(logs) == ["b", "e", "f"]


def _reading(
    *reads: dict[str, int] | Exception,
) -> tuple[Callable[[], dict[str, int]], threading.Event]:
    """A read of the restart counts that answers each of ``reads`` in turn, then
    no container at all, as once every pod is removed; and an event set when all
    of them have been asked for."""
    left = list(reads)
    done = threading.Event()

    def read() -> dict[str, int]:
        if not left:
            done.set()
            return {}
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return read, done


def test_a_restart_in_a_pod_removed_before_the_end_fails() -> None:
    read, done = _reading(
        {"engine-a/engine": 0}, {"engine-a/engine": 1}, {"engine-a/engine": 0}
    )

    with (
        pytest.raises(AssertionError, match=r"restarted: \{'engine-a/engine': 1\}"),
        without_restarts(read, every=0.001),
    ):
        assert done.wait(10)


def test_every_container_seen_is_reported_when_none_restarted() -> None:
    read, done = _reading({"engine-a/engine": 0}, {"worker-b/worker": 0})

    with without_restarts(read, every=0.001) as seen:
        assert done.wait(10)

    assert seen == {"engine-a/engine": 0, "worker-b/worker": 0}


def test_restart_counts_that_could_not_be_read_fail() -> None:
    read, done = _reading({}, RuntimeError("no answer"), {})

    with (
        pytest.raises(AssertionError, match="no answer"),
        without_restarts(read, every=0.001),
    ):
        assert done.wait(10)
