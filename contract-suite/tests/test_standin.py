"""The **stand-in worker**, against a real Valkey.

Jobs are written and read here by the layout of ``docs/job-store.md``, which is
all that the API and a worker share.
"""

import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

import pytest
import redis

from slm_ocr_contract.standin import StandinWorker
from slm_ocr_contract.standin.__main__ import main

RECORD = "slm-ocr:job:job-1"
DOCUMENT = "slm-ocr:job:job-1:document"
RESULT = "slm-ocr:job:job-1:result"
STREAM = "slm-ocr:jobs"
CREATED = "2026-01-01T10:00:00.000Z"
# A time as a record holds it.
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
EXAMPLES = Path(__file__).resolve().parents[2] / "contracts" / "examples" / "valid"


def submit(valkey: redis.Redis, job_id: str = "job-1", prefix: str = "slm-ocr") -> None:
    """Write a job as the API does: its document, then its record and its stream
    entry in one transaction. It expires in 50 seconds, sooner than the worker's
    own job TTL in these tests, so that the worker's resetting it shows."""
    record = f"{prefix}:job:{job_id}"
    valkey.set(f"{record}:document", "%PDF-", ex=50)
    transaction = valkey.pipeline(  # pyright: ignore[reportUnknownMemberType]
        transaction=True
    )
    transaction.hset(record, mapping={"status": "queued", "created_at": CREATED})
    transaction.expire(record, 50)
    transaction.xadd(f"{prefix}:jobs", {"job_id": job_id})
    transaction.execute()


def hash_of(valkey: redis.Redis, key: str) -> dict[str, str]:
    # The connection answers in text, which redis-py's types do not say.
    return cast("dict[str, str]", valkey.hgetall(key))


def keys_of(valkey: redis.Redis) -> list[str]:
    keys = valkey.keys()  # pyright: ignore[reportUnknownMemberType]
    return sorted(cast("list[str]", keys))


def assert_entry_gone(valkey: redis.Redis, stream: str = STREAM) -> None:
    """The entry is acknowledged, so not pending, and deleted."""
    assert valkey.xlen(stream) == 0
    pending = cast("dict[str, object]", valkey.xpending(stream, "workers"))
    assert pending["pending"] == 0


def test_a_job_goes_from_queued_through_running_to_succeeded(
    valkey: redis.Redis, valkey_url: str
) -> None:
    seen: list[tuple[float, object]] = []
    worker = StandinWorker(
        valkey_url,
        delay_before_running=1.5,
        delay_before_end=2.5,
        job_ttl=600,
        sleep=lambda seconds: seen.append((seconds, hash_of(valkey, RECORD))),
    )
    worker.ensure_group()
    submit(valkey)

    assert worker.work_one()

    queued = {"status": "queued", "created_at": CREATED}
    record = hash_of(valkey, RECORD)
    started_at, finished_at = record["started_at"], record["finished_at"]
    running = {**queued, "status": "running", "started_at": started_at}
    assert seen == [(1.5, queued), (2.5, running)]
    assert record == {**running, "status": "succeeded", "finished_at": finished_at}
    assert TIME.fullmatch(started_at)
    assert TIME.fullmatch(finished_at)
    assert CREATED <= started_at <= finished_at
    result = (EXAMPLES / "two-stage-pdf.json").read_text(encoding="utf-8")
    assert valkey.get(RESULT) == result
    assert not valkey.exists(DOCUMENT)
    assert_entry_gone(valkey)
    assert 50 < valkey.ttl(RECORD) <= 600
    assert 50 < valkey.ttl(RESULT) <= 600


def test_a_partial_job_has_the_partial_example_as_its_result(
    valkey: redis.Redis, valkey_url: str
) -> None:
    submit(valkey)

    with StandinWorker(valkey_url, outcome="partial", job_ttl=600) as worker:
        worker.ensure_group()
        assert worker.work_one()

    assert valkey.hget(RECORD, "status") == "partial"
    result = (EXAMPLES / "partial-with-failed-elements.json").read_text("utf-8")
    assert valkey.get(RESULT) == result
    assert not valkey.exists(DOCUMENT)
    assert_entry_gone(valkey)


def test_a_failed_job_says_why_and_has_no_result(
    valkey: redis.Redis, valkey_url: str
) -> None:
    submit(valkey)

    with StandinWorker(valkey_url, outcome="failed", job_ttl=600) as worker:
        worker.ensure_group()
        assert worker.work_one()

    record = hash_of(valkey, RECORD)
    assert record["status"] == "failed"
    assert record["error_code"] == "processing_failed"
    assert record["error_message"]
    assert TIME.fullmatch(record["started_at"])
    assert TIME.fullmatch(record["finished_at"])
    assert not valkey.exists(RESULT)
    assert not valkey.exists(DOCUMENT)
    assert_entry_gone(valkey)
    assert 50 < valkey.ttl(RECORD) <= 600


