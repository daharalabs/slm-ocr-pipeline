"""A stand-in delivery: it moves each job through its life as a parse would,
without one (the stand-in worker's part, on this target). No document is opened:
a job is ``queued`` for one delay, then ``running`` for another, then ends with
the outcome given, with the result given for it. It is for tests and local work
only."""

import logging
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Literal

from slm_ocr_modal.target.jobs import JobStatus
from slm_ocr_modal.target.store import Store

_logger = logging.getLogger(__name__)

Outcome = Literal[JobStatus.SUCCEEDED, JobStatus.PARTIAL, JobStatus.FAILED]
_FAILURE = "The stand-in delivery was started to fail every job."


class StandInDelivery:
    """A ``Delivery`` whose calls are threads. ``results`` holds the result of
    each outcome that has one."""

    def __init__(
        self,
        store: Store,
        *,
        results: Mapping[JobStatus, bytes],
        outcome: Outcome = JobStatus.SUCCEEDED,
        delay_before_running: float = 0.0,
        delay_before_end: float = 0.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._store = store
        self._results = results
        self._outcome: Outcome = outcome
        self._delay_before_running = delay_before_running
        self._delay_before_end = delay_before_end
        self._sleep = sleep
        self._calls: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    def spawn(self, job_id: str) -> str:
        call_id = f"fc-{uuid.uuid4()}"
        call = threading.Thread(target=self._work, args=(job_id,), daemon=True)
        call.start()
        with self._lock:
            self._calls[call_id] = call
        return call_id

    def call_ended(self, call_id: str) -> bool:
        with self._lock:
            call = self._calls[call_id]
        return not call.is_alive()

    def unfinished(self) -> int:
        with self._lock:
            return sum(call.is_alive() for call in self._calls.values())

    def _work(self, job_id: str) -> None:
        try:
            self._sleep(self._delay_before_running)
            if self._store.write_attempts(job_id, 1) is None:
                return
            self._sleep(self._delay_before_end)
            if self._outcome is JobStatus.FAILED:
                self._store.fail(job_id, _FAILURE)
            else:
                self._store.finish_with_result(
                    job_id, self._outcome, self._results[self._outcome]
                )
        except Exception:
            # The call has ended, and a read of the job ends it (C188).
            _logger.exception("the call failed", extra={"job_id": job_id})
