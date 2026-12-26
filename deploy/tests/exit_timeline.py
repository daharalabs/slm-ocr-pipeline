"""The figures of the exit evidence, read from what the test on kind saw: when the
replicas changed, and which jobs a scale-down handed back."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from kind_jobs import log_lines


@dataclass(frozen=True)
class Sample:
    """The replicas of each Deployment, ``at`` seconds after the first
    submission: asked for, and ready."""

    at: float
    replicas: Mapping[str, int]
    ready: Mapping[str, int]


@dataclass(frozen=True)
class Timeline:
    """Seconds after the first submission, at the first sample that showed each,
    except ``jobs_ended``, which the test sees for itself."""

    engine_ready: float
    worker_ready: float
    most_workers: int
    most_workers_at: float
    most_workers_ready: int
    most_engines: int
    most_engines_at: float
    jobs_ended: float
    workers_none: float
    engine_none: float


def timeline(samples: Sequence[Sample], jobs_ended: float) -> Timeline:
    """The timeline of a run that starts idle and ends with no worker and no
    engine asked for."""

    def first(what: str, after: float, when: Callable[[Sample], bool]) -> float:
        found = next((s.at for s in samples if s.at >= after and when(s)), None)
        assert found is not None, f"no sample showed {what}"
        return found

    def most(app: str) -> tuple[int, float]:
        count = max(s.replicas[app] for s in samples)
        return count, first(f"{app} at {count}", 0, lambda s: s.replicas[app] == count)

    workers, workers_at = most("worker")
    engines, engines_at = most("engine")
    return Timeline(
        engine_ready=first("a ready engine", 0, lambda s: s.ready["engine"] > 0),
        worker_ready=first("a ready worker", 0, lambda s: s.ready["worker"] > 0),
        most_workers=workers,
        most_workers_at=workers_at,
        most_workers_ready=max(s.ready["worker"] for s in samples),
        most_engines=engines,
        most_engines_at=engines_at,
        jobs_ended=jobs_ended,
        workers_none=first(
            "no worker again", workers_at, lambda s: s.replicas["worker"] == 0
        ),
        engine_none=first(
            "no engine again", engines_at, lambda s: s.replicas["engine"] == 0
        ),
    )


def handed_back_by_scale_down(logs: Sequence[str]) -> list[str]:
    """The jobs that a worker handed back after it was told to stop, from each
    worker's log."""
    handed: list[str] = []
    for log in logs:
        stopping = False
        for line in log_lines(log):
            if line.get("message") == "stopping: no more jobs are taken":
                stopping = True
            elif stopping and line.get("message") == "the job was handed back":
                handed.append(line["job_id"])
    return handed
