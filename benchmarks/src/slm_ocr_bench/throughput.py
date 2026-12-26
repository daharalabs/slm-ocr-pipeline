"""A **throughput** run (C122): a fixed page set, the first 300 pages of
OmniDocBench's list, sent to an engine that is ready, by this project's
**pipeline** at a stated concurrency or by the GLM-OCR SDK **baseline** as
shipped.

The pipeline's pages go through ``pages`` with as many documents at once as
requests in flight, and the SDK's in one run of its own batch command, as the
baseline's runner gives it a chunk. While they do, the engine's requests are read
once a second (``engine_metrics``). ``measures`` gives the window, the rate, the
latencies, whether the engine was saturated and how long the pipeline's layout
detector was busy, and ``cost`` what the engine's container cost over the window.

A run is made in one go: it is not resumed, since a window over an interrupted
run measures nothing. One in which a page or a request failed is no figure; its
result file stays in the run directory.
"""

import asyncio
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from pydantic import JsonValue

from slm_ocr.engine import EngineError
from slm_ocr.pipeline import models
from slm_ocr.pipeline.config import PipelineConfig, Shape
from slm_ocr.pipeline.documents import PageImage
from slm_ocr.pipeline.layout import LayoutDetector, Region
from slm_ocr.pipeline.layout_onnx import OnnxLayoutDetector
from slm_ocr.pipeline.parsing import Pipeline
from slm_ocr_bench import (
    baseline_glmocr,
    cost,
    engine_metrics,
    glmocr_sdk,
    measures,
    omnidocbench,
    pages,
    runs,
)
from slm_ocr_bench.results import (
    BaselineSystem,
    Benchmark,
    Dataset,
    Engine,
    Failures,
    PageRecord,
    PageSet,
    PipelineSystem,
    ResultFile,
    Run,
    Secrets,
    Throughput,
    Window,
    Writer,
    configuration_hash,
    write_atomically,
)
from slm_ocr_modal.budget import CostSummary, modal_summary

SYSTEMS = (runs.SYSTEM, baseline_glmocr.NAME)
# The page set: the first pages of the benchmark's list, enough for several
# minutes of steady work.
SET_PAGES = 300
# How often the engine's requests are read.
SAMPLE_SECONDS = 1.0


@dataclass(frozen=True, kw_only=True)
class Arguments:
    """What the command line says of a throughput run."""

    engine: Path
    command: str
    max_num_seqs: int
    """The most requests the engine runs at once."""
    system: str = runs.SYSTEM
    concurrency: int | None = None
    """The pipeline's recognition requests in flight; ``None`` for what
    ``SLM_OCR_CONCURRENCY`` or its default says."""
    dataset: Path | None = None
    run_id: str | None = None
    wait_ready: float | None = None
    gone_timeout: float = 30
    results: Path | None = None
    runs: Path | None = None


@dataclass
class _Progress:
    """What has been measured, filled in while the pages go, so that a run that
    ends early keeps it. A time is ``time.perf_counter``'s."""

    started: float
    """When the pages were started; once they are all sent, when the first
    was."""
    completed: dict[str, float] = field(default_factory=dict[str, float])
    """When each page that got a result had it."""
    layout_calls: list[tuple[float, float]] = field(
        default_factory=list[tuple[float, float]]
    )
    """When each call of the pipeline's layout detector began and ended."""


@dataclass(frozen=True)
class _Sent:
    """What sending the page set gave."""

    records: Mapping[str, pages.Record]
    failed_requests: int | None = None
    """The baseline's, which only its log says."""


@dataclass(frozen=True, kw_only=True)
class _System:
    """What is measured, made ready before any page is sent."""

    recorded: PipelineSystem | BaselineSystem
    in_flight: int
    """The most pages it keeps in flight."""
    send: Callable[[_Progress], _Sent]


@dataclass(frozen=True, kw_only=True)
class _Context:
    """What making either system ready takes."""

    arguments: Arguments
    engine: Engine
    selected: Sequence[pages.Page]
    records: pages.RunDirectory
    """Where the pages' records are kept: under the run's directory, apart from
    an accuracy run's, which would count them."""
    commit: str
    ready_timeout: float
    hidden: Secrets
    log: Callable[[str], None]


# What makes the layout detector of a configuration.
MakeDetector = Callable[[PipelineConfig], LayoutDetector]


