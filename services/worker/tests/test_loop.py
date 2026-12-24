"""The worker's loop, against a real Valkey, with a ``Parser`` of the test's
own."""

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Literal, cast

import pytest
import redis
from redis.exceptions import NoPermissionError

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
from slm_ocr.pipeline.report import ParseReport, StageSeconds
from slm_ocr_worker.loop import WorkerError
from slm_ocr_worker.metrics import Metrics
from slm_ocr_worker.parsing import (
    Attempt,
    DocumentFault,
    NotStarted,
    Parsed,
    ParseFailed,
    ResultTooLarge,
    TimedOut,
    Unanswered,
)
from slm_ocr_worker.store import DeadLetterReason, Entry
from store_support import Rigged, rigged
from worker_support import (
    CREATED,
    DEAD,
    STREAM,
    Server,
    dead_letters,
    deliveries,
    document,
    drained,
    fill,
    hash_of,
    holders,
    idle_for,
    pending,
    record,
    result,
    status,
    submit,
    taken_by,
)


@pytest.mark.parametrize(
    ("answer", "ends"),
    [
        (Parsed("succeeded", RESULT), "succeeded"),
        (Parsed("partial", RESULT), "partial"),
        (ParseFailed("unreadable_document", "it cannot be read"), "failed"),
    ],
)
def test_a_job_goes_from_queued_to_running_to_its_outcome(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    answer: Parsed | ParseFailed,
    ends: str,
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = answer
        gate = parser.hold("job-1")
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: parser.parsed)
            running = hash_of(valkey, record("job-1"))
            assert running["status"] == "running"
            assert running["started_at"]
            gate.set()
            await until(lambda: status(valkey) == ends)

        assert parser.documents == [b"%PDF-"]

    play(scenario())

    job = hash_of(valkey, record("job-1"))
    assert job["finished_at"] >= job["started_at"] >= job["created_at"]
    if ends == "failed":
        assert job["error_code"] == "processing_failed"
        assert job["error_message"] == "it cannot be read"
        assert not valkey.exists(result("job-1"))
    else:
        assert valkey.get(result("job-1")) == RESULT.decode()
        assert 0 < valkey.ttl(result("job-1")) <= 86400
    # The job TTL anew, from when it finished.
    assert valkey.ttl(record("job-1")) > 50
    assert not valkey.exists(document("job-1"))
    assert drained(valkey)
    assert valkey.xlen(DEAD) == 0


def only_entry(valkey: Server) -> Entry:
    """The one entry of the stream."""
    [(entry_id, fields)] = valkey.xrange(STREAM)
    return Entry(entry_id, {k.encode(): v.encode() for k, v in fields.items()})


def test_a_job_that_never_ends_holds_one_slot_and_no_more(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey, "stuck")
    submit(valkey, "quick")

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.hold("stuck")
        config = settings(valkey_url, engine, WORKER_MAX_JOBS="2")
        async with working(config, parser):
            await until(lambda: status(valkey, "quick") == "succeeded")
            assert status(valkey, "stuck") == "running"
        # It was ended at the stop, and its job handed back.
        assert parser.ended == ["stuck"]

    play(scenario())


def test_no_more_attempts_run_at_once_than_the_worker_has_slots(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey, "first")
    submit(valkey, "second")

    async def scenario() -> None:
        parser = ScriptedParser()
        gate = parser.hold("first")
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: parser.parsed)
            await asyncio.sleep(1.5)
            # The worker never holds a job it is not working on.
            assert (parser.parsed, len(pending(valkey))) == (["first"], 1)
            gate.set()
            await until(lambda: status(valkey, "second") == "succeeded")

    play(scenario())


# Taking back.


def test_the_entry_of_a_consumer_that_stopped_is_taken_after_the_claim_idle_time(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="3"
        )
        async with working(config, ScriptedParser()) as first:
            await until(lambda: status(valkey) == "succeeded")
            first.stop.now()
        submit(valkey, "left")
        taken_by(valkey, "gone")
        since = time.monotonic()
        valkey.hset(
            record("left"), mapping={"status": "running", "started_at": CREATED}
        )
        parser = ScriptedParser()
        async with working(config, parser):
            await asyncio.sleep(2)
            assert holders(valkey) == ["gone"]
            assert parser.parsed == []
            await until(lambda: status(valkey, "left") == "succeeded")
            assert 2.9 <= time.monotonic() - since < 6
        assert hash_of(valkey, record("left"))["started_at"] == CREATED

    play(scenario())


