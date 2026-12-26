"""The worker's side of the **job store**, as ``docs/job-store.md`` lays it out.

Replies are read as bytes (C76), so that an entry holding bytes that are not
UTF-8 cannot break the reading of a reply.

A job is written only through the Lua scripts of ``lua/``, each of which reads
and writes in one step (C78). A script is asked for by its hash, and sent as
source with ``EVAL`` when the server does not hold it, never with ``SCRIPT
LOAD``, which a server over its ``maxmemory`` refuses. The client retries no
error of its own accord: whether one is retried is the caller's to decide, by
``is_transient``.
"""

import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from importlib import resources
from typing import Any, Literal, Protocol, Self, cast

import redis
from redis.asyncio import BlockingConnectionPool, Redis
from redis.asyncio.connection import Connection, UnixDomainSocketConnection
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import NoPermissionError, NoScriptError

from slm_ocr_worker.config import Config, RedisServer

# The consumer group the workers read the job stream through.
GROUP = "workers"
# The contract's pattern of a job's ID.
_JOB_ID = re.compile(rb"[A-Za-z0-9_-]+")
# Seconds, as the API's: to connect, to be answered, and to get a connection.
_CONNECT_TIMEOUT = 5
_REPLY_TIMEOUT = 30
_POOL_TIMEOUT = 5
# Error replies that say the server cannot answer now, not that it never will.
# `OOM` is a server over its ``maxmemory``, which keys that expire and jobs that
# finish bring back under it.
_SERVER_STATES = frozenset(
    {"LOADING", "BUSY", "READONLY", "MASTERDOWN", "TRYAGAIN", "OOM"}
)


class DeadLetterReason(StrEnum):
    """Why a job was given up on, as its dead-letter entry says (C76)."""

    CRASHED = "crashed"
    MEMORY_LIMIT = "memory_limit"
    ATTEMPTS_EXHAUSTED = "attempts_exhausted"
    STORE_REFUSED = "store_refused"
    MALFORMED_ENTRY = "malformed_entry"


# What the job's record says, which the job's client reads: nothing of the
# document or of the server's replies, which only the dead-letter entry holds.
_GIVEN_UP = {
    DeadLetterReason.CRASHED: "reading the document crashed the parser",
    DeadLetterReason.MEMORY_LIMIT: (
        "the document needs more memory than a job may use"
    ),
    DeadLetterReason.ATTEMPTS_EXHAUSTED: "every attempt at it failed",
    DeadLetterReason.STORE_REFUSED: "the job store refused a step of it",
    DeadLetterReason.MALFORMED_ENTRY: "its stream entry is malformed",
}


def given_up_message(reason: DeadLetterReason) -> str:
    """What the record of a job given up on for ``reason`` says, which the job's
    client reads. The Modal target's records say the same."""
    return f"The job was given up on: {_GIVEN_UP[reason]}."


def is_transient(error: redis.RedisError) -> bool:
    """Whether ``error`` is one that trying again may mend: no connection, no
    answer in time, or a server that says it cannot answer now (C74 g). Any other
    error reply is about what was asked, and would be given again, as would the
    refusal of a missing or wrong password."""
    # redis-py makes it a kind of ``ConnectionError``.
    if isinstance(error, redis.AuthenticationError):
        return False
    if isinstance(error, redis.ConnectionError | redis.TimeoutError):
        return True
    return getattr(error, "status_code", None) in _SERVER_STATES


def is_not_permitted(error: redis.RedisError) -> bool:
    """Whether ``error`` says that the worker's user may not do what was asked,
    which is so of every job alike (C74 g). A command refused inside a script
    does not answer ``NOPERM`` but an ``ERR`` reply that says so."""
    return isinstance(error, NoPermissionError) or str(error).startswith(
        "ACL failure in script"
    )


