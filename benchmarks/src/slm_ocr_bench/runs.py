"""What an accuracy **run** of this project's **pipeline** does, whatever the
benchmark (C114-C118).

``make`` parses the benchmark's pages with the pipeline, resumably (``pages``),
checks that every page has its prediction, has the official scorer score them
and writes the result file. ``score_again`` scores the predictions of a run
directory again, parsing nothing: what parsed them is read from the run
directory, so that a change of the scoring code costs no engine time.

A benchmark says what is its own: its dataset, which pages a run takes, how its
scorer is run and what it reports.
"""

import asyncio
import os
import re
import secrets
import shutil
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any, Protocol, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from slm_ocr.pipeline import models
from slm_ocr.pipeline.config import PipelineConfig, Shape
from slm_ocr.pipeline.documents import MAX_DOCUMENT_BYTES
from slm_ocr.pipeline.parsing import Pipeline
from slm_ocr.pipeline.report import described
from slm_ocr.pipeline.settings import SettingsError, read_options
from slm_ocr_bench import datasets, pages
from slm_ocr_bench.results import (
    BaselineSystem,
    Benchmark,
    Client,
    Dataset,
    Elapsed,
    Engine,
    Failures,
    FormulaRenders,
    LargePage,
    PageRecord,
    PageSet,
    PipelineSystem,
    ResultFile,
    Scores,
    SecretFoundError,
    Secrets,
    Writer,
    configuration_hash,
    without_secret_keys,
    write_atomically,
)
from slm_ocr_bench.results import Run as RunInfo
from slm_ocr_bench.results import Scorer as ScorerInfo
from slm_ocr_bench.scorer_environment import ScoringError

# The system that is this project's pipeline.
SYSTEM = "slm-ocr"

# What a result file takes as a run's identifier.
_RUN_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# How long to wait for the engine before the first page: a cold start (C118).
READY_TIMEOUT = 900.0


class RunError(Exception):
    """A run that cannot be made, or not finished."""


@dataclass(frozen=True, kw_only=True)
class Arguments:
    """What the command line says of a run, whatever the benchmark."""

    engine: Path
    command: str
    """The command line, as the result file records it."""
    dataset: Path | None = None
    """``None`` for the pinned dataset, where ``fetch`` puts it."""
    run_id: str | None = None
    page_names: tuple[str, ...] = ()
    limit: int | None = None
    documents_at_once: int = 8
    wait_ready: float | None = None
    gone_timeout: float = 30
    """How long an engine that failed a page has to answer ready."""
    results: Path | None = None
    runs: Path | None = None
    reparse: bool = False
    """Parse again the pages whose records were made under another
    configuration."""


@dataclass(frozen=True, kw_only=True)
class ScoreArguments:
    """What the command line says of scoring a run again."""

    run_id: str
    command: str
    dataset: Path | None = None
    results: Path | None = None
    runs: Path | None = None


class DescribedDataset(BaseModel):
    """What a dataset is: the pinned one, or one that describes itself in its
    ``dataset.json``, as the fixtures do."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    version: str | None = None
    repository: str
    revision: str


class Parsed(BaseModel):
    """What parsed a run's pages under one configuration: what a result file
    says of that, so that the predictions can be scored again without parsing.
    The run directory keeps one for each configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset: DescribedDataset
    system: Annotated[PipelineSystem | BaselineSystem, Field(discriminator="kind")]
    configuration_sha256: str
    """The hash under which the run's records count."""
    engine: Engine
    client: Client
    pages: tuple[str, ...]
    """Every page an invocation was asked to parse."""
    categories: tuple[str, ...] = ()
    """The categories the invocations were limited to; empty for all, or for a
    benchmark without them."""
    diagnostic: str | None = None
    """What was changed, if the predictions are not the run's own."""


@dataclass(frozen=True)
class Selected:
    """The pages a run takes."""

    pages: list[pages.Page]
    subset: bool
    """Whether these are fewer than the benchmark's pages."""
    categories: tuple[str, ...] = ()
    """The categories the run is limited to; empty for all."""


@dataclass(frozen=True, kw_only=True)
class Figures:
    """What a benchmark's official scorer gave."""

    scorer: ScorerInfo
    scores: Scores
    page_metrics: Mapping[str, Mapping[str, float]]
    formula_renders: FormulaRenders | None = None
    scorer_fallbacks: Mapping[str, int] | None = None
    not_a_result: str | None = None
    """Why the run is not to be committed, if it is not: its result file then
    stays in the run directory, and the run fails."""
    notes: tuple[str, ...] = ()
    """What to say once the result file is written."""


