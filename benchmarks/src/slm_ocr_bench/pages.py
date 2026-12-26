"""Driving the **pipeline** over a benchmark's pages, resumably (C118).

``drive`` parses each page of a page set that has no final record yet, a bounded
number of documents at once, and keeps what each gave in a **run directory**
outside the repository: its prediction, the result's Markdown as ``slm-ocr
parse`` writes it (C117), and a record of how it went.

A page's record is **terminal** when the parse succeeded, when the document was
refused, or when every failed region was cut off by the token limit. It is
**retried** when a region failed otherwise, or the pipeline itself faulted: the
page is parsed again on resuming, and after it has been retried in three runs its
last outcome is kept, as a failure. A record counts only for the same input and
the same configuration hash.

A run stops when the engine stops answering ready, or after five pages in a row
that no earlier run retried or held end in a retried failure. It then writes no
record for a page whose last attempt was a retried failure, so an interruption
leaves no failure behind; it holds those pages' names, so that they do not count
towards the five again.

Here too is what every accuracy runner records of its run beside the scores: the
page set, the predictions' checksum, the client's machine and the harness's
invocations.
"""

import asyncio
import hashlib
import platform
import re
import subprocess
import tarfile
import time
import traceback
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from shutil import which
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, JsonValue

from slm_ocr.engine import EngineError
from slm_ocr.pipeline.documents import ErrorCode
from slm_ocr.pipeline.parsing import Outcome, ParseOutcome
from slm_ocr_bench.results import Client, Engine, write_atomically

# The largest document a benchmark run parses (C117): above every page of either
# benchmark, so that a system without the contract's 10 MiB limit and this
# project's pipeline read the same inputs.
BENCHMARK_DOCUMENT_BYTES = 32 * 1024 * 1024

# A page retried in this many runs keeps its last outcome, as a failure.
RUNS_OF_A_RETRIED_PAGE = 3

# This many retried failures in a row stop a run.
RETRIED_IN_A_ROW = 5

# The errors that refuse a document before the engine sees it: its own outcomes.
_REFUSALS = frozenset(
    {
        ErrorCode.DOCUMENT_TOO_LARGE,
        ErrorCode.UNSUPPORTED_DOCUMENT_TYPE,
        ErrorCode.UNREADABLE_DOCUMENT,
        ErrorCode.TOO_MANY_PAGES,
    }
)

# What ``slm-ocr parse`` exits with for each outcome.
_EXIT_CODES = {Outcome.SUCCEEDED: 0, Outcome.PARTIAL: 3, Outcome.FAILED: 1}

_GONE = "the engine stopped answering ready"


class UncommittedChangesError(Exception):
    """The tree a run would be made from has no commit that says what runs."""


# A result file the harness has written and that is not committed yet, as git
# names it. It changes nothing of what runs, and committing it would change the
# commit, and with it the hash, under which a run being resumed counts.
_NEW_RESULT = re.compile(r'\?\? "?results/[^/]+/.+\.json"?')


def clean_commit(repository: Path) -> str:
    """The commit of ``repository``, whose tree has no uncommitted change but for
    result files not yet committed."""
    git = which("git")
    if git is None:
        raise UncommittedChangesError("git is not on PATH, so no commit is known")

    def answer(*arguments: str) -> str:
        done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [git, "-C", str(repository), *arguments],
            capture_output=True,
            text=True,
        )
        if done.returncode != 0:
            raise UncommittedChangesError(f"git failed: {done.stderr.strip()}")
        return done.stdout

    listed = answer("status", "--porcelain", "--untracked-files=all").splitlines()
    if changes := [line for line in listed if not _NEW_RESULT.fullmatch(line)]:
        raise UncommittedChangesError(
            "the tree has uncommitted changes, so no commit says what would run:\n"
            + "\n".join(changes)
        )
    return answer("rev-parse", "HEAD").strip()


@dataclass(frozen=True)
class Page:
    """A page of a benchmark: a document, and where its prediction goes."""

    name: str
    path: Path
    prediction: str
    """Relative to the run directory's predictions, as the scorer expects it."""


class Record(BaseModel):
    """How one page of a run went."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    input_sha256: str
    configuration_sha256: str
    terminal: bool
    outcome: Literal["succeeded", "cut_off", "refused", "failed"]
    kind: str | None
    """Why a terminal page did not succeed: ``cut_off``, a refusal's error code
    or ``retries_exhausted``."""
    retried: tuple[str, ...]
    """What each run that retried the page ended in: ``engine`` for a region the
    engine did not read, ``fault`` for a fault of the pipeline."""
    exit_code: int
    """What ``slm-ocr parse`` would have exited with."""
    seconds: float | None
    """``None`` where the system does not say how long one page took, as the
    baseline's batch command does not."""
    message: str | None
    prediction_sha256: str | None
    report: dict[str, JsonValue] | None
    """The parse report, without the configuration it repeats."""


