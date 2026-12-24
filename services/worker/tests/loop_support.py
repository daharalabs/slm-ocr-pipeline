"""What the tests of the worker's loop share: a ``Parser`` that answers as a test
says, a stand-in engine whose health a test switches, and a worker running on the
test's own event loop, in asyncio's debug mode."""

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Callable, Coroutine, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any

from engine_server_support import Answer, Asked, engine_server
from slm_ocr.engine import EngineClient
from slm_ocr_worker.config import Config
from slm_ocr_worker.loop import Engine as LoopEngine
from slm_ocr_worker.loop import Stop, Worker, WorkerError
from slm_ocr_worker.parsing import Attempt, Parsed
from slm_ocr_worker.store import JobStore
from worker_support import config_for

RESULT = b'{"pages": []}'
# A callback that keeps the event loop longer than this has blocked it: a call to
# the job store that is waited for does so for as long as the server takes.
_SLOW_CALLBACK = 0.25


class ScriptedParser:
    """A ``Parser`` that answers ``succeeded``, or what ``answers`` says of the
    job, once the job's gate, if it has one, is open."""

    def __init__(self) -> None:
        self.answers: dict[str, Attempt | Exception] = {}
        self.gates: dict[str, asyncio.Event] = {}
        self.parsed: list[str] = []
        """The jobs it was asked to parse, in order."""
        self.documents: list[bytes] = []
        self.ended: list[str] = []
        """The jobs whose attempt was cancelled."""

    def hold(self, job_id: str) -> asyncio.Event:
        """Keep the job's attempts running until the event is set."""
        self.gates[job_id] = asyncio.Event()
        return self.gates[job_id]

    async def parse(self, job_id: str, document: bytes) -> Attempt:
        self.parsed.append(job_id)
        self.documents.append(document)
        try:
            if gate := self.gates.get(job_id):
                await gate.wait()
        except asyncio.CancelledError:
            self.ended.append(job_id)
            raise
        answer = self.answers.get(job_id, Parsed("succeeded", RESULT))
        if isinstance(answer, Exception):
            raise answer
        return answer


@dataclass
class Engine:
    """A stand-in **engine**, which answers ``/health`` with ``status``."""

    url: str = ""
    status: int = 200
    delay: float = 0.0
    """How long, in seconds, it takes to answer."""

    asked: list[Asked] = field(default_factory=list[Asked])


@contextmanager
def running_engine() -> Generator[Engine]:
    engine = Engine()

    def health(asked: Asked) -> Answer:
        engine.asked.append(asked)
        time.sleep(engine.delay)
        return engine.status, {}, ""

    def never(number: int, asked: Asked) -> Answer:
        raise AssertionError("the worker asks the engine for no completion")

    with engine_server(never, get=health) as server:
        engine.url = server.base_url
        yield engine


def settings(url: str, engine: Engine, **variables: str) -> Config:
    """A configuration for the worker against the servers of the test."""
    return config_for(url, SLM_OCR_ENGINE_URL=engine.url, **variables)


@dataclass
class Running:
    """A worker that runs on the test's event loop."""

    worker: Worker
    store: JobStore
    stop: Stop
    task: asyncio.Task[None]
    faulted: bool = False

    async def fault(self) -> str:
        """Why the worker stopped of its own accord, once it has."""
        async with asyncio.timeout(20):
            await asyncio.wait([self.task])
        error = self.task.exception()
        assert isinstance(error, WorkerError), error
        self.faulted = True
        return str(error)


@asynccontextmanager
async def working(
    config: Config,
    parser: ScriptedParser,
    *,
    store_class: type[JobStore] = JobStore,
    engine: LoopEngine | None = None,
    **options: Any,
) -> AsyncGenerator[Running]:
    """A worker on ``config`` with ``parser``, stopped at once on the way out.
    What made it stop of its own accord is raised there."""
    stop = Stop()
    asked = config.pipeline.engine
    async with (
        store_class(config) as store,
        EngineClient(asked.base_url, asked.model) as client,
    ):
        worker = Worker(config, store, parser, engine or client, stop, **options)
        running = Running(worker, store, stop, asyncio.create_task(worker.run()))
        try:
            yield running
        finally:
            stop.now()
            if not running.faulted:
                async with asyncio.timeout(20):
                    await running.task


async def until(condition: Callable[[], object], *, within: float = 10) -> None:
    """Wait until ``condition`` is true."""
    deadline = time.monotonic() + within
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"still not true after {within:g} s")
        await asyncio.sleep(0.02)


class _SlowCallbacks(logging.Handler):
    """What asyncio's debug mode says of callbacks that kept the loop."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.said: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if message.startswith("Executing ") and " took " in message:
            self.said.append(message)


def play(scenario: Coroutine[Any, Any, None]) -> None:
    """Run ``scenario`` in asyncio's debug mode, and fail if a callback blocked
    the event loop."""
    slow = _SlowCallbacks()

    async def watched() -> None:
        asyncio.get_running_loop().slow_callback_duration = _SLOW_CALLBACK
        await scenario

    logger = logging.getLogger("asyncio")
    logger.addHandler(slow)
    try:
        asyncio.run(watched(), debug=True)
    finally:
        logger.removeHandler(slow)
    assert not slow.said, slow.said