class Benchmarked(Protocol):
    """A benchmark's dataset, open."""

    @property
    def described(self) -> DescribedDataset: ...

    @property
    def pinned(self) -> bool:
        """Whether the dataset is the pinned one, checked against its
        manifest."""
        ...


class AccuracyBenchmark(Protocol):
    """A benchmark whose dataset is open."""

    @property
    def name(self) -> str:
        """As a result file names it."""
        ...

    @property
    def command(self) -> str:
        """The subcommand that runs it."""
        ...

    @property
    def described(self) -> DescribedDataset: ...

    @property
    def directory(self) -> Path: ...

    @property
    def pinned(self) -> bool:
        """Whether the dataset is the pinned one, checked against its
        manifest."""
        ...

    def select(
        self,
        page_names: Sequence[str],
        limit: int | None,
        categories: Sequence[str],
    ) -> Selected: ...

    def check_scorer(self, run: pages.RunDirectory, selected: Selected) -> None:
        """Raise ``ScoringError`` if the scorer cannot run here, before anything
        is parsed."""
        ...

    def score(self, run: pages.RunDirectory, selected: Selected, work: Path) -> Figures:
        """Score the run's predictions of ``selected``, in ``work``."""
        ...


def reported(work: Callable[[], int], say: Callable[[str], None]) -> int:
    """The exit code of ``work``, or 1 with its refusal said."""
    try:
        return work()
    except (
        RunError,
        ScoringError,
        SecretFoundError,
        pages.ConfigurationError,
        pages.MissingPredictionError,
        pages.UncommittedChangesError,
        datasets.ManifestError,
        models.ModelError,
    ) as error:
        say(f"error: {error}")
        return 1


def check_pinned(
    manifest: datasets.Manifest, path: str, data: bytes, benchmark: str
) -> None:
    """Refuse ``data`` unless it is the file at ``path`` of the pinned dataset
    of ``benchmark``."""
    listed = {file.path: file for file in manifest.files}.get(path)
    if listed is None or (len(data), pages.sha256(data)) != (
        listed.size,
        listed.sha256,
    ):
        raise RunError(
            f"{path} is not the file of the pinned dataset: `just bench-fetch "
            f"{benchmark}` fetches it again"
        )


def described_by(directory: Path, name: str) -> DescribedDataset:
    """What the ``dataset.json`` of a dataset other than the pinned one says it
    is, which has to be ``name``."""
    try:
        held = DescribedDataset.model_validate_json(
            (directory / "dataset.json").read_bytes()
        )
    except (OSError, ValidationError) as error:
        raise RunError(
            f"{directory} is not the pinned dataset, and its dataset.json does "
            f"not say what it is: {error}"
        ) from error
    if held.name != name:
        raise RunError(f"{directory} holds {held.name}, not {name}")
    return held


def pipeline_configuration(
    environ: Mapping[str, str],
) -> tuple[PipelineConfig, float | None]:
    """The pipeline's configuration as ``slm-ocr parse`` reads it, except that a
    document may be larger than the contract's limit (C117), and how long to
    wait for the engine."""
    try:
        options = read_options(environ)
    except SettingsError as error:
        raise RunError(str(error)) from error
    documents = options.config.documents.model_copy(
        update={"max_document_bytes": pages.BENCHMARK_DOCUMENT_BYTES}
    )
    return options.config.model_copy(update={"documents": documents}), (
        options.wait_ready
    )


def engine_of(path: Path, model: str) -> Engine:
    """The engine ``path`` describes, which has to serve ``model``."""
    try:
        engine = pages.load_engine(path)
    except (OSError, ValidationError) as error:
        raise RunError(f"{path} does not describe an engine: {error}") from error
    if engine.served_name != model:
        raise RunError(
            f"{path} serves {engine.served_name!r}, and the run asks for {model!r}"
        )
    return engine


