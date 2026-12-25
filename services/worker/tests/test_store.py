"""The worker's side of the **job store**, against a real Valkey."""

import asyncio
import sys
import tempfile
import time
from pathlib import Path
from typing import cast

import pytest
import redis
from redis.backoff import NoBackoff
from redis.exceptions import OutOfMemoryError
from redis.retry import Retry

from slm_ocr_worker.store import Entry, JobStore, is_transient
from worker_support import (
    DEAD,
    STREAM,
    Server,
    calls_of,
    config_for,
    document,
    fill,
    idle_for,
    pending,
    run,
    submit,
)


def groups(valkey: Server) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", valkey.xinfo_groups(STREAM))


async def ensure(store: JobStore) -> None:
    await store.ensure_group()


def test_the_group_is_created_with_the_stream_from_the_first_entry(
    valkey: Server, valkey_url: str
) -> None:
    run(config_for(valkey_url), ensure)

    [group] = groups(valkey)
    assert (group["name"], group["last-delivered-id"]) == ("workers", "0-0")
    assert valkey.xlen(STREAM) == 0


def test_the_group_is_made_over_a_stream_that_has_jobs(
    valkey: Server, valkey_url: str
) -> None:
    submit(valkey)
    valkey.xgroup_create(STREAM, "others", id="0")

    async def take(store: JobStore) -> Entry | None:
        await store.ensure_group()
        return await store.read_new("w1", 0.05)

    entry = run(config_for(valkey_url), take)

    assert entry is not None
    assert entry.job_id == "job-1"


def test_a_group_in_place_is_looked_for_and_not_created_on_a_full_server(
    valkey: Server, valkey_url: str
) -> None:
    submit(valkey)
    run(config_for(valkey_url), ensure)
    fill(valkey)
    with pytest.raises(OutOfMemoryError):
        valkey.xgroup_create(STREAM, "workers", id="0")
    valkey.config_resetstat()

    run(config_for(valkey_url), ensure)

    assert calls_of(valkey, "xgroup|create") == 0
    assert calls_of(valkey, "xinfo|groups") == 1


def test_a_group_created_between_the_look_and_the_creation_is_success(
    valkey: Server, valkey_url: str
) -> None:
    valkey.config_resetstat()
    # Writes wait, so both have looked before either creates.
    valkey.client_pause(500, all=False)

    async def twice(store: JobStore) -> None:
        await asyncio.gather(store.ensure_group(), store.ensure_group())

    run(config_for(valkey_url), twice)

    assert calls_of(valkey, "xgroup|create") == 2
    assert len(groups(valkey)) == 1


def test_a_stream_key_of_another_type_is_an_error(
    valkey: Server, valkey_url: str
) -> None:
    valkey.set(STREAM, "not a stream")

    with pytest.raises(redis.ResponseError) as refused:
        run(config_for(valkey_url), ensure)

    assert not is_transient(refused.value)


def test_a_group_that_is_missing_cannot_be_created_on_a_full_server(
    valkey: Server, valkey_url: str
) -> None:
    submit(valkey)
    fill(valkey)

    with pytest.raises(OutOfMemoryError) as refused:
        run(config_for(valkey_url), ensure)

    # The server's state, not a fault of any job: it is tried again.
    assert is_transient(refused.value)


def test_reclaiming_an_entry_that_was_deleted_drops_it(
    valkey: Server, valkey_url: str
) -> None:
    submit(valkey)

    async def reclaim(store: JobStore) -> Entry | None:
        await store.ensure_group()
        entry = await store.read_new("w1", 0.05)
        assert entry is not None
        idle_for(valkey, entry, "w1", 61)
        valkey.xdel(STREAM, entry.id)
        return await store.reclaim("w2")

    assert run(config_for(valkey_url), reclaim) is None
    assert pending(valkey) == []


def test_new_entries_are_read_one_at_a_time_and_then_none(
    valkey: Server, valkey_url: str
) -> None:
    submit(valkey, "job-1")
    submit(valkey, "job-2")

    async def read(store: JobStore) -> list[Entry | None]:
        await store.ensure_group()
        return [await store.read_new("w1", 0.05) for _ in range(3)]

    first, second, third = run(config_for(valkey_url), read)

    assert first is not None
    assert second is not None
    assert (first.job_id, second.job_id, third) == ("job-1", "job-2", None)
    assert [(consumer, count) for _, consumer, _, count in pending(valkey)] == [
        ("w1", 1),
        ("w1", 1),
    ]


