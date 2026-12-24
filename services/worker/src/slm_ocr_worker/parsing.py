"""The **parse process** as the worker sees it: a ``Parser``, the ways an
**attempt** at a job can end (C74), and ``ProcessParser``, which runs each
attempt in a parse process of its own and judges how it ended.

The loop decides what follows from each end. A dead worker's attempt has no
value here: another worker sees it as a delivery taken back.

The parse process, ``WORKER_PARSER``, is given the document on standard input
and answers with one JSON object on standard output:

    {"outcome": "succeeded", "report": {...}, "result": {...}}
    {"outcome": "partial", "report": {...}, "result": {...}}
    {"outcome": "failed", "code": "...", "message": "...", "report": {...}}
    {"outcome": "result_too_large"}
    {"outcome": "memory_limit"}

and, asked to ``--check-config``, with ``{"outcome": "ready"}``,
``memory_limit``, or ``{"outcome": "unready", "message": "..."}``.
``docs/worker.md`` describes its command line and the bounds it runs under.
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, cast

from slm_ocr.pipeline.report import ParseReport
from slm_ocr_worker.config import CHECK_HEADROOM, Config

# The longest the check at startup may take, or WORKER_JOB_TIMEOUT if that is
# less. It takes seconds; under some caps too low for it, ONNX Runtime hangs.
CHECK_TIME_LIMIT = 120

# What the worker reads of the answer beyond the largest result (C73): the
# parse process keeps what it says beside the result well within it.
ANSWER_ALLOWANCE = 64 * 1024

# Where a line of the parse process's standard error is cut (C85).
_MAX_LINE = 4 * 1024

_CHUNK = 64 * 1024

# MALLOC_ARENA_MAX of the parse process, unless the worker's environment sets it.
_ARENAS = "2"

# How long, once the parse process has ended, what it wrote is still waited for:
# only something it started, outside its process group, can hold a pipe open.
_GRACE = 0.5

# The signals a crash ends a process with, as the API judges a check (C36).
_CRASHES = frozenset({"SIGSEGV", "SIGBUS", "SIGABRT", "SIGFPE", "SIGILL", "SIGTRAP"})

_stderr = logging.getLogger("parse_job.stderr")


@dataclass(frozen=True)
class Parsed:
    """The parse process answered with a result (C74 a)."""

    outcome: Literal["succeeded", "partial"]

    result: bytes
    """The result's JSON, as the parse process sent it."""

    report: ParseReport | None = None


@dataclass(frozen=True)
class ParseFailed:
    """The parse process answered that the pipeline refused the document, or that
    every element of it failed (C74 a)."""

    code: str
    """The pipeline's own code, which goes only to the log."""

    message: str
    """The pipeline's message, which the job's record keeps."""

    report: ParseReport | None = None


@dataclass(frozen=True)
class ResultTooLarge:
    """The result is over ``WORKER_MAX_RESULT_BYTES``, so the job fails, finally
    (C74 b)."""

    message: str
    """Says so, for the job's record."""


@dataclass(frozen=True)
class DocumentFault:
    """The document's fault, given up on at once (C74 c): the parse process was
    ended by a crash signal, or was refused an allocation under its memory
    cap."""

    reason: Literal["crashed", "memory_limit"]

    message: str
    """What happened, for the dead-letter entry."""


@dataclass(frozen=True)
class TimedOut:
    """The time limit passed, or the CPU cap ended the process: a slow or hung
    engine can do either, so it counts as an attempt (C74 d), and the engine is
    asked whether it is still there (C74 e)."""

    message: str


@dataclass(frozen=True)
class Unanswered:
    """The process ended without an answer that can be used: another signal, an
    exit, or an answer that is not one. It counts as an attempt (C74 d)."""

    message: str


@dataclass(frozen=True)
class NotStarted:
    """The parse process could not be started: the worker's own fault, which does
    not count against the job (C74 f)."""

    message: str


Attempt = (
    Parsed
    | ParseFailed
    | ResultTooLarge
    | DocumentFault
    | TimedOut
    | Unanswered
    | NotStarted
)
"""How an attempt at a job ended."""


class Parser(Protocol):
    async def parse(self, job_id: str, document: bytes) -> Attempt:
        """Run one attempt at the job ``job_id`` on ``document``.

        Cancelling the call ends the attempt, and whatever runs it, before the
        cancellation is passed on.
        """
        ...


