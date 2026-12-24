"""The **stand-in worker** does the worker's part of ``docs/job-store.md`` that a
job's life needs, so that the contract suite has jobs that move on the Rust API.

It reads jobs through the consumer group, marks each ``running``, ends it with
the outcome given at startup after the delays given there, with one of the
example results, and leaves the record's and the entry's fate to the same two
Lua scripts that a worker runs. No document is opened. It takes back no entry
left by a worker that died, retries nothing and dead-letters nothing: that is the
worker's work (milestone 8).
"""

import hashlib
import logging
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self, cast

import redis
from redis.exceptions import NoScriptError

from slm_ocr_contract.outcomes import Outcome, example_results

logger = logging.getLogger(__name__)

# The worker's scripts, which the API's and the worker's tests hold to the layout.
_SCRIPTS = (
    Path(__file__).resolve().parents[4]
    / "services"
    / "worker"
    / "src"
    / "slm_ocr_worker"
    / "lua"
)
# The consumer group the workers read the job stream through.
_GROUP = "workers"
_FAILURE = "The stand-in worker was started to fail every job."
_EXPIRED = "The document expired before it was processed."


def _now() -> str:
    """The time now as a job record holds it."""
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    return now.removesuffix("+00:00") + "Z"


class StandinWorker:
    """A worker on the job store at ``redis_url``.

    Every job ends with ``outcome``. After the worker is handed a job it leaves
    it ``queued`` for ``delay_before_running`` seconds and then ``running`` for
    ``delay_before_end`` seconds, one job at a time. ``job_ttl``, in seconds, and
    ``key_prefix`` are the API's ``API_JOB_TTL`` and ``API_KEY_PREFIX``.
    """

    def __init__(
        self,
        redis_url: str,
        *,
        outcome: Outcome = "succeeded",
        delay_before_running: float = 0.0,
        delay_before_end: float = 0.0,
        job_ttl: int = 86400,
        key_prefix: str = "slm-ocr",
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        # redis-py leaves the types of some keyword arguments unannotated.
        self._client = redis.Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
            redis_url, decode_responses=True
        )
        self._start = self._script("start_job.lua")
        self._finish = self._script("finish_job.lua")
        self._outcome: Outcome = outcome
        self._delay_before_running = delay_before_running
        self._delay_before_end = delay_before_end
        self._job_ttl = job_ttl
        self._prefix = key_prefix
        self._stream = f"{key_prefix}:jobs"
        self._consumer = f"standin-{uuid.uuid4().hex}"
        self._results = example_results()
        self._sleep = sleep

    def _script(self, name: str) -> Callable[..., Any]:
        """The worker's script ``name``, run by its hash, or from its source with
        ``EVAL`` when the server does not hold it: ``register_script`` would send
        ``SCRIPT LOAD``, which a server over its ``maxmemory`` refuses."""
        source = (_SCRIPTS / name).read_text(encoding="utf-8")
        sha = hashlib.sha1(source.encode(), usedforsecurity=False).hexdigest()

        def script(keys: list[str], args: list[Any]) -> Any:
            try:
                return self._client.evalsha(sha, len(keys), *keys, *args)
            except NoScriptError:  # As after a restart of the server.
                return self._client.eval(source, len(keys), *keys, *args)

        return script

    def ensure_group(self) -> None:
        """Create the consumer group, from the start of the stream, so that jobs
        added before it existed are delivered. The API creates it too, so
        neither has to start first."""
        try:
            self._client.xgroup_create(self._stream, _GROUP, id="0", mkstream=True)
        except redis.ResponseError as error:
            if not str(error).startswith("BUSYGROUP"):
                raise

    def work_one(self, wait: float = 1.0) -> bool:
        """Take the next job, if one comes within ``wait`` seconds, and see it to
        its end. Whether there was one."""
        reply = self._client.xreadgroup(
            _GROUP,
            self._consumer,
            {self._stream: ">"},
            count=1,
            # 0 would be no limit.
            block=max(1, round(wait * 1000)),
        )
        if not reply:
            return False
        # One stream was asked, for one entry: [[stream, [(entry ID, fields)]]].
        ((_, ((entry, fields),)),) = cast(
            "list[tuple[str, list[tuple[str, dict[str, str]]]]]", reply
        )
        self._work(entry, fields["job_id"])
        return True

    def run(self) -> None:
        """Work the jobs, one after the other, until interrupted."""
        self.ensure_group()
        logger.info(
            "the stand-in worker is reading %s; every job ends as %s",
            self._stream,
            self._outcome,
        )
        while True:
            self.work_one()

    def _work(self, entry: str, job_id: str) -> None:
        record = f"{self._prefix}:job:{job_id}"
        self._sleep(self._delay_before_running)
        answer = self._start(keys=[record, self._stream], args=[_GROUP, entry, _now()])
        if answer != "running":
            # The job is gone or had finished; the script dropped the entry.
            logger.info("job %s: nothing to do, it is %s", job_id, answer)
            return
        logger.info("job %s: running", job_id)
        outcome, detail = self._outcome_of(record)
        answer = self._finish(
            keys=[record, f"{record}:document", f"{record}:result", self._stream],
            args=[_GROUP, entry, self._job_ttl, outcome, _now(), detail],
        )
        logger.info("job %s: %s", job_id, answer)

    def _outcome_of(self, record: str) -> tuple[Outcome, str | bytes]:
        """How the running job ends, with its result or why it failed."""
        # A worker would read the document here. It is only looked for.
        if not self._client.exists(f"{record}:document"):
            return "failed", _EXPIRED
        self._sleep(self._delay_before_end)
        if self._outcome == "failed":
            return "failed", _FAILURE
        return self._outcome, self._results[self._outcome]

    def close(self) -> None:
        """Close the connections to the server."""
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
