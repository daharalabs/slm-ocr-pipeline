"""Job stores that fail, or are held back, where a test says: a worker is given
one to see what it does when a step of the store's goes wrong."""

import asyncio
from datetime import timedelta
from typing import Literal

import redis

from loop_support import Running
from slm_ocr_worker.config import Config
from slm_ocr_worker.store import DeadLetterReason, Entry, JobStore


class Rigged(JobStore):
    """A job store whose steps raise what ``failing`` holds under their name, and
    wait at the gate that ``gates`` holds under it."""

    def __init__(self, config: Config) -> None:
        super().__init__(config)
        self.failing: dict[str, Exception] = {}
        self.gates: dict[str, asyncio.Event] = {}
        self.calls: list[str] = []
        self.lost_replies: set[str] = set()
        """Steps whose next call is made, and its reply then lost."""

    def shut(self, step: str) -> asyncio.Event:
        """Hold ``step`` back until the event is set."""
        self.gates[step] = asyncio.Event()
        return self.gates[step]

    async def _step(self, step: str) -> None:
        self.calls.append(step)
        if gate := self.gates.get(step):
            await gate.wait()
        if error := self.failing.get(step):
            raise error

    def _reply(self, step: str) -> None:
        if step in self.lost_replies:
            self.lost_replies.remove(step)
            raise redis.ConnectionError("the reply was lost")

    async def ping(self) -> None:
        await self._step("ping")
        await super().ping()

    async def ensure_group(self) -> None:
        await self._step("ensure_group")
        await super().ensure_group()

    async def read_new(self, consumer: str, block: float) -> Entry | None:
        await self._step("read_new")
        return await super().read_new(consumer, block)

    async def reclaim(self, consumer: str) -> Entry | None:
        await self._step("reclaim")
        return await super().reclaim(consumer)

    async def deliveries(self, consumer: str, entry_id: str) -> int | None:
        await self._step("deliveries")
        return await super().deliveries(consumer, entry_id)

    async def start(self, job_id: str, entry_id: str) -> str:
        await self._step("start")
        return await super().start(job_id, entry_id)

    async def finish(
        self,
        job_id: str,
        entry_id: str,
        outcome: Literal["succeeded", "partial", "failed"],
        detail: bytes | str,
    ) -> str:
        await self._step("finish")
        return await super().finish(job_id, entry_id, outcome, detail)

    async def touch(
        self, consumer: str, entry_id: str, *, count: int | None = None
    ) -> bool:
        await self._step("touch")
        kept = await super().touch(consumer, entry_id, count=count)
        self._reply("touch")
        return kept

    async def release(self, consumer: str, entry_id: str, count: int) -> bool:
        # The gate of a release is passed once it has been made.
        self.calls.append("release")
        if error := self.failing.get("release"):
            raise error
        handed = await super().release(consumer, entry_id, count)
        self._reply("release")
        if gate := self.gates.get("release"):
            await gate.wait()
        return handed

    async def dead_letter(
        self, consumer: str, entry: Entry, reason: DeadLetterReason, message: str
    ) -> str:
        await self._step("dead_letter")
        return await super().dead_letter(consumer, entry, reason, message)

    async def delete_idle_consumers(self, idle: timedelta = timedelta(hours=1)) -> int:
        await self._step("delete_idle_consumers")
        return await super().delete_idle_consumers(idle)


def rigged(running: Running) -> Rigged:
    """The store of a worker that was given a ``Rigged`` one."""
    assert isinstance(running.store, Rigged)
    return running.store
