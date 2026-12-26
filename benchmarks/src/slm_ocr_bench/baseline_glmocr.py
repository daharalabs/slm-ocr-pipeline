"""The GLM-OCR SDK, the **baseline**, on OmniDocBench and olmOCR-bench (C119).

``run`` gives the SDK's own batch command the pages still to do, in chunks,
through a staging directory, waiting for the engine before each chunk. The
command says that a region was not recognised only in its log, and writes the
page's Markdown without it, so a page is done only when the log shows no failed
request for it, its raw JSON holds no unrecognised region and it has output.
Another page is put back for a later chunk; after three tries it is kept as a
failure. An interruption counts as no try: the engine gone, the SDK not run, or
the SDK stopped before the page was written. A page's prediction is the SDK's
Markdown, flattened to the names the scorer expects, that of its last try for a
page given up on, and empty only where the SDK wrote none; the raw JSON behind it
is kept in the run directory. The dataset, scoring and the result file are those
of the benchmark's own runner (``omnidocbench``, ``olmocrbench``). The SDK
renders olmOCR-bench's PDFs itself, at the 200 DPI it ships with (C117).

``diagnose`` runs the SDK's result formatter over a run's raw JSON again with
formula-number merging off (owner question 8), in a run directory of its own,
and scores that as a diagnostic. It is OmniDocBench's only: it is there for the
gap to that benchmark's published figure (C120).

The SDK takes where the engine is from the ``SLM_OCR_ENGINE_URL``,
``SLM_OCR_MODEL`` and ``SLM_OCR_ENGINE_HEADERS`` variables, as the pipeline
does; no other ``SLM_OCR_*`` setting applies to it, and no variable of the
caller's reaches it.
"""

import asyncio
import hashlib
import json
import re
import shutil
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Literal, cast

from pydantic import JsonValue

from slm_ocr.engine import EngineClient, EngineError
from slm_ocr.pipeline import models, settings
from slm_ocr_bench import (
    glmocr_sdk,
    olmocrbench,
    olmocrbench_scorer,
    omnidocbench,
    pages,
    runs,
)
from slm_ocr_bench.omnidocbench_scorer import Scorer
from slm_ocr_bench.results import (
    BaselineSystem,
    Engine,
    Secrets,
    Writer,
)

NAME = "glmocr"
CHUNK = 50

# A page the SDK stopped before, in this many chunks that finished no page,
# counts a try the next time.
_UNCOUNTED_STOPS = 3

_DIAGNOSTIC = (
    "formula-number merging off: the SDK's result formatter, run again over the "
    "raw JSON of run {run_id}"
)
_DIAGNOSTIC_SUFFIX = "-unmerged"
# The variables of ``slm-ocr parse`` that say where the engine is; the SDK has
# settings of its own for everything else.
_ENGINE_VARIABLES = frozenset(
    {
        "SLM_OCR_ENGINE_URL",
        "SLM_OCR_MODEL",
        settings.HEADERS_VARIABLE,
        "SLM_OCR_WAIT_READY",
    }
)
_GONE = "the engine stopped answering ready"
# The variables of ``slm-ocr parse`` that say how a PDF is rendered. The SDK
# does not read them, but olmOCR-bench is refused as the pipeline's run is if
# one asks for anything but its resolution.
_RENDERING_VARIABLES = frozenset({"SLM_OCR_DPI", "SLM_OCR_MAX_LONG_SIDE"})

# The SDK's own lines. A progress bar can stand before one, on the same line.
_FAILED = re.compile(r"Recognition failed for page (\d+)")
_LAYOUT_FAILED = re.compile(r"Layout detection failed for pages \[([\d, ]*)\]")
_SKIPPED = re.compile(r"Skipping source \(unit (\d+)\)")
# A PDF's page it could not load or render is left out with no line of the
# source: its line names the file. Of a PDF of one page, which olmOCR-bench's
# are, page 0 is the page.
_NOT_RENDERED = re.compile(r"Skipping page 0 of '[^\r\n]*?[/\\](\d+)\.pdf'")
_NOT_SAVED = re.compile(r"Failed: (\d+)\.(?:jpg|png|pdf):")
# The command's progress bar, which it draws once the SDK has started.
_STARTED = "Parsing:"

_Kind = Literal["failed_request", "no_output"]