class ParserCheckError(Exception):
    """The parse process cannot work, so the worker takes no job (C81)."""


class ProcessParser:
    """Runs each attempt in a new process of ``WORKER_PARSER`` (C72), under the
    bounds of C73.

    The process gets ``environ``, the worker's own environment by default, less
    every ``WORKER_*`` variable, so it never sees the job store's URL. It runs
    in a process group of its own, which is killed whole.
    """

    def __init__(
        self, config: Config, environ: Mapping[str, str] | None = None
    ) -> None:
        self._program = config.parser
        self._time_limit = config.job_timeout
        self._address_space = config.job_memory
        self._max_result = config.max_result_bytes
        self._environment = {
            name: value
            for name, value in (os.environ if environ is None else environ).items()
            if not name.startswith("WORKER_")
        }
        # glibc reserves 64 MiB of address space for the arena of each of many
        # threads, which would fill the cap on a machine with many CPUs.
        self._environment.setdefault("MALLOC_ARENA_MAX", _ARENAS)

    async def parse(self, job_id: str, document: bytes) -> Attempt:
        """One attempt at the job ``job_id`` on ``document``."""
        ran = await self._run(
            [f"--job-id={job_id}"],
            document,
            job_id,
            address_space=self._address_space,
            time_limit=self._time_limit,
        )
        if not isinstance(ran, _Ran):
            return ran
        # In a thread: a result can be many megabytes of JSON.
        return await asyncio.to_thread(self._judge, ran)

    async def check(self) -> None:
        """Run ``WORKER_PARSER --check-config``, or raise ``ParserCheckError``,
        whose message names the variable at fault.

        It runs under the caps of an attempt, but with ``CHECK_HEADROOM`` less
        address space and for no longer than ``CHECK_TIME_LIMIT``.
        """
        ran = await self._run(
            ["--check-config"],
            b"",
            None,
            address_space=self._address_space - CHECK_HEADROOM,
            time_limit=min(self._time_limit, CHECK_TIME_LIMIT),
        )
        if isinstance(ran, TimedOut):
            problem = f"{ran.message}; too low a WORKER_JOB_MEMORY can hang it"
        elif not isinstance(ran, _Ran):
            problem = ran.message
        else:
            answer = _outcome_of(ran.output) if ran.returncode == 0 else None
            match answer:
                case "ready":
                    return
                case "memory_limit":
                    raise ParserCheckError(
                        f"WORKER_JOB_MEMORY: {self._address_space} bytes are too "
                        "few for the parse process, WORKER_PARSER "
                        f"{self._program!r}: its check, which runs with "
                        f"{CHECK_HEADROOM // 1024**2} MiB less, was refused an "
                        "allocation"
                    )
                case "unready":
                    problem = str(json.loads(ran.output).get("message"))
                case _:
                    problem = _how_it_ended(ran.returncode)
        raise ParserCheckError(
            f"WORKER_PARSER: the check of {self._program!r} failed: {problem}"
        )

    def _command(self, arguments: Sequence[str], address_space: int) -> list[str]:
        return [
            self._program,
            *arguments,
            f"--worker-pid={os.getpid()}",
            # A backstop for a parse process whose worker is gone (C73).
            f"--cpu-seconds={self._time_limit * _cpus()}",
            f"--address-space={address_space}",
            f"--max-result-bytes={self._max_result}",
        ]

    async def _run(
        self,
        arguments: Sequence[str],
        document: bytes,
        job_id: str | None,
        *,
        address_space: int,
        time_limit: int,
    ) -> "_Ran | TimedOut | ResultTooLarge | NotStarted":
        """Run the parse process on ``document``: how it ended and what it
        answered, unless it was not heard out."""
        try:
            started = await _Started.start(
                self._command(arguments, address_space), self._environment
            )
        except (OSError, ValueError) as error:
            return NotStarted(
                f"the parse process {self._program!r} could not be started: {error}"
            )
        answer = bytearray()
        most = self._max_result + ANSWER_ALLOWANCE
        sending = asyncio.create_task(_send(started.stdin, document))
        receiving = asyncio.create_task(_receive(started.stdout, answer, most))
        relaying = asyncio.create_task(_relay(started.stderr, job_id))
        try:
            # From the moment the process started (C73).
            async with asyncio.timeout(time_limit):
                exiting = asyncio.create_task(started.process.wait())
                await asyncio.wait(
                    (receiving, exiting), return_when=asyncio.FIRST_COMPLETED
                )
                # One that has said too much is not waited for: it may be
                # blocked writing what will not be read.
                if len(answer) < most:
                    await exiting
                    # What it started may still hold its pipes.
                    started.kill()
                    await asyncio.wait((receiving,), timeout=_GRACE)
        except TimeoutError:
            return TimedOut(f"the parse process did not answer within {time_limit} s")
        finally:
            # Also when the attempt is cancelled: nothing of it is left running.
            started.kill()
            returncode = await started.process.wait()
            await asyncio.wait((relaying,), timeout=_GRACE)
            for task in (sending, receiving, relaying):
                task.cancel()
            await asyncio.gather(sending, receiving, relaying, return_exceptions=True)
            started.close()
        if len(answer) >= most:
            return self._too_large()
        return _Ran(returncode, bytes(answer))

    def _too_large(self) -> ResultTooLarge:
        return ResultTooLarge(
            f"the result is larger than the {self._max_result} bytes a result may have"
        )

    def _judge(self, ran: "_Ran") -> Attempt:
        """How the attempt of a parse process that ran to its end ended."""
        if ran.returncode < 0:
            name = _signal_name(-ran.returncode)
            if name in _CRASHES:
                return DocumentFault("crashed", _how_it_ended(ran.returncode))
            if name == "SIGXCPU":
                return TimedOut(
                    "the parse process was ended by SIGXCPU, its cap on CPU time"
                )
        if ran.returncode != 0:
            return Unanswered(_how_it_ended(ran.returncode))
        try:
            return self._answered(_members(ran.output.decode()))
        except (KeyError, ValueError, RecursionError):
            return Unanswered("the parse process answered with what is not an answer")

    def _answered(self, members: "dict[str, tuple[object, str]]") -> Attempt:
        """The attempt that the members of an answer say; ``KeyError`` or
        ``ValueError`` if they are not an answer's."""
        outcome = members["outcome"][0]
        report = (
            ParseReport.model_validate_json(members["report"][1])
            if "report" in members
            else None
        )
        match outcome:
            case "succeeded" | "partial":
                value, text = members["result"]
                if not isinstance(value, dict):
                    raise ValueError("the result is not an object")
                result = text.encode()
                if len(result) > self._max_result:
                    return self._too_large()
                return Parsed(
                    "succeeded" if outcome == "succeeded" else "partial", result, report
                )
            case "failed":
                code, message = members["code"][0], members["message"][0]
                if not isinstance(code, str) or not isinstance(message, str):
                    raise ValueError("a failure's code and message are text")
                return ParseFailed(code, message, report)
            case "result_too_large":
                return self._too_large()
            case "memory_limit":
                return DocumentFault(
                    "memory_limit",
                    "the parse process was refused an allocation under its memory "
                    f"cap of {self._address_space} bytes",
                )
            case _:
                raise ValueError("an outcome no answer has")