def _onnx_detector(config: PipelineConfig) -> LayoutDetector:
    return OnnxLayoutDetector(config.models_dir, threads=config.layout.threads)


class _TimedDetector:
    """A layout detector that keeps when each call of another began and ended.

    The parse reports' layout stage cannot say how long detection took: it holds
    each page's wait for a thread and for the other pages' detection as well.
    """

    def __init__(
        self, detector: LayoutDetector, calls: list[tuple[float, float]]
    ) -> None:
        self._detector = detector
        self._calls = calls

    def detect(self, page_image: PageImage) -> Sequence[Region]:
        started = time.perf_counter()
        try:
            return self._detector.detect(page_image)
        finally:
            self._calls.append((started, time.perf_counter()))


def _pipeline(
    context: _Context, config: PipelineConfig, make_detector: MakeDetector
) -> _System:
    concurrency = context.arguments.concurrency or config.concurrency
    config = config.model_copy(update={"concurrency": concurrency})
    measures.check_window(len(context.selected), in_flight=concurrency)
    configuration_sha256 = configuration_hash(
        config=config,
        commit=context.commit,
        engine_image_digest=context.engine.image_digest,
        recogniser=context.engine.recogniser,
        layout_model_revision=models.LAYOUT_REVISION
        if config.shape.value == "two-stage"
        else None,
        max_document_bytes=config.documents.max_document_bytes,
    )
    calls: list[tuple[float, float]] = []
    # Before the engine is waited for, so that a layout model that is not there
    # costs nothing.
    pipeline = Pipeline(
        config,
        layout=_TimedDetector(make_detector(config), calls)
        if config.shape is Shape.TWO_STAGE
        else None,
    )

    async def drive(progress: _Progress, started: list[float]) -> str | None:
        def ended(name: str, at: float, to: float) -> None:
            started.append(at)
            progress.completed[name] = to

        async with pipeline as parser:
            drove = await pages.drive(
                parser,
                context.selected,
                context.records,
                configuration_sha256=configuration_sha256,
                limits=pages.Limits(
                    # A page in flight holds a request or waits for one.
                    documents_at_once=concurrency,
                    ready_timeout=context.ready_timeout,
                    gone_timeout=context.arguments.gone_timeout,
                ),
                log=context.log,
                completed=ended,
            )
        return drove.stopped

    def send(progress: _Progress) -> _Sent:
        progress.layout_calls = calls
        started: list[float] = []
        if stopped := asyncio.run(drive(progress, started)):
            raise runs.RunError(
                f"stopped: {stopped}. A throughput run is not resumed: start a new one"
            )
        progress.started = min(started)
        return _Sent({record.name: record for record in context.records.records()})

    return _System(
        recorded=runs.pipeline_system(config, context.commit, configuration_sha256),
        in_flight=concurrency,
        send=send,
    )


def _baseline(
    context: _Context,
    where: baseline_glmocr.EngineAddress,
    *,
    repository: Path,
    environ: Mapping[str, str],
    execute: glmocr_sdk.Execute,
    weights: Callable[[], Path],
) -> _System:
    if context.arguments.concurrency is not None:
        raise runs.RunError(
            "the SDK runs as shipped: --concurrency is the pipeline's alone"
        )
    weights_directory = weights()
    sdk = glmocr_sdk.Sdk(
        repository, environ, context.records.path.parent / "sdk", execute
    )
    sdk.check()
    configuration = sdk.configure(
        glmocr_sdk.changes(
            base_url=where.base_url,
            headers=where.headers,
            model=context.engine.served_name,
            weights=weights_directory,
        )
    )
    effective = cast("dict[str, dict[str, JsonValue]]", configuration.recorded)
    max_workers = cast(
        int,
        cast("dict[str, JsonValue]", effective["effective"]["pipeline"])["max_workers"],
    )
    measures.check_window(len(context.selected), in_flight=max_workers)
    configuration_sha256 = baseline_glmocr.baseline_configuration_hash(
        configuration, context.engine, context.commit
    )

    def send(progress: _Progress) -> _Sent:
        # The SDK says when a page is done only by writing it: a file's time is
        # turned into this clock's.
        clock = time.time() - time.perf_counter()
        ran = baseline_glmocr.parse_chunk(
            sdk, context.selected, Writer(context.hidden), configuration.skip_labels
        )
        progress.started = ran.started
        records: dict[str, pages.Record] = {}
        for index, (page, judged) in enumerate(
            zip(context.selected, ran.judged, strict=True)
        ):
            record = baseline_glmocr.page_record(
                page, pages.input_sha256(page), configuration_sha256, judged, None
            )
            context.records.write(page, record, judged.markdown)
            records[page.name] = record
            written = baseline_glmocr.output_of(ran.output, index).glob("**/*")
            times = [path.stat().st_mtime for path in written if path.is_file()]
            if times:
                progress.completed[page.name] = max(times) - clock
        # After the pages are recorded, so that they can be looked at.
        if ran.done.returncode != 0:
            raise runs.RunError(
                f"the SDK exited {ran.done.returncode} before it was done; its log "
                f"is {ran.log_path}. A throughput run is not resumed: start a new one"
            )
        return _Sent(records, ran.failed_requests)

    return _System(
        recorded=BaselineSystem(
            kind="baseline",
            name=baseline_glmocr.NAME,
            version=glmocr_sdk.VERSION,
            layout_model_revision=glmocr_sdk.LAYOUT.revision,
            configuration=configuration.recorded,
        ),
        in_flight=max_workers,
        send=send,
    )


