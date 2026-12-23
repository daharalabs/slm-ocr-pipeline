"""What the pipeline holds and sends at once (C24, C29), and what a cancelled or
broken parse leaves behind."""

import asyncio
import threading
import weakref
from collections.abc import Callable, Mapping

import pytest
from PIL import Image

from pipeline_support import (
    StandInLayout,
    grid_of_regions,
    pipeline_config,
    small_pdf,
)
from slm_ocr.pipeline import parsing
from slm_ocr.pipeline.config import PipelineConfig, Shape
from slm_ocr.pipeline.documents import Document, DocumentConfig, PageImage
from slm_ocr.pipeline.layout import Region
from slm_ocr.pipeline.parsing import Outcome, Pipeline
from slm_ocr.pipeline.recognition import (
    RecognisedText,
    Recogniser,
    Recognition,
    RecognitionKind,
    RegionRef,
    crop_region,
)
from slm_ocr.result import ElementType

pytestmark = pytest.mark.anyio

FIFTY_PAGES = small_pdf([f"page {number}" for number in range(1, 51)])


def every_page(regions: int, pages: int = 50) -> Mapping[int, list[Region]]:
    return {number: grid_of_regions(regions) for number in range(1, pages + 1)}


class GatedRecogniser:
    """Holds every call until the gate opens, and counts those in flight."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.calls = 0
        self.in_flight = 0
        self.peak = 0

    async def recognise(
        self,
        image: Image.Image,
        *,
        kind: RecognitionKind,
        element_type: ElementType,
        ref: RegionRef,
    ) -> Recognition:
        self.calls += 1
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            await self.gate.wait()
            await asyncio.sleep(0)
        finally:
            self.in_flight -= 1
        return RecognisedText(text="read", attempts=1)


def config(
    concurrency: int = 32, page_images: int = 2, shape: Shape = Shape.TWO_STAGE
) -> PipelineConfig:
    return pipeline_config(
        documents=DocumentConfig(dpi=72),
        concurrency=concurrency,
        page_images=page_images,
        shape=shape,
    )


def pipeline_of(
    recogniser: Recogniser,
    regions: Mapping[int, list[Region]],
    concurrency: int = 32,
    page_images: int = 2,
) -> Pipeline:
    return Pipeline(
        config(concurrency, page_images),
        layout=StandInLayout(regions),
        recogniser=recogniser,
    )


async def until(condition: Callable[[], bool]) -> None:
    """Wait for ``condition``, however slow the machine."""
    async with asyncio.timeout(30):
        while not condition():
            await asyncio.sleep(0.01)


async def settle(reading: Callable[[], object], quiet: float = 0.3) -> None:
    """Wait until what ``reading`` returns has not changed for ``quiet``
    seconds."""
    async with asyncio.timeout(30):
        last, since = reading(), asyncio.get_running_loop().time()
        while asyncio.get_running_loop().time() - since < quiet:
            await asyncio.sleep(0.02)
            if (now := reading()) != last:
                last, since = now, asyncio.get_running_loop().time()


@pytest.mark.parametrize("limit", [1, 32, 512])
async def test_the_requests_in_flight_reach_the_limit_and_never_pass_it(
    limit: int,
) -> None:
    recogniser = GatedRecogniser()
    pipeline = pipeline_of(recogniser, every_page(12), concurrency=limit)

    parse = asyncio.create_task(pipeline.parse(FIFTY_PAGES))
    await until(lambda: recogniser.in_flight >= limit)
    await settle(lambda: recogniser.calls)
    assert recogniser.in_flight == limit
    recogniser.gate.set()
    outcome = await parse

    assert recogniser.peak == limit
    assert recogniser.calls == 600
    assert outcome.result is not None
    assert len(outcome.result.elements) == 600


async def test_two_parses_at_once_on_one_pipeline_share_the_limit() -> None:
    recogniser = GatedRecogniser()
    pipeline = pipeline_of(recogniser, every_page(12), concurrency=32)

    parses = [asyncio.create_task(pipeline.parse(FIFTY_PAGES)) for _ in range(2)]
    await until(lambda: recogniser.in_flight >= 32)
    await settle(lambda: recogniser.calls)
    assert recogniser.in_flight == 32
    recogniser.gate.set()
    outcomes = await asyncio.gather(*parses)

    assert recogniser.peak == 32
    assert recogniser.calls == 1200
    assert [outcome.outcome for outcome in outcomes] == [Outcome.SUCCEEDED] * 2


class Alive:
    """The images made that are still referred to, and the most there ever
    were at once."""

    def __init__(self) -> None:
        self.made = 0
        self.now = 0
        self.most = 0
        self._lock = threading.Lock()

    def track(self, image: Image.Image) -> None:
        with self._lock:
            self.made += 1
            self.now += 1
            self.most = max(self.most, self.now)
        weakref.finalize(image, self._gone)

    def _gone(self) -> None:
        with self._lock:
            self.now -= 1


@pytest.fixture
def page_images(monkeypatch: pytest.MonkeyPatch) -> Alive:
    """Every page image rasterised."""
    alive = Alive()
    render = Document.render

    def tracked(document: Document, number: int) -> PageImage:
        page_image = render(document, number)
        alive.track(page_image.image)
        return page_image

    monkeypatch.setattr(Document, "render", tracked)
    return alive


@pytest.fixture
def crops(monkeypatch: pytest.MonkeyPatch) -> Alive:
    """Every crop cut out of a page image."""
    alive = Alive()

    def tracked(
        image: Image.Image,
        box: tuple[float, float, float, float],
        *,
        margin: int = 0,
    ) -> Image.Image:
        crop = crop_region(image, box, margin=margin)
        alive.track(crop)
        return crop

    monkeypatch.setattr(parsing, "crop_region", tracked)
    return alive


async def test_while_recognition_is_blocked_few_pages_are_rasterised(
    page_images: Alive, crops: Alive
) -> None:
    recogniser = GatedRecogniser()
    pipeline = pipeline_of(recogniser, every_page(3), concurrency=8, page_images=2)

    parse = asyncio.create_task(pipeline.parse(FIFTY_PAGES))
    await until(lambda: recogniser.in_flight >= 8 and crops.made >= 9)
    await settle(lambda: (recogniser.calls, page_images.made, crops.made))

    assert recogniser.in_flight == 8
    # Three crops a page: after the third page, nine wait or are being read.
    assert 3 <= page_images.made <= 5
    assert 9 <= crops.now <= 15
    assert page_images.most <= 2

    recogniser.gate.set()
    outcome = await parse

    assert outcome.outcome is Outcome.SUCCEEDED
    assert page_images.made == 50
    assert crops.made == 150
    assert page_images.most <= 2
    assert crops.most <= 15
    assert (page_images.now, crops.now) == (0, 0)


class HoldsTheFirstRegion(GatedRecogniser):
    """Reads every region but the first of each page, which waits."""

    async def recognise(
        self,
        image: Image.Image,
        *,
        kind: RecognitionKind,
        element_type: ElementType,
        ref: RegionRef,
    ) -> Recognition:
        if ref.order > 0:
            return RecognisedText(text="read", attempts=1)
        return await super().recognise(
            image, kind=kind, element_type=element_type, ref=ref
        )


async def test_a_crop_is_let_go_as_soon_as_it_has_been_read(crops: Alive) -> None:
    recogniser = HoldsTheFirstRegion()
    pipeline = pipeline_of(recogniser, every_page(12), concurrency=8, page_images=2)

    parse = asyncio.create_task(pipeline.parse(FIFTY_PAGES))
    await until(lambda: recogniser.in_flight >= 8)
    await settle(lambda: (recogniser.calls, crops.made))

    # The eight that wait, and no more than the crops of two pages beside them,
    # not all the crops of the eight pages that have one waiting.
    assert crops.made >= 8 * 12
    assert crops.now <= 8 + 2 * 12

    recogniser.gate.set()
    assert (await parse).outcome is Outcome.SUCCEEDED


async def test_a_single_stage_page_is_its_own_crop(page_images: Alive) -> None:
    recogniser = GatedRecogniser()
    pipeline = Pipeline(
        config(concurrency=4, page_images=2, shape=Shape.SINGLE_STAGE),
        recogniser=recogniser,
    )

    parse = asyncio.create_task(pipeline.parse(FIFTY_PAGES))
    await until(lambda: recogniser.in_flight >= 4)
    await settle(lambda: (recogniser.calls, page_images.made))

    # The page images that wait are crops in recognition, which the limit on
    # requests bounds, not the limit on page images.
    assert recogniser.in_flight == 4
    assert page_images.now <= 4 + 2

    recogniser.gate.set()
    outcome = await parse

    assert outcome.outcome is Outcome.SUCCEEDED
    assert page_images.made == 50
    assert page_images.most <= 4 + 2
    assert page_images.now == 0


class WaitingLayout(StandInLayout):
    """Detects page 2 only once something of page 1 has been read, which the
    recogniser holds back until this detection is under way."""

    def __init__(self) -> None:
        super().__init__(every_page(1, pages=2))
        self.detecting = threading.Event()
        self.recognised = threading.Event()

    def detect(self, page_image: PageImage) -> list[Region]:
        if page_image.page.number == 2:
            self.detecting.set()
            assert self.recognised.wait(10), "layout detection blocked recognition"
        return super().detect(page_image)


class WaitingRecogniser(GatedRecogniser):
    def __init__(self, layout: WaitingLayout) -> None:
        super().__init__()
        self.gate.set()
        self.layout = layout

    async def recognise(
        self,
        image: Image.Image,
        *,
        kind: RecognitionKind,
        element_type: ElementType,
        ref: RegionRef,
    ) -> Recognition:
        async with asyncio.timeout(10):
            while not self.layout.detecting.is_set():
                await asyncio.sleep(0.01)
        self.layout.recognised.set()
        return await super().recognise(
            image, kind=kind, element_type=element_type, ref=ref
        )


async def test_recognition_goes_on_while_the_next_page_is_being_detected() -> None:
    layout = WaitingLayout()
    pipeline = Pipeline(config(), layout=layout, recogniser=WaitingRecogniser(layout))

    outcome = await pipeline.parse(small_pdf(["one", "two"]))

    assert outcome.outcome is Outcome.SUCCEEDED


async def test_cancelling_a_parse_cancels_its_requests_and_leaves_no_task() -> None:
    recogniser = GatedRecogniser()
    pipeline = pipeline_of(recogniser, every_page(3), concurrency=8)
    before = asyncio.all_tasks()

    parse = asyncio.create_task(pipeline.parse(FIFTY_PAGES))
    await until(lambda: recogniser.in_flight == 8)
    parse.cancel()
    with pytest.raises(asyncio.CancelledError):
        await parse

    assert recogniser.in_flight == 0
    assert asyncio.all_tasks() == before


class BreaksOnce(GatedRecogniser):
    """Raises on the last region of the second page, while the others wait."""

    async def recognise(
        self,
        image: Image.Image,
        *,
        kind: RecognitionKind,
        element_type: ElementType,
        ref: RegionRef,
    ) -> Recognition:
        if ref == RegionRef(2, 2):
            raise KeyError("a bug")
        return await super().recognise(
            image, kind=kind, element_type=element_type, ref=ref
        )


async def test_a_bug_in_one_request_cancels_the_others_and_leaves_no_task() -> None:
    recogniser = BreaksOnce()
    pipeline = pipeline_of(recogniser, every_page(3))
    before = asyncio.all_tasks()

    async with asyncio.timeout(30):
        with pytest.raises(KeyError, match="a bug"):
            await pipeline.parse(FIFTY_PAGES)

    assert recogniser.in_flight == 0
    assert asyncio.all_tasks() == before


async def test_the_slots_of_a_cancelled_parse_are_free_for_the_next() -> None:
    recogniser = GatedRecogniser()
    pipeline = pipeline_of(recogniser, every_page(3, pages=3), concurrency=4)
    data = small_pdf(["one", "two", "three"])

    first = asyncio.create_task(pipeline.parse(data))
    await until(lambda: recogniser.in_flight == 4)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    recogniser.gate.set()
    async with asyncio.timeout(10):
        outcome = await pipeline.parse(data)

    assert outcome.outcome is Outcome.SUCCEEDED