@dataclass(frozen=True)
class _Ran:
    """A parse process that was heard to its end."""

    returncode: int
    """As ``subprocess`` gives it: negative for the signal that ended it."""

    output: bytes


@dataclass(eq=False)
class _Started:
    """A process and the worker's ends of the pipes to it. The pipes are the
    worker's own, not ``asyncio``'s, so that no more is read from them than asked
    for, and waiting for the process does not wait for whatever else holds
    them."""

    process: asyncio.subprocess.Process
    stdin: int
    stdout: int
    stderr: int

    @classmethod
    async def start(
        cls, command: Sequence[str], environment: Mapping[str, str]
    ) -> "_Started":
        stdin_end, stdin = os.pipe()
        stdout, stdout_end = os.pipe()
        stderr, stderr_end = os.pipe()
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=stdin_end,
                stdout=stdout_end,
                stderr=stderr_end,
                env=dict(environment),
                # Out of the worker's process group, so that a signal to that
                # does not end an attempt before the worker has decided to (C82),
                # and so that whatever it starts is killed with it.
                process_group=0,
            )
        except BaseException:
            for end in (stdin, stdout, stderr):
                os.close(end)
            raise
        finally:
            for end in (stdin_end, stdout_end, stderr_end):
                os.close(end)
        for end in (stdin, stdout, stderr):
            os.set_blocking(end, False)
        return cls(process, stdin, stdout, stderr)

    def kill(self) -> None:
        """Kill the process and whatever is left of its group."""
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.process.pid, signal.SIGKILL)

    def close(self) -> None:
        """Close the worker's ends of the pipes; the input's is closed by the
        task that writes to it."""
        os.close(self.stdout)
        os.close(self.stderr)