def _keep(
    run: pages.RunDirectory, progress: _Progress, sampler: engine_metrics.Sampler
) -> None:
    """What was measured, so that a run that gives no figure can be looked at.
    Its times are in seconds after ``progress.started``."""
    started = progress.started
    kept = {
        "completed": {
            name: at - started for name, at in sorted(progress.completed.items())
        },
        "samples": [
            [sample.at - started, sample.running, sample.waiting]
            for sample in sampler.samples
        ],
        "missed": [[missed.at - started, missed.why] for missed in sampler.failures],
        "sampling_stopped_on": sampler.stopped_on,
        "layout_busy": [
            [began - started, ended - started]
            for began, ended in sorted(progress.layout_calls)
        ],
    }
    write_atomically(run.path / "throughput.json", json.dumps(kept) + "\n")


def _measured(
    system: _System,
    sent: _Sent,
    progress: _Progress,
    sampler: engine_metrics.Sampler,
    max_num_seqs: int,
) -> Throughput:
    if sampler.stopped_on:
        raise runs.RunError(
            "the sampling of the engine's metrics stopped on "
            f"{sampler.stopped_on}, so whether it was saturated is not known"
        )
    names = sorted(progress.completed)
    times = [progress.completed[name] for name in names]
    window: Window = measures.window_of(times, in_flight=system.in_flight)
    ordered = sorted(times)
    opens = ordered[window.first_completion - 1]
    closes = ordered[window.last_completion - 1]
    if missed := [m for m in sampler.failures if opens <= m.at <= closes]:
        raise runs.RunError(
            f"the engine's metrics could not be read {len(missed)} times in the "
            f"window, so whether it was saturated is not known: {missed[0].why}"
        )
    samples = [s for s in sampler.samples if opens <= s.at <= closes]
    if not samples:
        raise runs.RunError(
            f"the engine's metrics could not be read in the window: it lasted "
            f"{window.seconds:.2f} s, and no sample fell in it"
        )
    inside = [sent.records[names[i]] for i in measures.in_window(times, window)]
    # The SDK's batch command does not show when it sends a page, or how long
    # its layout detection took.
    pipeline = system.recorded.kind == "pipeline"
    return Throughput(
        pages_per_second=window.pages / window.seconds,
        warm_up_pages=measures.WARM_UP_PAGES,
        window=window,
        concurrency=system.in_flight if pipeline else None,
        max_workers=None if pipeline else system.in_flight,
        latency_seconds=measures.percentiles(
            [cast(float, record.seconds) for record in inside]
        )
        if pipeline
        else None,
        layout_seconds=measures.busy_seconds(
            progress.layout_calls, opens=opens, closes=closes
        )
        if pipeline
        else None,
        saturation=measures.saturation(
            samples,
            max_num_seqs=max_num_seqs,
            in_flight=system.in_flight,
            expected_samples=int(window.seconds / sampler.interval),
        ),
    )


def _no_figure(sent: _Sent) -> str | None:
    """Why a measured run is still no figure, if it is not."""
    failed = sum(r.outcome in ("failed", "refused") for r in sent.records.values())
    why: list[str] = []
    if failed:
        why.append(f"{failed} {'page' if failed == 1 else 'pages'} failed")
    if sent.failed_requests:
        why.append(f"{sent.failed_requests} recognition requests failed")
    if not why:
        return None
    return (
        f"{' and '.join(why)}, so this is no figure of a steady run: its result "
        "file is not to be committed"
    )