class _Held(BaseModel):
    """The pages whose retried failures stopped runs left unrecorded."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configuration_sha256: str
    names: tuple[str, ...]


class _FailedRequests(BaseModel):
    """The recognition requests that failed, under one configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configuration_sha256: str
    count: int


class RunDirectory:
    """The files of one run, which outlive the engine it was made against (C127:
    they hold the predictions, so the directory is outside the repository)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.predictions = path / "predictions"

    def _record_path(self, name: str) -> Path:
        # A page's name can hold what a file name cannot.
        digest = hashlib.sha256(name.encode()).hexdigest()[:40]
        return self.path / "records" / f"{digest}.json"

    def record(self, name: str) -> Record | None:
        path = self._record_path(name)
        if not path.is_file():
            return None
        return Record.model_validate_json(path.read_bytes())

    def records(self) -> list[Record]:
        return [
            Record.model_validate_json(path.read_bytes())
            for path in sorted((self.path / "records").glob("*.json"))
        ]

    def held(self, configuration_sha256: str) -> frozenset[str]:
        """The pages held under this configuration (C118: no record of them)."""
        path = self.path / "held.json"
        if not path.is_file():
            return frozenset()
        held = _Held.model_validate_json(path.read_bytes())
        if held.configuration_sha256 != configuration_sha256:
            return frozenset()
        return frozenset(held.names)

    def hold(self, configuration_sha256: str, names: Iterable[str]) -> None:
        """Keep ``names``, with those already held under this configuration."""
        held = _Held(
            configuration_sha256=configuration_sha256,
            names=tuple(sorted(self.held(configuration_sha256).union(names))),
        )
        write_atomically(self.path / "held.json", held.model_dump_json(indent=2) + "\n")

    def failed_requests(self, configuration_sha256: str) -> int:
        """The recognition requests that failed under this configuration, of a
        system that only says so in its log (C119)."""
        path = self.path / "failed-requests.json"
        if not path.is_file():
            return 0
        held = _FailedRequests.model_validate_json(path.read_bytes())
        return held.count if held.configuration_sha256 == configuration_sha256 else 0

    def count_failed_requests(self, configuration_sha256: str, more: int) -> None:
        held = _FailedRequests(
            configuration_sha256=configuration_sha256,
            count=self.failed_requests(configuration_sha256) + more,
        )
        write_atomically(
            self.path / "failed-requests.json", held.model_dump_json(indent=2) + "\n"
        )

    def write(self, page: Page, record: Record, prediction: bytes | None) -> None:
        """Keep ``record``, and ``prediction`` if the page is terminal."""
        target = self.predictions / page.prediction
        if prediction is None:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(prediction)
        # The record last: a page with a record has its prediction.
        write_atomically(
            self._record_path(record.name), record.model_dump_json(indent=2) + "\n"
        )


class Invocation(BaseModel):
    """One invocation of the harness that worked at parsing a run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    command: str
    commit: str
    """The repository's, which parsed what this invocation parsed."""
    configuration_sha256: str
    started_at: datetime
    parse_seconds: float | None = None
    """``None`` if the invocation never ended, as when the client was killed."""


