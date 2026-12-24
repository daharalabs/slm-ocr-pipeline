"""The job store's scripts, through the store that runs them, against a real
Valkey: what C75 to C78 and C81 say each does, and nothing else."""

import asyncio
import re
from datetime import timedelta
from typing import cast

import pytest
import redis
from redis.exceptions import OutOfMemoryError

from slm_ocr_worker.config import Config
from slm_ocr_worker.store import DeadLetterReason, Entry, JobStore
from worker_support import (
    CREATED,
    DEAD,
    STREAM,
    Server,
    config_for,
    document,
    fill,
    hash_of,
    idle_for,
    pending,
    record,
    result,
    run,
    submit,
)

# A time as a record holds it.
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")


@pytest.fixture
def config(valkey_url: str) -> Config:
    return config_for(valkey_url, WORKER_JOB_TTL="600")


async def taken(store: JobStore, consumer: str = "w1") -> Entry:
    """The next new entry, taken by ``consumer``."""
    await store.ensure_group()
    entry = await store.read_new(consumer, 0.05)
    assert entry is not None
    return entry


def assert_entry_gone(valkey: Server) -> None:
    """The entry is acknowledged, so not pending, and deleted."""
    assert valkey.xlen(STREAM) == 0
    assert pending(valkey) == []


def dead_letters(valkey: Server) -> list[dict[str, str]]:
    entries = cast("list[tuple[str, dict[str, str]]]", valkey.xrange(DEAD))
    return [fields for _, fields in entries]


def snapshot(valkey: Server) -> dict[str, object]:
    """What the store holds, but for how long each entry has been idle."""
    keys: list[str] = sorted(valkey.keys())
    held: dict[str, object] = {key: valkey.dump(key) for key in keys if key != STREAM}
    held["entries"] = valkey.xrange(STREAM)
    held["pending"] = [
        (entry, consumer, count) for entry, consumer, _, count in pending(valkey)
    ]
    return held


def test_a_job_is_started_and_finished(valkey: Server, config: Config) -> None:
    submit(valkey)

    async def work(store: JobStore) -> tuple[str, str]:
        entry = await taken(store)
        started = await store.start("job-1", entry.id)
        return started, await store.finish("job-1", entry.id, "succeeded", b'{"a":1}')

    assert run(config, work) == ("running", "succeeded")

    held = hash_of(valkey, record("job-1"))
    assert held["status"] == "succeeded"
    assert TIME.fullmatch(held["started_at"])
    assert TIME.fullmatch(held["finished_at"])
    assert CREATED <= held["started_at"] <= held["finished_at"]
    assert valkey.get(result("job-1")) == '{"a":1}'
    assert 50 < valkey.ttl(record("job-1")) <= 600
    assert 50 < valkey.ttl(result("job-1")) <= 600
    assert not valkey.exists(document("job-1"))
    assert_entry_gone(valkey)


def test_a_touch_by_the_entrys_consumer_sets_its_idle_time_and_keeps_its_count(
    valkey: Server, config: Config
) -> None:
    submit(valkey)

    async def touch(store: JobStore) -> bool:
        entry = await taken(store)
        idle_for(valkey, entry, "w1", 50)
        return await store.touch("w1", entry.id)

    assert run(config, touch)

    [(_, consumer, idle, count)] = pending(valkey)
    assert (consumer, count) == ("w1", 1)
    assert idle < 1000


def test_a_touch_can_set_the_count_however_often_it_is_made(
    valkey: Server, config: Config
) -> None:
    submit(valkey)

    async def touch(store: JobStore) -> list[bool]:
        entry = await taken(store)
        idle_for(valkey, entry, "w1", 61)
        again = await store.reclaim("w1")
        assert again == entry
        assert pending(valkey)[0][3] == 2
        # Twice, as when the first reply is lost.
        return [await store.touch("w1", entry.id, count=1) for _ in range(2)]

    assert run(config, touch) == [True, True]

    [(_, consumer, idle, count)] = pending(valkey)
    assert (consumer, count) == ("w1", 1)
    assert idle < 1000


def test_a_touch_of_an_entry_that_is_not_the_consumers_changes_nothing(
    valkey: Server, config: Config
) -> None:
    submit(valkey)

    async def touch(store: JobStore) -> list[bool]:
        entry = await taken(store)
        idle_for(valkey, entry, "w1", 50)
        before = snapshot(valkey)
        answers = [
            await store.touch("w2", entry.id),
            await store.touch("w2", entry.id, count=0),
        ]
        assert snapshot(valkey) == before
        assert pending(valkey)[0][2] >= 50_000
        await store.finish("job-1", entry.id, "failed", "done")
        after = snapshot(valkey)
        answers.append(await store.touch("w1", entry.id))
        assert snapshot(valkey) == after
        return answers

    assert run(config, touch) == [False, False, False]