@dataclass(frozen=True)
class Keys:
    """The store's keys, which all start with ``prefix``."""

    prefix: str

    def record(self, job_id: str) -> str:
        return f"{self.prefix}:job:{job_id}"

    def document(self, job_id: str) -> str:
        return f"{self.record(job_id)}:document"

    def result(self, job_id: str) -> str:
        return f"{self.record(job_id)}:result"

    @property
    def jobs(self) -> str:
        return f"{self.prefix}:jobs"

    @property
    def dead_letters(self) -> str:
        return f"{self.prefix}:jobs:dead"

    def templates(self) -> list[str]:
        """Every key, with ``<job_id>`` in place of a job's ID."""
        job = "<job_id>"
        return [
            self.record(job),
            self.document(job),
            self.result(job),
            self.jobs,
            self.dead_letters,
        ]


@dataclass(frozen=True)
class Entry:
    """An entry of the job stream that was handed to a consumer."""

    id: str
    fields: Mapping[bytes, bytes]

    @property
    def job_id(self) -> str | None:
        """The job the entry is for, or ``None`` if it names none: its
        ``job_id`` is missing or does not match the contract's pattern."""
        value = self.fields.get(b"job_id", b"")
        return value.decode("ascii") if _JOB_ID.fullmatch(value) else None


class DocumentStore(Protocol):
    """Where a worker reads documents from (D8). Deleting a document is part of
    finishing its job, which ``finish_job.lua`` does."""

    async def get(self, job_id: str) -> bytes | None:
        """The document of ``job_id``, or ``None`` if it has expired."""
        ...


class RedisDocumentStore:
    """Documents kept in the job store itself."""

    def __init__(self, client: Redis, keys: Keys) -> None:
        self._client = client
        self._keys = keys

    async def get(self, job_id: str) -> bytes | None:
        reply = await self._client.get(self._keys.document(job_id))
        return cast("bytes | None", reply)


def _now() -> str:
    """The time now as a job record holds it."""
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    return now.removesuffix("+00:00") + "Z"


def _client(server: RedisServer, connections: int) -> Redis:
    if server.path is None:
        connection_class = Connection
        address: dict[str, Any] = {"host": server.host, "port": server.port}
    else:
        connection_class = UnixDomainSocketConnection
        address = {"path": server.path}
    pool = BlockingConnectionPool(
        max_connections=connections,
        timeout=_POOL_TIMEOUT,
        connection_class=connection_class,
        db=server.db,
        username=server.username,
        password=server.password,
        socket_timeout=_REPLY_TIMEOUT,
        socket_connect_timeout=_CONNECT_TIMEOUT,
        protocol=2,
        retry=Retry(NoBackoff(), 0),
        **address,
    )
    return Redis.from_pool(pool)


