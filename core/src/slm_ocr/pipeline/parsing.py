"""The **pipeline**: a document's bytes in, its result out (C16).

``Pipeline`` is built once, and ``await pipeline.parse(data)`` gives a
``ParseOutcome``: the outcome, the result or the error, and a parse report.

The document is opened and checked, and each page goes through page triage and
rasterisation, then layout detection and cropping (**two-stage**) or goes whole
to the recogniser (**single-stage**). What is to be read is prepared by the
recogniser, resized and encoded, before the page image is let go of. Both shapes
read through the same recogniser interface. Assembly makes the result from what
was read.

What is bounded:

- recognition requests in flight, by ``concurrency``, over every parse the
  pipeline runs (C24);
- page images a parse holds, by ``page_images``, and with them the crops, each of
  which is let go of as soon as it is prepared;
- rasterising ahead: a page is rasterised only while fewer crops of its parse
  than ``concurrency`` wait for recognition or are in it (C29).

So what waits for recognition is payloads, not pixels, in both shapes: a whole
page counts as a crop here. The payloads a parse holds are bounded by
``concurrency`` and the regions of the pages in hand, and nothing grows with the
page count but the text that was read.

An element is failed only if the recogniser says so: an engine error or an
answer cut off. Any other exception fails the parse (C25). No file is written
(R9).
"""

import asyncio
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from importlib.metadata import version
from types import TracebackType
from typing import Self, cast

import httpx

from slm_ocr.engine import EngineClient, Timeouts
from slm_ocr.pipeline import layout_onnx, models
from slm_ocr.pipeline.assembly import ReadPage, ReadRegion, assemble, element_id
from slm_ocr.pipeline.config import PipelineConfig, Shape
from slm_ocr.pipeline.documents import (
    Document,
    DocumentError,
    DocumentPage,
    ErrorCode,
    PageImage,
    open_document,
    too_large,
)
from slm_ocr.pipeline.engine_recogniser import EngineRecogniser
from slm_ocr.pipeline.layout import LayoutDetector, Region, postprocess
from slm_ocr.pipeline.profiles import load_profile
from slm_ocr.pipeline.recognition import (
    Recogniser,
    Recognition,
    RecognitionFailure,
    RecognitionKind,
    RegionRef,
    crop_region,
)
from slm_ocr.pipeline.report import (
    PageSignals,
    ParseReport,
    RegionFailure,
    StageSeconds,
    described,
)
from slm_ocr.pipeline.triage import PageTriage, RecogniseEveryPage, TriageDecision
from slm_ocr.result import ElementType, Result


class Outcome(StrEnum):
    """How a parse ended: a job's final status (C3)."""

    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


@dataclass(frozen=True, kw_only=True)
class ParseError:
    """Why a parse failed."""

    code: ErrorCode
    message: str
    """For people. It quotes nothing of the document."""


@dataclass(frozen=True, kw_only=True)
class ParseOutcome:
    outcome: Outcome
    result: Result | None
    """``None`` if the parse failed."""

    error: ParseError | None
    """``None`` unless the parse failed."""

    report: ParseReport


@dataclass(frozen=True, eq=False)
class _Cut:
    """A region of a page, with what is to be read in it."""

    region: Region
    element_type: ElementType

    reading: tuple[bytes, RecognitionKind] | None
    """What the recogniser prepared of the region, and what to read it as;
    ``None`` if it is not sent."""