def _result(
    context: _Context,
    system: _System,
    sent: _Sent,
    progress: _Progress,
    measured: Throughput,
    dataset: omnidocbench.OmniDocBenchDataset,
    subset: bool,
    started_at: datetime,
) -> ResultFile:
    engine = context.engine
    ran = [sent.records[page.name] for page in context.selected]
    terminal, retried = runs.failures_of(ran)
    priced = None
    if engine.kind == "modal":
        priced = cost.engine_cost(
            gpu=cast(str, engine.gpu),
            max_containers=cast(int, engine.max_containers),
            window_seconds=measured.window.seconds,
            window_pages=measured.window.pages,
        )
    baseline = system.recorded.kind == "baseline"
    return ResultFile(
        schema_version="1.1.0",
        run=Run(
            id=context.records.path.parent.name,
            kind="throughput",
            commands=(context.hidden.redact(context.arguments.command),),
            harness_commit=context.commit,
            started_at=started_at,
            ended_at=datetime.now(UTC),
        ),
        benchmark=Benchmark(
            name=dataset.name,
            version=dataset.described.version,
            dataset=Dataset(
                repository=dataset.described.repository,
                revision=dataset.described.revision,
            ),
            page_set=PageSet(
                sha256=pages.page_set_sha256(
                    {record.name: record.input_sha256 for record in ran}
                ),
                pages=len(ran),
                subset=subset,
            ),
        ),
        system=system.recorded,
        engine=engine,
        client=pages.client(),
        pages=tuple(
            PageRecord(
                name=record.name,
                outcome=record.outcome,
                seconds=record.seconds,
                completed_seconds=progress.completed[record.name] - progress.started
                if record.name in progress.completed
                else None,
                metrics={},
            )
            for record in ran
        ),
        failures=Failures(
            terminal=terminal,
            retried=retried,
            failed_requests=sent.failed_requests,
            unfinished_pages=sum(r.outcome == "failed" for r in ran)
            if baseline
            else None,
        ),
        pages_over_10_mib=runs.large_pages(context.selected),
        throughput=measured,
        engine_cost=priced,
    )


def _said(result: ResultFile, in_flight: int, log: Callable[[str], None]) -> None:
    measured = cast(Throughput, result.throughput)
    saturation = measured.saturation
    state = "saturated" if saturation.saturated else "not saturated"
    log(
        f"{measured.pages_per_second:.3f} pages a second, over a window of "
        f"{measured.window.pages} pages in {measured.window.seconds:.1f} s; the "
        f"engine was {state} ({saturation.share_saturated:.0%} of "
        f"{saturation.samples} samples)"
    )
    if held := measures.below_capacity(saturation, in_flight=in_flight):
        log(held)
    if saturation.samples < saturation.expected_samples:
        log(
            f"warning: {saturation.samples} samples of the engine's metrics fell in "
            f"the window, where the interval would give "
            f"{saturation.expected_samples}: reads were slow, so saturation rests on "
            "fewer"
        )
    if priced := result.engine_cost:
        log(
            f"engine cost ${priced.usd_per_1000_pages_at_requests:.4f} per 1,000 "
            f"pages at the requests, ${priced.usd_per_1000_pages_at_limits:.4f} at "
            "the limits: the engine's container alone; layout detection on the "
            "client is not priced"
        )


def _keep_billing(
    run: pages.RunDirectory,
    summary: Callable[[datetime], CostSummary],
    log: Callable[[str], None],
) -> None:
    """Keep what the month had cost before the run, for ``cost`` to set what it
    costs after beside the computed figure. A check, so the run goes on without
    it."""
    try:
        cost.keep_metered_before(run.path, summary, datetime.now(UTC))
    except Exception as error:
        log(
            f"Modal's billing summary could not be read ({type(error).__name__}: "
            f"{error}): give `cost` what `just modal-spend` showed before the "
            "session, with --metered-before"
        )