class _Invocations(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    invocations: tuple[Invocation, ...]


def invocations(run: RunDirectory) -> tuple[Invocation, ...]:
    path = run.path / "run.json"
    if not path.is_file():
        return ()
    return _Invocations.model_validate_json(path.read_bytes()).invocations


def _write_invocations(run: RunDirectory, held: Sequence[Invocation]) -> None:
    written = _Invocations(invocations=tuple(held)).model_dump_json(indent=2) + "\n"
    write_atomically(run.path / "run.json", written)


def begin_invocation(
    run: RunDirectory, command: str, *, commit: str, configuration_sha256: str
) -> None:
    """Record an invocation before it works, so that one that is killed is
    known."""
    invocation = Invocation(
        command=command,
        commit=commit,
        configuration_sha256=configuration_sha256,
        started_at=datetime.now(UTC),
    )
    _write_invocations(run, [*invocations(run), invocation])


def copy_invocations_untimed(source: RunDirectory, target: RunDirectory) -> None:
    """Give ``target`` the invocations that parsed ``source``, without how long
    they parsed for: ``target``'s predictions were not parsed in that time."""
    _write_invocations(
        target,
        [
            invocation.model_copy(update={"parse_seconds": None})
            for invocation in invocations(source)
        ],
    )


def end_invocation(run: RunDirectory, parse_seconds: float) -> None:
    """Record how long the last invocation parsed for."""
    held = list(invocations(run))
    held[-1] = held[-1].model_copy(update={"parse_seconds": parse_seconds})
    _write_invocations(run, held)


class Parser(Protocol):
    """What ``drive`` uses of a ``Pipeline``."""

    async def parse(self, data: bytes) -> ParseOutcome: ...

    async def wait_until_ready(self, *, timeout: float) -> None: ...


@dataclass(frozen=True)
class Limits:
    documents_at_once: int = 8
    """So that layout detection on the client keeps the engine busy."""
    ready_timeout: float = 900
    """How long to wait for the engine before the first page: a cold start."""
    gone_timeout: float = 30
    """How long an engine that failed a page has to answer ready."""


@dataclass(frozen=True)
class Progress:
    """What one ``drive`` did."""

    parsed: int
    """The pages it parsed to a record."""
    kept: int
    """The pages that had a terminal record already."""
    remaining: int
    """The pages without a terminal record now."""
    stopped: str | None
    """Why it stopped before it had tried every page, if it did."""
    seconds: float
    """Parsing: from the first page sent to the last done or cancelled, without
    the wait for the engine; 0 if no page was sent."""


def runs_directory() -> Path:
    """Where run directories are kept: in the cache in the home directory, as
    they hold the predictions (C127)."""
    return Path.home() / ".cache" / "slm-ocr" / "runs"


def load_engine(path: Path) -> Engine:
    """The engine a run is made against, as a JSON file of the result file's
    ``engine`` describes it."""
    return Engine.model_validate_json(path.read_bytes())


class ConfigurationError(Exception):
    """A run directory that does not hold one run."""


def records_of(
    run: RunDirectory, pages: Sequence[Page], configuration_sha256: str
) -> dict[str, Record]:
    """The record of each of ``pages``, from a run directory whose every record
    is under this configuration: one result file cannot mix code, engine image
    or recogniser revision."""
    records = {record.name: record for record in run.records()}
    hashes = sorted({record.configuration_sha256 for record in records.values()})
    if hashes != [configuration_sha256]:
        raise ConfigurationError(
            f"{run.path} holds records under the configurations "
            f"{', '.join(hashes) or '(none)'}, and this run is "
            f"{configuration_sha256}: parse every page again, or start a run with "
            "a new --run-id"
        )
    missing = [page.name for page in pages if page.name not in records]
    if missing:
        raise ConfigurationError(f"{run.path} has no record of {_named(missing)}")
    return {page.name: records[page.name] for page in pages}


class MissingPredictionError(Exception):
    """A page without the prediction its record was made with."""


def _named(names: Sequence[str]) -> str:
    listed = ", ".join(names[:10])
    return f"{listed} and {len(names) - 10} more" if len(names) > 10 else listed


def check_predictions(run: RunDirectory, pages: Sequence[Page]) -> None:
    """Refuse to score unless every page has its prediction: a scorer takes a
    missing one for an empty page."""
    missing: list[str] = []
    for page in pages:
        record = run.record(page.name)
        path = run.predictions / page.prediction
        if (
            record is None
            or not path.is_file()
            or hashlib.sha256(path.read_bytes()).hexdigest() != record.prediction_sha256
        ):
            missing.append(page.name)
    if missing:
        raise MissingPredictionError(
            f"{len(missing)} pages are missing their prediction, so nothing is "
            f"scored: {_named(missing)}"
        )


def predictions_sha256(run: RunDirectory, pages: Sequence[Page]) -> str:
    """The SHA-256 of a tar of the pages' predictions that holds only their
    names and bytes, so that the same predictions give the same checksum."""
    buffer = BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for page in sorted(pages, key=lambda page: page.prediction):
            data = (run.predictions / page.prediction).read_bytes()
            entry = tarfile.TarInfo(page.prediction)
            entry.size = len(data)
            archive.addfile(entry, BytesIO(data))
    return hashlib.sha256(buffer.getvalue()).hexdigest()


def page_set_sha256(inputs: dict[str, str]) -> str:
    """The hash of a page set: of each page's name and the SHA-256 of its
    input."""
    listed = "".join(f"{name}\t{inputs[name]}\n" for name in sorted(inputs))
    return hashlib.sha256(listed.encode()).hexdigest()


_CPUINFO = Path("/proc/cpuinfo")


def _processor() -> str | None:
    if platform.system() == "Darwin":
        sysctl = which("sysctl")
        if sysctl is None:
            return None
        done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [sysctl, "-n", "machdep.cpu.brand_string"], capture_output=True, text=True
        )
        return done.stdout.strip() or None
    if not _CPUINFO.is_file():
        return None
    for line in _CPUINFO.read_text("utf-8").splitlines():
        name, _, value = line.partition(":")
        if name.strip() == "model name":
            return value.strip() or None
    return None