@dataclass(frozen=True, kw_only=True)
class Arguments:
    """What the command line says of a baseline run."""

    engine: Path
    command: str
    benchmark: str = omnidocbench.OmniDocBench.command
    """The command that runs the benchmark, as ``--benchmark`` names it."""
    dataset: Path | None = None
    run_id: str | None = None
    page_names: tuple[str, ...] = ()
    categories: tuple[str, ...] = ()
    """olmOCR-bench's categories to run; empty for all."""
    limit: int | None = None
    chunk_size: int = CHUNK
    wait_ready: float | None = None
    gone_timeout: float = 30
    cdm: bool = True
    workers: int | None = None
    results: Path | None = None
    runs: Path | None = None
    reparse: bool = False


@dataclass(frozen=True)
class EngineAddress:
    """Where the engine is, which the SDK is configured with and the harness asks
    whether it is ready."""

    base_url: str
    model: str
    headers: Mapping[str, str]
    wait_ready: float | None

    def wait_until_ready(self, timeout: float) -> None:
        async def waited() -> None:
            async with EngineClient(
                self.base_url, self.model, headers=self.headers
            ) as client:
                await client.wait_until_ready(timeout=timeout)

        asyncio.run(waited())


def engine_settings(environ: Mapping[str, str]) -> EngineAddress:
    try:
        options = settings.read_options(
            environ,
            # The settings of a parse need a profile; the SDK reads GLM-OCR alone.
            flags={"--profile": "glm-ocr"},
            ignored=set(settings.VARIABLES) - _ENGINE_VARIABLES,
        )
    except settings.SettingsError as error:
        raise runs.RunError(str(error)) from error
    engine = options.config.engine
    return EngineAddress(
        engine.base_url,
        engine.model,
        {name: value.get_secret_value() for name, value in engine.headers.items()},
        options.wait_ready,
    )


def _check_rendering_settings(environ: Mapping[str, str]) -> None:
    read = _ENGINE_VARIABLES | _RENDERING_VARIABLES
    try:
        options = settings.read_options(
            {name: value for name, value in environ.items() if name in read},
            flags={"--profile": "glm-ocr"},
        )
    except settings.SettingsError as error:
        raise runs.RunError(str(error)) from error
    olmocrbench.check_200_dpi(options.config)


@dataclass(frozen=True)
class _Read:
    """What one chunk's log says, by the index of the page in the chunk."""

    failed_requests: Counter[int]
    failed_layout: frozenset[int]
    not_loaded: frozenset[int]
    not_saved: frozenset[int]


def _read_log(log: str, size: int) -> _Read:
    not_loaded = frozenset(
        int(found) for found in (*_SKIPPED.findall(log), *_NOT_RENDERED.findall(log))
    )
    # The SDK numbers the pages it loaded, leaving out those it could not.
    loaded = [index for index in range(size) if index not in not_loaded]

    def at(page: str) -> int:
        return loaded[int(page)]

    return _Read(
        Counter(at(page) for page in _FAILED.findall(log)),
        frozenset(
            at(page)
            for listed in _LAYOUT_FAILED.findall(log)
            for page in re.findall(r"\d+", listed)
        ),
        not_loaded,
        frozenset(int(found) for found in _NOT_SAVED.findall(log)),
    )


def _unrecognised(raw: Path, skip_labels: frozenset[str]) -> bool:
    """Whether the raw JSON holds a region that was to be recognised and has no
    content, which the SDK writes for a request that failed."""
    written = cast("list[list[dict[str, JsonValue]]]", json.loads(raw.read_bytes()))
    return any(
        region["content"] is None and region["label"] not in skip_labels
        for page in written
        for region in page
    )


@dataclass(frozen=True)
class Judged:
    kind: _Kind | None
    """Why the page is not done, if it is not."""

    failed_requests: int
    markdown: bytes | None
    """What the SDK wrote of the page, done or not."""

    raw: Path | None
    """The raw JSON that Markdown was made of."""

    unwritten: bool = False
    """Whether the SDK wrote nothing of the page, and no line of its log says
    why."""