# Entries no job can be read from: fields that are not UTF-8, a `job_id` the
# contract's pattern refuses, and none at all.
NOT_JOBS: list[dict[bytes | str, bytes | str]] = [
    {b"job_id": b"\xff\xfe", b"\x80": b"\x81"},
    {"job_id": "job 1"},
    {"job_id": "job-1\n"},
    {"job_id": ""},
    {"other": "field"},
]


@pytest.mark.parametrize("fields", NOT_JOBS)
def test_an_entry_that_names_no_job_is_read_as_it_is(
    valkey: Server,
    valkey_url: str,
    fields: dict[bytes | str, bytes | str],
) -> None:
    valkey.xadd(STREAM, fields)
    expected = {
        (name if isinstance(name, bytes) else name.encode()): (
            value if isinstance(value, bytes) else value.encode()
        )
        for name, value in fields.items()
    }

    async def read_and_reclaim(store: JobStore) -> list[Entry | None]:
        await store.ensure_group()
        first = await store.read_new("w1", 0.05)
        assert first is not None
        idle_for(valkey, first, "w1", 61)
        return [first, await store.reclaim("w2")]

    entries = run(config_for(valkey_url), read_and_reclaim)

    for entry in entries:
        assert entry is not None
        assert dict(entry.fields) == expected
        assert entry.job_id is None


def test_an_entry_idle_for_the_claim_idle_time_is_reclaimed(
    valkey: Server, valkey_url: str
) -> None:
    submit(valkey)

    async def reclaim(store: JobStore) -> list[Entry | None]:
        await store.ensure_group()
        entry = await store.read_new("w1", 0.05)
        assert entry is not None
        too_soon = await store.reclaim("w2")
        idle_for(valkey, entry, "w1", 61)
        return [too_soon, await store.reclaim("w2")]

    too_soon, taken = run(config_for(valkey_url), reclaim)

    assert too_soon is None
    assert taken is not None
    assert taken.job_id == "job-1"
    assert [(consumer, count) for _, consumer, _, count in pending(valkey)] == [
        ("w2", 2)
    ]


def test_reclaiming_follows_the_cursor_past_entries_that_are_being_held(
    valkey: Server, valkey_url: str
) -> None:
    for number in range(25):
        submit(valkey, f"job-{number}")

    async def reclaim(store: JobStore) -> Entry | None:
        await store.ensure_group()
        entries = [await store.read_new("w1", 0.05) for _ in range(25)]
        last = entries[-1]
        assert last is not None
        idle_for(valkey, last, "w1", 61)
        valkey.config_resetstat()
        return await store.reclaim("w2")

    taken = run(config_for(valkey_url), reclaim)

    assert taken is not None
    assert taken.job_id == "job-24"
    # One call examines at most ten pending entries.
    assert calls_of(valkey, "xautoclaim") == 3


def test_a_document_is_read_as_its_bytes(valkey: Server, valkey_url: str) -> None:
    valkey.set(document("job-1"), b"%PDF-\x00\xff")

    async def read(store: JobStore) -> list[bytes | None]:
        return [await store.documents.get(job) for job in ("job-1", "job-2")]

    assert run(config_for(valkey_url), read) == [b"%PDF-\x00\xff", None]


def test_a_document_key_of_another_type_is_that_jobs_own_error(
    valkey: Server, valkey_url: str
) -> None:
    valkey.hset(document("job-1"), "a", "b")

    async def read(store: JobStore) -> bytes | None:
        return await store.documents.get("job-1")

    with pytest.raises(redis.ResponseError) as refused:
        run(config_for(valkey_url), read)

    assert not is_transient(refused.value)


def test_the_keys_start_with_the_configured_prefix(
    valkey: Server, valkey_url: str
) -> None:
    valkey.set("other:job:job-1:document", "d")

    async def use(store: JobStore) -> bytes | None:
        await store.ensure_group()
        return await store.documents.get("job-1")

    assert run(config_for(valkey_url, WORKER_KEY_PREFIX="other"), use) == b"d"
    assert valkey.exists("other:jobs")


