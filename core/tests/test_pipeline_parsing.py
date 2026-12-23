"""The **pipeline** as a whole: ``slm_ocr.pipeline.parsing``."""

import asyncio
import threading
from collections.abc import Mapping
from pathlib import Path

import httpx
import pytest

from pipeline_support import (
    ScriptedRecogniser,
    StandInLayout,
    grid_of_regions,
    pipeline_config,
    small_pdf,
)
from slm_ocr.pipeline import models
from slm_ocr.pipeline.config import Shape
from slm_ocr.pipeline.documents import (
    Document,
    DocumentConfig,
    ErrorCode,
    PageImage,
    UnreadableDocumentError,
)
from slm_ocr.pipeline.layout import LabelMapping, LayoutConfig, Region
from slm_ocr.pipeline.parsing import Outcome, ParseOutcome, Pipeline
from slm_ocr.pipeline.recognition import (
    RecognisedText,
    Recognition,
    RecognitionFailure,
    RecognitionKind,
    RegionRef,
)
from slm_ocr.result import ElementStatus, ElementType, TextFormat

pytestmark = pytest.mark.anyio

DOCUMENTS = Path(__file__).resolve().parent / "documents"

TWO_PAGES = small_pdf(["page one", "page two"])
TWO_PAGE_REGIONS: Mapping[int, list[Region]] = {
    1: grid_of_regions(3),
    2: grid_of_regions(2),
}


def scripted(*failing: tuple[int, int]) -> ScriptedRecogniser:
    """Answers every region of ``TWO_PAGE_REGIONS``, the ``failing`` ones, by
    page and order, with a failure."""
    table: dict[RegionRef, Recognition] = {}
    for page, regions in TWO_PAGE_REGIONS.items():
        for region in regions:
            ref = RegionRef(page, region.order)
            table[ref] = (
                RecognitionFailure(message="the engine is down", attempts=4)
                if (page, region.order) in failing
                else RecognisedText(text=f"text {page}.{region.order}", attempts=1)
            )
    return ScriptedRecogniser(table)


async def parsed(
    recogniser: ScriptedRecogniser,
    data: bytes = TWO_PAGES,
    regions: Mapping[int, list[Region]] = TWO_PAGE_REGIONS,
    layout: LayoutConfig | None = None,
) -> ParseOutcome:
    config = pipeline_config(documents=DocumentConfig(dpi=72), layout=layout)
    pipeline = Pipeline(config, layout=StandInLayout(regions), recogniser=recogniser)
    return await pipeline.parse(data)


async def test_a_parse_whose_every_region_is_read_succeeded() -> None:
    outcome = await parsed(scripted())

    assert outcome.outcome is Outcome.SUCCEEDED
    assert outcome.error is None
    assert outcome.result is not None
    assert [element.text for element in outcome.result.elements] == [
        "text 1.0",
        "text 1.1",
        "text 1.2",
        "text 2.0",
        "text 2.1",
    ]


async def test_one_failed_region_makes_the_parse_partial() -> None:
    outcome = await parsed(scripted((1, 1)))

    assert outcome.outcome is Outcome.PARTIAL
    assert outcome.error is None
    assert outcome.result is not None
    assert [(e.id, e.status) for e in outcome.result.elements] == [
        ("p1-1", ElementStatus.SUCCEEDED),
        ("p1-2", ElementStatus.FAILED),
        ("p1-3", ElementStatus.SUCCEEDED),
        ("p2-1", ElementStatus.SUCCEEDED),
        ("p2-2", ElementStatus.SUCCEEDED),
    ]


async def test_a_parse_whose_every_region_failed_failed_and_has_no_result() -> None:
    every = [(1, 0), (1, 1), (1, 2), (2, 0), (2, 1)]

    outcome = await parsed(scripted(*every))

    assert outcome.outcome is Outcome.FAILED
    assert outcome.result is None
    assert outcome.error is not None
    assert outcome.error.code is ErrorCode.PROCESSING_FAILED
    assert outcome.error.message == (
        "recognition failed for all 5 elements; the first: the engine is down"
    )


class AnswersTheFirstLast(ScriptedRecogniser):
    """Answers page 1's first region only after page 2's second."""

    def __init__(self, table: Mapping[RegionRef, Recognition]) -> None:
        super().__init__(table)
        self.later_one_answered = asyncio.Event()

    async def recognise(
        self,
        payload: bytes,
        *,
        kind: RecognitionKind,
        element_type: ElementType,
        ref: RegionRef,
    ) -> Recognition:
        if ref == RegionRef(1, 0):
            async with asyncio.timeout(10):
                await self.later_one_answered.wait()
        if ref == RegionRef(2, 1):
            self.later_one_answered.set()
        return await super().recognise(
            payload, kind=kind, element_type=element_type, ref=ref
        )


async def test_the_reports_failures_are_in_reading_order() -> None:
    recogniser = AnswersTheFirstLast(scripted((1, 0), (2, 1)).table)

    outcome = await parsed(recogniser)

    assert [failure.element_id for failure in outcome.report.failures] == [
        "p1-1",
        "p2-2",
    ]


