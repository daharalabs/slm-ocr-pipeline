"""What the worker does when the job store fails it: errors that trying again may
mend, replies about one job, and faults of the deployment."""

import asyncio
from collections.abc import Callable, Generator

import pytest
import redis
from redis.exceptions import NoPermissionError

from loop_support import (
    Engine,
    ScriptedParser,
    play,
    settings,
    until,
    working,
)
from slm_ocr_worker.parsing import DocumentFault, Parsed
from store_support import Rigged, rigged
from valkey_support import Valkey, client_of, require_docker, restartable_valkey
from worker_support import (
    DEAD,
    STREAM,
    Server,
    dead_letters,
    deliveries,
    drained,
    hash_of,
    pending,
    record,
    result,
    status,
    submit,
)


@pytest.fixture(scope="module")
def server() -> Generator[Valkey]:
    """A Valkey of this module's own, which a test can stop and start."""
    require_docker()
    with restartable_valkey() as running:
        yield running


def test_a_job_store_restarted_while_a_job_is_finished_is_asked_again(
    server: Valkey, engine: Engine
) -> None:
    with client_of(server.url) as client:
        valkey: Server = client
        valkey.flushall()
        submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        gate = parser.hold("job-1")
        config = settings(server.url, engine)
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            await asyncio.to_thread(server.stop)
            gate.set()
            await until(lambda: rigged(running).calls.count("finish") >= 2)
            await asyncio.to_thread(server.start)
            with client_of(server.url) as client:
                valkey: Server = client
                await until(lambda: status(valkey) == "succeeded", within=20)
        # Finished once, by the one attempt there was.
        assert parser.parsed == ["job-1"]

    play(scenario())

    with client_of(server.url) as client:
        valkey = client
        assert drained(valkey)
        assert valkey.xlen(DEAD) == 0


def test_a_read_that_fails_is_tried_again(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(valkey_url, engine)
        async with working(config, ScriptedParser(), store_class=Rigged) as running:
            store = rigged(running)
            store.failing["reclaim"] = redis.ConnectionError("to 127.0.0.1:16379")
            await until(lambda: store.calls.count("reclaim") >= 3)
            assert status(valkey) == "queued"
            del store.failing["reclaim"]
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())

    assert "no entry could be read: ConnectionError" in caplog.messages
    # The server's address is in the error's own message.
    assert "16379" not in caplog.text


@pytest.mark.parametrize("step", ["reclaim", "touch", "start", "ensure_group"], ids=str)
def test_a_refusal_that_is_not_about_a_job_stops_the_worker(
    valkey: Server, valkey_url: str, engine: Engine, step: str
) -> None:
    submit(valkey)
    refusal = NoPermissionError("this user may not")

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.hold("job-1")
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="60"
        )
        async with working(config, parser, store_class=Rigged) as running:
            rigged(running).failing[step] = refusal
            fault = await running.fault()
        assert fault.startswith("WORKER_REDIS_URL: ")
        assert "this user may not" in fault

    play(scenario())

    assert valkey.xlen(DEAD) == 0
    assert status(valkey) in ("queued", "running")
    # Taken or not, no attempt was counted. Refused the group, the worker made
    # none to count in.
    if step != "ensure_group":
        assert deliveries(valkey) == ([] if step == "reclaim" else [0])


@pytest.fixture
def restricted(valkey: Server, valkey_url: str) -> Generator[Callable[..., str]]:
    """The URL of the server for a user whom the rules given, added to
    ``+@all``, keep from something."""

    def url(*rules: str) -> str:
        valkey.execute_command(
            "ACL", "SETUSER", "restricted", "reset", "on", ">pw", "~*", "&*",
            "+@all", *rules,
        )  # fmt: skip
        return valkey_url.replace("redis://", "redis://restricted:pw@")

    yield url
    valkey.execute_command("ACL", "DELUSER", "restricted")


def until_it_stops(url: str, engine: Engine) -> None:
    """Run a worker as the user of ``url``, which stops of its own accord over
    what the user may not do."""

    async def scenario() -> None:
        async with working(settings(url, engine), ScriptedParser()) as running:
            fault = await running.fault()
        assert fault.startswith("WORKER_REDIS_URL: "), fault
        assert "permissions" in fault

    play(scenario())


# Refused as a command of the worker's own, and inside one of its scripts.
@pytest.mark.parametrize("rule", ["-get", "-hget", "-set"])
def test_a_user_who_may_not_do_a_step_costs_no_job_an_attempt(
    valkey: Server,
    engine: Engine,
    restricted: Callable[..., str],
    rule: str,
) -> None:
    submit(valkey)
    url = restricted(rule)

    # As under a supervisor that starts it again, more often than a job has
    # attempts.
    for _ in range(4):
        until_it_stops(url, engine)
        assert deliveries(valkey) == [0]

    assert valkey.xlen(DEAD) == 0
    assert status(valkey) in ("queued", "running")

    async def mended() -> None:
        parser = ScriptedParser()
        async with working(settings(restricted(), engine), parser):
            await until(lambda: status(valkey) == "succeeded")
        assert parser.parsed == ["job-1"]

    play(mended())

    assert drained(valkey)


