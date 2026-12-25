"""The **checker** of a submission: ``slm-ocr-check-document``, run in a process
of its own for each document, so that the application never parses one.

It is the program the Kubernetes target's API runs, with that API's caps, and
each of its endings comes to what ``docs/api.md`` says it does there ("Document
checks").
"""

import asyncio
import contextlib
import logging
import os
import signal
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, cast

from pydantic import BaseModel, TypeAdapter, ValidationError

_logger = logging.getLogger(__name__)

COMMAND = ("slm-ocr-check-document",)
# The API's defaults: ``API_CHECK_TIMEOUT``, and the address space of C36.
TIME_LIMIT = 10.0
ADDRESS_SPACE = 2 * 1024**3
# An image at the pixel limit holds up to about 1.75 GiB while it is checked, so
# the container's memory holds two checks (C172).
MAX_AT_ONCE = 2
# The most a checker may answer; a verdict is one short line.
_MAX_ANSWER = 64 * 1024
# The most of its standard error that is logged.
_MAX_ERRORS = 16 * 1024
# What the checker may have of the environment, which on Modal also holds the
# container's credentials: it reads an untrusted document.
_ENVIRONMENT = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TZ",
    "TMPDIR",
    "MALLOC_ARENA_MAX",
    "ORT_DISABLE_TELEMETRY",
    # Without it Python does not start on Windows, a development platform only.
    "SYSTEMROOT",
)
# The signals that end a checker because of its document: the one of its cap on
# CPU time, and those a crash ends in. Windows has only some of them.
_THE_DOCUMENTS_DOING = frozenset(
    int(getattr(signal, name))
    for name in (
        "SIGXCPU",
        "SIGSEGV",
        "SIGBUS",
        "SIGABRT",
        "SIGFPE",
        "SIGILL",
        "SIGTRAP",
    )
    if hasattr(signal, name)
)

RefusalCode = Literal[
    "document_too_large",
    "unsupported_document_type",
    "unreadable_document",
    "too_many_pages",
]


@dataclass(frozen=True)
class Refusal:
    """Why a document is refused: the contract's code, and what is wrong with it,
    for the log."""

    code: RefusalCode
    message: str


class _Accepted(BaseModel):
    verdict: Literal["accepted"]
    pages: int


class _Refused(BaseModel):
    verdict: RefusalCode
    message: str


_Verdict = TypeAdapter[_Accepted | _Refused](_Accepted | _Refused)


class NoVerdictError(Exception):
    """A check that gave no verdict, which says nothing about the document: the
    deployment is at fault."""


class Checker:
    """Runs the checker, at most ``max_at_once`` of them at a time."""

    def __init__(
        self,
        *,
        page_limit: int,
        command: Sequence[str] = COMMAND,
        time_limit: float = TIME_LIMIT,
        max_at_once: int = MAX_AT_ONCE,
    ) -> None:
        self._arguments = (
            *command,
            "--page-limit",
            str(page_limit),
            # It cannot have used more CPU time than the time limit, unless it
            # is left running.
            "--cpu-seconds",
            str(max(int(time_limit), 1)),
            "--address-space",
            str(ADDRESS_SPACE),
        )
        self._time_limit = time_limit
        self._slots = asyncio.Semaphore(max_at_once)

    async def check(self, document: bytes) -> Refusal | None:
        """Judges ``document``: ``None`` when it is accepted.

        A check that runs out of time, or whose process its cap on CPU time or a
        crash ends, refuses the document. The time starts with the process. A
        check that is cancelled leaves no process.
        """
        async with self._slots:
            return await self._run(document)

    async def _run(self, document: bytes) -> Refusal | None:
        try:
            process = await asyncio.create_subprocess_exec(
                *self._arguments,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={k: os.environ[k] for k in _ENVIRONMENT if k in os.environ},
                # Out of the server's process group, so that a signal that asks
                # the server to stop does not end the checks still in flight.
                process_group=0,
            )
        except OSError as error:
            raise NoVerdictError(
                f"the checker could not be started: {type(error).__name__}"
            ) from error
        try:
            async with asyncio.timeout(self._time_limit):
                answer, errors = await _converse(process, document)
                status = await process.wait()
        except TimeoutError:
            _logger.warning("a check ran out of time")
            return _unreadable("the document was not checked within the time allowed")
        finally:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
        if errors:
            _logger.warning(
                "the checker wrote to standard error",
                extra={"stderr": errors.decode(errors="replace")},
            )
        return _judge(status, answer)


def _unreadable(message: str) -> Refusal:
    return Refusal(code="unreadable_document", message=message)


def _judge(status: int, answer: bytes) -> Refusal | None:
    if status < 0:
        if -status not in _THE_DOCUMENTS_DOING:
            raise NoVerdictError(
                f"the checker was ended by signal {-status}, from outside it"
            )
        _logger.warning("a check was ended by signal %d", -status)
        return _unreadable("checking the document ended the checker")
    if status != 0:
        raise NoVerdictError(f"the checker ended with status {status}")
    wrong = NoVerdictError("the checker answered something that is not a verdict")
    if len(answer) > _MAX_ANSWER:
        raise wrong
    try:
        verdict = _Verdict.validate_json(answer, strict=True)
    except ValidationError:
        raise wrong from None
    if isinstance(verdict, _Accepted):
        return None
    return Refusal(verdict.verdict, verdict.message)


async def _converse(
    process: asyncio.subprocess.Process, document: bytes
) -> tuple[bytes, bytes]:
    """Sends the checker ``document`` and hears what it says until it closes."""
    # Each is a pipe, as it was started.
    stdin = cast("asyncio.StreamWriter", process.stdin)
    stdout = cast("asyncio.StreamReader", process.stdout)
    stderr = cast("asyncio.StreamReader", process.stderr)

    async def send() -> None:
        # A checker may end before it has read everything, and then how it
        # ended says what happened, not this.
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            stdin.write(document)
            await stdin.drain()
        # Closed, so that the checker sees where the document ends.
        stdin.close()

    _, answer, errors = await asyncio.gather(
        send(),
        _read(stdout, _MAX_ANSWER + 1),
        _read(stderr, _MAX_ERRORS),
    )
    return answer, errors


async def _read(stream: asyncio.StreamReader, most: int) -> bytes:
    """Reads ``stream`` to its end, so that a process that says much is not held
    by a full pipe, keeping no more than ``most`` bytes of it."""
    kept = bytearray()
    while chunk := await stream.read(64 * 1024):
        kept += chunk[: most - len(kept)]
    return bytes(kept)