def _made(
    arguments: Arguments,
    *,
    environ: Mapping[str, str],
    repository: Path,
    say: Callable[[str], None],
    sample_seconds: float,
    summary: Callable[[datetime], CostSummary],
    execute: glmocr_sdk.Execute,
    weights: Callable[[], Path],
    make_detector: MakeDetector,
) -> int:
    baseline = arguments.system == baseline_glmocr.NAME
    if baseline:
        where = baseline_glmocr.engine_settings(environ)
        config, waits = None, where.wait_ready
    else:
        config, waits = runs.pipeline_configuration(environ)
        where = baseline_glmocr.EngineAddress(
            config.engine.base_url,
            config.engine.model,
            {n: v.get_secret_value() for n, v in config.engine.headers.items()},
            waits,
        )
    hidden = Secrets(where.base_url, where.headers)

    def log(line: str) -> None:
        say(hidden.redact(line))

    engine = runs.engine_of(arguments.engine, where.model)
    if engine.kind == "modal":
        cost.check_priced(cast(str, engine.gpu), cast(int, engine.max_containers))
    dataset = omnidocbench.OmniDocBenchDataset(arguments.dataset)
    selected = dataset.select((), SET_PAGES, ())
    commit = pages.clean_commit(repository)
    run = runs.run_directory(arguments.run_id, arguments.runs, repository)
    if run.path.exists() and any(run.path.iterdir()):
        raise runs.RunError(
            f"{run.path} holds a run already, and a throughput run is not resumed: "
            "give another --run-id"
        )
    results = runs.results_directory(
        arguments.results, engine, dataset, repository, run
    )
    context = _Context(
        arguments=arguments,
        engine=engine,
        selected=selected.pages,
        records=pages.RunDirectory(run.path / "pages"),
        commit=commit,
        ready_timeout=arguments.wait_ready or waits or runs.READY_TIMEOUT,
        hidden=hidden,
        log=log,
    )
    system = (
        _baseline(
            context,
            where,
            repository=repository,
            environ=environ,
            execute=execute,
            weights=weights,
        )
        if config is None
        else _pipeline(context, config, make_detector)
    )
    log(f"run {run.path.name}, in {run.path}: {len(selected.pages)} pages")
    run.path.mkdir(parents=True, exist_ok=True)
    if engine.kind == "modal":
        _keep_billing(run, summary, log)
    try:
        where.wait_until_ready(context.ready_timeout)
    except EngineError as error:
        raise runs.RunError(f"the engine was not ready: {error}") from error

    with engine_metrics.EngineMetrics(where.base_url, where.headers) as metrics:
        # Before any page: an engine whose metrics cannot be read gives no figure.
        metrics.read()
        started_at = datetime.now(UTC)
        progress = _Progress(started=time.perf_counter())
        sampler = engine_metrics.Sampler(metrics, interval=sample_seconds)
        try:
            with sampler:
                sent = system.send(progress)
        finally:
            # However the pages ended: a stopped run's samples cost as much.
            _keep(run, progress, sampler)

    measured = _measured(system, sent, progress, sampler, arguments.max_num_seqs)
    result = _result(
        context,
        system,
        sent,
        progress,
        measured,
        dataset,
        selected.subset,
        started_at,
    )
    refused = _no_figure(sent)
    if refused:
        results = run.path / "results"
    log(f"wrote {Writer(hidden).write_result(result, results)}")
    _said(result, system.in_flight, log)
    if refused:
        log(refused)
        return 1
    return 0


def run(
    arguments: Arguments,
    *,
    environ: Mapping[str, str],
    repository: Path,
    say: Callable[[str], None],
    sample_seconds: float = SAMPLE_SECONDS,
    summary: Callable[[datetime], CostSummary] = modal_summary,
    execute: glmocr_sdk.Execute = glmocr_sdk.execute,
    weights: Callable[[], Path] | None = None,
    make_detector: MakeDetector = _onnx_detector,
) -> int:
    """Make the throughput run ``arguments`` describe, and return its exit code:
    0 once its result file is written, 1 otherwise."""

    def checked_weights() -> Path:
        configured = environ.get(models.MODELS_DIR_VARIABLE)
        return glmocr_sdk.check_layout(Path(configured) if configured else None)

    def refusing() -> int:
        try:
            return _made(
                arguments,
                environ=environ,
                repository=repository,
                say=say,
                sample_seconds=sample_seconds,
                summary=summary,
                execute=execute,
                weights=weights or checked_weights,
                make_detector=make_detector,
            )
        except (
            measures.MeasureError,
            engine_metrics.MetricsError,
            glmocr_sdk.SdkError,
        ) as error:
            raise runs.RunError(str(error)) from error

    return runs.reported(refusing, say)
