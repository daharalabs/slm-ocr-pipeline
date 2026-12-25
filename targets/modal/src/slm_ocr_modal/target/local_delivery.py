"""The local delivery: the body of ``parse`` run in this process, in place of
Modal's function calls, for the local server and CI (C180).

Modal has no local emulator, so this stands in for ``spawn`` and for what the
target asks of a call. As ``parse``'s containers, it runs a bounded number of
jobs at once, each on an event loop of its own thread; the others wait.
"""

import asyncio
import logging
import threading
import uuid
from collections.abc import Callable, Coroutine, Mapping
from concurrent.futures import Future
from datetime import datetime
from types import TracebackType
from typing import Any, Self

from slm_ocr_modal.target.parse import Limits, parse_body, parse_settings
from slm_ocr_modal.target.store import Store

logger = logging.getLogger("slm_ocr_modal.target.local_delivery")

# ``parse``'s ``max_containers``, each of which takes one job at a time (C172).
AT_ONCE = 2


class LocalDelivery:
    """Runs ``run`` for each job spawned, at most ``at_once`` at a time. Its
    methods are called from threads, several at once. Leaving it ends what is
    still running."""

    def __init__(
        self, run: Callable[[str], Coroutine[Any, Any, None]], *, at_once: int = AT_ONCE
    ) -> None:
        self._run = run
        self._slots = asyncio.Semaphore(at_once)
        self._calls: dict[str, Future[None]] = {}
        self._lock = threading.Lock()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    def spawn(self, job_id: str) -> str:
        """Starts the parse of a job, and answers the ID of the call."""
        call_id = f"local-{uuid.uuid4().hex}"
        with self._lock:
            self._calls[call_id] = asyncio.run_coroutine_threadsafe(
                self._call(job_id), self._loop
            )
        return call_id

    def call_ended(self, call_id: str) -> bool:
        """Whether the call has ended, however it did. One this process did not
        make has: nothing of it runs here."""
        with self._lock:
            call = self._calls.get(call_id)
        return call is None or call.done()

    def unfinished(self) -> int:
        """The jobs waiting or running."""
        with self._lock:
            return sum(not call.done() for call in self._calls.values())

    async def _call(self, job_id: str) -> None:
        async with self._slots:
            try:
                await self._run(job_id)
            except Exception as error:
                # Not an ending: the body writes those. Its type alone.
                logger.error(
                    "the call ended in an error",
                    extra={"job_id": job_id, "error": type(error).__name__},
                )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Ends the bodies still running, which ends their parse processes, and
        the thread."""

        async def cancel() -> None:
            running = asyncio.all_tasks() - {asyncio.current_task()}
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
            # A write to the store that was under way in a thread is let finish.
            await asyncio.get_running_loop().shutdown_default_executor()

        asyncio.run_coroutine_threadsafe(cancel(), self._loop).result()
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join()
        self._loop.close()


def local_delivery(
    environ: Mapping[str, str],
    store: Store,
    *,
    stop_at: datetime | None = None,
    limits: Limits | None = None,
) -> LocalDelivery:
    """The local delivery of the body of ``parse``, in the environment
    ``environ``, whose engine is the simulator. A setting that cannot be used
    raises here."""
    parse_settings(environ, simulator=True)

    async def run(job_id: str) -> None:
        async with parse_body(
            environ, store, simulator=True, stop_at=stop_at, limits=limits
        ) as body:
            await body.run(job_id)

    return LocalDelivery(run)