def results_directory(
    results: Path | None,
    engine: Engine,
    benchmark: Benchmarked,
    repository: Path,
    run: pages.RunDirectory,
) -> Path:
    """Under the repository only for a run against a real engine over the pinned
    dataset (D15, C112)."""
    real = engine.kind == "modal" and benchmark.pinned
    directory = results or (repository / "results" if real else run.path / "results")
    if not real and directory.resolve().is_relative_to(repository.resolve()):
        raise RunError(
            f"a result of a {engine.kind} engine over "
            f"{benchmark.described.repository} is not written under the repository"
        )
    return directory


def run_directory(
    run_id: str | None, runs: Path | None, repository: Path
) -> pages.RunDirectory:
    run_id = run_id or f"{datetime.now(UTC):%Y%m%d}-{secrets.token_hex(4)}"
    if not _RUN_ID.fullmatch(run_id):
        raise RunError(
            f"{run_id!r} is not a run identifier: use at most 64 lower-case letters, "
            "digits and hyphens, not starting with a hyphen"
        )
    path = (runs or pages.runs_directory()) / run_id
    if path.resolve().is_relative_to(repository.resolve()):
        raise RunError(
            f"{path} is in the repository: predictions are kept outside it (C127)"
        )
    return pages.RunDirectory(path)


def check_same_dataset(run: pages.RunDirectory, described: DescribedDataset) -> None:
    """Refuse, before anything is parsed, a run directory that parsed another
    dataset, such as another benchmark's: a result file takes its commands and
    its elapsed time from the whole directory, and is over one dataset."""
    for path in sorted((run.path / "parsed").glob("*.json")):
        held = _read_parsed(path).dataset
        if held != described:
            raise RunError(
                f"{run.path} holds a run of {held.name} over {held.repository} at "
                f"{held.revision}, and this is one of {described.name} over "
                f"{described.repository} at {described.revision}: one run directory "
                "holds one dataset. Nothing is parsed: give this run another --run-id"
            )


def check_other_configurations(
    run: pages.RunDirectory,
    selected: Sequence[pages.Page],
    configuration_sha256: str,
    commit: str,
    reparse: bool,
    log: Callable[[str], None],
) -> None:
    """Refuse, before anything is spent, to parse again what was parsed under
    another configuration, unless asked to."""
    others = {
        record.name: record.configuration_sha256
        for record in run.records()
        if record.configuration_sha256 != configuration_sha256
    }
    if not others:
        return
    hashes = set(others.values())
    commits = sorted(
        {i.commit for i in pages.invocations(run) if i.configuration_sha256 in hashes}
    )
    made = (
        "at this same commit, so a setting, the engine's image or the recogniser "
        "differs"
        if commits == [commit]
        else f"at commit {', '.join(commits)}"
    )
    if outside := others.keys() - {page.name for page in selected}:
        raise RunError(
            f"{run.path} holds records under another configuration, made {made}, of "
            f"pages that are not run now, such as {min(outside)}: run them too, or "
            "start a new run"
        )
    if not reparse:
        raise RunError(
            f"{len(others)} pages of {run.path} were parsed under another "
            f"configuration, {made}. Nothing is parsed: go back to that commit and "
            "those settings to keep them (docs/benchmarks.md, Paid runs), score them "
            f"as they are with `slm-ocr-bench score --run-id {run.path.name}`, or "
            "pass --reparse to parse them again on the engine"
        )
    log(
        f"{len(others)} pages were parsed under another configuration and are "
        "parsed again (--reparse)"
    )


def _parsed_path(run: pages.RunDirectory, configuration_sha256: str) -> Path:
    return run.path / "parsed" / f"{configuration_sha256}.json"


def _read_parsed(path: Path) -> Parsed:
    try:
        return Parsed.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as error:
        raise RunError(f"{path} does not say what parsed the run: {error}") from error


def holds_a_diagnostic(run: pages.RunDirectory) -> bool | None:
    """Whether what ``run`` keeps as parsed is a diagnostic's, and ``None`` if it
    keeps nothing."""
    kept = [_read_parsed(path) for path in (run.path / "parsed").glob("*.json")]
    return any(parsed.diagnostic is not None for parsed in kept) if kept else None