class _Backlog:
    """The crops of one parse that wait for recognition or are in it."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._count = 0
        self._shrunk = asyncio.Event()

    def add(self, count: int) -> None:
        self._count += count

    def done(self) -> None:
        self._count -= 1
        self._shrunk.set()

    async def wait_for_room(self) -> None:
        """Return once there are fewer crops than the limit."""
        while self._count >= self._limit:
            self._shrunk.clear()
            await self._shrunk.wait()


@dataclass(eq=False)
class _Tally:
    """What a parse has done so far, for its report."""

    started: float = field(default_factory=time.perf_counter)
    seconds: dict[str, float] = field(default_factory=dict[str, float])
    pages: int = 0
    regions: int = 0
    requests: int = 0
    retries: int = 0

    failures: dict[tuple[int, int], RegionFailure] = field(
        default_factory=dict[tuple[int, int], RegionFailure]
    )
    """By page and position on it, so that they can be put in reading order."""

    triage: dict[int, PageSignals] = field(default_factory=dict[int, PageSignals])
    """By page."""

    @contextmanager
    def timing(self, stage: str) -> Generator[None]:
        """Add the time the block takes to ``stage``."""
        started = time.perf_counter()
        try:
            yield
        finally:
            taken = time.perf_counter() - started
            self.seconds[stage] = self.seconds.get(stage, 0.0) + taken

    def recognised(self, page: int, position: int, answer: Recognition) -> None:
        """Count what the answer to a request says."""
        self.retries += answer.attempts - 1
        if isinstance(answer, RecognitionFailure):
            self.failures[page, position] = RegionFailure(
                element_id=element_id(page, position),
                page=page,
                message=answer.message,
                cut_off=answer.cut_off,
                attempts=answer.attempts,
            )


@dataclass(frozen=True, eq=False)
class _Parse:
    """What the steps of one parse share."""

    document: Document
    tally: _Tally
    backlog: _Backlog

    page_images: asyncio.Semaphore
    """One permit for each page image the parse may hold."""


class Pipeline:
    """Turns documents into results, as ``config`` says.

    It loads the layout model and holds the engine client, so build one and keep
    it, and close it with ``aclose`` or ``async with``. Its parses can run at
    once, on one event loop, and share the limit on requests in flight.

    ``layout``, ``recogniser`` and ``triage`` take the place of the layout model,
    of the engine-backed recogniser and of page triage. The fields that configure
    what one of them replaces then do nothing: ``layout.threads`` and
    ``models_dir``; ``engine``, ``recognition.profile`` and
    ``recognition.max_tokens``. ``transport`` takes the place of the network in
    tests.

    Raises ``models.MissingWeightsError`` if a two-stage pipeline has no weights
    for the layout model. Nothing is downloaded.
    """

    def __init__(
        self,
        config: PipelineConfig,
        *,
        layout: LayoutDetector | None = None,
        recogniser: Recogniser | None = None,
        triage: PageTriage | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config
        self._triage = triage or RecogniseEveryPage()
        # Only of the layout model, not of a detector the caller gave.
        self._layout_model_revision: str | None = None
        if config.shape is Shape.SINGLE_STAGE:
            if layout is not None:
                raise ValueError("a single-stage pipeline has no layout detection")
        elif layout is None:
            layout = layout_onnx.OnnxLayoutDetector(
                config.models_dir, threads=config.layout.threads
            )
            self._layout_model_revision = models.LAYOUT_REVISION
        self._layout = layout
        # After the weights are loaded, so that nothing is left open if they are
        # not there.
        self._client: EngineClient | None = None
        if recogniser is None:
            self._client = EngineClient(
                config.engine.base_url,
                config.engine.model,
                headers={
                    name: value.get_secret_value()
                    for name, value in config.engine.headers.items()
                },
                timeouts=Timeouts(
                    read=config.engine.read_timeout,
                    overall=config.engine.overall_timeout,
                ),
                transport=transport,
            )
            recogniser = EngineRecogniser(
                self._client,
                load_profile(config.recognition.profile),
                max_tokens=config.recognition.max_tokens,
            )
        self._recogniser = recogniser
        self._configuration = described(config)
        self._package_version = version("slm-ocr")
        # Recognition requests in flight, over every parse of this pipeline.
        self._slots = asyncio.Semaphore(config.concurrency)

    async def wait_until_ready(self, *, timeout: float) -> None:
        """Return once the engine answers, for a **cold start**.

        It asks as ``EngineClient.wait_until_ready`` does, and raises its
        ``EngineError`` if the engine is not ready within ``timeout`` seconds or
        refuses the question. A pipeline given a recogniser of the caller's has
        no engine to wait for, and returns at once.
        """
        if self._client is not None:
            await self._client.wait_until_ready(timeout=timeout)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def parse(self, data: bytes) -> ParseOutcome:
        """The result of the document in ``data``, the outcome and a report.

        The outcome is ``succeeded`` with no failed element, a document with no
        region among them; ``partial`` with at least one element sent to the
        recogniser failed and at least one read; and ``failed``, with no result,
        for a document that cannot be processed or one of which every element
        sent to the recogniser failed, whatever elements were not sent. Only a
        fault raises.

        Cancelling it cancels its requests.
        """
        tally = _Tally()
        try:
            pages = await self._read_pages(data, tally)
        except DocumentError as error:
            return self._failed(tally, error.code, str(error))
        with tally.timing("assemble"):
            result = assemble(pages, self._config.layout.label_mappings)
        failed = [
            element.error for element in result.elements if element.error is not None
        ]
        if not failed:
            return self._outcome(tally, Outcome.SUCCEEDED, result=result)
        # Of what was sent: an element that was not is succeeded, and says
        # nothing about whether the recogniser could be reached (question 4).
        if len(failed) < tally.requests:
            return self._outcome(tally, Outcome.PARTIAL, result=result)
        sent = "" if len(failed) == len(result.elements) else " sent to the recogniser"
        return self._failed(
            tally,
            ErrorCode.PROCESSING_FAILED,
            f"recognition failed for all {len(failed)} elements{sent}; "
            f"the first: {failed[0].message}",
        )

    def refuse_size(self, size: int) -> ParseOutcome:
        """What ``parse`` gives for a document of ``size`` bytes, which has to
        be more than the configured ``max_document_bytes``, for a caller that has
        not read it.
        """
        error = too_large(size, self._config.documents.max_document_bytes)
        return self._failed(_Tally(), error.code, str(error))

    def _failed(self, tally: _Tally, code: ErrorCode, message: str) -> ParseOutcome:
        error = ParseError(code=code, message=message)
        return self._outcome(tally, Outcome.FAILED, error=error)

    def _outcome(
        self,
        tally: _Tally,
        outcome: Outcome,
        *,
        result: Result | None = None,
        error: ParseError | None = None,
    ) -> ParseOutcome:
        return ParseOutcome(
            outcome=outcome, result=result, error=error, report=self._report(tally)
        )

    def _report(self, tally: _Tally) -> ParseReport:
        seconds = {
            stage: tally.seconds.get(stage, 0.0) for stage in StageSeconds.model_fields
        }
        seconds["total"] = time.perf_counter() - tally.started
        return ParseReport(
            package_version=self._package_version,
            profile=self._config.recognition.profile,
            layout_model_revision=self._layout_model_revision,
            configuration=self._configuration,
            seconds=StageSeconds(**seconds),
            pages=tally.pages,
            regions=tally.regions,
            recognition_requests=tally.requests,
            retries=tally.retries,
            failures=tuple(tally.failures[key] for key in sorted(tally.failures)),
            triage=tuple(tally.triage[page] for page in sorted(tally.triage)),
        )

    async def _read_pages(self, data: bytes, tally: _Tally) -> list[ReadPage]:
        """What is read on each page of the document in ``data``."""
        with tally.timing("open"):
            document = await asyncio.to_thread(
                open_document, data, self._config.documents
            )
        tally.pages = len(document.pages)
        parse = _Parse(
            document,
            tally,
            _Backlog(self._config.concurrency),
            asyncio.Semaphore(self._config.page_images),
        )
        failure: BaseException
        try:
            async with asyncio.TaskGroup() as group:
                pages: list[asyncio.Task[ReadPage]] = []
                for page in parse.document.pages:
                    # Released once the page is cut up, and held until then, so
                    # that the next page waits for it.
                    await parse.page_images.acquire()
                    pages.append(group.create_task(self._read_page(parse, page)))
        except BaseExceptionGroup as errors:
            failure = _first(errors)
        else:
            return [task.result() for task in pages]
        # Outside the handler, so that the group is not its context.
        raise failure

    async def _read_page(self, parse: _Parse, page: DocumentPage) -> ReadPage:
        try:
            size, cuts = await self._cut_page(parse, page)
            parse.backlog.add(sum(cut.reading is not None for cut in cuts))
        finally:
            parse.page_images.release()
        parse.tally.regions += len(cuts)
        async with asyncio.TaskGroup() as group:
            regions = [
                group.create_task(self._read_region(parse, page.number, position, cut))
                for position, cut in enumerate(cuts, start=1)
            ]
            # Each task holds its own payload, and only until it is done with it.
            del cuts
        return ReadPage(
            page=page, size=size, regions=[task.result() for task in regions]
        )

    async def _cut_page(
        self, parse: _Parse, page: DocumentPage
    ) -> tuple[tuple[int, int], list[_Cut]]:
        """The size of the page image of ``page``, and its regions cut out of it
        and prepared, in reading order. The page image is let go of on return."""
        tally = parse.tally
        with tally.timing("triage"):
            triage = await asyncio.to_thread(self._triage.triage, parse.document, page)
        tally.triage[page.number] = PageSignals(
            page=page.number,
            decision=triage.decision,
            text_characters=triage.signals.text_characters,
            image_coverage=triage.signals.image_coverage,
            from_image=triage.signals.from_image,
        )
        if triage.decision is not TriageDecision.RECOGNISE:
            raise NotImplementedError(
                "reading a page from the file comes with milestone 11"
            )
        # Not rasterised while recognition has enough to do.
        await parse.backlog.wait_for_room()
        with tally.timing("rasterise"):
            page_image = await asyncio.to_thread(parse.document.render, page.number)
        size = page_image.image.size
        if self._layout is None:
            # The page is its own crop.
            with tally.timing("crop"):
                payload = await asyncio.to_thread(
                    self._recogniser.prepare, page_image.image
                )
            cut = _Cut(
                Region.whole_page(page_image),
                ElementType.OTHER,
                (payload, RecognitionKind.PAGE),
            )
            return size, [cut]
        # In a worker thread, so that recognition of earlier pages goes on.
        with tally.timing("layout"):
            regions = await asyncio.to_thread(self._detect, self._layout, page_image)
        with tally.timing("crop"):
            cuts = await asyncio.to_thread(self._cut, page_image, regions)
        return size, cuts

    def _detect(self, layout: LayoutDetector, page_image: PageImage) -> list[Region]:
        return postprocess(
            layout.detect(page_image), page_image.image.size, self._config.layout
        )

    def _cut(self, page_image: PageImage, regions: Sequence[Region]) -> list[_Cut]:
        cuts: list[_Cut] = []
        for region in regions:
            if region.label is None:
                raise ValueError("a region that was detected has a label")
            mapping = self._config.layout.label_mappings[region.label]
            reading = None
            if mapping.kind is not None:
                # The crop is not named, so that it is gone once it is prepared.
                payload = self._recogniser.prepare(
                    crop_region(
                        page_image.image,
                        region.box,
                        margin=self._config.recognition.crop_margin,
                    )
                )
                reading = (payload, mapping.kind)
            cuts.append(_Cut(region, mapping.element_type, reading))
        return cuts

    async def _read_region(
        self, parse: _Parse, page: int, position: int, cut: _Cut
    ) -> ReadRegion:
        if cut.reading is None:
            return ReadRegion(region=cut.region, recognition=None)
        payload, kind = cut.reading
        try:
            async with self._slots:
                # Counted as it is sent: a parse that fails part-way cancels
                # requests the engine has had.
                parse.tally.requests += 1
                with parse.tally.timing("recognise"):
                    recognition = await self._recogniser.recognise(
                        payload,
                        kind=kind,
                        element_type=cut.element_type,
                        ref=RegionRef(page, cut.region.order),
                    )
        finally:
            parse.backlog.done()
        parse.tally.recognised(page, position, recognition)
        return ReadRegion(region=cut.region, recognition=recognition)


def _first(errors: BaseExceptionGroup[BaseException]) -> BaseException:
    """The first exception of a task group, which only wraps it."""
    error = errors.exceptions[0]
    if isinstance(error, BaseExceptionGroup):
        return _first(cast("BaseExceptionGroup[BaseException]", error))
    return error