def test_an_idle_entry_is_found_behind_more_than_ten_that_are_touched(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    valkey.xgroup_create(STREAM, "workers", id="0", mkstream=True)
    live: list[str] = []
    for number in range(12):
        submit(valkey, f"live-{number}")
        [[_, [(entry_id, _)]]] = valkey.xreadgroup(
            "workers", "live", {STREAM: ">"}, count=1
        )
        live.append(entry_id)
    submit(valkey, "idle")
    taken_by(valkey, "gone")

    async def keep_touching() -> None:
        while True:
            valkey.xclaim(STREAM, "workers", "live", 0, live, justid=True)
            await asyncio.sleep(0.2)

    async def scenario() -> None:
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="3"
        )
        toucher = asyncio.create_task(keep_touching())
        parser = ScriptedParser()
        since = time.monotonic()
        try:
            async with working(config, parser):
                await until(lambda: status(valkey, "idle") == "succeeded")
                taken = time.monotonic() - since
        finally:
            toucher.cancel()
        # Within one poll, a read of 1 s, of the claim idle time passing.
        assert 2.9 <= taken < 3 + 2
        assert parser.parsed == ["idle"]

    play(scenario())


def test_a_handed_back_entry_is_taken_at_once(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    valkey.xgroup_create(STREAM, "workers", id="0", mkstream=True)
    live: list[str] = []
    for number in range(12):
        submit(valkey, f"live-{number}")
        [[_, [(entry_id, _)]]] = valkey.xreadgroup(
            "workers", "live", {STREAM: ">"}, count=1
        )
        live.append(entry_id)
    submit(valkey, "back")
    taken_by(valkey, "other")

    async def scenario() -> None:
        parser = ScriptedParser()
        config = settings(valkey_url, engine, WORKER_CLAIM_IDLE="60")
        async with working(config, parser) as running:
            await asyncio.sleep(1.5)
            assert parser.parsed == []
            [back] = [e for e, consumer, _, _ in pending(valkey) if consumer == "other"]
            since = time.monotonic()
            assert await running.store.release("other", back, 0)
            await until(lambda: status(valkey, "back") == "succeeded")
            assert time.monotonic() - since < 2
        assert parser.parsed == ["back"]

    play(scenario())


def test_a_long_attempt_with_heartbeats_is_not_taken_by_another_worker(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="3"
        )
        first, second = ScriptedParser(), ScriptedParser()
        gate = first.hold("job-1")
        async with working(config, first) as holding:
            await until(lambda: first.parsed)
            async with working(config, second):
                # Five claim idle times, and a little more.
                deadline = time.monotonic() + 16
                while time.monotonic() < deadline:
                    assert holders(valkey) == [holding.worker.consumer]
                    assert deliveries(valkey) == [1]
                    await asyncio.sleep(0.5)
                gate.set()
                await until(lambda: status(valkey) == "succeeded")
        assert second.parsed == []

    play(scenario())


def test_a_worker_whose_entry_is_taken_ends_its_attempt_and_finishes_nothing(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="3"
        )
        first, second = ScriptedParser(), ScriptedParser()
        first.hold("job-1")
        gate = second.hold("job-1")
        async with working(config, first, store_class=Rigged) as lost:
            await until(lambda: first.parsed)
            entry = only_entry(valkey)
            beats = rigged(lost).shut("touch")
            async with working(config, second) as taking:
                await until(lambda: second.parsed)
                beats.set()
                await until(lambda: first.ended == ["job-1"])
                assert status(valkey) == "running"
                assert holders(valkey) == [taking.worker.consumer]
                assert (
                    await lost.store.dead_letter(
                        lost.worker.consumer, entry, DeadLetterReason.CRASHED, "no"
                    )
                    == "lost"
                )
                assert (status(valkey), valkey.xlen(DEAD)) == ("running", 0)
                gate.set()
                await until(lambda: status(valkey) == "succeeded")

    play(scenario())


def test_an_entry_taken_before_the_parse_starts_is_not_parsed(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="3"
        )
        parser = ScriptedParser()
        async with working(config, parser, store_class=Rigged) as running:
            start = rigged(running).shut("start")
            await until(lambda: "start" in rigged(running).calls)
            entry = only_entry(valkey)
            valkey.xclaim(STREAM, "workers", "other", 0, [entry.id])
            await until(lambda: "touch" in rigged(running).calls)
            await asyncio.sleep(0.2)
            start.set()
            await asyncio.sleep(0.5)
            assert parser.parsed == []
            assert holders(valkey) == ["other"]

    play(scenario())


def test_an_outcome_is_not_written_once_the_entry_is_taken_during_an_outage(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        # The entry is not taken back from the other consumer in the test's time.
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="60"
        )
        async with working(config, ScriptedParser(), store_class=Rigged) as running:
            store = rigged(running)
            store.failing["finish"] = redis.ConnectionError("gone")
            await until(lambda: "finish" in store.calls)
            entry = only_entry(valkey)
            valkey.xclaim(STREAM, "workers", "other", 0, [entry.id])
            await until(lambda: "touch" in store.calls)
            # Past the wait before the next try, which is under 2 s by now.
            await asyncio.sleep(2)
            tried = store.calls.count("finish")
            await asyncio.sleep(2)
            assert store.calls.count("finish") == tried
            assert (status(valkey), holders(valkey)) == ("running", ["other"])

    play(scenario())


@pytest.mark.parametrize("attempts", [1, 2])
def test_a_reclaim_of_the_workers_own_entry_starts_no_second_attempt(
    valkey: Server, valkey_url: str, engine: Engine, attempts: int
) -> None:
    submit(valkey)

    async def scenario() -> None:
        # No heartbeat in the time of the test, so only the reclaim acts.
        config = settings(
            valkey_url,
            engine,
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="100",
            WORKER_CLAIM_IDLE="300",
        )
        parser = ScriptedParser()
        gate = parser.hold("job-1")
        async with working(config, parser) as running:
            await until(lambda: parser.parsed)
            entry = only_entry(valkey)
            for _ in range(attempts):
                idle_for(valkey, entry, running.worker.consumer, 400)
                await until(lambda: pending(valkey)[0][2] < 10_000)
                await asyncio.sleep(0.3)
            assert (parser.parsed, deliveries(valkey)) == (["job-1"], [1])
            gate.set()
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())