def test_an_error_about_the_stream_is_not_taken_as_an_entry_lost(
    valkey: Server, config: Config
) -> None:
    valkey.set(STREAM, "not a stream")

    async def touch(store: JobStore) -> bool:
        return await store.touch("w1", "1-0")

    with pytest.raises(redis.ResponseError, match="WRONGTYPE"):
        run(config, touch)


def test_a_hand_back_is_taken_at_once_and_is_not_counted(
    valkey: Server, config: Config
) -> None:
    submit(valkey)

    async def release(store: JobStore) -> tuple[bool, Entry | None]:
        entry = await taken(store)
        released = await store.release("w1", entry.id, 0)
        # Made again, as when the first reply is lost.
        assert await store.release("w1", entry.id, 0)
        [(_, consumer, idle, count)] = pending(valkey)
        assert (consumer, count) == ("w1", 0)
        assert idle >= 60_000
        return released, await store.reclaim("w2")

    released, again = run(config, release)

    assert released
    assert again is not None
    assert again.job_id == "job-1"
    assert [(consumer, count) for _, consumer, _, count in pending(valkey)] == [
        ("w2", 1)
    ]


def test_a_hand_back_by_a_consumer_without_the_entry_changes_nothing(
    valkey: Server, config: Config
) -> None:
    submit(valkey)

    async def release(store: JobStore) -> list[bool]:
        entry = await taken(store)
        before = snapshot(valkey)
        answers = [await store.release("w2", entry.id, 0)]
        assert snapshot(valkey) == before
        assert pending(valkey)[0][2] < 60_000
        await store.finish("job-1", entry.id, "failed", "done")
        answers.append(await store.release("w1", entry.id, 0))
        return answers

    assert run(config, release) == [False, False]


@pytest.mark.parametrize("started", [False, True], ids=["queued", "running"])
def test_a_dead_letter_fails_the_job_and_keeps_an_entry_of_it(
    valkey: Server, config: Config, started: bool
) -> None:
    submit(valkey)

    async def give_up(store: JobStore) -> str:
        entry = await taken(store)
        if started:
            await store.start("job-1", entry.id)
        return await store.dead_letter(
            "w1", entry, DeadLetterReason.CRASHED, "signal SIGSEGV"
        )

    assert run(config, give_up) == "dead_lettered"

    held = hash_of(valkey, record("job-1"))
    finished_at = held["finished_at"]
    assert held == {
        "status": "failed",
        "created_at": CREATED,
        "finished_at": finished_at,
        "error_code": "processing_failed",
        "error_message": (
            "The job was given up on: reading the document crashed the parser."
        ),
        **({"started_at": held["started_at"]} if started else {}),
    }
    assert TIME.fullmatch(finished_at)
    assert 50 < valkey.ttl(record("job-1")) <= 600
    assert not valkey.exists(document("job-1"))
    assert not valkey.exists(result("job-1"))
    [letter] = dead_letters(valkey)
    assert letter == {
        "job_id": "job-1",
        "attempts": "1",
        "reason": "crashed",
        "message": "signal SIGSEGV",
        "consumer": "w1",
        "at": finished_at,
    }
    assert_entry_gone(valkey)


@pytest.mark.parametrize("reason", list(DeadLetterReason))
def test_every_reason_gives_the_job_a_message_that_says_it_was_given_up_on(
    valkey: Server, config: Config, reason: DeadLetterReason
) -> None:
    submit(valkey)

    async def give_up(store: JobStore) -> str:
        return await store.dead_letter("w1", await taken(store), reason, "why")

    run(config, give_up)

    message = hash_of(valkey, record("job-1"))["error_message"]
    assert message.startswith("The job was given up on")
    assert dead_letters(valkey)[0]["reason"] == reason


def test_a_dead_letters_attempts_are_the_entrys_deliveries(
    valkey: Server, config: Config
) -> None:
    submit(valkey)

    async def give_up(store: JobStore) -> None:
        entry = await taken(store)
        for consumer in ("w2", "w3"):
            idle_for(valkey, entry, "w1" if consumer == "w2" else "w2", 61)
            await store.reclaim(consumer)
        await store.dead_letter(
            "w3", entry, DeadLetterReason.ATTEMPTS_EXHAUSTED, "three time-outs"
        )

    run(config, give_up)

    assert dead_letters(valkey)[0]["attempts"] == "3"