def _judge(
    index: int, output: Path, read: _Read, skip_labels: frozenset[str]
) -> Judged:
    """Whether page ``index`` of a chunk is done, from what the SDK wrote of it."""
    stem = f"{index:04d}"
    markdown = output / stem / f"{stem}.md"
    raw = output / stem / f"{stem}_model.json"
    written = markdown.read_bytes() if markdown.is_file() else None
    kept = raw if written is not None and raw.is_file() else None
    failed = read.failed_requests[index]
    if (
        failed
        or index in read.failed_layout
        or (raw.is_file() and _unrecognised(raw, skip_labels))
    ):
        return Judged("failed_request", failed, written, kept)
    if index in read.not_loaded or index in read.not_saved:
        return Judged("no_output", 0, written, kept)
    if kept is None:
        unwritten = not (output / stem).exists()
        return Judged("no_output", 0, written, kept, unwritten)
    return Judged(None, 0, written, kept)


@dataclass(frozen=True)
class Chunk:
    """One run of the SDK's batch command over staged pages."""

    number: int
    done: glmocr_sdk.Completed
    judged: list[Judged]
    """In the order of the pages."""
    failed_requests: int
    output: Path
    """Under which the SDK wrote page ``n`` of the chunk to ``output_of(n)``."""
    log_path: Path
    started: float
    """When the command started, by ``time.perf_counter``."""
    seconds: float
    """How long the command ran."""


def output_of(output: Path, index: int) -> Path:
    """Where the SDK wrote page ``index`` of a chunk."""
    return output / f"{index:04d}"


def parse_chunk(
    sdk: glmocr_sdk.Sdk,
    chunk: Sequence[pages.Page],
    writer: Writer,
    skip_labels: frozenset[str],
    count_failed: Callable[[int], None] = lambda failed: None,
) -> Chunk:
    """Stage the pages of ``chunk``, run the SDK's command over them, keep its
    log and judge each page. ``count_failed`` is given the chunk's failed
    requests before any page is judged, so that they are kept though one cannot
    be."""
    staging = sdk.directory / "staging"
    output = sdk.directory / "output"
    for directory in (staging, output):
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True)
    for index, page in enumerate(chunk):
        # A name of the harness's own: it keeps the pages in the order of the
        # chunk, in which the log numbers them.
        shutil.copyfile(page.path, staging / f"{index:04d}{page.path.suffix}")
    number = len(list((sdk.directory / "logs").glob("*.log"))) + 1
    log_path = sdk.directory / "logs" / f"chunk-{number:04d}.log"
    started = time.perf_counter()
    done = sdk.parse(staging, output)
    seconds = time.perf_counter() - started
    said = done.stdout + done.stderr
    writer.write_log(said, log_path)

    read = _read_log(said, len(chunk))
    count_failed(read.failed_requests.total())
    judged = [_judge(index, output, read, skip_labels) for index in range(len(chunk))]
    return Chunk(
        number,
        done,
        judged,
        read.failed_requests.total(),
        output,
        log_path,
        started,
        seconds,
    )


def page_record(
    page: pages.Page,
    input_hash: str,
    configuration_sha256: str,
    judged: Judged,
    before: pages.Record | None,
) -> pages.Record:
    tried = () if judged.kind is None else (judged.kind,)
    retried = (*(before.retried if before else ()), *tried)
    done = judged.kind is None
    given_up = not done and len(retried) >= pages.RUNS_OF_A_RETRIED_PAGE
    message = (
        f"{judged.failed_requests} recognition requests failed"
        if judged.failed_requests
        else None
    )
    return pages.Record(
        name=page.name,
        input_sha256=input_hash,
        configuration_sha256=configuration_sha256,
        terminal=done or given_up,
        outcome="succeeded" if done else "failed",
        kind="retries_exhausted" if given_up else None,
        retried=retried,
        exit_code=0 if done else 1,
        seconds=None,
        message=message,
        prediction_sha256=None,
        report=None,
    )