def test_a_reclaim_of_its_own_entry_that_is_gone_at_once_ends_the_attempt(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url,
            engine,
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="100",
            WORKER_CLAIM_IDLE="300",
        )
        parser = ScriptedParser()
        parser.hold("job-1")
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            entry = only_entry(valkey)
            touch = rigged(running).shut("touch")
            idle_for(valkey, entry, running.worker.consumer, 400)
            await until(lambda: "touch" in rigged(running).calls)
            valkey.xclaim(STREAM, "workers", "other", 0, [entry.id])
            touch.set()
            await until(lambda: parser.ended == ["job-1"])

    play(scenario())


def test_an_outage_of_the_heartbeats_adds_no_attempt(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url,
            engine,
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="1",
            WORKER_CLAIM_IDLE="3",
        )
        parser = ScriptedParser()
        gate = parser.hold("job-1")
        async with working(config, parser, store_class=Rigged) as running:
            store = rigged(running)
            await until(lambda: parser.parsed)
            store.failing["touch"] = redis.ConnectionError("gone")
            await until(lambda: "touch" in store.calls)
            entry = only_entry(valkey)
            idle_for(valkey, entry, running.worker.consumer, 400)
            store.calls.clear()
            await asyncio.sleep(2)
            # Nothing is taken back while an entry held cannot be touched.
            assert "reclaim" not in store.calls
            del store.failing["touch"]
            store.calls.clear()
            await until(lambda: "reclaim" in store.calls)
            assert store.calls.index("touch") < store.calls.index("reclaim")
            assert (parser.parsed, deliveries(valkey)) == (["job-1"], [1])
            gate.set()
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())


@pytest.mark.parametrize("held", [1, 2])
def test_a_job_store_paused_for_longer_than_the_claim_idle_time_costs_no_attempt(
    valkey: Server, valkey_url: str, engine: Engine, held: int
) -> None:
    for number in range(held):
        submit(valkey, f"job-{number}")

    async def scenario() -> None:
        config = settings(
            valkey_url,
            engine,
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="1",
            WORKER_CLAIM_IDLE="3",
        )
        parser = ScriptedParser()
        gates = [parser.hold(f"job-{number}") for number in range(held)]
        async with working(config, parser):
            await until(lambda: len(parser.parsed) == held)
            valkey.client_pause(4500)
            # The server answers no command of anyone until the pause is over.
            await asyncio.sleep(6)
            assert len(parser.parsed) == held
            assert deliveries(valkey) == [1] * held
            for gate in gates:
                gate.set()
            await until(lambda: drained(valkey))

    play(scenario())


# Attempts.


def test_attempts_that_fail_leave_the_job_to_be_taken_back_until_the_last(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="3"
        )
        parser = ScriptedParser()
        parser.answers["job-1"] = TimedOut("the time limit passed")
        async with working(config, parser):
            await until(lambda: parser.parsed)
            await asyncio.sleep(0.3)
            assert (status(valkey), deliveries(valkey)) == ("running", [1])
            parser.answers["job-1"] = Unanswered("it was killed")
            await until(lambda: len(parser.parsed) == 2)
            await asyncio.sleep(0.3)
            assert (status(valkey), deliveries(valkey)) == ("running", [2])
            await until(lambda: status(valkey) == "failed", within=20)
        assert len(parser.parsed) == 3

    play(scenario())

    [letter] = dead_letters(valkey)
    assert (letter["reason"], letter["attempts"]) == ("attempts_exhausted", "3")
    assert letter["message"] == "it was killed"
    assert hash_of(valkey, record("job-1"))["error_code"] == "processing_failed"
    assert drained(valkey)


@pytest.mark.parametrize("reason", ["crashed", "memory_limit"])
def test_a_fault_of_the_documents_own_is_given_up_on_at_once(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    reason: Literal["crashed", "memory_limit"],
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = DocumentFault(reason, "SIGSEGV")
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: status(valkey) == "failed")
        assert len(parser.parsed) == 1

    play(scenario())

    [letter] = dead_letters(valkey)
    assert (letter["reason"], letter["attempts"]) == (reason, "1")
    assert drained(valkey)