@pytest.mark.skipif(sys.platform == "win32", reason="asyncio has no Unix sockets")
def test_a_unix_sockets_url_reaches_the_server_behind_the_socket(
    valkey: Server, valkey_url: str
) -> None:
    valkey.set(document("job-1"), "d")
    host, _, port = valkey_url.removeprefix("redis://").partition(":")

    async def forward(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        writer.close()

    async def relay(client: asyncio.StreamReader, back: asyncio.StreamWriter) -> None:
        server, out = await asyncio.open_connection(host, int(port))
        await asyncio.gather(forward(client, out), forward(server, back))

    async def read(socket: Path) -> bytes | None:
        store = JobStore(config_for(f"unix://{socket}"))
        async with await asyncio.start_unix_server(relay, socket), store:
            return await store.documents.get("job-1")

    # A short path: a Unix socket's may hold little more than 100 bytes.
    with tempfile.TemporaryDirectory() as directory:
        assert asyncio.run(read(Path(directory) / "s")) == b"d"


def test_the_pool_holds_three_connections_more_than_the_jobs_at_once(
    valkey: Server, valkey_url: str
) -> None:
    def reading() -> int:
        clients = cast("list[dict[str, str]]", valkey.client_list())
        return sum(client["cmd"] == "xreadgroup" for client in clients)

    async def read_together(store: JobStore) -> int:
        await store.ensure_group()
        reads = [
            asyncio.create_task(store.read_new(f"w{number}", 0.5))
            for number in range(8)
        ]
        await asyncio.sleep(0.25)
        during = reading()
        await asyncio.gather(*reads)
        return during

    during = run(config_for(valkey_url, WORKER_MAX_JOBS="2"), read_together)

    assert during == 5


def test_a_ping_waits_for_no_connection_that_the_jobs_are_using(
    valkey: Server, valkey_url: str
) -> None:
    async def ping_while_every_connection_reads(store: JobStore) -> float:
        await store.ensure_group()
        reads = [
            asyncio.create_task(store.read_new(f"w{number}", 2)) for number in range(4)
        ]
        await asyncio.sleep(0.25)
        since = time.monotonic()
        await asyncio.gather(*(store.ping() for _ in range(5)))
        took = time.monotonic() - since
        await asyncio.gather(*reads)
        return took

    took = run(config_for(valkey_url), ping_while_every_connection_reads)

    assert took < 0.5


def error_from(command: list[str], valkey_url: str) -> redis.RedisError:
    """The error the server or the connection gives ``command``."""
    client_class: Server = redis.Redis
    client = client_class.from_url(valkey_url, retry=Retry(NoBackoff(), 0))
    with client, pytest.raises(redis.RedisError) as refused:
        client.execute_command(*command)
    return refused.value


def test_a_connection_refused_is_transient() -> None:
    # Port 9 is the discard port, which nothing here listens on.
    assert is_transient(error_from(["PING"], "redis://127.0.0.1:9"))


@pytest.mark.parametrize("given", ["", ":wrong@"], ids=["missing", "wrong"])
def test_a_missing_or_wrong_password_is_not_transient(
    valkey: Server, valkey_url: str, given: str
) -> None:
    url = valkey_url.replace("redis://", f"redis://{given}")
    # This test's own connection is in already, and stays so.
    valkey.config_set("requirepass", "right")
    try:
        with pytest.raises(redis.AuthenticationError) as refused:
            run(config_for(url), ensure)
    finally:
        valkey.config_set("requirepass", "")

    assert not is_transient(refused.value)


def test_a_replica_that_takes_no_writes_is_transient(
    valkey: Server, valkey_url: str
) -> None:
    valkey.replicaof("127.0.0.1", 9)
    try:
        read_only = error_from(["SET", "k", "v"], valkey_url)
        valkey.config_set("replica-serve-stale-data", "no")
        master_down = error_from(["GET", "k"], valkey_url)
    finally:
        valkey.config_set("replica-serve-stale-data", "yes")
        valkey.replicaof("NO", "ONE")

    assert isinstance(read_only, redis.ReadOnlyError)
    assert str(master_down).startswith("Link with MASTER is down")
    assert is_transient(read_only)
    assert is_transient(master_down)


def test_a_server_busy_in_a_script_is_transient(
    valkey: Server, valkey_url: str
) -> None:
    threshold = valkey.config_get("busy-reply-threshold")["busy-reply-threshold"]
    valkey.config_set("busy-reply-threshold", 10)

    async def busy() -> redis.RedisError:
        endless = asyncio.create_task(
            asyncio.to_thread(
                error_from, ["EVAL", "while true do end", "0"], valkey_url
            )
        )
        await asyncio.sleep(0.5)
        try:
            return await asyncio.to_thread(error_from, ["GET", "k"], valkey_url)
        finally:
            valkey.script_kill()
            await endless

    try:
        error = asyncio.run(busy())
    finally:
        valkey.config_set("busy-reply-threshold", threshold)

    assert str(error).startswith("BUSY ")
    assert is_transient(error)


@pytest.mark.parametrize("state", ["LOADING", "TRYAGAIN"])
def test_the_states_of_a_server_that_cannot_be_provoked_here_are_transient(
    valkey_url: str, state: str
) -> None:
    # The server sends the reply a server in that state sends.
    reply = f"return redis.error_reply('{state} later')"

    assert is_transient(error_from(["EVAL", reply, "0"], valkey_url))


def test_a_time_out_is_transient() -> None:
    assert is_transient(redis.TimeoutError("Timeout reading from store:6379"))


@pytest.mark.parametrize(
    "command",
    [
        ["HGET", "a-string", "f"],
        ["EVAL", "return redis.error_reply('ERR refused')", "0"],
        ["NOSUCHCOMMAND"],
        ["XREADGROUP", "GROUP", "g", "c", "STREAMS", "none", ">"],
    ],
    ids=["WRONGTYPE", "a script's refusal", "unknown command", "NOGROUP"],
)
def test_any_other_error_reply_is_not_transient(
    valkey: Server, valkey_url: str, command: list[str]
) -> None:
    valkey.set("a-string", "v")

    assert not is_transient(error_from(command, valkey_url))


def test_the_delivery_count_of_an_entry_is_read_for_the_consumer_that_holds_it(
    valkey: Server, valkey_url: str
) -> None:
    submit(valkey)

    async def count(store: JobStore) -> tuple[int | None, ...]:
        await store.ensure_group()
        entry = await store.read_new("w1", 0.05)
        assert entry is not None
        first = await store.deliveries("w1", entry.id)
        another = await store.deliveries("w2", entry.id)
        idle_for(valkey, entry, "w1", 60)
        assert await store.reclaim("w2") is not None
        return (
            first,
            another,
            await store.deliveries("w1", entry.id),
            await store.deliveries("w2", entry.id),
        )

    assert run(config_for(valkey_url, WORKER_CLAIM_IDLE="30"), count) == (
        1,
        None,
        None,
        2,
    )


def test_no_delivery_count_is_read_from_a_server_that_came_back_empty(
    valkey: Server, valkey_url: str
) -> None:
    async def count(store: JobStore) -> int | None:
        return await store.deliveries("w1", "1-1")

    assert run(config_for(valkey_url), count) is None


def test_a_delivery_count_of_a_key_that_is_not_a_stream_is_an_error(
    valkey: Server, valkey_url: str
) -> None:
    valkey.set(STREAM, "not a stream")

    async def count(store: JobStore) -> int | None:
        return await store.deliveries("w1", "1-1")

    with pytest.raises(redis.ResponseError, match="WRONGTYPE"):
        run(config_for(valkey_url), count)


@pytest.mark.parametrize(("made", "kind"), [(False, "none"), (True, "string")])
def test_the_dead_letter_keys_type_is_read(
    valkey: Server, valkey_url: str, made: bool, kind: str
) -> None:
    if made:
        valkey.set(DEAD, "not a stream")

    async def look(store: JobStore) -> str:
        return await store.dead_letter_type()

    assert run(config_for(valkey_url), look) == kind