async def test_a_document_with_no_region_succeeded_with_no_element() -> None:
    outcome = await parsed(scripted(), regions={})

    assert outcome.outcome is Outcome.SUCCEEDED
    assert outcome.result is not None
    assert outcome.result.elements == ()
    assert len(outcome.result.pages) == 2


class BuggyRecogniser(ScriptedRecogniser):
    """Fails in a way that is no failed region."""

    async def recognise(
        self,
        payload: bytes,
        *,
        kind: RecognitionKind,
        element_type: ElementType,
        ref: RegionRef,
    ) -> Recognition:
        if ref == RegionRef(1, 1):
            raise KeyError("a bug")
        return await super().recognise(
            payload, kind=kind, element_type=element_type, ref=ref
        )


class BuggyLayout(StandInLayout):
    def detect(self, page_image: PageImage) -> list[Region]:
        raise ZeroDivisionError("a bug")


async def test_an_exception_from_the_recogniser_propagates() -> None:
    recogniser = BuggyRecogniser(scripted().table)

    with pytest.raises(KeyError, match="a bug"):
        await parsed(recogniser)


async def test_an_exception_from_layout_detection_propagates() -> None:
    pipeline = Pipeline(
        pipeline_config(), layout=BuggyLayout({}), recogniser=scripted()
    )

    with pytest.raises(ZeroDivisionError, match="a bug"):
        await pipeline.parse(TWO_PAGES)


async def test_a_page_that_cannot_be_rendered_fails_the_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render = Document.render

    def second_page_is_broken(document: Document, number: int) -> PageImage:
        if number == 2:
            raise UnreadableDocumentError("a page of the PDF cannot be rendered")
        return render(document, number)

    monkeypatch.setattr(Document, "render", second_page_is_broken)
    before = asyncio.all_tasks()

    outcome = await parsed(scripted())

    assert outcome.outcome is Outcome.FAILED
    assert outcome.result is None
    assert outcome.error is not None
    assert outcome.error.code is ErrorCode.UNREADABLE_DOCUMENT
    assert outcome.report.pages == 2
    assert asyncio.all_tasks() == before


async def test_a_parse_that_fails_part_way_reports_the_requests_it_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arrived = 0
    all_arrived = threading.Event()

    async def engine(request: httpx.Request) -> httpx.Response:
        nonlocal arrived
        arrived += 1
        if arrived == 3:
            all_arrived.set()
        await asyncio.Event().wait()  # Never answered.
        raise AssertionError("unreachable")

    render = Document.render

    def second_page_breaks_late(document: Document, number: int) -> PageImage:
        if number == 2:
            assert all_arrived.wait(10), "page 1 was not sent"
            raise UnreadableDocumentError("a page of the PDF cannot be rendered")
        return render(document, number)

    monkeypatch.setattr(Document, "render", second_page_breaks_late)
    async with Pipeline(
        pipeline_config(documents=DocumentConfig(dpi=72)),
        layout=StandInLayout(TWO_PAGE_REGIONS),
        transport=httpx.MockTransport(engine),
    ) as pipeline:
        outcome = await pipeline.parse(TWO_PAGES)

    assert outcome.outcome is Outcome.FAILED
    assert arrived == 3
    assert outcome.report.regions == 3
    assert outcome.report.recognition_requests == 3
    assert outcome.report.retries == 0
    assert outcome.report.failures == ()


class UnlabelledLayout(StandInLayout):
    def detect(self, page_image: PageImage) -> list[Region]:
        return [Region.whole_page(page_image)]


async def test_a_detected_region_without_a_label_is_a_fault() -> None:
    pipeline = Pipeline(
        pipeline_config(), layout=UnlabelledLayout({}), recogniser=scripted()
    )

    with pytest.raises(ValueError, match="has a label"):
        await pipeline.parse(TWO_PAGES)


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"text", ErrorCode.UNSUPPORTED_DOCUMENT_TYPE),
        (b"%PDF-1.7 and nothing else", ErrorCode.UNREADABLE_DOCUMENT),
        (b"%PDF-" + bytes(10 * 1024 * 1024), ErrorCode.DOCUMENT_TOO_LARGE),
    ],
    ids=["unsupported", "unreadable", "too large"],
)
async def test_a_document_that_cannot_be_processed_failed_with_its_code(
    data: bytes, code: ErrorCode
) -> None:
    recogniser = scripted()

    outcome = await parsed(recogniser, data=data)

    assert outcome.outcome is Outcome.FAILED
    assert outcome.result is None
    assert outcome.error is not None
    assert outcome.error.code is code
    assert outcome.error.message
    assert recogniser.calls == []


async def test_a_region_that_is_not_to_be_read_is_not_sent() -> None:
    layout = LayoutConfig(
        label_mappings={
            "text": LabelMapping(element_type=ElementType.PARAGRAPH, kind=None)
        }
    )
    recogniser = scripted()

    outcome = await parsed(recogniser, layout=layout)

    assert recogniser.calls == []
    assert outcome.outcome is Outcome.SUCCEEDED
    assert outcome.result is not None
    assert [element.text for element in outcome.result.elements] == [""] * 5


