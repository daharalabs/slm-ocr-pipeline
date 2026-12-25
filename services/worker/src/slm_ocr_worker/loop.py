"""The worker's life: it takes jobs from the job stream, holds them while an
**attempt** runs, finishes them, and gives up on those that keep failing
(``docs/worker.md`` and ``docs/job-store.md``; ADR 0010).

Everything here runs on one event loop: a coroutine that reads, one for each job
in hand, and one each for the heartbeats, the engine's readiness and the tidying
of the consumer group.
"""

import asyncio
import logging
import os
import secrets
import socket
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import timedelta
from typing import Literal, NoReturn, Protocol

import redis

from slm_ocr.engine import EngineError
from slm_ocr.pipeline.report import ParseReport
from slm_ocr_worker.config import Config
from slm_ocr_worker.metrics import Ending, Metrics
from slm_ocr_worker.parsing import (
    Attempt,
    DocumentFault,
    Parsed,
    ParseFailed,
    Parser,
    ResultTooLarge,
    TimedOut,
    Unanswered,
)
from slm_ocr_worker.store import (
    DeadLetterReason,
    Entry,
    JobStore,
    is_not_permitted,
    is_transient,
)

logger = logging.getLogger("slm_ocr_worker")

# Seconds. How long one read for a new entry waits (C82); the wait between two
# looks at whether there is something to do; the first and the longest wait
# before the job store is asked again (C74 g).
_READ_BLOCK = 1.0
_PAUSE = 0.05
_FIRST_BACKOFF = 0.1
_LONGEST_BACKOFF = 5.0
# How often the engine is asked whether it is ready, and how long one question
# may take (C80).
_ASK_EVERY = 1.0
_ASK_WITHIN = 1.0
# How long readiness waits for the job store (C84).
_PING_WITHIN = 1.0
# How long, at most, a stopping worker spends on everything that is left to do
# once the attempts have had their time: the read under way, the hand-backs under
# way and those of the attempts it ends, all against this one deadline. With the
# default WORKER_SHUTDOWN_TIMEOUT of 25 s that makes 28 s, within Kubernetes'
# grace period of 30 s. A start under way when the order comes has as long.
_LAST_WORDS = 3.0

_DOCUMENT_EXPIRED = "the document expired before it was processed"


class Engine(Protocol):
    """What the worker asks of the **engine**, which ``EngineClient`` is."""

    async def ask_ready(self) -> str | None:
        """``None`` if the engine is ready, else why not; ``EngineError`` if
        waiting cannot mend it."""
        ...


class WorkerError(Exception):
    """The worker cannot go on, through no job's fault. The message names the
    variable or the key that whoever deploys it has to look at."""


class Stop:
    """The order to stop: the first ``request`` lets the attempts running end in
    their own time, a second ends the wait (C82)."""

    def __init__(self) -> None:
        self.requested = asyncio.Event()
        self.forced = asyncio.Event()

    def request(self) -> None:
        if self.requested.is_set():
            self.forced.set()
        self.requested.set()

    def now(self) -> None:
        """Stop without waiting for the attempts running."""
        self.requested.set()
        self.forced.set()


class _AbandonedError(Exception):
    """The job is no longer this worker's to do anything about."""


def _about(entry: Entry) -> dict[str, str]:
    """What every log line about ``entry`` holds."""
    about = {"entry": entry.id}
    if (job_id := entry.job_id) is not None:
        about["job_id"] = job_id
    return about


