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
    Engine,
    ScriptedParser,
    play,
    settings,
    until,
    working,
)
from slm_ocr_worker import cli
from slm_ocr_worker.parsing import Parsed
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