def test_a_user_who_may_not_delete_entries_leaves_a_finished_job_to_be_dropped(
    valkey: Server, engine: Engine, restricted: Callable[..., str]
) -> None:
    submit(valkey)

    # ``finish_job.lua`` is refused at ``XDEL``, after it has written the
    # result: what a script has written stays.
    until_it_stops(restricted("-xdel"), engine)

    assert status(valkey) == "succeeded"
    assert valkey.exists(result("job-1"))
    assert valkey.xlen(DEAD) == 0
    # Still pending, so that a worker finds it again, and not acknowledged, which
    # would leave it in the stream for good.
    assert (valkey.xlen(STREAM), deliveries(valkey)) == (1, [0])

    async def mended() -> None:
        parser = ScriptedParser()
        async with working(settings(restricted(), engine), parser):
            await until(lambda: drained(valkey))
        assert parser.parsed == []

    play(mended())

    assert status(valkey) == "succeeded"
    assert valkey.xlen(DEAD) == 0


def test_a_user_who_may_not_add_a_dead_letter_is_named_by_the_url(
    valkey: Server, engine: Engine, restricted: Callable[..., str]
) -> None:
    valkey.xadd(STREAM, {"no": "job"})

    until_it_stops(restricted("-xadd"), engine)

    assert deliveries(valkey) == [0]