def test_a_job_ends_on_a_full_server_that_holds_no_script(
    valkey: redis.Redis, valkey_url: str
) -> None:
    submit(valkey)
    with StandinWorker(valkey_url, job_ttl=600) as worker:
        worker.ensure_group()
        # redis-py leaves the types of these commands unannotated.
        server = cast("Any", valkey)
        limit = server.config_get("maxmemory")["maxmemory"]
        # As after a restart: the server holds no script.
        server.script_flush()
        server.config_set("maxmemory", "1mb")
        try:
            assert worker.work_one()
        finally:
            server.config_set("maxmemory", limit)

    assert valkey.hget(RECORD, "status") == "succeeded"
    assert_entry_gone(valkey)


def test_an_entry_whose_record_has_expired_is_acknowledged_and_dropped(
    valkey: redis.Redis, valkey_url: str
) -> None:
    submit(valkey)
    valkey.delete(RECORD, DOCUMENT)

    with StandinWorker(valkey_url) as worker:
        worker.ensure_group()
        assert worker.work_one()

    assert_entry_gone(valkey)
    assert keys_of(valkey) == [STREAM]


def test_a_job_whose_document_has_expired_fails(
    valkey: redis.Redis, valkey_url: str
) -> None:
    submit(valkey)
    valkey.delete(DOCUMENT)

    with StandinWorker(valkey_url, job_ttl=600) as worker:
        worker.ensure_group()
        assert worker.work_one()

    record = hash_of(valkey, RECORD)
    assert record["status"] == "failed"
    assert record["error_code"] == "processing_failed"
    assert "document expired" in record["error_message"]
    assert not valkey.exists(RESULT)
    assert_entry_gone(valkey)


def test_with_no_job_waiting_the_worker_says_so(
    valkey: redis.Redis, valkey_url: str
) -> None:
    with StandinWorker(valkey_url) as worker:
        worker.ensure_group()

        assert not worker.work_one(wait=0.05)


def test_the_group_starts_at_the_first_entry_and_is_created_once(
    valkey: redis.Redis, valkey_url: str
) -> None:
    # Submitted before any worker, so before there is a group.
    submit(valkey)

    with StandinWorker(valkey_url) as first, StandinWorker(valkey_url) as second:
        first.ensure_group()
        second.ensure_group()

        assert first.work_one()
        assert not second.work_one(wait=0.05)

    assert valkey.hget(RECORD, "status") == "succeeded"


def test_the_keys_start_with_the_given_prefix(
    valkey: redis.Redis, valkey_url: str
) -> None:
    submit(valkey, prefix="other")

    with StandinWorker(valkey_url, key_prefix="other", job_ttl=600) as worker:
        worker.ensure_group()
        assert worker.work_one()

    assert valkey.hget("other:job:job-1", "status") == "succeeded"
    assert valkey.exists("other:job:job-1:result")
    assert_entry_gone(valkey, "other:jobs")
    assert keys_of(valkey) == [
        "other:job:job-1",
        "other:job:job-1:result",
        "other:jobs",
    ]


def test_the_command_works_the_jobs_until_it_is_stopped(
    valkey: redis.Redis, valkey_url: str
) -> None:
    command = [sys.executable, "-m", "slm_ocr_contract.standin"]
    options = ["--redis-url", valkey_url, "--outcome", "partial", "--job-ttl", "600"]
    process = subprocess.Popen(  # noqa: S603 - fixed arguments, no shell
        [*command, *options], stderr=subprocess.PIPE, text=True
    )
    try:
        for job_id in ("job-1", "job-2"):
            submit(valkey, job_id)
        deadline = time.monotonic() + 30
        while valkey.hget("slm-ocr:job:job-2", "status") != "partial":
            assert process.poll() is None, "the stand-in worker ended"
            assert time.monotonic() < deadline, "job-2 was not finished in 30 s"
            time.sleep(0.05)
    finally:
        # Ctrl-C, which Windows cannot send to one process.
        if sys.platform == "win32":
            process.kill()
        else:
            process.send_signal(signal.SIGINT)
        _, log = process.communicate(timeout=10)

    if sys.platform != "win32":
        assert process.returncode == 0, log
    assert "Traceback" not in log
    # Job 1's end was logged before job 2 was taken. Job 2's is logged after the
    # status waited for above, so the signal may come first: it is not asserted.
    assert "job job-1: partial" in log
    assert 50 < valkey.ttl(RECORD) <= 600


@pytest.mark.parametrize("seconds", ["0", "-1", "1.5", "a day"])
def test_the_command_refuses_a_job_ttl_that_is_not_whole_seconds(seconds: str) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["--job-ttl", seconds])

    assert stopped.value.code == 2