def keep_parsed(run: pages.RunDirectory, parsed: Parsed, hidden: Secrets) -> None:
    """Write ``parsed``, with the pages of earlier invocations under the same
    configuration."""
    path = _parsed_path(run, parsed.configuration_sha256)
    if path.is_file():
        before = _read_parsed(path)
        every = tuple(dict.fromkeys((*before.pages, *parsed.pages)))
        # One invocation over every category makes the run one over them all.
        categories = (
            tuple(sorted({*before.categories, *parsed.categories}))
            if before.categories and parsed.categories
            else ()
        )
        parsed = parsed.model_copy(update={"pages": every, "categories": categories})
    text = parsed.model_dump_json(indent=2) + "\n"
    # A result file would be refused for it, after the engine had been paid for.
    if hidden.appear_in(text):
        raise SecretFoundError(
            "a secret of the run is in what would be recorded of it, such as the "
            "engine file; nothing was parsed"
        )
    write_atomically(path, text)


def pipeline_system(
    config: PipelineConfig, commit: str, configuration_sha256: str
) -> PipelineSystem:
    """What a result file says of the pipeline ``config`` configures."""
    # Without the engine's URL and headers, which the run directory must not hold.
    configuration = cast("dict[str, Any]", without_secret_keys(described(config)))
    configuration.pop("models_dir", None)
    layout = models.LAYOUT_REVISION if config.shape is Shape.TWO_STAGE else None
    return PipelineSystem(
        kind="pipeline",
        name=SYSTEM,
        version=version("slm-ocr"),
        commit=commit,
        shape=config.shape.value,
        profile=config.recognition.profile,
        layout_model_revision=layout,
        max_document_bytes=config.documents.max_document_bytes,
        configuration=configuration,
        configuration_sha256=configuration_sha256,
    )


def failures_of(
    records: Sequence[pages.Record],
) -> tuple[dict[str, int], dict[str, int]]:
    """The final and the retried failures of ``records``, by kind."""
    terminal = Counter(record.kind for record in records if record.kind)
    retried = Counter(kind for record in records for kind in record.retried)
    return dict(sorted(terminal.items())), dict(sorted(retried.items()))


def large_pages(selected: Sequence[pages.Page]) -> tuple[LargePage, ...]:
    """The pages larger than the pipeline's document limit."""
    return tuple(
        LargePage(name=page.name, bytes=size)
        for page in selected
        if (size := page.path.stat().st_size) > MAX_DOCUMENT_BYTES
    )


def _result(
    *,
    run: pages.RunDirectory,
    benchmark: AccuracyBenchmark,
    selected: Selected,
    records: Mapping[str, pages.Record],
    figures: Figures,
    parsed: Parsed,
    harness_commit: str,
    commands: Sequence[str],
) -> ResultFile:
    invocations = pages.invocations(run)
    # Only the parsing whose records survive: that of this configuration. Unknown
    # if such an invocation was killed before it could say how long it parsed.
    times = [
        i.parse_seconds
        for i in invocations
        if i.configuration_sha256 == parsed.configuration_sha256
    ]
    known = [seconds for seconds in times if seconds is not None]
    seconds = sum(known) if len(known) == len(times) else 0.0
    inputs = {name: record.input_sha256 for name, record in records.items()}
    ran = [records[page.name] for page in selected.pages]
    # Only a baseline's failed requests are counted apart from its pages: the
    # pipeline's are in its pages' parse reports.
    failed_requests = unfinished_pages = None
    if parsed.system.kind == "baseline":
        failed_requests = run.failed_requests(parsed.configuration_sha256)
        unfinished_pages = sum(record.outcome == "failed" for record in ran)
    terminal, retried = failures_of(ran)
    return ResultFile(
        schema_version="1.1.0",
        run=RunInfo(
            id=run.path.name,
            kind="accuracy",
            commands=tuple(commands),
            harness_commit=harness_commit,
            started_at=invocations[0].started_at,
            ended_at=datetime.now(UTC),
            diagnostic=parsed.diagnostic,
        ),
        benchmark=Benchmark(
            name=benchmark.name,
            version=benchmark.described.version,
            dataset=Dataset(
                repository=benchmark.described.repository,
                revision=benchmark.described.revision,
            ),
            page_set=PageSet(
                sha256=pages.page_set_sha256(inputs),
                pages=len(selected.pages),
                subset=selected.subset,
            ),
            scorer=figures.scorer,
        ),
        system=parsed.system,
        engine=parsed.engine,
        client=parsed.client,
        scores=figures.scores,
        elapsed=Elapsed(seconds=seconds, pages_per_second=len(selected.pages) / seconds)
        if seconds > 0
        else None,
        pages=tuple(
            PageRecord(
                name=record.name,
                outcome=record.outcome,
                seconds=record.seconds,
                metrics=dict(figures.page_metrics.get(record.name, {})),
            )
            for record in ran
        ),
        failures=Failures(
            terminal=terminal,
            retried=retried,
            failed_requests=failed_requests,
            unfinished_pages=unfinished_pages,
            formula_renders=figures.formula_renders,
            scorer_fallbacks=None
            if figures.scorer_fallbacks is None
            else dict(figures.scorer_fallbacks),
        ),
        pages_over_10_mib=large_pages(selected.pages),
        predictions_sha256=pages.predictions_sha256(run, selected.pages),
    )