def client() -> Client:
    """The machine that sends the pages: its hardware and operating system, and
    never its name."""
    if platform.system() == "Darwin":
        system = f"macOS {platform.mac_ver()[0]}"
    else:
        system = f"{platform.system()} {platform.release()}"
    return Client(
        architecture=platform.machine(),
        processor=_processor(),
        operating_system=system,
    )


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def input_sha256(page: Page) -> str:
    return sha256(page.path.read_bytes())


def terminal_record(
    run: RunDirectory, page: Page, input_hash: str, configuration_sha256: str
) -> Record | None:
    """The page's record, if it counts for this input and configuration and is
    final."""
    record = counting_record(run, page, input_hash, configuration_sha256)
    return record if record is not None and record.terminal else None


def counting_record(
    run: RunDirectory, page: Page, input_hash: str, configuration_sha256: str
) -> Record | None:
    record = run.record(page.name)
    if record is None or (record.input_sha256, record.configuration_sha256) != (
        input_hash,
        configuration_sha256,
    ):
        return None
    return record


@dataclass(frozen=True)
class _Attempt:
    """One parse of a page, and what its record would say."""

    page: Page
    record: Record
    prediction: bytes


def _attempt(
    page: Page,
    input_hash: str,
    configuration_sha256: str,
    parsed: ParseOutcome,
    seconds: float,
) -> _Attempt:
    failures = parsed.report.failures
    terminal, kind, message = True, None, None
    outcome: Literal["succeeded", "cut_off", "refused", "failed"] = "succeeded"
    if parsed.outcome is not Outcome.SUCCEEDED:
        error = parsed.error
        if error is not None and error.code in _REFUSALS:
            outcome, kind, message = "refused", error.code.value, error.message
        elif failures and all(failure.cut_off for failure in failures):
            outcome, kind = "cut_off", "cut_off"
            message = failures[0].message
        else:
            terminal, outcome = False, "failed"
            message = next(
                (failure.message for failure in failures if not failure.cut_off),
                error.message if error is not None else None,
            )
    prediction = parsed.result.markdown.encode() if parsed.result else b""
    record = Record(
        name=page.name,
        input_sha256=input_hash,
        configuration_sha256=configuration_sha256,
        terminal=terminal,
        outcome=outcome,
        kind=kind,
        retried=() if terminal else ("engine",),
        exit_code=_EXIT_CODES[parsed.outcome],
        seconds=seconds,
        message=message,
        prediction_sha256=None,
        report=parsed.report.model_dump(mode="json", exclude={"configuration"}),
    )
    return _Attempt(page, record, prediction)


def _faulted(
    page: Page,
    input_hash: str,
    configuration_sha256: str,
    error: Exception,
    seconds: float,
) -> _Attempt:
    record = Record(
        name=page.name,
        input_sha256=input_hash,
        configuration_sha256=configuration_sha256,
        terminal=False,
        outcome="failed",
        kind=None,
        retried=("fault",),
        exit_code=1,
        seconds=seconds,
        # Its type only: a fault's message could quote the document.
        message=type(error).__name__,
        prediction_sha256=None,
        report=None,
    )
    return _Attempt(page, record, b"")


class _StoppedError(Exception):
    pass