class _Held:
    """An entry this worker is working on."""

    work: asyncio.Task[None]
    """Set for an entry whose job is in hand."""

    def __init__(self, entry: Entry, attempts: int, since: float | None = None) -> None:
        self.entry = entry
        self.attempts = attempts
        """The entry's delivery count when it was taken. A count set on the job
        store is worked out from this one, so that a call whose reply was lost
        can be made again."""
        self.about = _about(entry)
        self.lost = False
        """Whether a touch found that another consumer has the entry."""
        self.handing_back = False
        self.concluding = False
        """Whether a step that drops the entry is under way or done, so that a
        heartbeat may find it gone by the worker's own doing."""
        self.since = time.monotonic() if since is None else since
        """When the worker took the entry in hand, from which it is timed."""
        self.ending: Ending | None = None
        """How the worker is letting go of the entry, once that is known."""
        self.counted = False
        # Held over a touch and over a hand-back, so that no touch comes after a
        # hand-back and undoes the idle time it gave.
        self.lock = asyncio.Lock()
        self.parsing: asyncio.Task[Attempt] | None = None

    def lose(self) -> None:
        """End the attempt: the entry is another's."""
        self.lost = True
        if self.parsing is not None:
            self.parsing.cancel()


def _group_gone(error: redis.RedisError) -> bool:
    """Whether ``error`` says that the stream or its group is not there, as on a
    server that came back empty, or one flushed while a read waited."""
    return str(error).startswith(("NOGROUP", "UNBLOCKED"))


def _is_the_jobs_own(error: redis.RedisError) -> bool:
    """Whether a reply that is not transient is about the job asked about, and
    not about what this worker may do (C74 g)."""
    return isinstance(error, redis.ResponseError) and not is_not_permitted(error)


def _described(error: redis.RedisError) -> str:
    """``error`` for a log line: a reply's own words, and of a failure to reach
    the server only its kind, whose message holds the server's address."""
    return (
        str(error) if isinstance(error, redis.ResponseError) else type(error).__name__
    )


