"""A run of this project's **pipeline** on OmniDocBench (C114, C117, C118).

``run`` parses the benchmark's page images with the pipeline, resumably
(``pages``), checks that every page has its prediction, has the official scorer
score them (``omnidocbench_scorer``) and writes the result file. The pipeline is
configured by the ``SLM_OCR_*`` variables, as ``slm-ocr parse`` is, except that
a document may be larger than the contract's limit (C117).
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
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, ValidationError

from slm_ocr.pipeline import models
from slm_ocr.pipeline.config import PipelineConfig, Shape
from slm_ocr.pipeline.documents import MAX_DOCUMENT_BYTES
from slm_ocr.pipeline.parsing import Pipeline
from slm_ocr.pipeline.report import described
from slm_ocr.pipeline.settings import SettingsError, read_options
from slm_ocr_bench import datasets, omnidocbench_scorer, pages
from slm_ocr_bench.omnidocbench_scorer import Scored, Scorer, ScoringError
from slm_ocr_bench.results import (
    Benchmark,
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
_READY_TIMEOUT = 900.0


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


class _Described(BaseModel):
    """The ``dataset.json`` of a dataset other than the pinned one, such as the
    fixtures."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    version: str
    repository: str
    revision: str


@dataclass(frozen=True)
class _Dataset:
    directory: Path
    described: _Described
    ground_truth: list[dict[str, Any]]
    ground_truth_bytes: bytes
    pinned: datasets.Manifest | None


def _page_name(entry: Mapping[str, Any]) -> str:
    return PurePosixPath(str(entry["page_info"]["image_path"])).name