async def _parse(
    config: PipelineConfig,
    selected: Sequence[pages.Page],
    run: pages.RunDirectory,
    configuration_sha256: str,
    limits: pages.Limits,
    log: Callable[[str], None],
) -> pages.Progress:
    async with Pipeline(config) as pipeline:
        return await pages.drive(
            pipeline,
            selected,
            run,
            configuration_sha256=configuration_sha256,
            limits=limits,
            log=log,
        )


def score_and_write(
    *,
    run: pages.RunDirectory,
    benchmark: AccuracyBenchmark,
    selected: Selected,
    parsed: Parsed,
    harness_commit: str,
    commands: Sequence[str],
    results: Path,
    hidden: Secrets,
    log: Callable[[str], None],
) -> int:
    records = pages.records_of(run, selected.pages, parsed.configuration_sha256)
    log(f"scoring {len(selected.pages)} pages")
    pages.check_predictions(run, selected.pages)
    work = run.path / "scoring"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    figures = benchmark.score(run, selected, work)
    result = _result(
        run=run,
        benchmark=benchmark,
        selected=selected,
        records=records,
        figures=figures,
        parsed=parsed,
        harness_commit=harness_commit,
        commands=commands,
    )
    if figures.not_a_result is not None:
        results = run.path / "results"
    written = Writer(hidden).write_result(result, results)
    log(f"wrote {written}")
    if figures.not_a_result is not None:
        log(figures.not_a_result)
        return 1
    for note in figures.notes:
        log(note)
    return 0


