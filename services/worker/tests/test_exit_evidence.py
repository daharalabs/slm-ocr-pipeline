"""The exit evidence of milestone 8 (task 8.5): a killed worker's job finishes on
another, a poisoned job is dead-lettered without holding up the jobs behind it,
and a stopped worker's job is handed back uncounted.

Everything here is what runs: ``slm-ocr-worker`` processes with their **parse
processes**, a real job store, the **simulator** and jobs written as the API
writes them. The faults come from ``faulty_parse_job.py`` (C86). Each test says
what it measured in the test log.
"""

import json
import math
import os
import signal
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator

from faulty_parse_job import (
    CRASHES,
    KILLS_ITS_WORKER,
    NEVER_ENDS,
    RUNS_VARIABLE,
)
from simulator_support import MODEL, Simulator
from slm_ocr.result import Result
from worker_support import (
    STREAM,
    Server,
    children,
    dead_letters,
    document,
    drained,
    ended,
    hash_of,
    pending,
    record,
    result,
    status,
)

pytestmark = [
    pytest.mark.skipif(
        sys.platform == "win32", reason="the worker runs its parse processes on POSIX"
    ),
    pytest.mark.usefixtures("layout_weights"),
]

ROOT = Path(__file__).resolve().parents[3]
TWO_PAGES = (ROOT / "contracts/examples/documents/two-page-text.pdf").read_bytes()
SCHEMA: Validator = Draft202012Validator(
    json.loads((ROOT / "contracts" / "result.v1.schema.json").read_text("utf-8"))
)
FAULTY_PARSE_JOB = Path(__file__).with_name("faulty_parse_job.py")
# The console script, beside the interpreter that runs the tests.
WORKER = str(Path(sys.executable).with_name("slm-ocr-worker"))
FINISHED = ("succeeded", "partial", "failed")


@dataclass(eq=False)
class Workers:
    """``slm-ocr-worker`` processes that run until the test ends, each writing its
    log to a file of its own."""

    environment: Mapping[str, str]
    logs: Path
    running: list[subprocess.Popen[bytes]] = field(
        default_factory=list[subprocess.Popen[bytes]]
    )
    ended: list[int] = field(default_factory=list[int])
    """The exit statuses of the workers that were replaced."""

    _started: list[subprocess.Popen[bytes]] = field(
        default_factory=list[subprocess.Popen[bytes]]
    )

    def start(self) -> subprocess.Popen[bytes]:
        with (self.logs / f"worker-{len(self._started)}.log").open("wb") as log:
            process = subprocess.Popen(  # noqa: S603 - the project's own script
                [WORKER],
                env=dict(self.environment),
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        self._started.append(process)
        return process

    def restart_ended(self) -> None:
        """Start a worker in the place of each that has ended, as Kubernetes
        would."""
        for place, process in enumerate(self.running):
            if (returncode := process.poll()) is not None:
                self.ended.append(returncode)
                self.running[place] = self.start()

    def holding(self, consumer: str) -> subprocess.Popen[bytes]:
        """The worker whose consumer name is ``consumer``, which holds its
        process ID."""
        pid = int(consumer.rsplit("-", 2)[1])
        [process] = [each for each in self.running if each.pid == pid]
        return process

    def other_than(self, worker: subprocess.Popen[bytes]) -> subprocess.Popen[bytes]:
        [other] = [each for each in self.running if each is not worker]
        return other

    def log_of(self, worker: subprocess.Popen[bytes]) -> str:
        number = self._started.index(worker)
        return (self.logs / f"worker-{number}.log").read_text(errors="replace")

    def close(self) -> None:
        """Stop every worker at once, so that each ends its parse process: a
        second signal ends the wait for its attempts."""
        live = [process for process in self._started if process.poll() is None]
        for _ in range(2):
            for process in live:
                process.send_signal(signal.SIGTERM)
            time.sleep(0.2)
        for process in live:
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


@contextmanager
def running_workers(
    count: int, url: str, engine: str, logs: Path, **variables: str
) -> Generator[Workers]:
    """``count`` workers against the job store at ``url`` and the engine at
    ``engine``. Their logs are printed if the test fails."""
    others = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("WORKER_", "SLM_OCR_"))
    }
    logs.mkdir()
    workers = Workers(
        others
        | {
            "SLM_OCR_ENGINE_URL": engine,
            "SLM_OCR_MODEL": MODEL,
            "SLM_OCR_PROFILE": "glm-ocr",
            # Above the echo of the largest image the document gives.
            "SLM_OCR_MAX_TOKENS": "1000000",
            "WORKER_REDIS_URL": url,
            # A free port, as the workers run side by side.
            "WORKER_LISTEN_ADDR": "127.0.0.1:0",
        }
        | variables,
        logs,
    )
    try:
        workers.running.extend(workers.start() for _ in range(count))
        yield workers
    except BaseException:
        for path in sorted(logs.glob("*.log")):
            print(f"--- {path.name}", path.read_text(errors="replace")[-6000:])
        raise
    finally:
        workers.close()