@pytest.mark.parametrize("finished", ["succeeded", "partial", "failed", "gone"])
def test_a_dead_letter_of_a_finished_or_gone_job_only_drops_the_entry(
    valkey: Server, config: Config, finished: str
) -> None:
    submit(valkey)
    if finished == "gone":
        valkey.delete(record("job-1"))
    else:
        valkey.hset(record("job-1"), "status", finished)
    held = hash_of(valkey, record("job-1"))

    async def give_up(store: JobStore) -> str:
        return await store.dead_letter(
            "w1", await taken(store), DeadLetterReason.CRASHED, "late"
        )

    assert run(config, give_up) == finished

    assert hash_of(valkey, record("job-1")) == held
    assert valkey.exists(document("job-1"))
    assert not valkey.exists(DEAD)
    assert_entry_gone(valkey)


@pytest.mark.parametrize("broken", ["another type", "an unknown status", "no status"])
def test_a_dead_letter_of_a_record_that_is_not_a_job_record_leaves_it(
    valkey: Server, config: Config, broken: str
) -> None:
    submit(valkey)
    if broken == "another type":
        valkey.set(record("job-1"), "text", ex=50)
    elif broken == "an unknown status":
        valkey.hset(record("job-1"), "status", "lost")
    else:
        valkey.hdel(record("job-1"), "status")
    held = valkey.dump(record("job-1"))

    async def give_up(store: JobStore) -> str:
        return await store.dead_letter(
            "w1", await taken(store), DeadLetterReason.STORE_REFUSED, "ERR refused"
        )

    assert run(config, give_up) == "dead_lettered"

    assert valkey.dump(record("job-1")) == held
    assert 0 < valkey.ttl(record("job-1")) <= 50
    assert valkey.exists(document("job-1"))
    [letter] = dead_letters(valkey)
    assert (letter["job_id"], letter["message"]) == ("job-1", "ERR refused")
    assert_entry_gone(valkey)


def test_a_malformed_entry_is_dead_lettered_with_its_fields_as_they_were(
    valkey: Server, config: Config
) -> None:
    fields = {b"job_id": b"\xff", b"\x80": b"\x81"}
    valkey.xadd(STREAM, fields)
    valkey.hset("slm-ocr:job:other", "status", "queued")

    async def give_up(store: JobStore) -> str:
        return await store.dead_letter(
            "w1", await taken(store), DeadLetterReason.MALFORMED_ENTRY, "no job_id"
        )

    assert run(config, give_up) == "dead_lettered"

    client: Server = redis.Redis
    with client.from_url(f"redis://{config.redis.host}:{config.redis.port}") as raw:
        [(_, letter)] = cast("list[tuple[bytes, dict[bytes, bytes]]]", raw.xrange(DEAD))
    assert letter.pop(b"at").endswith(b"Z")
    assert letter == {
        **fields,
        b"attempts": b"1",
        b"reason": b"malformed_entry",
        b"message": b"no job_id",
        b"consumer": b"w1",
    }
    assert hash_of(valkey, "slm-ocr:job:other") == {"status": "queued"}
    assert_entry_gone(valkey)


def test_an_entry_of_very_many_fields_can_still_be_given_up_on(
    valkey: Server, config: Config
) -> None:
    valkey.xadd(STREAM, {f"field-{number}": "v" for number in range(5000)})

    async def give_up(store: JobStore) -> str:
        return await store.dead_letter(
            "w1", await taken(store), DeadLetterReason.MALFORMED_ENTRY, "no job_id"
        )

    assert run(config, give_up) == "dead_lettered"

    [letter] = dead_letters(valkey)
    assert letter["field-0"] == "v"
    assert "field-499" in letter
    assert "field-500" not in letter
    assert letter["reason"] == "malformed_entry"
    assert_entry_gone(valkey)


def test_a_dead_letter_by_a_consumer_without_the_entry_changes_nothing(
    valkey: Server, config: Config
) -> None:
    submit(valkey)

    async def give_up(store: JobStore) -> str:
        entry = await taken(store)
        idle_for(valkey, entry, "w1", 61)
        assert await store.reclaim("w2") == entry
        await store.start("job-1", entry.id)
        before = snapshot(valkey)
        answer = await store.dead_letter(
            "w1", entry, DeadLetterReason.CRASHED, "too late"
        )
        assert snapshot(valkey) == before
        return answer

    assert run(config, give_up) == "lost"
    assert hash_of(valkey, record("job-1"))["status"] == "running"
    assert not valkey.exists(DEAD)