@dataclass
class _Driving:
    """The state of the chunks of one run."""

    sdk: glmocr_sdk.Sdk
    skip_labels: frozenset[str]
    engine: EngineAddress
    run: pages.RunDirectory
    configuration_sha256: str
    chunk_size: int
    ready_timeout: float
    gone_timeout: float
    writer: Writer
    log: Callable[[str], None]
    seconds: float = 0.0
    """The time the SDK's command ran."""
    pending: list[tuple[pages.Page, str]] = field(
        default_factory=list[tuple[pages.Page, str]]
    )
    held_before: frozenset[str] = frozenset[str]()
    """The pages of a chunk that stopped an earlier run."""
    stopped_before: Counter[str] = field(default_factory=Counter[str])
    """The chunks that finished no page and that the SDK stopped before each
    page of, by its name."""

    def drive(self, selected: Sequence[pages.Page]) -> str | None:
        """Run the SDK until every page of ``selected`` has a final record, and
        return why it stopped before that, if it did."""
        for page in selected:
            input_hash = pages.input_sha256(page)
            record = pages.terminal_record(
                self.run, page, input_hash, self.configuration_sha256
            )
            if record is None:
                self.pending.append((page, input_hash))
        kept = len(selected) - len(self.pending)
        self.log(f"{len(self.pending)} pages to parse, {kept} kept")
        # Last, so that an engine that reads nothing is found out on other pages
        # before these are given their tries.
        self.held_before = self.run.held(self.configuration_sha256)
        self.pending.sort(key=lambda entry: entry[0].name in self.held_before)
        while self.pending:
            try:
                self.engine.wait_until_ready(self.ready_timeout)
            except EngineError as error:
                return f"the engine was not ready: {error}"
            # A page the SDK stopped before goes alone, so that one that stops it
            # every time is told from those beside it.
            alone = self.stopped_before[self.pending[0][0].name]
            size = 1 if alone else self.chunk_size
            chunk = self.pending[:size]
            del self.pending[:size]
            if stopped := self._chunk(chunk):
                return stopped
        return None

    def _chunk(self, chunk: Sequence[tuple[pages.Page, str]]) -> str | None:
        ran = parse_chunk(
            self.sdk,
            [page for page, _ in chunk],
            self.writer,
            self.skip_labels,
            partial(self.run.count_failed_requests, self.configuration_sha256),
        )
        self.seconds += ran.seconds
        done, judged = ran.done, ran.judged
        output, log_path, number = ran.output, ran.log_path, ran.number
        finished = 0
        unfinished: list[tuple[pages.Page, str, Judged]] = []
        for (page, input_hash), found in zip(chunk, judged, strict=True):
            if found.kind is None:
                self._write(page, input_hash, found)
                finished += 1
            else:
                unfinished.append((page, input_hash, found))
        self.log(
            f"chunk {number}: {finished} of {len(chunk)} pages done, "
            f"{ran.failed_requests} failed requests"
        )
        if not unfinished:
            return None
        return self._put_back(unfinished, finished, done, output, log_path)

    def _put_back(
        self,
        unfinished: Sequence[tuple[pages.Page, str, Judged]],
        finished: int,
        done: glmocr_sdk.Completed,
        output: Path,
        log_path: Path,
    ) -> str | None:
        """Record a try of each page that is not done and give it a later chunk,
        unless what stopped it is not the page's: then say what stopped the run,
        or give a page the SDK stopped before a later chunk and no try."""
        code = done.returncode
        started = _STARTED in done.stdout + done.stderr
        if code != 0 and not started and not any(output.rglob("*.json")):
            return f"the SDK did not run: it exited {code}; its log is {log_path}"
        try:
            self.engine.wait_until_ready(self.gone_timeout)
        except EngineError:
            return _GONE
        # As the pipeline's runner does, but of pages of one chunk: a page an
        # earlier run retried or held is already known to fail, so it says
        # nothing new about the engine.
        fresh = sum(
            page.name not in self.held_before
            and pages.counting_record(
                self.run, page, input_hash, self.configuration_sha256
            )
            is None
            for page, input_hash, _ in unfinished
        )
        if not finished and fresh >= pages.RETRIED_IN_A_ROW:
            # Held, so that pages that always fail cannot stop every run.
            self.run.hold(
                self.configuration_sha256, [page.name for page, _, _ in unfinished]
            )
            return f"no page of a chunk was done; its log is {log_path}"
        for page, input_hash, found in unfinished:
            # The SDK can stop part way, as its health watchdog does at one
            # failed connection. A chunk that finished a page leaves fewer to
            # parse, so the run ends; one that did not is counted.
            if (
                code != 0
                and found.unwritten
                and (finished or self.stopped_before[page.name] < _UNCOUNTED_STOPS)
            ):
                if not finished:
                    self.stopped_before[page.name] += 1
                self.pending.append((page, input_hash))
            elif not self._write(page, input_hash, found).terminal:
                self.pending.append((page, input_hash))
        return None

    def _write(self, page: pages.Page, input_hash: str, judged: Judged) -> pages.Record:
        before = pages.counting_record(
            self.run, page, input_hash, self.configuration_sha256
        )
        record = page_record(
            page, input_hash, self.configuration_sha256, judged, before
        )
        prediction = None
        if record.terminal:
            # A page given up on predicts what the SDK wrote of it on its last
            # try, as the pipeline's does (C117): each system is scored on what
            # it writes. Its record says that it failed.
            prediction = judged.markdown or b""
            record = record.model_copy(
                update={"prediction_sha256": hashlib.sha256(prediction).hexdigest()}
            )
            self._keep_raw(page, judged.raw)
        self.run.write(page, record, prediction)
        return record

    def _keep_raw(self, page: pages.Page, raw: Path | None) -> None:
        """Keep the raw JSON of the page's prediction, and of no earlier one."""
        kept = self.run.path / "raw" / Path(page.prediction).with_suffix(".json")
        if raw is None:
            kept.unlink(missing_ok=True)
        else:
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(raw, kept)