# Pictures are not sent; two regions of text are.
PICTURES_UNREAD = LayoutConfig(
    label_mappings={"image": LabelMapping(element_type=ElementType.FIGURE, kind=None)}
)
TEXT_AND_A_PICTURE = {1: [*grid_of_regions(2), grid_of_regions(3, label="image")[2]]}


@pytest.mark.parametrize(
    ("failing", "outcome"),
    [([(1, 0), (1, 1)], Outcome.FAILED), ([(1, 0)], Outcome.PARTIAL)],
    ids=["all that were sent", "one of those sent"],
)
async def test_an_element_that_was_not_sent_does_not_save_a_parse(
    failing: list[tuple[int, int]], outcome: Outcome
) -> None:
    parse = await parsed(
        scripted(*failing), regions=TEXT_AND_A_PICTURE, layout=PICTURES_UNREAD
    )

    assert parse.outcome is outcome
    if outcome is Outcome.FAILED:
        assert parse.result is None
        assert parse.error is not None
        assert parse.error.code is ErrorCode.PROCESSING_FAILED
        assert parse.error.message == (
            "recognition failed for all 2 elements sent to the recogniser; "
            "the first: the engine is down"
        )
    else:
        assert parse.result is not None
        assert len(parse.result.elements) == 3


async def test_the_recogniser_is_given_each_regions_crop_kind_and_type() -> None:
    table = RecognisedText(
        text="<table></table>", text_format=TextFormat.HTML, attempts=1
    )
    recogniser = ScriptedRecogniser(
        dict(scripted().table) | {RegionRef(1, order): table for order in range(3)}
    )
    regions = {1: grid_of_regions(3, label="table"), 2: grid_of_regions(2)}

    await parsed(recogniser, regions=regions)

    calls = sorted(recogniser.calls, key=lambda call: (call.ref.page, call.ref.order))
    assert [(c.size, c.kind, c.element_type) for c in calls[2:4]] == [
        ((46, 46), RecognitionKind.TABLE, ElementType.TABLE),
        ((46, 46), RecognitionKind.TEXT, ElementType.PARAGRAPH),
    ]


async def test_a_single_stage_parse_reads_each_whole_page() -> None:
    recogniser = ScriptedRecogniser(
        {
            RegionRef(page, 0): RecognisedText(text=f"page {page}", attempts=1)
            for page in (1, 2)
        }
    )
    config = pipeline_config(shape=Shape.SINGLE_STAGE, documents=DocumentConfig(dpi=72))

    outcome = await Pipeline(config, recogniser=recogniser).parse(TWO_PAGES)

    assert outcome.outcome is Outcome.SUCCEEDED
    assert {(c.size, c.kind, c.element_type) for c in recogniser.calls} == {
        ((200, 200), RecognitionKind.PAGE, ElementType.OTHER)
    }


def test_a_single_stage_pipeline_takes_no_layout_detector() -> None:
    with pytest.raises(ValueError, match="single-stage"):
        Pipeline(
            pipeline_config(shape=Shape.SINGLE_STAGE),
            layout=StandInLayout({}),
            recogniser=scripted(),
        )


def test_without_the_layout_weights_a_pipeline_says_how_to_get_them(
    tmp_path: Path,
) -> None:
    config = pipeline_config().model_copy(update={"models_dir": tmp_path})

    with pytest.raises(models.MissingWeightsError, match="slm-ocr models fetch"):
        Pipeline(config)


async def test_a_single_stage_pipeline_needs_no_layout_weights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(models.MODELS_DIR_VARIABLE, str(tmp_path))
    config = pipeline_config(shape=Shape.SINGLE_STAGE)

    async with Pipeline(config) as pipeline:
        assert isinstance(pipeline, Pipeline)


async def test_closing_a_pipeline_closes_its_engine_client() -> None:
    def engine(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing is sent")

    config = pipeline_config(shape=Shape.SINGLE_STAGE)
    async with Pipeline(config, transport=httpx.MockTransport(engine)) as pipeline:
        pass

    with pytest.raises(RuntimeError, match="closed"):
        await pipeline.parse(TWO_PAGES)


async def test_closing_a_pipeline_leaves_a_recogniser_it_was_given_alone() -> None:
    recogniser = scripted()
    async with Pipeline(
        pipeline_config(), layout=StandInLayout({}), recogniser=recogniser
    ) as pipeline:
        pass

    assert (await pipeline.parse(TWO_PAGES)).outcome is Outcome.SUCCEEDED


async def test_a_pipeline_given_a_recogniser_has_no_engine_to_wait_for() -> None:
    pipeline = Pipeline(
        pipeline_config(), layout=StandInLayout({}), recogniser=scripted()
    )

    # The configured engine does not exist, so asking it would not return.
    async with asyncio.timeout(5):
        await pipeline.wait_until_ready(timeout=60)
