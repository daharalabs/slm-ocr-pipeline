"""A run of this project's **pipeline** on OmniDocBench (C114, C117, C118).

``run`` parses the benchmark's page images with the pipeline, resumably
(``pages``), checks that every page has its prediction, has the official scorer
score them (``omnidocbench_scorer``) and writes the result file. The pipeline is
configured by the ``SLM_OCR_*`` variables, as ``slm-ocr parse`` is, except that
a document may be larger than the contract's limit (C117).

``score`` scores the predictions of a run directory again and writes its result
file, parsing nothing: what parsed them is read from the run directory, so that
a change of the scoring code costs no engine time.
"""

import asyncio
import json
import os
import re
import secrets
import shutil
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from slm_ocr.pipeline import models
from slm_ocr.pipeline.config import PipelineConfig, Shape
from slm_ocr.pipeline.documents import MAX_DOCUMENT_BYTES
from slm_ocr.pipeline.parsing import Pipeline
from slm_ocr.pipeline.report import described
from slm_ocr.pipeline.settings import SettingsError, read_options
from slm_ocr_bench import datasets, omnidocbench_scorer, pages
from slm_ocr_bench.omnidocbench_scorer import Scored, Scorer, ScoringError
from slm_ocr_bench.results import (
    BaselineSystem,
    Benchmark,
    Client,
    Dataset,
    Elapsed,
    Engine,
    Failures,
    LargePage,
    PageRecord,
    PageSet,
    PipelineSystem,
    ResultFile,
    Score,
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

NAME = "omnidocbench"
VERSION = "v1.6"
SYSTEM = "slm-ocr"

_GROUND_TRUTH = "OmniDocBench.json"
_IMAGES = "images"
_SUFFIXES = (".jpg", ".png")
# What a result file takes as a run's identifier.
_RUN_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# How long to wait for the engine before the first page: a cold start (C118).
READY_TIMEOUT = 900.0


class RunError(Exception):
    """A run that cannot be made, or not finished."""


@dataclass(frozen=True, kw_only=True)
class Arguments:
    """What the command line says of a run."""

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
    cdm: bool = True
    workers: int | None = None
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
    cdm: bool = True
    workers: int | None = None
    results: Path | None = None
    runs: Path | None = None


class Described(BaseModel):
    """The ``dataset.json`` of a dataset other than the pinned one, such as the
    fixtures."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    version: str
    repository: str
    revision: str


class Parsed(BaseModel):
    """What parsed a run's pages under one configuration: what a result file
    says of that, so that the predictions can be scored again without parsing.
    The run directory keeps one for each configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset: Described
    system: Annotated[PipelineSystem | BaselineSystem, Field(discriminator="kind")]
    configuration_sha256: str
    """The hash under which the run's records count."""
    engine: Engine
    client: Client
    pages: tuple[str, ...]
    """Every page an invocation was asked to parse."""
    diagnostic: str | None = None
    """What was changed, if the predictions are not the run's own."""


@dataclass(frozen=True)
class Opened:
    directory: Path
    described: Described
    ground_truth: list[dict[str, Any]]
    ground_truth_bytes: bytes
    pinned: datasets.Manifest | None


def _page_name(entry: Mapping[str, Any]) -> str:
    return PurePosixPath(str(entry["page_info"]["image_path"])).name


def open_dataset(directory: Path | None) -> Opened:
    pinned_directory = datasets.dataset_dir(NAME)
    directory = directory or pinned_directory
    ground_truth = directory / _GROUND_TRUTH
    if not ground_truth.is_file():
        raise RunError(
            f"{ground_truth} is not there: fetch the dataset with "
            f"`just bench-fetch {NAME}`"
        )
    data = ground_truth.read_bytes()
    manifest = None
    if directory.resolve() == pinned_directory.resolve():
        manifest = datasets.load_manifest(NAME)
        _check_pinned(manifest, _GROUND_TRUTH, data)
        pin = datasets.DATASETS[NAME]
        held = Described(
            name=NAME, version=VERSION, repository=pin.repository, revision=pin.revision
        )
    else:
        try:
            held = Described.model_validate_json(
                (directory / "dataset.json").read_bytes()
            )
        except (OSError, ValidationError) as error:
            raise RunError(
                f"{directory} is not the pinned dataset, and its dataset.json does "
                f"not say what it is: {error}"
            ) from error
        if held.name != NAME:
            raise RunError(f"{directory} holds {held.name}, not {NAME}")
    entries = cast("list[dict[str, Any]]", json.loads(data))
    return Opened(directory, held, entries, data, manifest)


def _check_pinned(manifest: datasets.Manifest, path: str, data: bytes) -> None:
    listed = {file.path: file for file in manifest.files}.get(path)
    if listed is None or (len(data), pages.sha256(data)) != (
        listed.size,
        listed.sha256,
    ):
        raise RunError(
            f"{path} is not the file of the pinned dataset: `just bench-fetch {NAME}` "
            "fetches it again"
        )


def selected_pages(
    dataset: Opened, page_names: Sequence[str], limit: int | None
) -> list[pages.Page]:
    names = [_page_name(entry) for entry in dataset.ground_truth]
    if len(set(names)) != len(names):
        raise RunError("the ground truth lists a page twice")
    if unknown := sorted(set(page_names) - set(names)):
        raise RunError(f"the ground truth has no page {', '.join(unknown)}")
    if page_names:
        wanted = set(page_names)
        names = [name for name in names if name in wanted]
    names = names[:limit]
    if not names:
        raise RunError("no page is selected")
    selected: list[pages.Page] = []
    for name in names:
        if PurePosixPath(name).suffix not in _SUFFIXES:
            raise RunError(f"{name} is not a .jpg or .png page image")
        path = dataset.directory / _IMAGES / name
        if not path.is_file():
            raise RunError(f"the page image {path} is not there")
        if dataset.pinned is not None:
            _check_pinned(dataset.pinned, f"{_IMAGES}/{name}", path.read_bytes())
        # The scorer takes the name without its four last characters.
        selected.append(pages.Page(name, path, f"{name[:-4]}.md"))
    return selected


def _configured(environ: Mapping[str, str]) -> tuple[PipelineConfig, float | None]:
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
    dataset: Opened,
    repository: Path,
    run: pages.RunDirectory,
) -> Path:
    """Under the repository only for a run against a real engine over the pinned
    dataset (D15, C112)."""
    real = engine.kind == "modal" and dataset.pinned is not None
    directory = results or (repository / "results" if real else run.path / "results")
    if not real and directory.resolve().is_relative_to(repository.resolve()):
        raise RunError(
            f"a result of a {engine.kind} engine over {dataset.described.repository} "
            "is not written under the repository"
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


def read_parsed(run: pages.RunDirectory, configuration_sha256: str) -> Parsed:
    path = _parsed_path(run, configuration_sha256)
    try:
        return Parsed.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as error:
        raise RunError(f"{path} does not say what parsed the run: {error}") from error


def holds_a_diagnostic(run: pages.RunDirectory) -> bool | None:
    """Whether what ``run`` keeps as parsed is a diagnostic's, and ``None`` if it
    keeps nothing."""
    kept = [
        read_parsed(run, path.stem) for path in (run.path / "parsed").glob("*.json")
    ]
    return any(parsed.diagnostic is not None for parsed in kept) if kept else None


def keep_parsed(run: pages.RunDirectory, parsed: Parsed, hidden: Secrets) -> None:
    """Write ``parsed``, with the pages of earlier invocations under the same
    configuration."""
    path = _parsed_path(run, parsed.configuration_sha256)
    if path.is_file():
        before = read_parsed(run, parsed.configuration_sha256).pages
        every = tuple(dict.fromkeys((*before, *parsed.pages)))
        parsed = parsed.model_copy(update={"pages": every})
    text = parsed.model_dump_json(indent=2) + "\n"
    # A result file would be refused for it, after the engine had been paid for.
    if hidden.appear_in(text):
        raise SecretFoundError(
            "a secret of the run is in what would be recorded of it, such as the "
            "engine file; nothing was parsed"
        )
    write_atomically(path, text)


def _system(
    config: PipelineConfig, commit: str, configuration_sha256: str
) -> PipelineSystem:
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


def _score(
    run: pages.RunDirectory,
    dataset: Opened,
    selected: Sequence[pages.Page],
    scorer: Scorer,
    workers: int,
) -> Scored:
    pages.check_predictions(run, selected)
    work = run.path / "scoring"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    ground_truth = work / "ground-truth.json"
    if len(selected) < len(dataset.ground_truth):
        # A subset is scored against a ground truth of exactly its pages.
        names = {page.name for page in selected}
        kept = [e for e in dataset.ground_truth if _page_name(e) in names]
        ground_truth.write_text(json.dumps(kept, ensure_ascii=False), "utf-8")
    else:
        ground_truth.write_bytes(dataset.ground_truth_bytes)
    return scorer.score(ground_truth, run.predictions, work, workers)


def _failures(
    records: Sequence[pages.Record],
    scored: Scored,
    run: pages.RunDirectory,
    parsed: Parsed,
) -> Failures:
    # Only a baseline's failed requests are counted apart from its pages: the
    # pipeline's are in its pages' parse reports.
    failed_requests = unfinished_pages = None
    if parsed.system.kind == "baseline":
        failed_requests = run.failed_requests(parsed.configuration_sha256)
        unfinished_pages = sum(record.outcome == "failed" for record in records)
    return Failures(
        terminal=dict(sorted(Counter(r.kind for r in records if r.kind).items())),
        retried=dict(sorted(Counter(k for r in records for k in r.retried).items())),
        failed_requests=failed_requests,
        unfinished_pages=unfinished_pages,
        formula_renders=scored.answer.formula_renders,
        scorer_fallbacks=scored.answer.fallbacks,
    )


def _scores(scored: Scored) -> Scores:
    answer = scored.answer
    return Scores(
        overall=None if answer.overall is None else Score(value=answer.overall),
        metrics={name: Score(value=value) for name, value in answer.metrics.items()},
        categories={},
        attributes=answer.attributes,
    )


def _result(
    *,
    run: pages.RunDirectory,
    dataset: Opened,
    selected: Sequence[pages.Page],
    records: Mapping[str, pages.Record],
    scored: Scored,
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
    return ResultFile(
        schema_version="1.0.0",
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
            name=NAME,
            version=dataset.described.version,
            dataset=Dataset(
                repository=dataset.described.repository,
                revision=dataset.described.revision,
            ),
            page_set=PageSet(
                sha256=pages.page_set_sha256(inputs),
                pages=len(selected),
                subset=len(selected) < len(dataset.ground_truth),
            ),
            scorer=ScorerInfo(
                repository=omnidocbench_scorer.REPOSITORY,
                commit=omnidocbench_scorer.COMMIT,
                environment=scored.environment,
                image_digest=scored.image_digest,
                pins=scored.answer.pins,
                configuration=scored.answer.configuration,
            ),
        ),
        system=parsed.system,
        engine=parsed.engine,
        client=parsed.client,
        scores=_scores(scored),
        elapsed=Elapsed(seconds=seconds, pages_per_second=len(selected) / seconds)
        if seconds > 0
        else None,
        pages=tuple(
            PageRecord(
                name=page.name,
                outcome=records[page.name].outcome,
                seconds=records[page.name].seconds,
                metrics=scored.answer.pages.get(page.name, {}),
            )
            for page in selected
        ),
        failures=_failures(
            [records[page.name] for page in selected], scored, run, parsed
        ),
        pages_over_10_mib=tuple(
            LargePage(name=page.name, bytes=size)
            for page in selected
            if (size := page.path.stat().st_size) > MAX_DOCUMENT_BYTES
        ),
        predictions_sha256=pages.predictions_sha256(run, selected),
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
    dataset: Opened,
    selected: Sequence[pages.Page],
    parsed: Parsed,
    harness_commit: str,
    commands: Sequence[str],
    scoring: Scorer,
    workers: int | None,
    results: Path,
    hidden: Secrets,
    log: Callable[[str], None],
) -> int:
    records = pages.records_of(run, selected, parsed.configuration_sha256)
    log(f"scoring {len(selected)} pages")
    workers = workers or max(1, min(13, (os.cpu_count() or 1) // 3))
    scored = _score(run, dataset, selected, scoring, workers)
    result = _result(
        run=run,
        dataset=dataset,
        selected=selected,
        records=records,
        scored=scored,
        parsed=parsed,
        harness_commit=harness_commit,
        commands=commands,
    )
    renders = scored.answer.formula_renders
    broken = renders is not None and (
        renders.ground_truth.failed + renders.ground_truth.timed_out > 0
    )
    if broken:
        # Not to be committed as a reproduction or a comparison (C115).
        results = run.path / "results"
    written = Writer(hidden).write_result(result, results)
    log(f"wrote {written}")
    if broken:
        log(
            "formulas of the ground truth could not be rendered, so this run is "
            "not to be committed as a reproduction or a comparison (C115)"
        )
        return 1
    if scored.answer.overall is None:
        log("CDM did not run, so the result has no overall score")
    return 0


def _made(
    arguments: Arguments,
    *,
    environ: Mapping[str, str],
    repository: Path,
    scorer: Callable[[pages.RunDirectory], Scorer],
    say: Callable[[str], None],
) -> int:
    config, waits = _configured(environ)
    headers = {n: v.get_secret_value() for n, v in config.engine.headers.items()}
    hidden = Secrets(config.engine.base_url, headers)

    def log(line: str) -> None:
        say(hidden.redact(line))

    engine = engine_of(arguments.engine, config.engine.model)
    dataset = open_dataset(arguments.dataset)
    selected = selected_pages(dataset, arguments.page_names, arguments.limit)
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
    results = results_directory(arguments.results, engine, dataset, repository, run)
    check_other_configurations(
        run, selected, configuration_sha256, commit, arguments.reparse, log
    )
    scoring = scorer(run)
    scoring.check()
    log(f"run {run.path.name}, in {run.path}; --run-id {run.path.name} resumes it")

    parsed = Parsed(
        dataset=dataset.described,
        system=_system(config, commit, configuration_sha256),
        configuration_sha256=configuration_sha256,
        engine=engine,
        client=pages.client(),
        pages=tuple(page.name for page in selected),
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
        _parse(config, selected, run, configuration_sha256, limits, log)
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
        dataset=dataset,
        selected=selected,
        parsed=parsed,
        harness_commit=commit,
        commands=[i.command for i in pages.invocations(run)],
        scoring=scoring,
        workers=arguments.workers,
        results=results,
        hidden=hidden,
        log=log,
    )


@dataclass(frozen=True)
class Finished:
    """A run whose every page is parsed to a final record, under one
    configuration."""

    run: pages.RunDirectory
    parsed: Parsed
    dataset: Opened
    selected: list[pages.Page]
    records: Mapping[str, pages.Record]


def finished_run(
    run_id: str, runs: Path | None, dataset_directory: Path | None, repository: Path
) -> Finished:
    """The finished run ``run_id``, with the pages it was asked to parse."""
    run = run_directory(run_id, runs, repository)
    hashes = sorted({record.configuration_sha256 for record in run.records()})
    if not hashes:
        raise RunError(f"{run.path} holds no run to score: it has no page's record")
    if len(hashes) > 1:
        raise RunError(
            f"{run.path} holds records under the configurations {', '.join(hashes)}: "
            "one result file holds one"
        )
    parsed = read_parsed(run, hashes[0])
    dataset = open_dataset(dataset_directory)
    if dataset.described != parsed.dataset:
        raise RunError(
            f"{run.path} was parsed from {parsed.dataset.repository} at "
            f"{parsed.dataset.revision}, which {dataset.directory} is not"
        )
    selected = selected_pages(dataset, parsed.pages, None)
    records = pages.records_of(run, selected, hashes[0])
    if unfinished := [name for name, r in records.items() if not r.terminal]:
        raise RunError(
            f"{len(unfinished)} pages have no final record, such as {unfinished[0]}: "
            "parse them first, by running the system again with the same --run-id"
        )
    for page in selected:
        if pages.input_sha256(page) != records[page.name].input_sha256:
            raise RunError(f"{page.path} is not the page that was parsed")
    return Finished(run, parsed, dataset, selected, records)


def _scored_again(
    arguments: ScoreArguments,
    *,
    repository: Path,
    scorer: Callable[[pages.RunDirectory], Scorer],
    say: Callable[[str], None],
) -> int:
    finished = finished_run(
        arguments.run_id, arguments.runs, arguments.dataset, repository
    )
    run, parsed, dataset = finished.run, finished.parsed, finished.dataset
    selected = finished.selected
    commit = pages.clean_commit(repository)
    results = results_directory(
        arguments.results, parsed.engine, dataset, repository, run
    )
    scoring = scorer(run)
    scoring.check()
    return score_and_write(
        run=run,
        dataset=dataset,
        selected=selected,
        parsed=parsed,
        harness_commit=commit,
        commands=[*(i.command for i in pages.invocations(run)), arguments.command],
        scoring=scoring,
        workers=arguments.workers,
        results=results,
        # No engine is asked, so there is no URL or header to hide: none is in
        # what the run directory holds.
        hidden=Secrets(),
        log=say,
    )


def default_scorer(
    cdm: bool, repository: Path, environ: Mapping[str, str]
) -> Callable[[pages.RunDirectory], Scorer]:
    def made(directory: pages.RunDirectory) -> Scorer:
        if cdm:
            return omnidocbench_scorer.ImageScorer(
                repository, environ, log=directory.path / "docker.log"
            )
        return omnidocbench_scorer.EnvironmentScorer(repository, environ)

    return made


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


def run(
    arguments: Arguments,
    *,
    environ: Mapping[str, str],
    repository: Path,
    say: Callable[[str], None],
    scorer: Callable[[pages.RunDirectory], Scorer] | None = None,
) -> int:
    """Make or resume the run ``arguments`` describe, and return its exit code:
    0 once its result file is written, 1 otherwise."""
    return reported(
        lambda: _made(
            arguments,
            environ=environ,
            repository=repository,
            scorer=scorer or default_scorer(arguments.cdm, repository, environ),
            say=say,
        ),
        say,
    )


def score(
    arguments: ScoreArguments,
    *,
    environ: Mapping[str, str],
    repository: Path,
    say: Callable[[str], None],
    scorer: Callable[[pages.RunDirectory], Scorer] | None = None,
) -> int:
    """Score the predictions of a run again and write its result file, parsing
    nothing, and return the exit code: 0 once the file is written."""
    return reported(
        lambda: _scored_again(
            arguments,
            repository=repository,
            scorer=scorer or default_scorer(arguments.cdm, repository, environ),
            say=say,
        ),
        say,
    )