def baseline_configuration_hash(
    configuration: glmocr_sdk.Configuration, engine: Engine, commit: str
) -> str:
    """The hash under which a page's record counts, as the pipeline's: the code,
    the engine and everything that changes what is computed."""
    covered = {
        "commit": commit,
        "engine_image_digest": engine.image_digest,
        "recogniser": engine.recogniser.model_dump(mode="json")
        if engine.recogniser
        else None,
        "layout_model_revision": glmocr_sdk.LAYOUT.revision,
        "system": [NAME, glmocr_sdk.VERSION],
        "configuration": configuration.recorded,
    }
    canonical = json.dumps(covered, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _check_options(arguments: Arguments) -> None:
    """Refuse an option of the benchmark that is not run."""
    if arguments.benchmark == olmocrbench.COMMAND:
        if not arguments.cdm or arguments.workers is not None:
            raise runs.RunError("--no-cdm and --workers are OmniDocBench's")
    elif arguments.categories:
        raise runs.RunError("--category is olmOCR-bench's")


def _made(
    arguments: Arguments,
    where: EngineAddress,
    *,
    environ: Mapping[str, str],
    repository: Path,
    execute: glmocr_sdk.Execute,
    open_benchmark: Callable[[], runs.AccuracyBenchmark],
    weights: Callable[[], Path],
    log: Callable[[str], None],
) -> int:
    hidden = Secrets(where.base_url, where.headers)
    _check_options(arguments)
    if arguments.benchmark == olmocrbench.COMMAND:
        _check_rendering_settings(environ)
    engine = runs.engine_of(arguments.engine, where.model)
    benchmark = open_benchmark()
    selected = benchmark.select(
        arguments.page_names, arguments.limit, arguments.categories
    )
    commit = pages.clean_commit(repository)
    run = runs.run_directory(arguments.run_id, arguments.runs, repository)
    # Its records count under the run's own configuration, so they would be kept
    # and written as the baseline's.
    if runs.holds_a_diagnostic(run):
        raise runs.RunError(
            f"{run.path} holds a diagnostic, not a run of the baseline: give "
            "another --run-id"
        )
    results = runs.results_directory(
        arguments.results, engine, benchmark, repository, run
    )
    runs.check_same_dataset(run, benchmark.described)
    benchmark.check_scorer(run, selected)
    weights_directory = weights()
    sdk = glmocr_sdk.Sdk(repository, environ, run.path / "sdk", execute)
    sdk.check()
    configuration = sdk.configure(
        glmocr_sdk.changes(
            base_url=where.base_url,
            headers=where.headers,
            model=engine.served_name,
            weights=weights_directory,
        )
    )
    if (
        arguments.benchmark == olmocrbench.COMMAND
        and configuration.pdf_dpi != olmocrbench.DPI
    ):
        raise runs.RunError(
            f"the SDK renders PDFs at {configuration.pdf_dpi} DPI, not at "
            f"{olmocrbench.DPI} (C117), so it is not run"
        )
    configuration_sha256 = baseline_configuration_hash(configuration, engine, commit)
    runs.check_other_configurations(
        run, selected.pages, configuration_sha256, commit, arguments.reparse, log
    )
    log(f"run {run.path.name}, in {run.path}; --run-id {run.path.name} resumes it")

    parsed = runs.Parsed(
        dataset=benchmark.described,
        system=BaselineSystem(
            kind="baseline",
            name=NAME,
            version=glmocr_sdk.VERSION,
            layout_model_revision=glmocr_sdk.LAYOUT.revision,
            configuration=configuration.recorded,
        ),
        configuration_sha256=configuration_sha256,
        engine=engine,
        client=pages.client(),
        pages=tuple(page.name for page in selected.pages),
        categories=selected.categories,
    )
    runs.keep_parsed(run, parsed, hidden)
    pages.begin_invocation(
        run,
        hidden.redact(arguments.command),
        commit=commit,
        configuration_sha256=configuration_sha256,
    )
    driving = _Driving(
        sdk=sdk,
        skip_labels=configuration.skip_labels,
        engine=where,
        run=run,
        configuration_sha256=configuration_sha256,
        chunk_size=arguments.chunk_size,
        ready_timeout=arguments.wait_ready or where.wait_ready or runs.READY_TIMEOUT,
        gone_timeout=arguments.gone_timeout,
        writer=Writer(hidden),
        log=log,
    )
    stopped = driving.drive(selected.pages)
    pages.end_invocation(run, driving.seconds)
    if stopped:
        remaining = sum(
            pages.terminal_record(
                run, page, pages.input_sha256(page), configuration_sha256
            )
            is None
            for page in selected.pages
        )
        log(
            f"stopped: {stopped}. {remaining} pages remain; run again with "
            f"--run-id {run.path.name} to parse them"
        )
        return 1

    return runs.score_and_write(
        run=run,
        benchmark=benchmark,
        selected=selected,
        parsed=parsed,
        harness_commit=commit,
        commands=[i.command for i in pages.invocations(run)],
        results=results,
        hidden=hidden,
        log=log,
    )


def _reported(work: Callable[[], int], say: Callable[[str], None]) -> int:
    def refusing() -> int:
        try:
            return work()
        except glmocr_sdk.SdkError as error:
            raise runs.RunError(str(error)) from error

    return runs.reported(refusing, say)


def run(
    arguments: Arguments,
    *,
    environ: Mapping[str, str],
    repository: Path,
    say: Callable[[str], None],
    execute: glmocr_sdk.Execute = glmocr_sdk.execute,
    scorer: Callable[[pages.RunDirectory], Scorer] | None = None,
    olmocr_scorer: Callable[[pages.RunDirectory], olmocrbench_scorer.Scorer]
    | None = None,
    weights: Callable[[], Path] | None = None,
) -> int:
    """Make or resume the baseline run ``arguments`` describe, and return its
    exit code: 0 once its result file is written, 1 otherwise. ``scorer``
    stands in for OmniDocBench's scorer, ``olmocr_scorer`` for
    olmOCR-bench's."""

    def open_benchmark() -> runs.AccuracyBenchmark:
        if arguments.benchmark == olmocrbench.COMMAND:
            return olmocrbench.OlmOcrBench(
                arguments.dataset,
                olmocr_scorer or olmocrbench.default_scorer(repository, environ),
            )
        return omnidocbench.OmniDocBench(
            arguments.dataset,
            scorer or omnidocbench.default_scorer(arguments.cdm, repository, environ),
            arguments.workers,
        )

    def checked_weights() -> Path:
        configured = environ.get(models.MODELS_DIR_VARIABLE)
        return glmocr_sdk.check_layout(Path(configured) if configured else None)

    try:
        where = engine_settings(environ)
    except runs.RunError as error:
        say(f"error: {error}")
        return 1

    # A message of the SDK, the engine or a library can quote where the engine is
    # and what is sent to it.
    hidden = Secrets(where.base_url, where.headers)

    def log(line: str) -> None:
        say(hidden.redact(line))

    return _reported(
        lambda: _made(
            arguments,
            where,
            environ=environ,
            repository=repository,
            execute=execute,
            open_benchmark=open_benchmark,
            weights=weights or checked_weights,
            log=log,
        ),
        log,
    )


def _reformatted(
    sdk: glmocr_sdk.Sdk,
    result_formatter: Mapping[str, JsonValue],
    finished: runs.Finished,
    output: Path,
) -> dict[str, bytes]:
    """The prediction of each page from its raw JSON: empty for a page the SDK
    wrote nothing of, which has none."""
    shutil.rmtree(output, ignore_errors=True)
    sdk.reformat(result_formatter, finished.run.path / "raw", output)
    predictions: dict[str, bytes] = {}
    for page in finished.selected.pages:
        written = output / page.prediction
        predictions[page.name] = written.read_bytes() if written.is_file() else b""
    return predictions


def _diagnosed(
    arguments: omnidocbench.ScoreArguments,
    *,
    environ: Mapping[str, str],
    repository: Path,
    execute: glmocr_sdk.Execute,
    scorer: Callable[[pages.RunDirectory], Scorer] | None,
    say: Callable[[str], None],
) -> int:
    if (
        runs.benchmark_of(arguments.run_id, arguments.runs, repository)
        == olmocrbench.NAME
    ):
        # It is there for the gap to OmniDocBench's published figure (C120).
        raise runs.RunError(
            "the diagnostic is of an OmniDocBench run; no olmOCR-bench run has one"
        )
    scoring = scorer or omnidocbench.default_scorer(arguments.cdm, repository, environ)
    finished = runs.finished_run(
        arguments.run_id,
        arguments.runs,
        lambda: omnidocbench.OmniDocBench(
            arguments.dataset, scoring, arguments.workers
        ),
        repository,
    )
    system = finished.parsed.system
    if system.kind != "baseline" or finished.parsed.diagnostic is not None:
        raise runs.RunError(
            f"{finished.run.path} is not a run of the SDK baseline, whose raw JSON "
            "alone can be formatted again"
        )
    effective = cast("dict[str, dict[str, JsonValue]]", system.configuration)[
        "effective"
    ]
    pipeline = cast("dict[str, dict[str, JsonValue]]", effective["pipeline"])
    merging = pipeline["result_formatter"]
    unmerging = {**merging, "enable_merge_formula_numbers": False}

    target = runs.run_directory(
        f"{arguments.run_id}{_DIAGNOSTIC_SUFFIX}", arguments.runs, repository
    )
    if target.path.exists() and not runs.holds_a_diagnostic(target):
        raise runs.RunError(
            f"{target.path} is not a diagnostic, so it is not removed: move it to "
            "make the diagnostic"
        )
    sdk = glmocr_sdk.Sdk(repository, environ, finished.run.path / "sdk", execute)
    work = finished.run.path / "diagnostic"
    # Formatted as the run was, the raw JSON has to give the run's predictions:
    # only then is what differs below the merging.
    again = _reformatted(sdk, merging, finished, work / "merged")
    if differing := [
        page.name
        for page in finished.selected.pages
        if again[page.name] != (finished.run.predictions / page.prediction).read_bytes()
    ]:
        raise runs.RunError(
            f"formatting the raw JSON of {finished.run.path} again does not give the "
            f"predictions of the run, such as that of {differing[0]}, so no "
            "diagnostic is made"
        )
    unmerged = _reformatted(sdk, unmerging, finished, work / "unmerged")

    configuration_sha256 = finished.parsed.configuration_sha256
    formatted = {**pipeline, "result_formatter": unmerging}
    parsed = finished.parsed.model_copy(
        update={
            "system": system.model_copy(
                update={
                    "configuration": {
                        **system.configuration,
                        "effective": {**effective, "pipeline": formatted},
                    }
                }
            ),
            "diagnostic": _DIAGNOSTIC.format(run_id=arguments.run_id),
        }
    )
    shutil.rmtree(target.path, ignore_errors=True)
    # First, so that one that is interrupted is still known for a diagnostic.
    runs.keep_parsed(target, parsed, Secrets())
    for page in finished.selected.pages:
        prediction = unmerged[page.name]
        record = finished.records[page.name].model_copy(
            update={"prediction_sha256": hashlib.sha256(prediction).hexdigest()}
        )
        target.write(page, record, prediction)
    target.count_failed_requests(
        configuration_sha256,
        finished.run.failed_requests(configuration_sha256),
    )
    # Without their times: how long the SDK parsed says nothing of this.
    pages.copy_invocations_untimed(finished.run, target)
    return omnidocbench.score(
        replace(arguments, run_id=target.path.name),
        environ=environ,
        repository=repository,
        say=say,
        scorer=scorer,
    )


def diagnose(
    arguments: omnidocbench.ScoreArguments,
    *,
    environ: Mapping[str, str],
    repository: Path,
    say: Callable[[str], None],
    execute: glmocr_sdk.Execute = glmocr_sdk.execute,
    scorer: Callable[[pages.RunDirectory], Scorer] | None = None,
) -> int:
    """Format a finished baseline run's raw JSON again with formula-number
    merging off, score it and write its result file, labelled as a diagnostic;
    return the exit code."""
    return _reported(
        lambda: _diagnosed(
            arguments,
            environ=environ,
            repository=repository,
            execute=execute,
            scorer=scorer,
            say=say,
        ),
        say,
    )