@dataclass
class _Driving:
    """The state of one ``drive``."""

    parser: Parser
    run: RunDirectory
    configuration_sha256: str
    limits: Limits
    log: Callable[[str], None]
    queue: deque[tuple[Page, str]]
    held_before: frozenset[str]
    """The pages a run that stopped left unrecorded."""
    parsed: int = 0
    in_a_row: int = 0
    held: list[_Attempt] = field(default_factory=list[_Attempt])
    """The retried failures, written only if the run does not stop."""
    completed: Callable[[str, float, float], None] | None = None
    """Told each page's name and when its parse started and ended, by
    ``time.perf_counter``."""

    def write(self, attempt: _Attempt) -> None:
        """Record ``attempt``, with what earlier runs retried of its page."""
        record = attempt.record
        before = counting_record(
            self.run, attempt.page, record.input_sha256, self.configuration_sha256
        )
        retried = (*(before.retried if before else ()), *record.retried)
        update: dict[str, object] = {"retried": retried}
        if not record.terminal and len(retried) >= RUNS_OF_A_RETRIED_PAGE:
            update |= {"terminal": True, "kind": "retries_exhausted"}
        record = record.model_copy(update=update)
        prediction = None
        if record.terminal:
            # A page given up on keeps its last outcome (C118), so it predicts
            # what `slm-ocr parse` would write of it (C117): nothing if the parse
            # failed as a whole.
            prediction = attempt.prediction
            digest = hashlib.sha256(prediction).hexdigest()
            record = record.model_copy(update={"prediction_sha256": digest})
        self.run.write(attempt.page, record, prediction)
        self.parsed += 1

    async def work(self) -> None:
        while self.queue:
            page, input_hash = self.queue.popleft()
            attempt = await self._parse(page, input_hash)
            if attempt.record.terminal:
                self.in_a_row = 0
                self.write(attempt)
                continue
            self.held.append(attempt)
            # A page an earlier run retried or held is already known to fail, so
            # it says nothing new about the engine. Counted, pages the engine
            # always refuses would be side by side once the others are done, stop
            # every run, and never be given up. An engine that is gone still
            # stops the run, by the check below.
            if page.name not in self.held_before and (
                counting_record(self.run, page, input_hash, self.configuration_sha256)
                is None
            ):
                self.in_a_row += 1
            self.log(f"{page.name}: retried: {attempt.record.message}")
            if self.in_a_row >= RETRIED_IN_A_ROW:
                raise _StoppedError(
                    f"{RETRIED_IN_A_ROW} pages in a row ended in a retried failure"
                )
            try:
                await self.parser.wait_until_ready(timeout=self.limits.gone_timeout)
            except EngineError as error:
                raise _StoppedError(_GONE) from error

    def _ended(self, page: Page, started: float) -> float:
        """The seconds the parse of ``page`` took, which has just ended."""
        ended = time.perf_counter()
        if self.completed is not None:
            self.completed(page.name, started, ended)
        return ended - started

    async def _parse(self, page: Page, input_hash: str) -> _Attempt:
        data = page.path.read_bytes()
        started = time.perf_counter()
        try:
            parsed = await self.parser.parse(data)
        except Exception as error:
            self.log(f"{page.name}: the pipeline faulted:\n{traceback.format_exc()}")
            seconds = self._ended(page, started)
            return _faulted(page, input_hash, self.configuration_sha256, error, seconds)
        seconds = self._ended(page, started)
        return _attempt(page, input_hash, self.configuration_sha256, parsed, seconds)


async def drive(
    parser: Parser,
    pages: Sequence[Page],
    run: RunDirectory,
    *,
    configuration_sha256: str,
    limits: Limits,
    log: Callable[[str], None],
    completed: Callable[[str, float, float], None] | None = None,
) -> Progress:
    """Parse every page of ``pages`` without a terminal record in ``run``.

    The engine is waited for first, unless there is nothing to parse; a run that
    cannot start, or stops, says why in ``Progress.stopped``.
    """
    queue: deque[tuple[Page, str]] = deque()
    for page in pages:
        input_hash = input_sha256(page)
        if terminal_record(run, page, input_hash, configuration_sha256) is None:
            queue.append((page, input_hash))
    kept = len(pages) - len(queue)
    pending = len(queue)
    held_before = run.held(configuration_sha256)
    driving = _Driving(
        parser,
        run,
        configuration_sha256,
        limits,
        log,
        queue,
        held_before,
        completed=completed,
    )
    stopped: str | None = None
    if queue:
        try:
            await parser.wait_until_ready(timeout=limits.ready_timeout)
        except EngineError as error:
            stopped = f"the engine was not ready: {error}"
    seconds = 0.0
    if queue and stopped is None:
        started = time.perf_counter()
        try:
            # A stop cancels the pages in flight.
            async with asyncio.TaskGroup() as group:
                for _ in range(min(limits.documents_at_once, len(queue))):
                    group.create_task(driving.work())
        except* _StoppedError as errors:
            stopped = str(errors.exceptions[0])
        if stopped is None:
            # The retried failures of a run that tried every page.
            for attempt in driving.held:
                driving.write(attempt)
        else:
            run.hold(
                configuration_sha256, [attempt.page.name for attempt in driving.held]
            )
        seconds = time.perf_counter() - started
    remaining = sum(
        terminal_record(run, page, input_sha256(page), configuration_sha256) is None
        for page in pages
    )
    log(
        f"{driving.parsed} of {pending} pages recorded, {kept} kept, {remaining} remain"
    )
    return Progress(driving.parsed, kept, remaining, stopped, seconds)
