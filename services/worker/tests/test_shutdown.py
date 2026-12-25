"""How the worker stops (C82): what it does with the attempts running, with the
read under way, and with the signals a process gets."""

import asyncio
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
import redis

from loop_support import (
    RESULT,
    Engine,
    ScriptedParser,
    play,
    settings,
    until,
    working,
)
from metrics_support import ended, read
from slm_ocr_worker import cli
from slm_ocr_worker.metrics import Metrics
from slm_ocr_worker.parsing import Attempt, Parsed
from store_support import Rigged, rigged
from worker_support import (
    PIPELINE,
    STREAM,
    Server,
    deliveries,
    drained,
    holders,
    pending,
    status,
    submit,
)

# Seconds. A stop with WORKER_SHUTDOWN_TIMEOUT=1: that, the 3 s for what is left
# to do, and room for a process to end on a busy machine.
BOUND = 6


def test_an_attempt_that_ends_in_time_is_finished(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        gate = parser.hold("job-1")
        async with working(settings(valkey_url, engine), parser) as running:
            await until(lambda: parser.parsed)
            running.stop.request()
            await asyncio.sleep(0.5)
            assert not running.task.done()
            gate.set()
            async with asyncio.timeout(5):
                await running.task
        assert parser.ended == []

    play(scenario())

    assert status(valkey) == "succeeded"
    assert drained(valkey)


def test_an_attempt_past_the_deadline_is_ended_and_handed_back_for_another(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url,
            engine,
            WORKER_SHUTDOWN_TIMEOUT="1",
            WORKER_CLAIM_IDLE="60",
        )
        first = ScriptedParser()
        first.hold("job-1")
        async with working(config, first) as running:
            await until(lambda: first.parsed)
            since = time.monotonic()
            running.stop.request()
            async with asyncio.timeout(5):
                await running.task
            assert 1 <= time.monotonic() - since < 3
        assert first.ended == ["job-1"]
        assert deliveries(valkey) == [0]
        second = ScriptedParser()
        gate = second.hold("job-1")
        async with working(config, second):
            # At once, not once the claim idle time has passed.
            await until(lambda: second.parsed, within=3)
            assert deliveries(valkey) == [1]
            gate.set()
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())


def test_a_second_order_to_stop_ends_the_wait_at_once(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_SHUTDOWN_TIMEOUT="60")
        async with working(config, parser) as running:
            await until(lambda: parser.parsed)
            running.stop.request()
            await asyncio.sleep(0.3)
            running.stop.request()
            async with asyncio.timeout(5):
                await running.task
        assert parser.ended == ["job-1"]

    play(scenario())

    assert deliveries(valkey) == [0]


