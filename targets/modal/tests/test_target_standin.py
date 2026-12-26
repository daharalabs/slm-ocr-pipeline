"""The stand-in delivery: each job ends with a set outcome after set delays, with
an example result and no document worked on."""

import json
import logging
import threading
from collections.abc import Callable

import pytest
from modal.exception import ConnectionError as ModalConnectionError

from fake_dict import FakeDict
from slm_ocr_modal.target.jobs import JobStatus
from slm_ocr_modal.target.standin import Outcome, StandInDelivery
from slm_ocr_modal.target.store import Store

RESULTS = {JobStatus.SUCCEEDED: b"all of it", JobStatus.PARTIAL: b"some of it"}


class Delays:
    """Delays that end when the test says."""

    def __init__(self) -> None:
        self.asked: list[float] = []
        self._begun = threading.Semaphore(0)
        self._over = threading.Semaphore(0)

    def __call__(self, seconds: float) -> None:
        self.asked.append(seconds)
        self._begun.release()
        assert self._over.acquire(timeout=30)

    def begun(self) -> None:
        """Waits for the next delay to begin."""
        assert self._begun.acquire(timeout=30)

    def end(self) -> None:
        self._over.release()


def submitted(store: Store, job_id: str = "a-job") -> str:
    assert store.create(job_id)
    store.write_document(job_id, b"a document")
    return job_id


def until(condition: Callable[[], bool]) -> None:
    waited = threading.Event()
    for _ in range(3000):
        if condition():
            return
        waited.wait(0.01)
    raise AssertionError("it did not happen")


@pytest.mark.parametrize("outcome", [JobStatus.SUCCEEDED, JobStatus.PARTIAL])
def test_a_job_is_queued_then_running_then_ends_with_its_result(
    outcome: Outcome,
) -> None:
    store, delays = Store(FakeDict()), Delays()
    delivery = StandInDelivery(
        store,
        outcome=outcome,
        results=RESULTS,
        delay_before_running=2,
        delay_before_end=3,
        sleep=delays,
    )
    job_id = submitted(store)

    call_id = delivery.spawn(job_id)

    delays.begun()
    assert _status(store, job_id) is JobStatus.QUEUED
    assert (delivery.call_ended(call_id), delivery.unfinished()) == (False, 1)
    delays.end()
    delays.begun()
    assert _status(store, job_id) is JobStatus.RUNNING
    delays.end()
    until(lambda: delivery.call_ended(call_id))
    assert delivery.unfinished() == 0
    assert delays.asked == [2, 3]
    assert _status(store, job_id) is outcome
    assert store.read_result(job_id) == RESULTS[outcome]
    assert store.read_document(job_id) is None


def test_a_job_that_is_to_fail_ends_failed_with_no_result() -> None:
    store = Store(FakeDict())
    delivery = StandInDelivery(store, outcome=JobStatus.FAILED, results=RESULTS)
    job_id = submitted(store)

    call_id = delivery.spawn(job_id)

    until(lambda: delivery.call_ended(call_id))
    record = store.read(job_id)
    assert record is not None
    assert (record.status, record.attempts) == (JobStatus.FAILED, 1)
    assert record.error is not None
    assert store.read_result(job_id) is None


@pytest.mark.parametrize("delay", ["delay_before_running", "delay_before_end"])
def test_a_job_that_is_gone_is_left_so(delay: str) -> None:
    dictionary, delays = FakeDict(), Delays()
    store = Store(dictionary)
    delivery = StandInDelivery(store, results=RESULTS, sleep=delays)
    job_id = submitted(store)
    call_id = delivery.spawn(job_id)

    delays.begun()
    if delay == "delay_before_end":
        delays.end()
        delays.begun()
    store.delete(job_id)
    delays.end()
    delays.end()

    until(lambda: delivery.call_ended(call_id))
    assert dictionary.values == {}


def test_a_call_that_fails_has_ended_and_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    dictionary = FakeDict()
    store = Store(dictionary)
    job_id = submitted(store)
    dictionary.failure = ModalConnectionError("no")
    delivery = StandInDelivery(store, results=RESULTS)

    with caplog.at_level(logging.ERROR):
        call_id = delivery.spawn(job_id)
        until(lambda: delivery.call_ended(call_id))

    (logged,) = caplog.records
    assert json.dumps(logged.__dict__["job_id"]) == '"a-job"'


def test_a_call_it_never_made_cannot_be_told_of() -> None:
    delivery = StandInDelivery(Store(FakeDict()), results=RESULTS)

    with pytest.raises(KeyError):
        delivery.call_ended("fc-unknown")


def _status(store: Store, job_id: str) -> JobStatus:
    record = store.read(job_id)
    assert record is not None
    return record.status