class JobStore:
    """The job store that ``config`` names, through a pool of
    ``WORKER_MAX_JOBS`` plus 3 connections, one of them for blocking reads
    (C83). ``ping`` has a connection of its own."""

    def __init__(self, config: Config) -> None:
        self.keys = Keys(config.key_prefix)
        self._client = _client(config.redis, config.max_jobs + 3)
        # So that probing the server neither waits for a connection that the
        # jobs are using nor takes one from them.
        self._probe = _client(config.redis, 1)
        self._claim_idle_ms = config.claim_idle * 1000
        self._job_ttl = config.job_ttl
        self._dead_letter_maxlen = config.dead_letter_maxlen
        self._start = self._script("start_job.lua")
        self._finish = self._script("finish_job.lua")
        self._touch = self._script("touch_job.lua")
        self._release = self._script("release_job.lua")
        self._dead_letter = self._script("dead_letter_job.lua")
        self._delete_idle = self._script("delete_idle_consumers.lua")
        self.documents: DocumentStore = RedisDocumentStore(self._client, self.keys)

    async def ping(self) -> None:
        """Ask the server to answer; a ``RedisError`` if it does not."""
        # redis-py leaves the return type of ``ping`` unannotated.
        await cast("Awaitable[object]", self._probe.ping())  # pyright: ignore[reportUnknownMemberType]

    async def ensure_group(self) -> None:
        """Make sure the job stream has its consumer group, from the start of the
        stream. It looks first, because a server over its ``maxmemory`` refuses
        ``XGROUP CREATE`` even when the group is there (C81)."""
        try:
            groups = cast(
                "list[dict[str, object]]",
                await self._client.xinfo_groups(self.keys.jobs),
            )
        except redis.ResponseError as error:
            if "no such key" not in str(error):
                raise
            groups = []
        if any(group["name"] == GROUP.encode() for group in groups):
            return
        try:
            await self._client.xgroup_create(
                self.keys.jobs, GROUP, id="0", mkstream=True
            )
        except redis.ResponseError as error:
            # Another process made it since we looked.
            if error.status_code != "BUSYGROUP":
                raise

    async def read_new(self, consumer: str, block: float) -> Entry | None:
        """The next entry no consumer has had, waiting up to ``block`` seconds
        for one, now pending for ``consumer``."""
        reply = cast(
            "list[tuple[bytes, list[tuple[bytes, dict[bytes, bytes]]]]]",
            await self._client.xreadgroup(
                GROUP,
                consumer,
                {self.keys.jobs: ">"},
                count=1,
                # 0 would be no limit.
                block=max(1, round(block * 1000)),
            ),
        )
        if not reply:  # The wait passed with nothing to read.
            return None
        [(_, [(entry_id, fields)])] = reply
        return Entry(entry_id.decode(), fields)

    async def reclaim(self, consumer: str) -> Entry | None:
        """An entry that has been idle for ``WORKER_CLAIM_IDLE``, now pending for
        ``consumer`` with one more delivery, or ``None``. One call of the server
        looks at ten pending entries, so its cursor is followed until it returns
        an entry or comes back to the start (C75)."""
        cursor = b"0-0"
        while True:
            reply = cast(
                "tuple[bytes, list[tuple[bytes, dict[bytes, bytes]]], object]",
                await self._client.xautoclaim(
                    self.keys.jobs,
                    GROUP,
                    consumer,
                    min_idle_time=self._claim_idle_ms,
                    start_id=cursor,
                    count=1,
                ),
            )
            cursor, entries = reply[0], reply[1]
            for entry_id, fields in entries:
                return Entry(entry_id.decode(), fields)
            if cursor == b"0-0":
                return None

    async def deliveries(self, consumer: str, entry_id: str) -> int | None:
        """How often the entry has been delivered, which counts its attempts
        (C76), or ``None`` when ``consumer`` does not hold it, as on a server
        that came back empty."""
        try:
            pending = cast(
                "list[dict[str, int]]",
                await self._client.xpending_range(
                    self.keys.jobs,
                    GROUP,
                    min=entry_id,
                    max=entry_id,
                    count=1,
                    consumername=consumer,
                ),
            )
        except redis.ResponseError as error:
            if not str(error).startswith("NOGROUP"):
                raise
            return None
        return pending[0]["times_delivered"] if pending else None

    async def dead_letter_type(self) -> str:
        """The type of the dead-letter stream's key, ``none`` when there is no
        such key."""
        return cast("bytes", await self._client.type(self.keys.dead_letters)).decode()

    def _script(self, name: str) -> "Callable[..., Awaitable[object]]":
        """The script of ``lua/`` named ``name``, to be called with its ``keys``
        and ``args``. ``register_script`` is not used: it answers a script the
        server does not hold with ``SCRIPT LOAD``, which a full server refuses,
        while ``EVAL`` of an ``allow-oom`` script runs there."""
        file = resources.files("slm_ocr_worker") / "lua" / name
        source = file.read_text(encoding="utf-8")
        sha = hashlib.sha1(source.encode(), usedforsecurity=False).hexdigest()

        async def script(keys: list[str], args: list[object]) -> object:
            values = cast("list[str]", [*keys, *args])
            try:
                reply = self._client.evalsha(sha, len(keys), *values)
                return await cast("Awaitable[object]", reply)
            except NoScriptError:  # As after a restart of the server.
                reply = self._client.eval(source, len(keys), *values)
                return await cast("Awaitable[object]", reply)

        return script

    async def start(self, job_id: str, entry_id: str) -> str:
        """Mark the job ``running``. It answers ``running`` when it is to be
        processed; ``gone`` or a finished status when it is not, and then its
        entry is acknowledged and deleted (``start_job.lua``)."""
        reply = await self._start(
            keys=[self.keys.record(job_id), self.keys.jobs],
            args=[GROUP, entry_id, _now()],
        )
        return cast("bytes", reply).decode()

    async def finish(
        self,
        job_id: str,
        entry_id: str,
        outcome: Literal["succeeded", "partial", "failed"],
        detail: bytes | str,
    ) -> str:
        """End the job as ``outcome``, with its result's JSON or, for
        ``failed``, why. It answers the status the job now has, or ``gone``
        (``finish_job.lua``)."""
        reply = await self._finish(
            keys=[
                self.keys.record(job_id),
                self.keys.document(job_id),
                self.keys.result(job_id),
                self.keys.jobs,
            ],
            args=[GROUP, entry_id, self._job_ttl, outcome, _now(), detail],
        )
        return cast("bytes", reply).decode()

    async def touch(
        self, consumer: str, entry_id: str, *, count: int | None = None
    ) -> bool:
        """Set the idle time of an entry ``consumer`` holds back to zero and,
        with ``count``, its delivery count to that. ``False``, and nothing is
        written, when it holds it no longer (``touch_job.lua``). Repeating it,
        as after a reply that was lost, changes nothing more."""
        reply = await self._on_held(
            self._touch,
            [self.keys.jobs],
            [GROUP, entry_id, consumer, "" if count is None else count],
            not_held=0,
        )
        return bool(reply)

    async def release(self, consumer: str, entry_id: str, count: int) -> bool:
        """Hand back an entry ``consumer`` holds, for any worker to take at once,
        leaving its delivery count at ``count``: one less than it is, for the
        delivery handed back not to be counted. ``False``, and nothing is
        written, when it holds it no longer (``release_job.lua``). Repeating it,
        as after a reply that was lost, changes nothing more."""
        reply = await self._on_held(
            self._release,
            [self.keys.jobs],
            [GROUP, entry_id, consumer, self._claim_idle_ms, count],
            not_held=0,
        )
        return bool(reply)

    async def _on_held(
        self,
        script: "Callable[..., Awaitable[object]]",
        keys: list[str],
        args: list[object],
        *,
        not_held: object,
    ) -> object:
        """What ``script``, which acts only on an entry its consumer holds,
        answers; ``not_held`` when there is no group, as on a server that came
        back empty, so that nothing is held."""
        try:
            return await script(keys=keys, args=args)
        except redis.ResponseError as error:
            if not str(error).startswith("NOGROUP"):
                raise
            return not_held

    async def dead_letter(
        self, consumer: str, entry: Entry, reason: DeadLetterReason, message: str
    ) -> str:
        """Give up on the job of an entry ``consumer`` holds: fail it, delete its
        document, add an entry to the dead-letter stream with ``message``, and
        acknowledge and delete the entry (``dead_letter_job.lua``).

        It answers ``dead_lettered``; ``gone`` or a finished status, when there
        was nothing to give up and the entry is only dropped; or ``lost``, when
        ``consumer`` holds it no longer and nothing is written.
        """
        keys = [self.keys.jobs, self.keys.dead_letters]
        if (job_id := entry.job_id) is not None:
            keys += [self.keys.record(job_id), self.keys.document(job_id)]
        reply = await self._on_held(
            self._dead_letter,
            keys,
            [
                GROUP,
                entry.id,
                consumer,
                self._job_ttl,
                _now(),
                reason.value,
                given_up_message(reason),
                message,
                self._dead_letter_maxlen,
            ],
            not_held=b"lost",
        )
        return cast("bytes", reply).decode()

    async def delete_idle_consumers(self, idle: timedelta = timedelta(hours=1)) -> int:
        """Delete the consumers that hold no entry and have been idle for
        ``idle``, and answer how many (``delete_idle_consumers.lua``); 0 when
        there is no stream or no group, as on a server that came back empty."""
        try:
            reply = await self._delete_idle(
                keys=[self.keys.jobs],
                args=[GROUP, idle // timedelta(milliseconds=1)],
            )
        except redis.ResponseError as error:
            # With no stream, the server says "no such key", not "NOGROUP".
            if not str(error).startswith(("NOGROUP", "no such key")):
                raise
            return 0
        return cast("int", reply)

    async def aclose(self) -> None:
        """Close the connections to the server."""
        await self._probe.aclose()
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