def test_an_entry_delivered_more_often_than_allowed_is_not_run(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        valkey.xgroup_create(STREAM, "workers", id="0", mkstream=True)
        taken_by(valkey, "gone")
        entry = only_entry(valkey)
        valkey.xclaim(
            STREAM, "workers", "gone", 0, [entry.id], idle=60_000, retrycount=3
        )
        parser = ScriptedParser()
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: status(valkey) == "failed")
        assert parser.parsed == []

    play(scenario())

    [letter] = dead_letters(valkey)
    assert (letter["reason"], letter["attempts"]) == ("attempts_exhausted", "4")
    assert drained(valkey)


def test_a_result_over_the_limit_fails_the_job_for_good(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = ResultTooLarge("the result is too large")
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: status(valkey) == "failed")

    play(scenario())

    job = hash_of(valkey, record("job-1"))
    assert job["error_message"] == "the result is too large"
    assert drained(valkey)
    assert valkey.xlen(DEAD) == 0


def test_an_exception_of_the_parser_counts_as_an_attempt_and_is_logged_by_type(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    submit(valkey, "broken")
    submit(valkey, "fine")

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["broken"] = RuntimeError("the text of the document")
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: status(valkey, "fine") == "succeeded")
        assert (status(valkey, "broken"), deliveries(valkey)) == ("running", [1])

    play(scenario())

    [logged] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert vars(logged)["error"] == "RuntimeError"
    assert vars(logged)["job_id"] == "broken"
    assert "the text of the document" not in caplog.text


def test_an_exception_of_the_parser_on_the_last_attempt_gives_the_job_up_at_once(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = RuntimeError("the text of the document")
        config = settings(valkey_url, engine, WORKER_MAX_ATTEMPTS="1")
        async with working(config, parser):
            await until(lambda: status(valkey) == "failed")

    play(scenario())

    [letter] = dead_letters(valkey)
    assert letter["reason"] == "attempts_exhausted"
    assert letter["message"] == "the parser raised RuntimeError"
    assert drained(valkey)
    assert "the text of the document" not in caplog.text


# An engine that went away (C74 e).


@pytest.mark.parametrize(
    "answer",
    [
        ParseFailed("recognition_failed", "every element failed"),
        Parsed("partial", RESULT),
        TimedOut("the time limit passed"),
    ],
    ids=["failed", "partial", "timed out"],
)
def test_an_attempt_the_engine_may_have_spoilt_is_handed_back(
    valkey: Server, valkey_url: str, engine: Engine, answer: Attempt
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = answer
        gate = parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_CLAIM_IDLE="60")
        async with working(config, parser):
            await until(lambda: parser.parsed)
            engine.status = 503
            gate.set()
            # Handed back: idle for the claim idle time, and not counted.
            await until(lambda: deliveries(valkey) == [0])
            assert pending(valkey)[0][2] >= 60_000
            await asyncio.sleep(1.5)
            assert (parser.parsed, status(valkey)) == (["job-1"], "running")
            parser.answers.clear()
            engine.status = 200
            await until(lambda: status(valkey) == "succeeded")
        assert parser.parsed == ["job-1", "job-1"]

    play(scenario())

    assert valkey.xlen(DEAD) == 0


def test_a_failed_parse_with_the_engine_ready_is_final(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = ParseFailed("recognition_failed", "all failed")
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: status(valkey) == "failed")
        assert parser.parsed == ["job-1"]

    play(scenario())

    assert drained(valkey)


def test_an_engine_back_while_a_job_is_handed_back_takes_it_up_again(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", RESULT)
        gate = parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_MAX_JOBS="2")
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            engine.status = 503
            released = rigged(running).shut("release")
            gate.set()
            await until(lambda: "release" in rigged(running).calls)
            parser.answers.clear()
            engine.status = 200
            await until(lambda: status(valkey) == "succeeded")
            released.set()
        assert parser.parsed == ["job-1", "job-1"]

    play(scenario())

    assert drained(valkey)


def test_a_count_that_cannot_be_read_as_an_entry_is_taken_back_is_asked_again(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    valkey.xgroup_create(STREAM, "workers", id="0")
    taken_by(valkey, "dead")
    idle_for(valkey, only_entry(valkey), "dead", 400)

    async def scenario() -> None:
        parser = ScriptedParser()
        gate = parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_CLAIM_IDLE="300")
        async with working(config, parser, store_class=Rigged) as running:
            store = rigged(running)
            store.failing["deliveries"] = redis.ConnectionError("gone")
            await until(lambda: store.calls.count("deliveries") >= 2)
            del store.failing["deliveries"]
            await until(lambda: parser.parsed)
            # Taken once, not left to be taken back and counted again.
            assert deliveries(valkey) == [2]
            gate.set()
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())


# The reply is lost after the script has run, so the call is made again.
def test_a_hand_back_made_twice_takes_no_more_than_the_attempt_off_the_count(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    valkey.xgroup_create(STREAM, "workers", id="0")
    taken_by(valkey, "dead")
    idle_for(valkey, only_entry(valkey), "dead", 400)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", RESULT)
        gate = parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_CLAIM_IDLE="300")
        async with working(config, parser, store_class=Rigged) as running:
            store = rigged(running)
            await until(lambda: parser.parsed)
            assert deliveries(valkey) == [2]
            engine.status = 503
            store.lost_replies.add("release")
            gate.set()
            await until(lambda: store.calls.count("release") == 2)
            await asyncio.sleep(0.2)
            # The first delivery, the dead worker's, stays counted.
            assert deliveries(valkey) == [1]

    play(scenario())