def make(
    arguments: Arguments,
    *,
    open_benchmark: Callable[[], AccuracyBenchmark],
    categories: Sequence[str] = (),
    check_config: Callable[[PipelineConfig], None] | None = None,
    environ: Mapping[str, str],
    repository: Path,
    say: Callable[[str], None],
) -> int:
    """Make or resume the run ``arguments`` describe, and return its exit code:
    0 once its result file is written, 1 otherwise."""
    config, waits = pipeline_configuration(environ)
    headers = {n: v.get_secret_value() for n, v in config.engine.headers.items()}
    hidden = Secrets(config.engine.base_url, headers)

    def log(line: str) -> None:
        say(hidden.redact(line))

    if check_config is not None:
        check_config(config)
    engine = engine_of(arguments.engine, config.engine.model)
    benchmark = open_benchmark()
    selected = benchmark.select(arguments.page_names, arguments.limit, categories)
    commit = pages.clean_commit(repository)
    configuration_sha256 = configuration_hash(
        config=config,
        commit=commit,
        engine_image_digest=engine.image_digest,
        recogniser=engine.recogniser,
        layout_model_revision=models.LAYOUT_REVISION
        if config.shape is Shape.TWO_STAGE
        else None,
        max_document_bytes=config.documents.max_document_bytes,
    )
    run = run_directory(arguments.run_id, arguments.runs, repository)
    results = results_directory(arguments.results, engine, benchmark, repository, run)
    check_same_dataset(run, benchmark.described)
    check_other_configurations(
        run, selected.pages, configuration_sha256, commit, arguments.reparse, log
    )
    benchmark.check_scorer(run, selected)
    log(f"run {run.path.name}, in {run.path}; --run-id {run.path.name} resumes it")

    parsed = Parsed(
        dataset=benchmark.described,
        system=pipeline_system(config, commit, configuration_sha256),
        configuration_sha256=configuration_sha256,
        engine=engine,
        client=pages.client(),
        pages=tuple(page.name for page in selected.pages),
        categories=selected.categories,
    )
    keep_parsed(run, parsed, hidden)
    pages.begin_invocation(
        run,
        hidden.redact(arguments.command),
        commit=commit,
        configuration_sha256=configuration_sha256,
    )
    limits = pages.Limits(
        documents_at_once=arguments.documents_at_once,
        ready_timeout=arguments.wait_ready or waits or READY_TIMEOUT,
        gone_timeout=arguments.gone_timeout,
    )
    progress = asyncio.run(
        _parse(config, selected.pages, run, configuration_sha256, limits, log)
    )
    pages.end_invocation(run, progress.seconds)
    if progress.stopped or progress.remaining:
        reason = progress.stopped or "some pages were retried"
        log(
            f"stopped: {reason}. {progress.remaining} pages remain; run again with "
            f"--run-id {run.path.name} to parse them"
        )
        return 1

    return score_and_write(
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


def parsed_of(run: pages.RunDirectory) -> Parsed:
    """What parsed ``run``, which has to hold the records of one
    configuration."""
    hashes = sorted({record.configuration_sha256 for record in run.records()})
    if not hashes:
        raise RunError(f"{run.path} holds no run to score: it has no page's record")
    if len(hashes) > 1:
        raise RunError(
            f"{run.path} holds records under the configurations {', '.join(hashes)}: "
            "one result file holds one"
        )
    return _read_parsed(_parsed_path(run, hashes[0]))


def benchmark_of(run_id: str, runs: Path | None, repository: Path) -> str | None:
    """The benchmark whose pages the run ``run_id`` parsed, or ``None`` if the
    run directory does not say."""
    try:
        return parsed_of(run_directory(run_id, runs, repository)).dataset.name
    except RunError:
        return None


@dataclass(frozen=True)
class Finished:
    """A run whose every page is parsed to a final record, under one
    configuration."""

    run: pages.RunDirectory
    parsed: Parsed
    benchmark: AccuracyBenchmark
    selected: Selected
    records: Mapping[str, pages.Record]


def finished_run(
    run_id: str,
    runs: Path | None,
    open_benchmark: Callable[[], AccuracyBenchmark],
    repository: Path,
) -> Finished:
    """The finished run ``run_id``, with the pages it was asked to parse."""
    run = run_directory(run_id, runs, repository)
    parsed = parsed_of(run)
    benchmark = open_benchmark()
    if benchmark.described != parsed.dataset:
        raise RunError(
            f"{run.path} was parsed from {parsed.dataset.repository} at "
            f"{parsed.dataset.revision}, which {benchmark.directory} is not"
        )
    selected = benchmark.select(parsed.pages, None, parsed.categories)
    records = pages.records_of(run, selected.pages, parsed.configuration_sha256)
    if unfinished := [name for name, r in records.items() if not r.terminal]:
        command = (
            f"baseline-glmocr --benchmark {benchmark.command}"
            if parsed.system.kind == "baseline"
            else benchmark.command
        )
        raise RunError(
            f"{len(unfinished)} pages have no final record, such as {unfinished[0]}: "
            f"parse them first, with `slm-ocr-bench {command}`"
        )
    for page in selected.pages:
        if pages.input_sha256(page) != records[page.name].input_sha256:
            raise RunError(f"{page.path} is not the page that was parsed")
    return Finished(run, parsed, benchmark, selected, records)


def score_again(
    arguments: ScoreArguments,
    *,
    open_benchmark: Callable[[], AccuracyBenchmark],
    repository: Path,
    say: Callable[[str], None],
) -> int:
    """Score the predictions of a run again and write its result file, parsing
    nothing, and return the exit code: 0 once the file is written."""
    finished = finished_run(
        arguments.run_id, arguments.runs, open_benchmark, repository
    )
    run, parsed, benchmark = finished.run, finished.parsed, finished.benchmark
    selected = finished.selected
    commit = pages.clean_commit(repository)
    results = results_directory(
        arguments.results, parsed.engine, benchmark, repository, run
    )
    benchmark.check_scorer(run, selected)
    return score_and_write(
        run=run,
        benchmark=benchmark,
        selected=selected,
        parsed=parsed,
        harness_commit=commit,
        commands=[*(i.command for i in pages.invocations(run)), arguments.command],
        results=results,
        # No engine is asked, so there is no URL or header to hide: none is in
        # what the run directory holds.
        hidden=Secrets(),
        log=say,
    )


def scorer_workers(workers: int | None) -> int:
    """A scorer's worker processes: those asked for, or a third of the
    processors, at most 13."""
    return workers or max(1, min(13, (os.cpu_count() or 1) // 3))