def test_an_entry_that_the_read_under_way_brings_is_handed_back(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    async def scenario() -> None:
        parser = ScriptedParser()
        config = settings(valkey_url, engine)
        async with working(config, parser) as running:
            await until(lambda: valkey.info("clients")["blocked_clients"] == 1)
            running.stop.request()
            submit(valkey)
            async with asyncio.timeout(5):
                await running.task
        assert parser.parsed == []

    play(scenario())

    assert status(valkey) == "queued"
    # Read, and handed back: the next worker has it with a count of 1.
    assert deliveries(valkey) == [0]
    assert len(holders(valkey)) == 1


def test_a_job_being_handed_back_when_the_order_comes_is_handed_back_once(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", b"{}")
        gate = parser.hold("job-1")
        config = settings(
            valkey_url,
            engine,
            WORKER_SHUTDOWN_TIMEOUT="1",
            WORKER_HEARTBEAT="1",
            WORKER_CLAIM_IDLE="60",
        )
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            engine.status = 503
            released = rigged(running).shut("release")
            gate.set()
            await until(lambda: "release" in rigged(running).calls)
            running.stop.request()
            await asyncio.sleep(1.3)
            released.set()
            async with asyncio.timeout(5):
                await running.task
            assert rigged(running).calls.count("release") == 1

    play(scenario())

    # No heartbeat came after the hand-back to undo the idle time it gave.
    assert deliveries(valkey) == [0]
    assert pending(valkey)[0][2] >= 60_000


def test_a_job_store_gone_at_shutdown_does_not_hold_the_worker(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_SHUTDOWN_TIMEOUT="1")
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            rigged(running).failing["release"] = redis.ConnectionError("gone")
            running.stop.request()
            async with asyncio.timeout(10):
                await running.task

    play(scenario())

    assert "the entry could not be handed back" in caplog.messages
    assert deliveries(valkey) == [1]


# A job store that stalls, as one paused or cut off from the worker does, holds a
# call for up to the socket's 30 s. The stop is bounded all the same.


def test_a_heartbeat_that_waits_on_the_job_store_holds_up_no_hand_back(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.hold("job-1")
        config = settings(
            valkey_url,
            engine,
            WORKER_SHUTDOWN_TIMEOUT="1",
            WORKER_HEARTBEAT="1",
            WORKER_CLAIM_IDLE="60",
        )
        async with working(config, parser, store_class=Rigged) as running:
            store = rigged(running)
            await until(lambda: parser.parsed)
            store.shut("touch")
            await until(lambda: "touch" in store.calls)
            running.stop.request()
            async with asyncio.timeout(BOUND):
                await running.task

    play(scenario())

    assert deliveries(valkey) == [0]


def test_a_reader_that_waits_on_a_touch_holds_up_no_hand_back(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.hold("job-1")
        config = settings(
            valkey_url,
            engine,
            WORKER_SHUTDOWN_TIMEOUT="1",
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="1",
            WORKER_CLAIM_IDLE="60",
        )
        async with working(config, parser, store_class=Rigged) as running:
            store = rigged(running)
            await until(lambda: parser.parsed)
            # After a failed heartbeat the reader touches too, before it takes
            # anything back.
            store.failing["touch"] = redis.ConnectionError("gone")
            await until(lambda: "touch" in store.calls)
            del store.failing["touch"]
            store.calls.clear()
            store.shut("touch")
            await until(lambda: "touch" in store.calls)
            running.stop.request()
            async with asyncio.timeout(BOUND):
                await running.task

    play(scenario())

    assert deliveries(valkey) == [0]


def test_every_wait_of_a_stop_comes_out_of_one_bound(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey, "back")
    submit(valkey, "kept")

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["back"] = Parsed("partial", b"{}")
        gate = parser.hold("back")
        parser.hold("kept")
        config = settings(
            valkey_url,
            engine,
            WORKER_SHUTDOWN_TIMEOUT="1",
            WORKER_MAX_JOBS="3",
            WORKER_HEARTBEAT="100",
            WORKER_CLAIM_IDLE="300",
        )
        async with working(config, parser, store_class=Rigged) as running:
            store = rigged(running)
            await until(lambda: len(parser.parsed) == 2)
            # A read that does not return, a hand-back under way that fails,
            # and an attempt that runs on.
            store.shut("reclaim")
            await until(lambda: "reclaim" in store.calls)
            engine.status = 503
            store.failing["release"] = redis.ConnectionError("gone")
            gate.set()
            await until(lambda: "release" in store.calls)
            running.stop.request()
            async with asyncio.timeout(BOUND):
                await running.task

    play(scenario())


def test_a_start_that_the_job_store_holds_up_does_not_hold_a_stop(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    async def scenario() -> None:
        config = settings(valkey_url, engine)
        async with working(config, ScriptedParser(), store_class=Rigged) as running:
            store = rigged(running)
            store.shut("delete_idle_consumers")
            await until(lambda: "delete_idle_consumers" in store.calls)
            running.stop.request()
            async with asyncio.timeout(BOUND):
                await running.task

    play(scenario())


# As when the parse process takes a while to be killed.
def test_a_stop_hands_back_no_entry_that_another_worker_has(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    class SlowToEnd(ScriptedParser):
        async def parse(self, job_id: str, document: bytes) -> Attempt:
            try:
                return await super().parse(job_id, document)
            except asyncio.CancelledError:
                await asyncio.sleep(1)
                raise

    submit(valkey)

    async def scenario() -> None:
        parser = SlowToEnd()
        parser.hold("job-1")
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="60"
        )
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            [(entry_id, _, _, _)] = pending(valkey)
            valkey.xclaim(STREAM, "workers", "other", 0, [entry_id])
            await until(lambda: parser.ended == ["job-1"])
            running.stop.now()
            async with asyncio.timeout(BOUND):
                await running.task
            assert "release" not in rigged(running).calls

    play(scenario())

    assert holders(valkey) == ["other"]


def test_an_attempt_that_is_too_slow_to_end_is_left_and_said_to_be(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Stubborn(ScriptedParser):
        async def parse(self, job_id: str, document: bytes) -> Attempt:
            try:
                return await super().parse(job_id, document)
            except asyncio.CancelledError:
                await asyncio.sleep(30)
                raise

    submit(valkey)

    async def scenario() -> None:
        parser = Stubborn()
        parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_SHUTDOWN_TIMEOUT="1")
        async with working(config, parser) as running:
            await until(lambda: parser.parsed)
            running.stop.request()
            async with asyncio.timeout(BOUND):
                await running.task

    play(scenario())

    assert "the entry could not be handed back" in caplog.messages
    assert deliveries(valkey) == [1]


def test_an_order_to_stop_while_the_job_store_is_away_at_startup_is_obeyed(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    async def scenario() -> None:
        config = settings(valkey_url, engine)
        async with working(config, ScriptedParser(), store_class=Rigged) as running:
            rigged(running).failing["ensure_group"] = redis.ConnectionError("gone")
            await until(lambda: "ensure_group" in rigged(running).calls)
            running.stop.request()
            async with asyncio.timeout(10):
                await running.task

    play(scenario())

    assert not valkey.exists(STREAM)


# The process.


def test_the_command_exits_0_once_it_is_told_to_stop(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in list(os.environ):
        if name.startswith(("WORKER_", "SLM_OCR_")):
            monkeypatch.delenv(name)
    for name, value in PIPELINE.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SLM_OCR_ENGINE_URL", engine.url)
    monkeypatch.setenv("SLM_OCR_ENGINE_HEADERS", "X-Key: k")
    monkeypatch.setenv("WORKER_REDIS_URL", valkey_url)
    monkeypatch.setenv("WORKER_LISTEN_ADDR", "127.0.0.1:0")
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", root.handlers[:])
    monkeypatch.setattr(root, "level", root.level)
    submit(valkey)

    def tell() -> None:
        # Once a job is done, the worker has long been listening for signals.
        wait_for(valkey, "succeeded")
        os.kill(os.getpid(), signal.SIGTERM)

    teller = threading.Thread(target=tell)
    teller.start()
    try:
        assert cli.main(ScriptedParser()) == 0
    finally:
        teller.join()

    assert engine.asked[0].headers["x-key"] == "k"


@contextmanager
def worker_process(
    url: str, engine: Engine, attempt_seconds: float, **variables: str
) -> Generator[subprocess.Popen[str]]:
    """``slm-ocr-worker`` as a process of its own, with a parser of the tests'."""
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("WORKER_", "SLM_OCR_"))
    }
    environment |= PIPELINE | {
        "SLM_OCR_ENGINE_URL": engine.url,
        "WORKER_REDIS_URL": url,
        "WORKER_LISTEN_ADDR": "127.0.0.1:0",
        "TEST_ATTEMPT_SECONDS": str(attempt_seconds),
    }
    process = subprocess.Popen(  # noqa: S603 - the tests' own program
        [sys.executable, str(Path(__file__).parent / "worker_process.py")],
        env=environment | variables,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        yield process
    finally:
        process.kill()
        process.communicate()


def wait_for(valkey: Server, state: str) -> None:
    deadline = time.monotonic() + 20
    while status(valkey) != state:
        assert time.monotonic() < deadline, f"the job did not become {state}"
        time.sleep(0.02)


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_lets_the_attempt_end_and_the_process_exit_0(
    valkey: Server, valkey_url: str, engine: Engine, sent: signal.Signals
) -> None:
    submit(valkey)

    with worker_process(valkey_url, engine, 1.5) as process:
        wait_for(valkey, "running")
        process.send_signal(sent)
        output, _ = process.communicate(timeout=20)

    assert process.returncode == 0, output
    assert status(valkey) == "succeeded"
    assert drained(valkey)
    assert "the worker stopped" in output


def test_sigterm_past_the_deadline_hands_the_job_back_and_exits_0(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    with worker_process(valkey_url, engine, 60, WORKER_SHUTDOWN_TIMEOUT="1") as process:
        wait_for(valkey, "running")
        process.send_signal(signal.SIGTERM)
        output, _ = process.communicate(timeout=20)

    assert process.returncode == 0, output
    assert status(valkey) == "running"
    assert deliveries(valkey) == [0]


def test_a_second_signal_ends_the_wait(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    with worker_process(
        valkey_url, engine, 60, WORKER_SHUTDOWN_TIMEOUT="60"
    ) as process:
        wait_for(valkey, "running")
        process.send_signal(signal.SIGTERM)
        time.sleep(0.3)
        process.send_signal(signal.SIGTERM)
        output, _ = process.communicate(timeout=20)

    assert process.returncode == 0, output
    assert len(pending(valkey)) == 1


@pytest.mark.parametrize("paused", ["while a job runs", "before it starts"])
def test_sigterm_with_the_job_store_stalled_exits_0_within_the_bound(
    valkey: Server, valkey_url: str, engine: Engine, paused: str
) -> None:
    submit(valkey)
    # Writes only, which scripts and reads of the stream are, so that this test
    # can still look and end the pause.
    if paused == "before it starts":
        valkey.client_pause(60_000, all=False)

    with worker_process(
        valkey_url,
        engine,
        60,
        WORKER_SHUTDOWN_TIMEOUT="1",
        WORKER_HEARTBEAT="1",
        WORKER_MAX_JOBS="2",
    ) as process:
        assert process.stdout is not None
        assert "the worker starts" in process.stdout.readline()
        if paused == "while a job runs":
            wait_for(valkey, "running")
            valkey.client_pause(60_000, all=False)
        # Long enough for a heartbeat, and a read, to be waiting on the server.
        time.sleep(1.5)
        since = time.monotonic()
        process.send_signal(signal.SIGTERM)
        output, _ = process.communicate(timeout=50)
        took = time.monotonic() - since
        valkey.client_unpause()

    assert process.returncode == 0, output
    assert took < BOUND, output


def test_a_fault_of_the_deployment_exits_1_with_a_line_naming_it(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    engine.status = 401

    with worker_process(valkey_url, engine, 0) as process:
        output, _ = process.communicate(timeout=20)

    assert process.returncode == 1, output
    assert '"level": "ERROR", "message": "SLM_OCR_ENGINE_URL: ' in output


def test_a_hand_back_that_never_ends_does_not_hold_the_worker(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", b"{}")
        gate = parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_SHUTDOWN_TIMEOUT="1")
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            engine.status = 503
            rigged(running).failing["release"] = redis.ConnectionError("gone")
            gate.set()
            await until(lambda: "release" in rigged(running).calls)
            running.stop.request()
            async with asyncio.timeout(8):
                await running.task

    play(scenario())

    assert deliveries(valkey) == [1]


class _AnswersAnyway(ScriptedParser):
    """A ``Parser`` whose attempt has its answer as it is cancelled."""

    async def parse(self, job_id: str, document: bytes) -> Attempt:
        try:
            return await super().parse(job_id, document)
        except asyncio.CancelledError:
            return Parsed("succeeded", RESULT)


# The deadline of a stop comes as the attempt ends: the job is finished, and the
# stop, which was ending it, looks at the entry too.
def test_an_attempt_that_ends_as_the_stop_ends_it_is_counted_once(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    metrics = Metrics()

    async def scenario() -> None:
        parser = _AnswersAnyway()
        parser.hold("job-1")
        config = settings(valkey_url, engine)
        async with working(config, parser, metrics=metrics) as running:
            await until(lambda: parser.parsed)
            running.stop.now()
            async with asyncio.timeout(10):
                await running.task

    play(scenario())

    assert status(valkey) == "succeeded"
    assert ended(metrics) == {"succeeded": 1}
    assert read(metrics, "attempt_seconds_count", ending="succeeded") == 1