def test_a_hand_back_refused_for_want_of_permission_stops_the_worker(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", b"{}")
        gate = parser.hold("job-1")
        config = settings(valkey_url, engine)
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            engine.status = 503
            rigged(running).failing["release"] = NoPermissionError("this user may not")
            gate.set()
            assert (await running.fault()).startswith("WORKER_REDIS_URL: ")

    play(scenario())


def test_a_password_the_job_store_refuses_stops_the_worker(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    url = valkey_url.replace("redis://", "redis://:secret-word@")

    async def scenario() -> None:
        async with working(settings(url, engine), ScriptedParser()) as running:
            fault = await running.fault()
        assert fault.startswith("WORKER_REDIS_URL: ")
        assert "secret-word" not in fault

    play(scenario())


def test_a_job_stream_that_is_not_a_stream_stops_the_worker_naming_it(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    valkey.set(STREAM, "not a stream")

    async def scenario() -> None:
        config = settings(valkey_url, engine)
        async with working(config, ScriptedParser()) as running:
            assert "slm-ocr:jobs" in await running.fault()

    play(scenario())


def test_a_dead_letter_key_of_another_type_stops_the_worker_before_any_job(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    valkey.set(DEAD, "not a stream")
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        async with working(settings(valkey_url, engine), parser) as running:
            fault = await running.fault()
        assert DEAD in fault
        assert parser.parsed == []

    play(scenario())

    assert (status(valkey), valkey.xlen(STREAM)) == ("queued", 1)


def test_a_dead_letter_the_store_refuses_stops_the_worker_and_keeps_the_job(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = DocumentFault("crashed", "SIGSEGV")
        gate = parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_CLAIM_IDLE="60")
        async with working(config, parser) as running:
            await until(lambda: parser.parsed)
            valkey.set(DEAD, "not a stream")
            gate.set()
            fault = await running.fault()
        assert DEAD in fault
        assert "WRONGTYPE" in fault
        # Once, and no more: the worker does not spin on it.
        assert parser.parsed == ["job-1"]

    play(scenario())

    # The job is where it was, handed back with no attempt counted.
    assert (status(valkey), deliveries(valkey)) == ("running", [0])
    assert hash_of(valkey, record("job-1"))["status"] == "running"

    valkey.delete(DEAD)

    async def mended() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = DocumentFault("crashed", "SIGSEGV")
        async with working(settings(valkey_url, engine), parser):
            await until(lambda: status(valkey) == "failed")

    play(mended())

    [letter] = dead_letters(valkey)
    assert (letter["job_id"], letter["reason"]) == ("job-1", "crashed")
    assert drained(valkey)


def test_a_dead_letter_refused_for_a_job_the_store_refuses_keeps_it_too(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    valkey.hset(record("job-1"), "status", "weird")

    async def scenario() -> None:
        config = settings(valkey_url, engine)
        async with working(config, ScriptedParser(), store_class=Rigged) as running:
            start = rigged(running).shut("start")
            await until(lambda: "start" in rigged(running).calls)
            valkey.set(DEAD, "not a stream")
            start.set()
            assert DEAD in await running.fault()

    play(scenario())

    assert (status(valkey), deliveries(valkey)) == ("weird", [0])


def test_a_hand_back_the_store_refuses_is_logged_and_leaves_the_entry(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", b"{}")
        gate = parser.hold("job-1")
        config = settings(valkey_url, engine)
        async with working(config, parser, store_class=Rigged) as running:
            await until(lambda: parser.parsed)
            engine.status = 503
            rigged(running).failing["release"] = redis.ResponseError("refused")
            gate.set()
            await until(lambda: "the entry could not be handed back" in caplog.messages)

    play(scenario())

    assert deliveries(valkey) == [1]
    assert len(pending(valkey)) == 1


def test_a_failure_of_one_of_the_workers_own_tasks_stops_it(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    class Broken:
        async def ask_ready(self) -> str | None:
            raise RuntimeError("a bug")

    async def scenario() -> None:
        config = settings(valkey_url, engine)
        async with working(config, ScriptedParser(), engine=Broken()) as running:
            assert "RuntimeError" in await running.fault()

    play(scenario())


def test_a_fault_of_the_workers_own_in_an_attempt_leaves_the_job_counted(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    submit(valkey)

    async def scenario() -> None:
        config = settings(valkey_url, engine, WORKER_CLAIM_IDLE="60")
        async with working(config, ScriptedParser(), store_class=Rigged) as running:
            rigged(running).failing["start"] = RuntimeError("the text of a reply")
            await until(
                lambda: "the attempt failed within the worker" in caplog.messages
            )

    play(scenario())

    assert (status(valkey), deliveries(valkey)) == ("queued", [1])
    assert "the text of a reply" not in caplog.text


def test_a_job_is_handed_back_once_an_outage_is_over(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", b"{}")
        gate = parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_CLAIM_IDLE="60")
        async with working(config, parser, store_class=Rigged) as running:
            store = rigged(running)
            await until(lambda: parser.parsed)
            engine.status = 503
            store.failing["release"] = redis.ConnectionError("gone")
            gate.set()
            # Longer than a stopping worker would try for.
            await asyncio.sleep(3)
            del store.failing["release"]
            await until(lambda: deliveries(valkey) == [0], within=15)

    play(scenario())


def test_a_hand_back_that_waits_holds_up_no_other_entrys_heartbeat(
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
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="1",
            WORKER_CLAIM_IDLE="60",
        )
        async with working(config, parser, store_class=Rigged) as running:
            store = rigged(running)
            await until(lambda: len(parser.parsed) == 2)
            engine.status = 503
            released = store.shut("release")
            gate.set()
            await until(lambda: "release" in store.calls)
            await asyncio.sleep(3)
            [kept] = [idle for _, _, idle, count in pending(valkey) if count == 1]
            assert kept < 2000
            released.set()

    play(scenario())


def test_a_user_who_may_not_ping_is_told_why_the_worker_is_unready(
    valkey: Server,
    restricted: Callable[..., str],
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    said = "WORKER_REDIS_URL: the job store refused PING, so the worker is not ready: "

    def lines() -> list[str]:
        return [each for each in caplog.messages if each.startswith(said)]

    async def scenario() -> None:
        url = restricted("-ping")
        async with working(
            settings(url, engine), ScriptedParser(), remind_every=1
        ) as running:
            not_ready = running.worker.not_ready
            async with asyncio.timeout(5):
                while await not_ready() == "the engine is not ready":
                    await asyncio.sleep(0.05)
            for _ in range(3):
                assert await not_ready() == "the job store refused PING"
            assert len(lines()) == 1
            # Again, as for an engine that stays unready.
            await asyncio.sleep(1.1)
            assert await not_ready() == "the job store refused PING"
            assert len(lines()) == 2
            valkey.execute_command("ACL", "SETUSER", "restricted", "+ping")
            assert await not_ready() is None
            # What is refused after that is new.
            valkey.execute_command("ACL", "SETUSER", "restricted", "-ping")
            assert await not_ready() == "the job store refused PING"
            assert len(lines()) == 3
            # The jobs are done all the same.
            submit(valkey)
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())

    assert "ping" in lines()[0].removeprefix(said)


def test_a_ping_that_fails_for_want_of_a_connection_is_not_called_refused(
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        config = settings(valkey_url, engine)
        async with working(config, ScriptedParser(), store_class=Rigged) as running:
            not_ready = running.worker.not_ready
            async with asyncio.timeout(5):
                while await not_ready() is not None:
                    await asyncio.sleep(0.05)
            rigged(running).failing["ping"] = redis.ConnectionError("gone")
            assert await not_ready() == "the job store does not answer"

    play(scenario())

    assert "PING" not in caplog.text


# A heartbeat could not be told of an entry, so the reader touches the entries
# itself before it takes another, and then reads on.
def test_once_the_reader_has_made_a_missed_heartbeat_good_it_reads_on(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey, "held")

    async def scenario() -> None:
        config = settings(
            valkey_url,
            engine,
            WORKER_MAX_JOBS="2",
            WORKER_HEARTBEAT="1",
            WORKER_CLAIM_IDLE="60",
        )
        parser = ScriptedParser()
        gate = parser.hold("held")
        async with working(config, parser, store_class=Rigged) as running:
            store = rigged(running)
            await until(lambda: parser.parsed)
            store.failing["touch"] = redis.ConnectionError("gone")
            # The heartbeat's, and then the reader's.
            await until(lambda: store.calls.count("touch") >= 2)
            del store.failing["touch"]
            submit(valkey, "next")
            await until(lambda: status(valkey, "next") == "succeeded")
            gate.set()
            await until(lambda: drained(valkey))

    play(scenario())