async def _ready(end: int, *, to_write: bool = False) -> None:
    """Return once ``end`` can be read from, or written to."""
    loop = asyncio.get_running_loop()
    add, remove = (
        (loop.add_writer, loop.remove_writer)
        if to_write
        else (loop.add_reader, loop.remove_reader)
    )
    ready = asyncio.Event()
    add(end, ready.set)
    try:
        await ready.wait()
    finally:
        remove(end)


async def _send(end: int, document: bytes) -> None:
    """Write ``document`` to ``end``, and close it, so that the process sees where
    the document ends."""
    left = memoryview(document)
    try:
        while left:
            await _ready(end, to_write=True)
            left = left[os.write(end, left[:_CHUNK]) :]
    except BrokenPipeError:
        pass  # It need not read it all: how it ends says what happened.
    finally:
        os.close(end)


async def _read(end: int, most: int) -> bytes:
    await _ready(end)
    return os.read(end, most)


async def _receive(end: int, into: bytearray, most: int) -> None:
    """Read what comes from ``end`` into ``into``, but no more than ``most``
    bytes of it."""
    while len(into) < most and (
        chunk := await _read(end, min(_CHUNK, most - len(into)))
    ):
        into += chunk


async def _relay(end: int, job_id: str | None) -> None:
    """Log each line that comes from ``end``, the parse process's standard error,
    cut at ``_MAX_LINE`` bytes (C85)."""
    about = {} if job_id is None else {"job_id": job_id}
    line = bytearray()

    def log() -> None:
        if line:
            _stderr.info(line.decode(errors="replace"), extra=about)
            line.clear()

    try:
        while chunk := await _read(end, _CHUNK):
            *ended, rest = chunk.split(b"\n")
            for piece in ended:
                line.extend(piece[: _MAX_LINE - len(line)])
                log()
            line.extend(rest[: _MAX_LINE - len(line)])
    finally:
        log()


_SPACE = re.compile(r"[ \t\n\r]*")


def _members(text: str) -> dict[str, tuple[object, str]]:
    """The members of the one JSON object that is ``text``: each value, and the
    text that wrote it, so that a result is kept as it was sent (C79).
    ``ValueError`` if ``text`` is not one object."""
    decoder = json.JSONDecoder()

    def skip(at: int) -> int:
        match = _SPACE.match(text, at)
        return at if match is None else match.end()

    def past(at: int, mark: str) -> int:
        if not text.startswith(mark, at):
            raise ValueError(f"{mark!r} was expected")
        return skip(at + 1)

    members: dict[str, tuple[object, str]] = {}
    at = past(skip(0), "{")
    while not text.startswith("}", at):
        if members:
            at = past(at, ",")
        name, at = cast("tuple[object, int]", decoder.raw_decode(text, at))
        if not isinstance(name, str):
            raise ValueError("a member's name is text")
        start = past(skip(at), ":")
        value, end = cast("tuple[object, int]", decoder.raw_decode(text, start))
        members[name] = (value, text[start:end])
        at = skip(end)
    if skip(at + 1) != len(text):
        raise ValueError("there is text after the object")
    return members


def _outcome_of(output: bytes) -> object:
    """The ``outcome`` of the answer in ``output``; ``None`` if it has none."""
    try:
        return _members(output.decode())["outcome"][0]
    except (KeyError, ValueError, RecursionError):
        return None


def _signal_name(number: int) -> str:
    # A real-time signal has no name of its own.
    names = {int(each): each.name for each in signal.Signals}
    return names.get(number, f"signal {number}")


def _how_it_ended(returncode: int) -> str:
    if returncode < 0:
        return f"the parse process was ended by {_signal_name(-returncode)}"
    return f"the parse process exited with status {returncode}, without an answer"


def _cpus() -> int:
    """The CPUs the parse process may use."""
    # Not every system has the first.
    return (
        len(os.sched_getaffinity(0)) if sys.platform == "linux" else os.cpu_count() or 1
    )