def wait_until(true: Callable[[], object], what: str, *, within: float = 60) -> None:
    deadline = time.monotonic() + within
    while not true():
        assert time.monotonic() < deadline, f"{what}, after {within:g} s"
        time.sleep(0.02)


def submit(valkey: Server, job_id: str, content: bytes) -> None:
    """Write a job as the API does (``docs/job-store.md``, Submitting a job), with
    the API's default job TTL."""
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    valkey.set(document(job_id), content, ex=86400)
    transaction = valkey.pipeline(transaction=True)
    transaction.hset(record(job_id), mapping={"status": "queued", "created_at": now})
    transaction.expire(record(job_id), 86400)
    transaction.xadd(STREAM, {"job_id": job_id})
    transaction.execute()


def own_time(valkey: Server, job_id: str) -> float:
    """How long, in seconds, the job ran, by its record."""
    times = hash_of(valkey, record(job_id))
    ran = datetime.fromisoformat(times["finished_at"]) - datetime.fromisoformat(
        times["started_at"]
    )
    return ran.total_seconds()


def assert_result_is_valid(valkey: Server, job_id: str) -> None:
    """The job's result fits ``result.v1`` and passes the semantic check."""
    stored = str(valkey.get(result(job_id)))
    SCHEMA.validate(json.loads(stored))
    assert [page.number for page in Result.model_validate_json(stored).pages] == [1, 2]


def mid_job(valkey: Server, simulator: Simulator, job_id: str) -> str:
    """Wait until a worker has the job and its parse process has requests waiting
    at the engine, and answer that worker's consumer name."""
    wait_until(
        lambda: (
            status(valkey, job_id) == "running"
            and simulator.gauge("num_requests_waiting") > 0
        ),
        "no job reached the engine",
    )
    [(_, consumer, _, delivered)] = pending(valkey)
    assert delivered == 1
    return consumer