def test_a_dead_letter_that_cannot_be_added_leaves_the_job_as_it_was(
    valkey: Server, config: Config
) -> None:
    submit(valkey)
    valkey.set(DEAD, "not a stream")

    async def give_up(store: JobStore) -> None:
        entry = await taken(store)
        await store.start("job-1", entry.id)
        before = snapshot(valkey)
        with pytest.raises(redis.ResponseError, match="WRONGTYPE"):
            await store.dead_letter("w1", entry, DeadLetterReason.CRASHED, "why")
        assert snapshot(valkey) == before

    run(config, give_up)


def test_after_a_server_came_back_empty_no_entry_is_held(
    valkey: Server, config: Config
) -> None:
    submit(valkey)

    async def use(store: JobStore) -> tuple[bool, bool, str]:
        entry = await taken(store)
        valkey.flushall()
        return (
            await store.touch("w1", entry.id),
            await store.release("w1", entry.id, 0),
            await store.dead_letter(
                "w1", entry, DeadLetterReason.CRASHED, "after a flush"
            ),
        )

    assert run(config, use) == (False, False, "lost")
    assert valkey.keys() == []


def test_the_dead_letter_stream_stays_near_its_maximum_length(
    valkey: Server, valkey_url: str
) -> None:
    config = config_for(valkey_url, WORKER_DEAD_LETTER_MAXLEN="100")
    for number in range(350):
        submit(valkey, f"job-{number}")

    async def give_up(store: JobStore) -> None:
        for _ in range(350):
            await store.dead_letter(
                "w1", await taken(store), DeadLetterReason.CRASHED, "why"
            )

    run(config, give_up)

    # `~` trims whole nodes of the stream, of 100 entries.
    assert 100 <= valkey.xlen(DEAD) <= 200
    assert dead_letters(valkey)[-1]["job_id"] == "job-349"


def test_an_idle_consumer_holding_nothing_is_deleted_and_no_other(
    valkey: Server, config: Config
) -> None:
    submit(valkey)

    def consumers() -> set[str]:
        infos = cast(
            "list[dict[str, object]]", valkey.xinfo_consumers(STREAM, "workers")
        )
        return {cast("str", info["name"]) for info in infos}

    async def clean(store: JobStore) -> list[int]:
        await taken(store, "holding")
        await store.read_new("empty", 0.01)
        await asyncio.sleep(1.2)
        await store.read_new("fresh", 0.01)
        assert consumers() == {"holding", "empty", "fresh"}
        hourly = await store.delete_idle_consumers()
        return [hourly, await store.delete_idle_consumers(timedelta(seconds=1))]

    assert run(config, clean) == [0, 1]
    assert consumers() == {"holding", "fresh"}
    assert [(consumer, count) for _, consumer, _, count in pending(valkey)] == [
        ("holding", 1)
    ]


@pytest.mark.parametrize("left", ["nothing", "a stream with no group"])
def test_tidying_a_group_that_is_not_there_deletes_no_consumer(
    valkey: Server, config: Config, left: str
) -> None:
    submit(valkey)

    async def clean(store: JobStore) -> int:
        await taken(store)
        valkey.flushall()
        if left != "nothing":
            submit(valkey)
        return await store.delete_idle_consumers()

    assert run(config, clean) == 0


def test_tidying_a_key_that_is_not_a_stream_is_an_error(
    valkey: Server, config: Config
) -> None:
    valkey.set(STREAM, "not a stream")

    async def clean(store: JobStore) -> int:
        return await store.delete_idle_consumers()

    with pytest.raises(redis.ResponseError, match="WRONGTYPE"):
        run(config, clean)


def test_every_script_runs_on_a_server_over_its_memory_limit(
    valkey: Server, config: Config
) -> None:
    for job_id in ("job-1", "job-2"):
        submit(valkey, job_id)

    async def work(store: JobStore) -> list[object]:
        first, second = await taken(store), await taken(store)
        # As after a restart: no script is cached, so none can have been run.
        valkey.script_flush()
        fill(valkey)
        with pytest.raises(OutOfMemoryError):
            valkey.set("probe", "x")
        answers: list[object] = [
            await store.start("job-1", first.id),
            await store.touch("w1", first.id),
            await store.touch("w1", first.id, count=1),
            await store.release("w1", first.id, 0),
            await store.dead_letter(
                "w1", first, DeadLetterReason.CRASHED, "on a full server"
            ),
            await store.start("job-2", second.id),
            await store.finish("job-2", second.id, "succeeded", b"{}"),
            await store.delete_idle_consumers(timedelta(0)),
        ]
        await store.ensure_group()
        return answers

    assert run(config, work) == [
        "running",
        True,
        True,
        True,
        "dead_lettered",
        "running",
        "succeeded",
        1,
    ]
    assert len(dead_letters(valkey)) == 1
    assert valkey.get(result("job-2")) == "{}"
    assert_entry_gone(valkey)
