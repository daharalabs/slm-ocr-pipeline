"""The local delivery: the body of ``parse`` run in this process, in place of
Modal's function calls."""

import asyncio
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from engine_server_support import Answer, Asked, engine_server
from slm_ocr.pipeline.settings import SettingsError
from slm_ocr_modal.target.delivery import LocalDelivery
from slm_ocr_modal.target.jobs import JobStatus
from slm_ocr_modal.target.local import local_delivery
from slm_ocr_modal.target.parse import Limits
from slm_ocr_modal.target.store import MemoryDictionary, Store


class Jobs:
    """Bodies that run until the test lets them end."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.cancelled: list[str] = []
        self.done = threading.Event()
        self.failure: Exception | None = None

    async def run(self, job_id: str) -> None:
        self.started.append(job_id)
        try:
            while not self.done.is_set():
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            self.cancelled.append(job_id)
            raise
        if self.failure is not None:
            raise self.failure


def until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_a_call_is_unfinished_until_its_body_ends() -> None:
    jobs = Jobs()
    with LocalDelivery(jobs.run, at_once=2) as delivery:
        call = delivery.spawn("one")
        until(lambda: jobs.started == ["one"])
        assert not delivery.call_ended(call)
        assert delivery.unfinished() == 1

        jobs.done.set()

        until(lambda: delivery.call_ended(call))
        assert delivery.unfinished() == 0


def test_no_more_jobs_run_at_once_than_given_and_the_rest_count_as_unfinished() -> None:
    jobs = Jobs()
    with LocalDelivery(jobs.run, at_once=2) as delivery:
        calls = [delivery.spawn(job) for job in ("one", "two", "three")]
        until(lambda: len(jobs.started) == 2)
        time.sleep(0.05)

        assert jobs.started == ["one", "two"]
        assert delivery.unfinished() == 3
        assert len(set(calls)) == 3

        jobs.done.set()
        until(lambda: delivery.unfinished() == 0)
        assert jobs.started == ["one", "two", "three"]


def test_by_default_two_jobs_run_at_once_as_parse_s_containers_do() -> None:
    jobs = Jobs()
    with LocalDelivery(jobs.run) as delivery:
        for job in ("one", "two", "three"):
            delivery.spawn(job)
        until(lambda: len(jobs.started) == 2)
        time.sleep(0.05)

        # ``parse``'s ``max_containers`` (C172).
        assert jobs.started == ["one", "two"]

        jobs.done.set()
        until(lambda: delivery.unfinished() == 0)


def test_a_call_that_ends_in_an_error_has_ended_and_only_its_type_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    jobs = Jobs()
    jobs.failure = RuntimeError("s3cret")
    jobs.done.set()
    with LocalDelivery(jobs.run, at_once=1) as delivery:
        call = delivery.spawn("one")

        until(lambda: delivery.call_ended(call))
        until(lambda: any(r.levelno == logging.ERROR for r in caplog.records))

    [error] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert vars(error)["job_id"] == "one"
    assert vars(error)["error"] == "RuntimeError"
    assert "s3cret" not in str(vars(error))


def test_a_call_it_does_not_know_has_ended() -> None:
    with LocalDelivery(Jobs().run, at_once=1) as delivery:
        assert delivery.call_ended("of-another-process")


def test_closing_ends_the_bodies_still_running() -> None:
    jobs = Jobs()
    with LocalDelivery(jobs.run, at_once=1) as delivery:
        delivery.spawn("one")
        delivery.spawn("two")
        until(lambda: jobs.started == ["one"])

    assert jobs.cancelled == ["one"]
    assert jobs.started == ["one"]


def test_a_setting_that_cannot_be_used_is_refused_before_any_job() -> None:
    with pytest.raises(SettingsError, match="SLM_OCR_TARGET_EXTRA_ENGINE_HEADERS"):
        local_delivery(
            {"SLM_OCR_TARGET_EXTRA_ENGINE_HEADERS": "Authorization: x"},
            Store(MemoryDictionary()),
        )


def engine_at(url: str) -> dict[str, str]:
    return {
        "SLM_OCR_ENGINE_URL": url,
        "SLM_OCR_MODEL": "test/recogniser",
        "SLM_OCR_PROFILE": "glm-ocr",
    }


@pytest.mark.parametrize(
    "url",
    [
        "https://planted.example.invalid",
        "http://10.0.0.1:8000",
        "http://127.0.0.1@planted.example.invalid",
        "http://localhost.planted.example.invalid",
        "http://0.0.0.0:8000",
    ],
)
def test_an_engine_that_is_not_on_this_machine_is_refused(url: str) -> None:
    with pytest.raises(SettingsError) as refused:
        local_delivery(engine_at(url), Store(MemoryDictionary()))

    assert str(refused.value).startswith("SLM_OCR_ENGINE_URL: ")
    # The URL can name a workspace, or hold a password.
    assert "planted" not in str(refused.value)


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1:18000", "http://[::1]:18000", "http://LocalHost:18000"],
)
def test_an_engine_on_this_machine_is_taken(url: str) -> None:
    with local_delivery(engine_at(url), Store(MemoryDictionary())) as delivery:
        assert delivery.unfinished() == 0


def test_a_spawned_job_is_parsed_to_its_ending(tmp_path: Path) -> None:
    store = Store(MemoryDictionary())
    assert store.create("job")
    store.write_document("job", b"%PDF-1.7")

    def never(number: int, request: Asked) -> Answer:
        raise AssertionError("the engine is asked for no completion")

    with engine_server(never, get=lambda request: (200, {}, "")) as server:
        environ = {
            "PATH": os.environ["PATH"],
            # No weights here: the parse process refuses the document's parse,
            # and every attempt at it fails.
            "HOME": str(tmp_path),
            "SLM_OCR_ENGINE_URL": server.base_url,
            "SLM_OCR_MODEL": "test/recogniser",
            "SLM_OCR_PROFILE": "glm-ocr",
        }
        with local_delivery(environ, store, limits=Limits(ask_every=0.01)) as delivery:
            call = delivery.spawn("job")
            until(lambda: delivery.call_ended(call))

    record = store.read("job")
    assert record is not None
    assert record.status is JobStatus.FAILED
    assert record.attempts == 3