def test_a_count_set_back_twice_is_set_back_once(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    valkey.xgroup_create(STREAM, "workers", id="0")
    taken_by(valkey, "dead")
    idle_for(valkey, only_entry(valkey), "dead", 400)

    metrics = Metrics()

    async def scenario() -> None:
        config = settings(
            valkey_url,
            engine,
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="100",
            WORKER_CLAIM_IDLE="300",
        )
        parser = ScriptedParser()
        gate = parser.hold("job-1")
        async with working(
            config, parser, store_class=Rigged, metrics=metrics
        ) as running:
            store = rigged(running)
            await until(lambda: parser.parsed)
            store.lost_replies.add("touch")
            idle_for(valkey, only_entry(valkey), running.worker.consumer, 400)
            await until(lambda: store.calls.count("touch") == 2)
            await asyncio.sleep(0.2)
            assert deliveries(valkey) == [2]
            gate.set()
            await until(lambda: status(valkey) == "succeeded")
            await until(lambda: ended(metrics) == {"succeeded": 1})

    play(scenario())

    # The dead worker's entry was taken back; the worker's own is not counted as
    # another such.
    assert read(metrics, "entries_taken_back_total") == 1
    assert ended(metrics) == {"succeeded": 1}


# The reclaim finds the entry while its hand-back is still being retried, as when
# one fault of the network takes the job store and the engine at once.
def test_a_hand_back_being_retried_is_given_up_once_the_entry_is_taken_on_again(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    metrics = Metrics()

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", RESULT)
        gate = parser.hold("job-1")
        config = settings(
            valkey_url,
            engine,
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="100",
            WORKER_CLAIM_IDLE="300",
        )
        async with working(
            config, parser, store_class=Rigged, metrics=metrics
        ) as running:
            store = rigged(running)
            await until(lambda: parser.parsed)
            await asyncio.sleep(1)
            engine.status = 503
            store.failing["release"] = redis.ConnectionError("gone")
            gate.set()
            await until(lambda: "release" in store.calls)
            second = parser.hold("job-1")
            engine.status = 200
            idle_for(valkey, only_entry(valkey), running.worker.consumer, 400)
            await until(lambda: len(parser.parsed) == 2)
            # The job store answers again while the second attempt runs.
            del store.failing["release"]
            store.calls.clear()
            await asyncio.sleep(2)
            assert "release" not in store.calls
            # The second attempt's still, and the hand-back counted no attempt.
            assert deliveries(valkey) == [1]
            assert pending(valkey)[0][2] < 300_000
            second.set()
            await until(lambda: status(valkey) == "partial")
            await until(lambda: ended(metrics) == {"partial": 1})
        assert parser.ended == []

    play(scenario())

    assert drained(valkey)
    # The hand-back that was given up counts as nothing, and the entry is timed
    # from when it was first taken: 1 s before the hand-back and 2 s after.
    assert ended(metrics) == {"partial": 1}
    assert read(metrics, "attempt_seconds_sum", ending="partial") >= 3
    assert read(metrics, "entries_taken_back_total") == 0


@pytest.mark.parametrize(
    ("happens", "counted"),
    [
        ("stop", "handed_back"),
        ("stop, store away", "handed_back"),
        ("taken", "lost"),
        ("refused", "left_pending"),
    ],
)
def test_an_order_to_stop_or_a_lost_entry_leaves_a_job_taken_on_again_unrun(
    valkey: Server, valkey_url: str, engine: Engine, happens: str, counted: str
) -> None:
    submit(valkey)
    metrics = Metrics()

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", RESULT)
        gate = parser.hold("job-1")
        config = settings(
            valkey_url,
            engine,
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="100",
            WORKER_CLAIM_IDLE="300",
        )
        async with working(
            config, parser, store_class=Rigged, metrics=metrics
        ) as running:
            store = rigged(running)
            await until(lambda: parser.parsed)
            engine.status = 503
            store.failing["release"] = redis.ConnectionError("gone")
            gate.set()
            await until(lambda: "release" in store.calls)
            engine.status = 200
            touch = store.shut("touch")
            idle_for(valkey, only_entry(valkey), running.worker.consumer, 400)
            await until(lambda: "touch" in store.calls)
            del store.failing["release"]
            if happens == "taken":
                valkey.xclaim(STREAM, "workers", "other", 0, [only_entry(valkey).id])
            elif happens == "refused":
                store.failing["touch"] = NoPermissionError("this user may not")
            else:
                if happens == "stop, store away":
                    store.failing["touch"] = redis.ConnectionError("gone")
                running.stop.request()
            touch.set()
            if happens == "refused":
                await running.fault()
            await asyncio.sleep(0.5)
        assert parser.parsed == ["job-1"]

    play(scenario())

    # Once for the one entry, as the job store has it.
    assert ended(metrics) == {counted: 1}
    if happens == "taken":
        assert holders(valkey) == ["other"]
    elif happens != "refused":
        # Handed back by the stop, and not counted.
        assert deliveries(valkey) == [0]
        assert pending(valkey)[0][2] >= 300_000


# The reclaim that was under way when the order came answers the entry whose
# hand-back is still being retried.
def test_an_entry_taken_on_again_as_a_stop_is_under_way_is_counted_once(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    metrics = Metrics()

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", RESULT)
        gate = parser.hold("job-1")
        config = settings(
            valkey_url,
            engine,
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="100",
            WORKER_CLAIM_IDLE="300",
        )
        async with working(
            config, parser, store_class=Rigged, metrics=metrics
        ) as running:
            store = rigged(running)
            await until(lambda: parser.parsed)
            engine.status = 503
            store.failing["release"] = redis.ConnectionError("gone")
            gate.set()
            await until(lambda: "release" in store.calls)
            reclaim = store.shut("reclaim")
            engine.status = 200
            store.calls.clear()
            await until(lambda: "reclaim" in store.calls)
            idle_for(valkey, only_entry(valkey), running.worker.consumer, 400)
            running.stop.request()
            del store.failing["release"]
            reclaim.set()
            async with asyncio.timeout(10):
                await running.task

    play(scenario())

    assert ended(metrics) == {"handed_back": 1}
    assert deliveries(valkey) == [0]


# Finishing twice.


@pytest.mark.parametrize(
    "late",
    [
        Parsed("succeeded", b'{"late": true}'),
        ParseFailed("unreadable_document", "late"),
        DocumentFault("crashed", "late"),
    ],
    ids=["finish", "failed", "dead-letter"],
)
def test_a_job_finished_by_another_worker_is_left_as_it_is(
    valkey: Server, valkey_url: str, engine: Engine, late: Attempt
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="3"
        )
        first, second = ScriptedParser(), ScriptedParser()
        gate = first.hold("job-1")
        first.answers["job-1"] = late
        async with working(config, first, store_class=Rigged) as slow:
            await until(lambda: first.parsed)
            rigged(slow).shut("touch")
            async with working(config, second):
                await until(lambda: status(valkey) == "succeeded")
            finished = hash_of(valkey, record("job-1"))
            # The first worker has not learnt that its entry is gone.
            gate.set()
            step = "dead_letter" if isinstance(late, DocumentFault) else "finish"
            await until(lambda: step in rigged(slow).calls)
            await asyncio.sleep(0.3)
            assert hash_of(valkey, record("job-1")) == finished
            rigged(slow).gates.pop("touch").set()

    play(scenario())

    assert valkey.get(result("job-1")) == RESULT.decode()
    assert drained(valkey)
    assert valkey.xlen(DEAD) == 0


# Jobs that are gone, and entries that name none.


def test_a_job_whose_record_has_expired_is_dropped(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    valkey.delete(record("job-1"))

    async def scenario() -> None:
        parser = ScriptedParser()
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: drained(valkey))
        assert parser.parsed == []

    play(scenario())

    assert not valkey.exists(record("job-1"))
    assert valkey.xlen(DEAD) == 0


def test_a_job_whose_document_has_expired_fails(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    valkey.delete(document("job-1"))

    async def scenario() -> None:
        parser = ScriptedParser()
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: status(valkey) == "failed")
        assert parser.parsed == []

    play(scenario())

    job = hash_of(valkey, record("job-1"))
    assert job["error_code"] == "processing_failed"
    assert "expired before it was processed" in job["error_message"]
    assert drained(valkey)


def as_bytes(value: str | bytes) -> bytes:
    return value.encode() if isinstance(value, str) else value


@pytest.mark.parametrize(
    "fields",
    [{"other": "x"}, {"job_id": "no spaces"}, {b"job_id": b"\xff", b"\xfe": b"\xfd"}],
    ids=["no job_id", "not a job_id", "not UTF-8"],
)
def test_a_malformed_entry_is_dead_lettered_and_the_worker_goes_on(
    valkey: Server, valkey_url: str, engine: Engine, fields: dict[str, str]
) -> None:
    valkey.xadd(STREAM, fields)
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: status(valkey) == "succeeded")
        assert parser.parsed == ["job-1"]

    play(scenario())

    # Read as bytes, as the entry's own fields, which the letter keeps, may be.
    reply = valkey.execute_command("XRANGE", DEAD, "-", "+", NEVER_DECODE=True)
    [(_, letter)] = cast("list[tuple[bytes, dict[bytes, bytes]]]", reply)
    assert (letter[b"reason"], letter[b"attempts"]) == (b"malformed_entry", b"1")
    given = {as_bytes(name): as_bytes(value) for name, value in fields.items()}
    assert given.items() <= letter.items()
    assert drained(valkey)


# Jobs the job store refuses a step of.


def unknown_status(valkey: Server) -> None:
    valkey.hset(record("bad"), "status", "weird")


def record_of_another_type(valkey: Server) -> None:
    valkey.set(record("bad"), "not a hash")


def document_of_another_type(valkey: Server) -> None:
    valkey.delete(document("bad"))
    valkey.hset(document("bad"), "not", "bytes")


@pytest.mark.parametrize(
    "spoil", [unknown_status, record_of_another_type, document_of_another_type]
)
def test_a_job_the_store_refuses_is_dead_lettered_and_others_finish(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    spoil: Callable[[Server], object],
) -> None:
    submit(valkey, "bad")
    submit(valkey, "good")
    spoil(valkey)

    async def scenario() -> None:
        async with working(settings(valkey_url, engine), ScriptedParser()):
            await until(lambda: drained(valkey))

    play(scenario())

    assert status(valkey, "good") == "succeeded"
    [letter] = dead_letters(valkey)
    assert (letter["job_id"], letter["reason"]) == ("bad", "store_refused")
    assert letter["message"]


# Before any job is taken.


def test_nothing_is_read_while_the_engine_is_not_ready(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    engine.status = 503

    async def scenario() -> None:
        async with working(
            settings(valkey_url, engine), ScriptedParser(), remind_every=0.5
        ):
            await until(lambda: len(engine.asked) >= 3)
            assert valkey.xlen(STREAM) == 1
            assert pending(valkey) == []
            assert status(valkey) == "queued"
            engine.status = 200
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())


def test_the_engine_is_logged_as_unready_once_and_then_once_a_minute(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, "slm_ocr_worker")
    engine.status = 503

    async def scenario() -> None:
        async with working(settings(valkey_url, engine), ScriptedParser()):
            await until(lambda: len(engine.asked) >= 3)
            engine.status = 200
            await until(lambda: "the engine is ready" in caplog.messages)

    play(scenario())

    unready = [m for m in caplog.messages if m.startswith("the engine is not ready")]
    assert unready == ["the engine is not ready: status 503"]


def test_an_engine_too_slow_to_answer_is_not_ready(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine.delay = 1.3
    submit(valkey)

    async def scenario() -> None:
        async with working(settings(valkey_url, engine), ScriptedParser()):
            await until(
                lambda: (
                    "the engine is not ready: no answer within 1 s" in caplog.messages
                )
            )
            assert pending(valkey) == []

    play(scenario())


def test_an_engine_that_refuses_the_question_stops_the_worker(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    engine.status = 401

    async def scenario() -> None:
        async with working(settings(valkey_url, engine), ScriptedParser()) as running:
            assert "SLM_OCR_ENGINE_URL" in await running.fault()

    play(scenario())

    assert (status(valkey), pending(valkey)) == ("queued", [])


def test_an_engine_that_refuses_the_question_while_a_job_runs_hands_it_back(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_CLAIM_IDLE="60")
        async with working(config, parser) as running:
            await until(lambda: parser.parsed)
            engine.status = 401
            assert "SLM_OCR_ENGINE_URL" in await running.fault()
        assert parser.ended == ["job-1"]

    play(scenario())

    assert deliveries(valkey) == [0]


def test_a_parse_process_that_cannot_start_hands_the_job_back_and_stops_the_worker(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = NotStarted("no such program")
        config = settings(valkey_url, engine, WORKER_CLAIM_IDLE="60")
        async with working(config, parser) as running:
            fault = await running.fault()
        assert fault.startswith("WORKER_PARSER: ")
        assert "no such program" in fault
        assert deliveries(valkey) == [0]
        taking = ScriptedParser()
        gate = taking.hold("job-1")
        async with working(config, taking):
            await until(lambda: taking.parsed)
            # Counted as the first: the worker that could not start it cost none.
            assert deliveries(valkey) == [1]
            gate.set()
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())


def test_a_check_that_fails_stops_the_worker_before_any_job(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def check() -> None:
        raise WorkerError("WORKER_PARSER: it cannot parse")

    async def scenario() -> None:
        config = settings(valkey_url, engine)
        async with working(config, ScriptedParser(), check=check) as running:
            assert await running.fault() == "WORKER_PARSER: it cannot parse"

    play(scenario())

    assert valkey.xlen(STREAM) == 1
    assert not valkey.exists("slm-ocr:jobs:dead")
    assert valkey.xinfo_groups(STREAM) == []


def test_a_server_over_its_memory_limit_gives_its_jobs(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    valkey.xgroup_create(STREAM, "workers", id="0")
    fill(valkey)

    async def scenario() -> None:
        async with working(settings(valkey_url, engine), ScriptedParser()):
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())

    assert drained(valkey)


def test_a_server_that_comes_back_empty_gets_its_group_again(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    async def scenario() -> None:
        async with working(settings(valkey_url, engine), ScriptedParser()):
            await until(lambda: valkey.exists(STREAM))
            await asyncio.sleep(0.3)
            valkey.flushall()
            await until(lambda: valkey.exists(STREAM) and valkey.xinfo_groups(STREAM))
            submit(valkey)
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())


def test_idle_consumers_are_deleted_at_startup_and_then_again_and_again(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    valkey.xgroup_create(STREAM, "workers", id="0", mkstream=True)
    valkey.xgroup_createconsumer(STREAM, "workers", "long-gone")

    def consumers() -> set[str]:
        return {c["name"] for c in valkey.xinfo_consumers(STREAM, "workers")}

    async def scenario() -> None:
        await asyncio.sleep(0.3)
        async with working(
            settings(valkey_url, engine),
            ScriptedParser(),
            tidy_every=0.2,
            consumer_idle=timedelta(milliseconds=200),
        ):
            await until(lambda: "long-gone" not in consumers())
            valkey.xgroup_createconsumer(STREAM, "workers", "gone-since")
            await until(lambda: "gone-since" not in consumers())

    play(scenario())


def test_a_tidying_that_fails_is_logged_and_tried_again(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        config = settings(valkey_url, engine)
        async with working(
            config, ScriptedParser(), store_class=Rigged, tidy_every=0.1
        ) as running:
            store = rigged(running)
            store.failing["delete_idle_consumers"] = redis.ConnectionError("gone")
            await until(lambda: store.calls.count("delete_idle_consumers") >= 3)

    play(scenario())

    assert "the idle consumers could not be deleted: ConnectionError" in caplog.messages


def test_the_harness_fails_a_scenario_that_blocks_the_event_loop() -> None:
    async def scenario() -> None:
        time.sleep(0.4)

    with pytest.raises(AssertionError, match="took"):
        play(scenario())


def test_an_entry_taken_before_its_attempts_are_counted_is_left_alone(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        config = settings(valkey_url, engine, WORKER_CLAIM_IDLE="60")
        async with working(config, parser, store_class=Rigged) as running:
            count = rigged(running).shut("deliveries")
            await until(lambda: "deliveries" in rigged(running).calls)
            valkey.xclaim(STREAM, "workers", "other", 0, [only_entry(valkey).id])
            count.set()
            await asyncio.sleep(0.3)
            assert (parser.parsed, status(valkey)) == ([], "queued")

    play(scenario())

    assert holders(valkey) == ["other"]


def test_a_job_that_is_no_longer_this_workers_is_not_handed_back(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, "slm_ocr_worker")
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", RESULT)
        gate = parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_CLAIM_IDLE="60")
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            valkey.xclaim(STREAM, "workers", "other", 0, [only_entry(valkey).id])
            engine.status = 503
            gate.set()
            await until(lambda: "release" in rigged(running).calls)
            await asyncio.sleep(0.2)

    play(scenario())

    assert holders(valkey) == ["other"]
    assert "the job was handed back" not in caplog.messages


def test_the_parse_report_is_logged_with_the_job(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, "slm_ocr_worker")
    submit(valkey)
    report = ParseReport(
        package_version="0.4.0",
        profile="glm-ocr",
        layout_model_revision=None,
        configuration={},
        seconds=StageSeconds(
            open=0.1,
            triage=0,
            rasterise=0,
            layout=0,
            crop=0,
            recognise=0,
            assemble=0,
            total=0.1,
        ),
        pages=1,
        regions=0,
        recognition_requests=0,
        retries=0,
        failures=(),
        triage=(),
    )

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = ParseFailed(
            "unreadable_document", "it cannot be read", report
        )
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: status(valkey) == "failed")

    play(scenario())

    [line] = [r for r in caplog.records if r.message == "the parse answered failed"]
    assert vars(line)["job_id"] == "job-1"
    # The pipeline's own code goes only to the log.
    assert vars(line)["code"] == "unreadable_document"
    assert vars(line)["report"]["pages"] == 1


def test_taking_back_its_own_entry_through_an_outage_does_not_stop_the_worker(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url,
            engine,
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="100",
            WORKER_CLAIM_IDLE="300",
        )
        parser = ScriptedParser()
        gate = parser.hold("job-1")
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            store = rigged(running)
            # The reclaim finds the worker's own entry, and the touch that sets
            # its count back fails for a while.
            store.failing["touch"] = redis.ConnectionError("gone")
            idle_for(valkey, only_entry(valkey), running.worker.consumer, 400)
            await until(lambda: store.calls.count("touch") >= 2)
            del store.failing["touch"]
            await until(lambda: deliveries(valkey) == [1])
            assert parser.parsed == ["job-1"]
            gate.set()
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())


def test_an_order_to_stop_ends_the_retries_of_taking_back_its_own_entry(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url,
            engine,
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="100",
            WORKER_CLAIM_IDLE="300",
            WORKER_SHUTDOWN_TIMEOUT="1",
        )
        parser = ScriptedParser()
        parser.hold("job-1")
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            store = rigged(running)
            store.failing["touch"] = redis.ConnectionError("gone")
            idle_for(valkey, only_entry(valkey), running.worker.consumer, 400)
            await until(lambda: "touch" in store.calls)
            running.stop.request()
            async with asyncio.timeout(10):
                await running.task

    play(scenario())