class Worker:
    """Takes the jobs of ``store`` and runs ``parser`` on each, asking ``engine``
    whether it is ready, until ``stop``.

    ``check``, if given, is run before any job is taken, and raises
    ``WorkerError`` if no job can be parsed here (C81). ``tidy_every`` and
    ``consumer_idle`` say how often the group's idle consumers are deleted, and
    how long one has to be idle for that; ``remind_every``, how often an engine
    that stays unready is logged, and a ``PING`` that stays refused. ``metrics``
    is what it counts and times.
    """

    def __init__(
        self,
        config: Config,
        store: JobStore,
        parser: Parser,
        engine: Engine,
        stop: Stop,
        *,
        check: Callable[[], Awaitable[None]] | None = None,
        tidy_every: float = 3600.0,
        consumer_idle: timedelta = timedelta(hours=1),
        remind_every: float = 60.0,
        metrics: Metrics | None = None,
    ) -> None:
        self._config = config
        self._store = store
        self._parser = parser
        self._engine = engine
        self._stop = stop
        self._check = check
        self._tidy_every = tidy_every
        self._consumer_idle = consumer_idle
        self._remind_every = remind_every
        # New for every process, so that a restarted worker never takes up
        # another's entries by its name (C81).
        self.consumer = f"{socket.gethostname()}-{os.getpid()}-{secrets.token_hex(4)}"
        self._held: dict[str, _Held] = {}
        self._metrics = Metrics() if metrics is None else metrics
        self._metrics.count_running(lambda: len(self._held))
        self._fault: str | None = None
        self._missed_heartbeat = False
        # Whether the reader is touching the entries, as the heartbeats do.
        self._reader_touches = False
        self._ready = False
        self._asking = asyncio.Lock()
        # When an engine that is not ready, and a refused ``PING``, were last
        # logged; ``None`` while ready and while answered.
        self._unready_logged: float | None = None
        self._refused_logged: float | None = None

    async def run(self) -> None:
        """Take jobs until told to stop. ``WorkerError`` if the worker stopped of
        its own accord."""
        if not await self._started():
            return
        reader = asyncio.create_task(self._watched(self._read()))
        heart = asyncio.create_task(self._watched(self._beat()))
        others = [
            heart,
            asyncio.create_task(self._watched(self._watch_engine())),
            asyncio.create_task(self._watched(self._tidy_hourly())),
        ]
        try:
            await self._stop.requested.wait()
            logger.info("stopping: no more jobs are taken")
            await self._drain(reader, heart)
        finally:
            for task in [reader, *others]:
                task.cancel()
            await asyncio.gather(reader, *others, return_exceptions=True)
        if self._fault is not None:
            raise WorkerError(self._fault)

    async def _started(self) -> bool:
        """Do what has to hold before a job is taken. ``False`` if the worker was
        told to stop while the job store was away or slow to answer."""
        starting = asyncio.create_task(self._start())
        stopping = asyncio.create_task(self._stop.requested.wait())
        await asyncio.wait([starting, stopping], return_when=asyncio.FIRST_COMPLETED)
        stopping.cancel()
        await asyncio.wait([starting], timeout=_LAST_WORDS)
        if not starting.done():
            starting.cancel()
            await asyncio.wait([starting])
            return False
        try:
            starting.result()
        except _AbandonedError:
            return False
        return True

    async def _start(self) -> None:
        """What has to hold before a job is taken (C81)."""
        if self._check is not None:
            await self._check()
        keys = self._store.keys
        try:
            await self._retrying(
                self._store.ensure_group, give_up=self._stop.requested.is_set
            )
            kind = await self._retrying(
                self._store.dead_letter_type, give_up=self._stop.requested.is_set
            )
        except redis.RedisError as error:
            raise WorkerError(
                f"WORKER_REDIS_URL: the job store refused the worker at {keys.jobs}: "
                f"{_described(error)}"
            ) from error
        # A job could be run but never given up on.
        if kind not in ("none", "stream"):
            raise WorkerError(
                f"the key {keys.dead_letters} holds a {kind}, not a stream, so no job "
                "could be given up on"
            )
        await self._tidy()

    async def not_ready(self) -> str | None:
        """Why the worker is not ready, or ``None`` if it is (C84): the engine's
        last answer was a success, and the job store answers, asked now."""
        if not self._ready:
            return "the engine is not ready"
        try:
            async with asyncio.timeout(_PING_WITHIN):
                await self._store.ping()
        except TimeoutError:
            return "the job store does not answer"
        except redis.RedisError as error:
            # It did answer: the user lacks a permission, which no wait mends
            # (C74 g).
            if not is_not_permitted(error):
                return "the job store does not answer"
            self._note_refused_ping(error)
            return "the job store refused PING"
        self._refused_logged = None
        return None

    def _note_refused_ping(self, error: redis.RedisError) -> None:
        """Log that ``PING`` is refused, and again as often as an unready engine
        while it stays so."""
        now = asyncio.get_running_loop().time()
        if self._refused_logged is None or (
            now - self._refused_logged >= self._remind_every
        ):
            logger.warning(
                "WORKER_REDIS_URL: the job store refused PING, so the worker is not "
                "ready: %s",
                _described(error),
            )
            self._refused_logged = now

    # Reading.

    async def _read(self) -> None:
        """Take one entry at a time while a slot is free (C72)."""
        delay = _FIRST_BACKOFF
        regroup = False
        while not self._stop.requested.is_set():
            if len(self._held) >= self._config.max_jobs or not self._ready:
                await self._pause(_PAUSE)
                continue
            try:
                if regroup:
                    await self._store.ensure_group()
                    regroup = False
                if self._missed_heartbeat:
                    self._reader_touches = True
                    answered = await self._touch_all()
                    self._reader_touches = False
                    if not answered:
                        await self._pause(_FIRST_BACKOFF)
                        continue
                taken = await self._next_entry()
                if taken is not None:
                    await self._accept(*taken)
                delay = _FIRST_BACKOFF
            except _AbandonedError:  # Told to stop while the job store was away.
                continue
            except redis.RedisError as error:
                if _group_gone(error):
                    logger.warning("the consumer group is gone, so it is made again")
                    regroup = True
                elif is_transient(error):
                    logger.warning("no entry could be read: %s", _described(error))
                    await self._pause(delay)
                    delay = min(delay * 2, _LONGEST_BACKOFF)
                else:
                    self._fail(
                        f"WORKER_REDIS_URL: the job store refused to hand out jobs: "
                        f"{_described(error)}"
                    )

    async def _next_entry(self) -> tuple[Entry, int] | None:
        """An entry whose worker stopped touching it, or else a new one, with its
        delivery count."""
        entry = await self._store.reclaim(self.consumer)
        if entry is None:
            entry = await self._store.read_new(self.consumer, _READ_BLOCK)
            # A new entry has been delivered once.
            return None if entry is None else (entry, 1)
        logger.info("an entry was taken back", extra=_about(entry))
        if entry.id not in self._held:
            self._metrics.entry_taken_back()
        # Asked until it is answered: left unread, the entry would wait to be
        # taken back again, and be counted for it. A stop's deadline ends this.
        attempts = await self._retrying(
            lambda: self._store.deliveries(self.consumer, entry.id),
            give_up=lambda: False,
            about=_about(entry),
        )
        return None if attempts is None else (entry, attempts)

    async def _accept(self, entry: Entry, attempts: int) -> None:
        """What follows from being handed ``entry``, delivered ``attempts``
        times."""
        since = None
        if (held := self._held.get(entry.id)) is not None:
            if not held.handing_back:
                # The heartbeats were held up, and the reclaim answered the
                # worker's own entry: no second attempt, and no attempt counted
                # (C75).
                logger.warning("the worker took back its own entry", extra=held.about)
                if not await self._set_back(held):
                    held.lose()
                return
            if not await self._take_over(held):
                return
            attempts, since = held.attempts, held.since
        taken = _Held(entry, attempts, since)
        if self._stop.requested.is_set() or not self._ready:
            try:
                await self._hand_back(taken)
            finally:
                self._let_go(taken)
            return
        self._held[entry.id] = taken
        taken.work = asyncio.create_task(self._work(taken))

    async def _take_over(self, held: _Held) -> bool:
        """End the hand-back of ``held``, whose entry the reclaim has answered
        meanwhile, as when the job store is slow to take it: a try that came
        after would release the entry under the attempt to come. ``False`` when
        another consumer has the entry.

        An entry that is kept stays in hand, so nothing is counted here: it is
        counted when the worker lets go of it."""
        # So that ending its work counts nothing.
        held.counted = True
        ending: Ending | None = "left_pending"  # If anything below raises.
        try:
            held.work.cancel()
            await asyncio.wait([held.work])
            ending = None if await self._set_back(held) else "lost"
        except _AbandonedError:  # Told to stop: the caller hands it back.
            ending = None
        finally:
            if ending is not None:
                held.ending, held.counted = ending, False
                self._let_go(held)
        return ending is None

    async def _set_back(self, held: _Held) -> bool:
        """After a reclaim of an entry this worker holds, set its delivery count
        to what it was, and its idle time to zero. ``False`` when another
        consumer has it."""
        return await self._retrying(
            lambda: self._store.touch(
                self.consumer, held.entry.id, count=held.attempts
            ),
            give_up=self._stop.requested.is_set,
            about=held.about,
        )

    # One job.

    async def _work(self, held: _Held) -> None:
        """Do the job of ``held``, and let go of it however that ends."""
        try:
            try:
                await self._attempt(held)
            except redis.RedisError as error:
                await self._refused(held, error)
        except _AbandonedError:
            held.ending = "lost"
            logger.warning(
                "the entry is no longer this worker's, so the attempt is ended",
                extra=held.about,
            )
        except Exception as error:
            # The entry stays pending, so the attempt is counted, and the job
            # given up on in the end.
            self._log_failure(held, error)
            held.ending = "left_pending"
        finally:
            del self._held[held.entry.id]
            # Else the attempt was cancelled before its end was known, and
            # whoever cancelled it says how it ended.
            if held.ending is not None:
                self._let_go(held)

    def _let_go(self, held: _Held) -> None:
        """Count how the worker let go of ``held``, once."""
        if held.counted:
            return
        held.counted = True
        ending = held.ending or ("lost" if held.lost else "left_pending")
        self._metrics.attempt_ended(ending, time.monotonic() - held.since)

    def _log_failure(self, held: _Held, error: Exception) -> None:
        """Log a fault of the worker's own in an attempt, which may quote the
        document: only its type is logged."""
        logger.error(
            "the attempt failed within the worker",
            extra=held.about | {"error": type(error).__name__},
        )

    async def _refused(self, held: _Held, error: redis.RedisError) -> None:
        """What follows from a step of a job that the job store refused and would
        refuse again (C74 g)."""
        if held.entry.job_id is not None and _is_the_jobs_own(error):
            await self._give_up(held, DeadLetterReason.STORE_REFUSED, str(error))
        else:
            # Stopping first, so that the hand-back is bounded in time.
            self._fail(
                "WORKER_REDIS_URL: the job store refused a step of a job: "
                f"{_described(error)}"
            )
            await self._hand_back(held)

    async def _attempt(self, held: _Held) -> None:
        entry, job_id = held.entry, held.entry.job_id
        if job_id is None:
            await self._give_up(
                held,
                DeadLetterReason.MALFORMED_ENTRY,
                "the entry holds no job_id as the contract has it",
            )
            return
        # Nothing is written to a job whose entry is no longer this worker's.
        delivered = await self._on_entry(
            held, lambda: self._store.deliveries(self.consumer, entry.id)
        )
        if delivered is None:
            raise _AbandonedError
        attempts = held.attempts
        if attempts > self._config.max_attempts:
            await self._give_up(
                held,
                DeadLetterReason.ATTEMPTS_EXHAUSTED,
                f"it was delivered {attempts} times",
            )
            return
        held.concluding = True
        state = await self._on_entry(held, lambda: self._store.start(job_id, entry.id))
        held.concluding = state != "running"
        if state != "running":
            held.ending = "gone"
            logger.info("nothing to do: the job is %s", state, extra=held.about)
            return
        document = await self._on_entry(held, lambda: self._store.documents.get(job_id))
        if document is None:
            await self._finish(held, "failed", _DOCUMENT_EXPIRED)
            return
        try:
            attempt = await self._parse(held, job_id, document)
        except _AbandonedError:
            raise
        except Exception as error:
            self._log_failure(held, error)
            await self._count(
                held, attempts, f"the parser raised {type(error).__name__}"
            )
            return
        await self._conclude(held, attempt, attempts)

    async def _parse(self, held: _Held, job_id: str, document: bytes) -> Attempt:
        """Run the parser, which the heartbeat cancels if the entry is taken."""
        if held.lost:
            raise _AbandonedError
        held.parsing = asyncio.create_task(self._parser.parse(job_id, document))
        try:
            return await held.parsing
        except asyncio.CancelledError:
            task = asyncio.current_task()
            # Cancelled by the heartbeat alone, not with the whole of the job's work.
            if held.lost and task is not None and not task.cancelling():
                raise _AbandonedError from None
            raise

    async def _conclude(self, held: _Held, attempt: Attempt, attempts: int) -> None:
        """What follows from how the attempt ended (C74)."""
        match attempt:
            case Parsed(outcome, result, report):
                self._log_and_count_report(held, outcome, report)
                if outcome == "partial" and not await self._engine_is_there(held):
                    return
                await self._finish(held, outcome, result)
            case ParseFailed(code, message, report):
                self._log_and_count_report(held, "failed", report, code=code)
                if await self._engine_is_there(held):
                    await self._finish(held, "failed", message)
            case ResultTooLarge(message):
                await self._finish(held, "failed", message)
            case DocumentFault(reason, message):
                await self._give_up(held, DeadLetterReason(reason), message)
            case TimedOut(message):
                if await self._engine_is_there(held):
                    await self._count(held, attempts, message)
            case Unanswered(message):
                await self._count(held, attempts, message)
            case _:  # ``NotStarted``
                # Stopping first, so that the hand-back is bounded in time.
                self._fail(
                    f"WORKER_PARSER: the parse process cannot start: {attempt.message}"
                )
                await self._hand_back(held)

    async def _engine_is_there(self, held: _Held) -> bool:
        """Ask the engine afresh after an attempt that it may have spoilt, and
        hand the job back if it is not ready (C74 e)."""
        if await self._ask_engine():
            return True
        await self._hand_back(held)
        return False

    async def _count(self, held: _Held, attempts: int, message: str) -> None:
        """An attempt that counts: leave the entry to be taken back, or give up
        on the job at its last one (C76)."""
        if attempts >= self._config.max_attempts:
            await self._give_up(held, DeadLetterReason.ATTEMPTS_EXHAUSTED, message)
            return
        held.ending = "left_pending"
        logger.warning(
            "the attempt failed, and the job is left to be taken back",
            extra=held.about | {"attempts": attempts, "why": message},
        )

    async def _finish(
        self,
        held: _Held,
        outcome: Literal["succeeded", "partial", "failed"],
        detail: bytes | str,
    ) -> None:
        job_id = held.entry.job_id
        assert job_id is not None  # noqa: S101 - `_attempt` saw to it
        held.concluding = True
        status = await self._on_entry(
            held,
            lambda: self._store.finish(job_id, held.entry.id, outcome, detail),
        )
        # Another status is one another worker gave the job, or ``gone``.
        held.ending = outcome if status == outcome else "gone"
        logger.info("the job is %s", status, extra=held.about)

    async def _give_up(
        self, held: _Held, reason: DeadLetterReason, message: str
    ) -> None:
        """Dead-letter the job of ``held``. A reply that refuses it is not the
        job's fault, since the script writes whatever the job's record holds: the
        worker stops, and the job stays."""
        held.concluding = True
        try:
            answer = await self._on_entry(
                held,
                lambda: self._store.dead_letter(
                    self.consumer, held.entry, reason, message
                ),
            )
        except redis.RedisError as error:
            what = (
                "WORKER_REDIS_URL: the job store refused to give a job up"
                if is_not_permitted(error)
                else f"the job store refused to add to {self._store.keys.dead_letters}"
            )
            self._fail(f"{what}: {_described(error)}")
            await self._hand_back(held)
            return
        if answer in ("dead_lettered", "lost"):
            held.ending = answer
        else:  # It had finished, or was gone, and only the entry was dropped.
            held.ending = "gone"
        logger.warning(
            "giving a job up answered %s",
            answer,
            extra=held.about | {"reason": reason.value, "why": message},
        )

    async def _hand_back(self, held: _Held) -> None:
        """Hand the entry back, not counted (C77). If the job store cannot be
        told, the entry stays pending, is taken back later and counted: a worker
        that is stopping gives up at its deadline (``_drain``)."""
        # Before the lock, so that no heartbeat waits for it while the hand-back
        # is being made, which would hold up the other entries' heartbeats.
        held.handing_back = True
        try:
            async with held.lock:
                handed = await self._retrying(
                    lambda: self._store.release(
                        self.consumer, held.entry.id, held.attempts - 1
                    ),
                    give_up=lambda: False,
                    about=held.about,
                )
        except asyncio.CancelledError:
            # By the deadline of a stop, or to take the entry on again.
            if self._stop.requested.is_set():
                self._not_handed_back(held, TimeoutError())
            raise
        except redis.RedisError as error:
            self._not_handed_back(held, error)
            if is_not_permitted(error):
                self._fail(
                    "WORKER_REDIS_URL: the job store refused a hand-back: "
                    f"{_described(error)}"
                )
            return
        held.ending = "handed_back" if handed else "lost"
        if handed:
            logger.info("the job was handed back", extra=held.about)

    def _not_handed_back(self, held: _Held, error: Exception) -> None:
        held.ending = "left_pending"
        logger.warning(
            "the entry could not be handed back",
            extra=held.about | {"error": type(error).__name__},
        )

    async def _on_entry[T](self, held: _Held, call: Callable[[], Awaitable[T]]) -> T:
        """What ``call`` answers, asked again after a transient error for as long
        as the entry is this worker's (C74 g)."""
        return await self._retrying(call, give_up=lambda: held.lost, about=held.about)

    async def _retrying[T](
        self,
        call: Callable[[], Awaitable[T]],
        *,
        give_up: Callable[[], bool],
        about: dict[str, str] | None = None,
    ) -> T:
        """What ``call`` answers, asked again, with a growing but bounded wait,
        after an error that trying again may mend; ``_AbandonedError`` once
        ``give_up`` says so. Any other error is raised."""
        delay = _FIRST_BACKOFF
        while True:
            try:
                return await call()
            except redis.RedisError as error:
                if not is_transient(error):
                    raise
                logger.warning(
                    "the job store is asked again after %s",
                    _described(error),
                    extra=about,
                )
            await asyncio.sleep(delay)
            delay = min(delay * 2, _LONGEST_BACKOFF)
            if give_up():
                raise _AbandonedError

    def _log_and_count_report(
        self,
        held: _Held,
        outcome: str,
        report: ParseReport | None,
        *,
        code: str | None = None,
    ) -> None:
        """Log what the parse answered, its report with it, which holds counts
        and times but no text of the document (C85), and count and time it in the
        metrics."""
        if report is not None:
            self._metrics.parsed(report)
        extra: dict[str, object] = dict(held.about)
        if code is not None:
            extra["code"] = code
        if report is not None:
            extra["report"] = report.model_dump(mode="json")
        logger.info("the parse answered %s", outcome, extra=extra)

    # Heartbeats.

    async def _beat(self) -> NoReturn:
        while True:
            await asyncio.sleep(self._config.heartbeat)
            await self._touch_all()

    async def _touch_all(self) -> bool:
        """Touch every entry held, and end the attempts of those that are no
        longer this worker's. ``False`` if the job store could not be told of
        one of them."""
        answered = True
        for held in list(self._held.values()):
            if held.handing_back or held.lost:
                continue
            # A touch that waits here goes before any hand-back that comes to
            # wait after it, as the lock is first come, first served.
            async with held.lock:
                try:
                    kept = await self._store.touch(self.consumer, held.entry.id)
                except redis.RedisError as error:
                    logger.warning(
                        "a heartbeat failed: %s",
                        _described(error),
                        extra=held.about,
                    )
                    answered = False
                    if not is_transient(error):
                        self._fail(
                            "WORKER_REDIS_URL: the job store refused a heartbeat: "
                            f"{_described(error)}"
                        )
                    continue
                if not kept:
                    if not (held.lost or held.concluding):
                        self._metrics.heartbeat_found_entry_gone()
                    held.lose()
        self._missed_heartbeat = not answered
        return answered

    # The engine's readiness.

    async def _watch_engine(self) -> NoReturn:
        while True:
            await self._ask_engine()
            await asyncio.sleep(_ASK_EVERY)

    async def _ask_engine(self) -> bool:
        """Ask the engine once, and keep the answer (C80). One question at a
        time, so that no older answer replaces a newer one."""
        async with self._asking:
            try:
                async with asyncio.timeout(_ASK_WITHIN):
                    why_not = await self._engine.ask_ready()
            except TimeoutError:
                why_not = f"no answer within {_ASK_WITHIN:g} s"
            except EngineError as error:
                why_not = str(error)
                self._fail(
                    "SLM_OCR_ENGINE_URL: the engine refuses the question whether it "
                    f"is ready: {why_not}"
                )
            self._ready = why_not is None
            self._metrics.engine_answered(self._ready)
            self._note_readiness(why_not)
            return self._ready

    def _note_readiness(self, why_not: str | None) -> None:
        """Log when the engine becomes unready, again once a minute while it
        stays so, and when it is ready again."""
        now = asyncio.get_running_loop().time()
        if why_not is None:
            if self._unready_logged is not None:
                logger.info("the engine is ready")
                self._unready_logged = None
        elif (
            self._unready_logged is None
            or now - self._unready_logged >= self._remind_every
        ):
            logger.warning("the engine is not ready: %s", why_not)
            self._unready_logged = now

    # Tidying.

    async def _tidy(self) -> None:
        try:
            deleted = await self._store.delete_idle_consumers(self._consumer_idle)
        except redis.RedisError as error:
            logger.warning(
                "the idle consumers could not be deleted: %s", _described(error)
            )
            return
        if deleted:
            logger.info("deleted idle consumers", extra={"deleted": deleted})

    async def _tidy_hourly(self) -> NoReturn:
        while True:
            await asyncio.sleep(self._tidy_every)
            await self._tidy()

    # Stopping.

    def _fail(self, message: str) -> None:
        """Stop at once because of ``message``, which ``run`` raises."""
        self._fault = self._fault or message
        self._stop.now()

    async def _watched(self, work: Awaitable[object]) -> None:
        """Run one of the worker's own coroutines, whose end by an error that
        nothing handles stops the worker rather than leaving it half alive."""
        try:
            await work
        except Exception as error:
            logger.exception("a part of the worker failed")
            self._fail(f"a part of the worker failed with {type(error).__name__}")

    async def _pause(self, seconds: float) -> None:
        """Wait ``seconds``, or less if told to stop."""
        with suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await self._stop.requested.wait()

    async def _drain(
        self, reader: asyncio.Task[None], heart: asyncio.Task[None]
    ) -> None:
        """Give the attempts running ``WORKER_SHUTDOWN_TIMEOUT`` to end, then end
        them and hand their entries back, all that within ``_LAST_WORDS``
        (C82)."""
        forced = asyncio.create_task(self._stop.forced.wait())
        with suppress(TimeoutError):
            async with asyncio.timeout(self._config.shutdown_timeout):
                # The read under way is let return, and the reader hands back
                # what it brings.
                while not forced.done() and (
                    running := [
                        task
                        for task in [reader, *(held.work for held in self._jobs())]
                        if not task.done()
                    ]
                ):
                    await asyncio.wait(
                        [forced, *running], return_when=asyncio.FIRST_COMPLETED
                    )
        forced.cancel()
        # From here no entry is touched: a touch that waits on the job store
        # holds its entry's lock, which the hand-back needs.
        heart.cancel()
        if self._reader_touches:
            reader.cancel()
        unfinished = self._jobs()
        # A job being handed back already is given time to end that. The others
        # are ended and handed back, side by side with what else is waited for.
        last = [reader, *(held.work for held in unfinished if held.handing_back)]
        last += [
            asyncio.create_task(self._end(held))
            for held in unfinished
            if not held.handing_back
        ]
        _, late = await asyncio.wait(last, timeout=_LAST_WORDS)
        for task in late:
            task.cancel()
        await asyncio.gather(*last, return_exceptions=True)

    async def _end(self, held: _Held) -> None:
        """End the attempt of ``held``, and hand its entry back."""
        held.work.cancel()
        try:
            try:
                await asyncio.wait([held.work])
            except asyncio.CancelledError:  # By the deadline of the stop.
                self._not_handed_back(held, TimeoutError())
                raise
            # One that ended by itself has seen to its entry.
            if held.work.cancelled() and not held.lost:
                await self._hand_back(held)
        finally:
            self._let_go(held)

    def _jobs(self) -> list["_Held"]:
        """The entries whose jobs are still being worked on."""
        return [held for held in self._held.values() if not held.work.done()]