def test_a_killed_worker_s_job_finishes_on_another_worker(
    # Before Valkey, so that without Docker the test is skipped as the other
    # simulator tests are.
    simulator: Simulator,
    valkey: Server,
    valkey_url: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    heartbeat, claim_idle = 1, 5
    with (
        simulator.time_to_first_token("1s"),
        running_workers(
            2,
            valkey_url,
            simulator.url,
            tmp_path / "logs",
            WORKER_HEARTBEAT=str(heartbeat),
            WORKER_CLAIM_IDLE=str(claim_idle),
        ) as workers,
    ):
        # A first job, run to the end, to measure the job's own time here.
        submit(valkey, "job-first", TWO_PAGES)
        wait_until(
            lambda: status(valkey, "job-first") == "succeeded",
            "the first job did not succeed",
        )
        took_alone = own_time(valkey, "job-first")
        # It outlasted the claim idle time, so only its worker's heartbeats kept
        # the other worker from taking it: a job is taken from a worker that has
        # died, not from one that is slow.
        assert took_alone > claim_idle
        assert not any(
            "an entry was taken back" in workers.log_of(each)
            for each in workers.running
        ), "a live worker's job was taken from it"

        submit(valkey, "job-killed", TWO_PAGES)
        victim = workers.holding(mid_job(valkey, simulator, "job-killed"))
        survivor = workers.other_than(victim)
        started_at = valkey.hget(record("job-killed"), "started_at")
        [parse_process] = children(victim.pid)

        victim.kill()
        killed = time.monotonic()
        victim.wait()
        if sys.platform == "linux":
            wait_until(
                lambda: ended(parse_process),
                "the killed worker's parse process is still there",
                within=2,
            )

        # Each consumer and delivery count the entry was seen with.
        held: set[tuple[str, int]] = set()

        def finished() -> bool:
            held.update(
                (consumer, delivered) for _, consumer, _, delivered in pending(valkey)
            )
            return status(valkey, "job-killed") in FINISHED

        bound = claim_idle + 2 * took_alone + 10
        wait_until(finished, "the job did not finish", within=bound)
        took = time.monotonic() - killed

        assert status(valkey, "job-killed") == "succeeded"
        assert took <= bound
        # Taken back by the other worker, which counts a delivery.
        by_survivor = {
            delivered
            for consumer, delivered in held
            if workers.holding(consumer) is survivor
        }
        assert by_survivor == {2}, held
        assert valkey.hget(record("job-killed"), "started_at") == started_at
        assert_result_is_valid(valkey, "job-killed")
        assert drained(valkey)

    with capsys.disabled():
        print(
            f"\nkilled worker: the job's own time was {took_alone:.1f} s; with its "
            f"worker killed mid-job it succeeded on the other {took:.1f} s after the "
            f"kill (bound {bound:.1f} s: claim idle {claim_idle} s + 2 x its own "
            "time + 10 s), delivered twice"
        )


def test_a_poisoned_job_is_dead_lettered_and_holds_up_no_other(
    simulator: Simulator,
    valkey: Server,
    valkey_url: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs = tmp_path / "runs"
    parser = tmp_path / "parse-job"
    parser.write_text(
        f"#!{sys.executable}\nimport runpy\n"
        f"runpy.run_path({str(FAULTY_PARSE_JOB)!r}, run_name='__main__')\n"
    )
    parser.chmod(0o755)
    variables = {"WORKER_PARSER": str(parser), RUNS_VARIABLE: str(runs)}

    with running_workers(
        1, valkey_url, simulator.url, tmp_path / "measuring", **variables
    ):
        submit(valkey, "job-measured", TWO_PAGES)
        wait_until(
            lambda: status(valkey, "job-measured") == "succeeded",
            "the job to measure did not succeed",
        )
    took_alone = own_time(valkey, "job-measured")

    # At least ten times the job's own time, so that no ordinary job reaches it.
    time_limit = max(20, math.ceil(10 * took_alone))
    # The wait before each attempt of the job that kills its worker, within which
    # the ordinary jobs, and the start of a new worker, fit.
    claim_idle = max(20, math.ceil(8 * took_alone))
    marked = {
        "job-crashes": CRASHES,
        "job-never-ends": NEVER_ENDS,
        "job-kills-its-worker": KILLS_ITS_WORKER,
    }
    ordinary = [f"job-ordinary-{number}" for number in (1, 2, 3)]
    for job_id, mark in marked.items():
        submit(valkey, job_id, mark)
    for job_id in ordinary:
        submit(valkey, job_id, TWO_PAGES)

    with running_workers(
        2,
        valkey_url,
        simulator.url,
        tmp_path / "logs",
        WORKER_JOB_TIMEOUT=str(time_limit),
        WORKER_HEARTBEAT="1",
        WORKER_CLAIM_IDLE=str(claim_idle),
        **variables,
    ) as workers:
        since = time.monotonic()

        def all_finished() -> bool:
            workers.restart_ended()
            return all(
                status(valkey, job_id) in FINISHED for job_id in [*marked, *ordinary]
            )

        wait_until(
            all_finished,
            "not every job finished",
            within=3 * time_limit + 3 * claim_idle + 120,
        )
        took = time.monotonic() - since
        workers.restart_ended()

        for job_id in ordinary:
            assert status(valkey, job_id) == "succeeded", job_id
            assert_result_is_valid(valkey, job_id)
        for job_id in marked:
            assert status(valkey, job_id) == "failed", job_id
            assert valkey.hget(record(job_id), "error_code") == "processing_failed"
        letters = dead_letters(valkey)
        assert sorted(
            (each["job_id"], each["reason"], each["attempts"]) for each in letters
        ) == [
            ("job-crashes", "crashed", "1"),
            # Its three attempts each killed a worker, so the fourth delivery
            # gave it up without running it.
            ("job-kills-its-worker", "attempts_exhausted", "4"),
            ("job-never-ends", "attempts_exhausted", "3"),
        ]
        [last_of_never_ends] = [
            each["message"] for each in letters if each["job_id"] == "job-never-ends"
        ]
        assert last_of_never_ends == (
            f"the parse process did not answer within {time_limit} s"
        )
        assert Counter(runs.read_text().split()) == {
            "job-crashes": 1,
            "job-kills-its-worker": 3,
            "job-never-ends": 3,
        }
        assert workers.ended == [-signal.SIGKILL] * 3
        assert drained(valkey)

        def finished_at(job_id: str) -> str:
            return str(valkey.hget(record(job_id), "finished_at"))

        first_given_up = min(
            finished_at("job-never-ends"), finished_at("job-kills-its-worker")
        )
        last_ordinary = max(finished_at(job_id) for job_id in ordinary)
        assert last_ordinary < first_given_up

    with capsys.disabled():
        print(
            f"\npoisoned job: the job's own time was {took_alone:.1f} s (time limit "
            f"{time_limit} s, claim idle {claim_idle} s); every job ended in "
            f"{took:.0f} s, the last ordinary one at {last_ordinary}, before the "
            f"first of the two that were given up on over time, at {first_given_up}; "
            "3 workers were killed and replaced; dead-letter stream:"
        )
        for each in letters:
            print(
                f"  {each['job_id']}: {each['reason']}, attempts {each['attempts']}: "
                f"{each['message']}"
            )


def test_a_stopped_worker_s_job_is_handed_back_uncounted(
    simulator: Simulator,
    valkey: Server,
    valkey_url: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    claim_idle = 30
    with (
        simulator.time_to_first_token("1s"),
        running_workers(
            2,
            valkey_url,
            simulator.url,
            tmp_path / "logs",
            WORKER_CLAIM_IDLE=str(claim_idle),
            WORKER_SHUTDOWN_TIMEOUT="1",
        ) as workers,
    ):
        submit(valkey, "job-stopped", TWO_PAGES)
        stopped = workers.holding(mid_job(valkey, simulator, "job-stopped"))
        other = workers.other_than(stopped)
        started_at = valkey.hget(record("job-stopped"), "started_at")
        [parse_process] = children(stopped.pid)

        stopped.send_signal(signal.SIGTERM)
        told = time.monotonic()
        # The delivery counts the other worker was seen to hold it with.
        counted: set[int] = set()
        taken_after: list[float] = []

        def finished() -> bool:
            for _, consumer, _, delivered in pending(valkey):
                if int(consumer.rsplit("-", 2)[1]) == other.pid:
                    counted.add(delivered)
                    taken_after.append(time.monotonic() - told)
            return status(valkey, "job-stopped") in FINISHED

        wait_until(finished, "the job did not finish")

        # At once. "Before the claim idle time" would not show that: the time
        # runs from the entry's last delivery or touch, before the SIGTERM, so an
        # entry merely left pending is also taken back sooner than that after it.
        assert taken_after[0] < claim_idle / 3
        assert counted == {1}
        assert status(valkey, "job-stopped") == "succeeded"
        assert valkey.hget(record("job-stopped"), "started_at") == started_at
        assert_result_is_valid(valkey, "job-stopped")
        assert drained(valkey)
        assert stopped.wait(timeout=30) == 0, workers.log_of(stopped)
        assert "the job was handed back" in workers.log_of(stopped)
        # The attempt that was ended left no process behind.
        with pytest.raises(ProcessLookupError):
            os.kill(parse_process, 0)

    with capsys.disabled():
        print(
            f"\nstopped worker: the other worker held the job {taken_after[0]:.1f} s "
            f"after SIGTERM (claim idle {claim_idle} s) with a delivery count of 1, "
            "and it succeeded"
        )
