"""What the worker's loop and the **parse process** agree on: a ``Parser``, and
the ways an **attempt** at a job can end (C74).

The loop (task 8.2) decides what follows from each; the ``Parser`` that runs the
parse process (task 8.3) judges which it was. A dead worker's attempt has no
value here: another worker sees it as a delivery taken back.
"""

from dataclasses import dataclass
from typing import Literal, Protocol

from slm_ocr.pipeline.report import ParseReport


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