def _open_dataset(directory: Path | None) -> _Dataset:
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
        held = _Described(
            name=NAME, version=VERSION, repository=pin.repository, revision=pin.revision
        )
    else:
        try:
            held = _Described.model_validate_json(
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
    return _Dataset(directory, held, entries, data, manifest)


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


def _selected(dataset: _Dataset, arguments: Arguments) -> list[pages.Page]:
    names = [_page_name(entry) for entry in dataset.ground_truth]
    if len(set(names)) != len(names):
        raise RunError("the ground truth lists a page twice")
    if unknown := sorted(set(arguments.page_names) - set(names)):
        raise RunError(f"the ground truth has no page {', '.join(unknown)}")
    if arguments.page_names:
        names = [name for name in names if name in arguments.page_names]
    names = names[: arguments.limit]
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


def _engine(path: Path, config: PipelineConfig) -> Engine:
    try:
        engine = pages.load_engine(path)
    except (OSError, ValidationError) as error:
        raise RunError(f"{path} does not describe an engine: {error}") from error
    if engine.served_name != config.engine.model:
        raise RunError(
            f"{path} serves {engine.served_name!r}, and the pipeline asks for "
            f"{config.engine.model!r}"
        )
    return engine


def _results_directory(
    arguments: Arguments,
    engine: Engine,
    dataset: _Dataset,
    repository: Path,
    run: pages.RunDirectory,
) -> Path:
    """Under the repository only for a run against a real engine over the pinned
    dataset (D15, C112)."""
    real = engine.kind == "modal" and dataset.pinned is not None
    directory = arguments.results or (
        repository / "results" if real else run.path / "results"
    )
    if not real and directory.resolve().is_relative_to(repository.resolve()):
        raise RunError(
            f"a result of a {engine.kind} engine over {dataset.described.repository} "
            "is not written under the repository"
        )
    return directory


def _run_directory(arguments: Arguments, repository: Path) -> pages.RunDirectory:
    run_id = arguments.run_id or (f"{datetime.now(UTC):%Y%m%d}-{secrets.token_hex(4)}")
    if not _RUN_ID.fullmatch(run_id):
        raise RunError(
            f"{run_id!r} is not a run identifier: use at most 64 lower-case letters, "
            "digits and hyphens, not starting with a hyphen"
        )
    path = (arguments.runs or pages.runs_directory()) / run_id
    if path.resolve().is_relative_to(repository.resolve()):
        raise RunError(
            f"{path} is in the repository: predictions are kept outside it (C127)"
        )
    return pages.RunDirectory(path)


def _check_other_configurations(
    run: pages.RunDirectory,
    selected: Sequence[pages.Page],
    configuration_sha256: str,
    log: Callable[[str], None],
) -> None:
    """Say, before anything is spent, what another configuration's records cost:
    those of selected pages are parsed again, and any other would have the run
    refused when its result is written."""
    others = {
        record.name
        for record in run.records()
        if record.configuration_sha256 != configuration_sha256
    }
    if outside := others - {page.name for page in selected}:
        raise RunError(
            f"{run.path} holds records under another configuration of pages that "
            f"are not run now, such as {min(outside)}: start a new run"
        )
    if others:
        log(
            f"{len(others)} pages were parsed under another configuration and are "
            "parsed again; a new --run-id would keep those records"
        )


def _score(
    run: pages.RunDirectory,
    dataset: _Dataset,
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


def _failures(records: Sequence[pages.Record], scored: Scored) -> Failures:
    return Failures(
        terminal=dict(sorted(Counter(r.kind for r in records if r.kind).items())),
        retried=dict(sorted(Counter(k for r in records for k in r.retried).items())),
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
    dataset: _Dataset,
    selected: Sequence[pages.Page],
    records: Mapping[str, pages.Record],
    scored: Scored,
    config: PipelineConfig,
    configuration_sha256: str,
    commit: str,
    engine: Engine,
    writer_secrets: Secrets,
) -> ResultFile:
    sessions = pages.sessions(run)
    # Unknown if a session was killed before it could say how long it parsed.
    times = [s.parse_seconds for s in sessions if s.parse_seconds is not None]
    seconds = sum(times) if len(times) == len(sessions) else 0.0
    inputs = {name: record.input_sha256 for name, record in records.items()}
    layout = models.LAYOUT_REVISION if config.shape is Shape.TWO_STAGE else None
    return ResultFile(
        schema_version="1.0.0",
        run=RunInfo(
            id=run.path.name,
            kind="accuracy",
            commands=tuple(writer_secrets.redact(s.command) for s in sessions),
            harness_commit=commit,
            started_at=sessions[0].started_at,
            ended_at=datetime.now(UTC),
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
        system=PipelineSystem(
            kind="pipeline",
            name=SYSTEM,
            version=version("slm-ocr"),
            commit=commit,
            shape=config.shape.value,
            profile=config.recognition.profile,
            layout_model_revision=layout,
            max_document_bytes=config.documents.max_document_bytes,
            configuration=described(config),
            configuration_sha256=configuration_sha256,
        ),
        engine=engine,
        client=pages.client(),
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
        failures=_failures([records[page.name] for page in selected], scored),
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

    engine = _engine(arguments.engine, config)
    dataset = _open_dataset(arguments.dataset)
    selected = _selected(dataset, arguments)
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
    run = _run_directory(arguments, repository)
    results = _results_directory(arguments, engine, dataset, repository, run)
    _check_other_configurations(run, selected, configuration_sha256, log)
    scoring = scorer(run)
    scoring.check()
    log(f"run {run.path.name}, in {run.path}; --run-id {run.path.name} resumes it")

    pages.begin_session(run, hidden.redact(arguments.command))
    limits = pages.Limits(
        documents_at_once=arguments.documents_at_once,
        ready_timeout=arguments.wait_ready or waits or _READY_TIMEOUT,
        gone_timeout=arguments.gone_timeout,
    )
    progress = asyncio.run(
        _parse(config, selected, run, configuration_sha256, limits, log)
    )
    pages.end_session(run, progress.seconds if progress.parsed else 0.0)
    if progress.stopped or progress.remaining:
        reason = progress.stopped or "some pages were retried"
        log(
            f"stopped: {reason}. {progress.remaining} pages remain; run again with "
            f"--run-id {run.path.name} to parse them"
        )
        return 1

    records = pages.records_of(run, selected, configuration_sha256)
    log(f"scoring {len(selected)} pages")
    workers = arguments.workers or max(1, min(13, (os.cpu_count() or 1) // 3))
    scored = _score(run, dataset, selected, scoring, workers)
    result = _result(
        run=run,
        dataset=dataset,
        selected=selected,
        records=records,
        scored=scored,
        config=config,
        configuration_sha256=configuration_sha256,
        commit=commit,
        engine=engine,
        writer_secrets=hidden,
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

    def default(directory: pages.RunDirectory) -> Scorer:
        if arguments.cdm:
            return omnidocbench_scorer.ImageScorer(
                repository, environ, log=directory.path / "docker.log"
            )
        return omnidocbench_scorer.EnvironmentScorer(repository, environ)

    try:
        return _made(
            arguments,
            environ=environ,
            repository=repository,
            scorer=scorer or default,
            say=say,
        )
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
