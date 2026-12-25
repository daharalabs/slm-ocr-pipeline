"""What the worker's tests share. Jobs are written and read here by the layout of
``docs/job-store.md``, which is all that the API and a worker share."""

import asyncio
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

from slm_ocr_worker.config import Config, load_config
from slm_ocr_worker.store import Entry, JobStore

STREAM = "slm-ocr:jobs"
DEAD = "slm-ocr:jobs:dead"
CREATED = "2026-01-01T10:00:00.000Z"
# The test's own connection to the server, which answers in text. redis-py leaves
# the types of many of its commands unannotated.
Server = Any
# The server's limit, as `compose.yaml` sets it.
MAXMEMORY = "512mb"

PIPELINE = {
    "SLM_OCR_ENGINE_URL": "http://127.0.0.1:18000",
    "SLM_OCR_MODEL": "test/recogniser",
    "SLM_OCR_PROFILE": "glm-ocr",
}


def config_for(url: str, **variables: str) -> Config:
    return load_config(PIPELINE | {"WORKER_REDIS_URL": url} | variables)


def run[T](config: Config, scenario: Callable[[JobStore], Awaitable[T]]) -> T:
    """What ``scenario`` returns when given a store on ``config``, with asyncio's
    debug mode on."""

    async def with_store() -> T:
        async with JobStore(config) as store:
            return await scenario(store)

    return asyncio.run(with_store(), debug=True)


def record(job_id: str) -> str:
    return f"slm-ocr:job:{job_id}"


def document(job_id: str) -> str:
    return f"slm-ocr:job:{job_id}:document"


def result(job_id: str) -> str:
    return f"slm-ocr:job:{job_id}:result"


def submit(valkey: Server, job_id: str = "job-1") -> None:
    """Write a job as the API does: its document, then its record and its stream
    entry in one transaction. It expires in 50 seconds, sooner than the worker's
    job TTL in these tests, so that the worker's resetting it shows."""
    valkey.set(document(job_id), "%PDF-", ex=50)
    transaction = valkey.pipeline(transaction=True)
    transaction.hset(
        record(job_id), mapping={"status": "queued", "created_at": CREATED}
    )
    transaction.expire(record(job_id), 50)
    transaction.xadd(STREAM, {"job_id": job_id})
    transaction.execute()


def hash_of(valkey: Server, key: str) -> dict[str, str]:
    return cast("dict[str, str]", valkey.hgetall(key))


def fill(valkey: Server) -> None:
    """Lower the server's memory limit under what it already uses."""
    valkey.config_set("maxmemory", "1mb")


def pending(valkey: Server) -> list[tuple[str, str, int, int]]:
    """Each pending entry: its ID, its consumer, the milliseconds it has been
    idle and its delivery count."""
    reply = cast(
        "list[dict[str, object]]",
        valkey.xpending_range(STREAM, "workers", "-", "+", 100),
    )
    return [
        (
            cast("str", entry["message_id"]),
            cast("str", entry["consumer"]),
            cast("int", entry["time_since_delivered"]),
            cast("int", entry["times_delivered"]),
        )
        for entry in reply
    ]


def idle_for(valkey: Server, entry: Entry, consumer: str, seconds: int) -> None:
    """Make ``entry``, pending for ``consumer``, have been idle for ``seconds``,
    with its delivery count left as it is."""
    valkey.xclaim(
        STREAM,
        "workers",
        consumer,
        min_idle_time=0,
        message_ids=[entry.id],
        idle=seconds * 1000,
        justid=True,
    )


def calls_of(valkey: Server, command: str) -> int:
    """How often the server was sent ``command``, refused calls included."""
    stats = cast("dict[str, dict[str, int]]", valkey.info("commandstats")).get(
        f"cmdstat_{command}"
    )
    return 0 if stats is None else stats["calls"] + stats["rejected_calls"]


def status(valkey: Server, job_id: str = "job-1") -> str | None:
    return cast("str | None", valkey.hget(record(job_id), "status"))


def drained(valkey: Server) -> bool:
    """Whether no job is left in the stream, waiting or pending."""
    return valkey.xlen(STREAM) == 0 and not pending(valkey)


def dead_letters(valkey: Server) -> list[dict[str, str]]:
    """The entries of the dead-letter stream, the oldest first."""
    return [fields for _, fields in valkey.xrange(DEAD)]


def holders(valkey: Server) -> list[str]:
    """The consumer of each pending entry."""
    return [consumer for _, consumer, _, _ in pending(valkey)]


def deliveries(valkey: Server) -> list[int]:
    """The delivery count of each pending entry."""
    return [count for _, _, _, count in pending(valkey)]


def taken_by(valkey: Server, consumer: str) -> None:
    """Have ``consumer`` read the next entry of the stream, as a worker that will
    do nothing more with it."""
    valkey.xreadgroup("workers", consumer, {STREAM: ">"}, count=1)


def children(pid: int) -> list[int]:
    """The processes whose parent is ``pid``."""
    listed = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid="],  # noqa: S607 - ps of the system
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [
        int(child)
        for child, parent in map(str.split, listed.splitlines())
        if int(parent) == pid
    ]


def ended(pid: int) -> bool:
    """Whether the process ``pid`` is gone or has ended, on Linux."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return True
    return stat.rpartition(")")[2].split()[0] in ("Z", "X")
