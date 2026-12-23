"""Page triage: ``slm_ocr.pipeline.triage``."""

import time
from pathlib import Path

import pytest

from document_verdicts import ACCEPTED_FIXTURES
from slm_ocr.pipeline.documents import Document, DocumentPage, open_document
from slm_ocr.pipeline.triage import (
    PageTriage,
    RecogniseEveryPage,
    Triage,
    TriageDecision,
)

DOCUMENTS = Path(__file__).resolve().parent / "documents"


def opened(name: str) -> Document:
    return open_document((DOCUMENTS / name).read_bytes())


def triaged(name: str, triage: PageTriage | None = None) -> list[Triage]:
    """The triage of every page of a fixture, through the interface alone."""
    triage = triage or RecogniseEveryPage()
    document = opened(name)
    return [triage.triage(document, page) for page in document.pages]


@pytest.mark.parametrize("name", ["text-page.pdf", "sixteen-pages.pdf"])
def test_a_page_of_text_has_characters_and_next_to_no_picture(name: str) -> None:
    for triage in triaged(name):
        assert triage.signals.text_characters > 0
        assert triage.signals.image_coverage < 0.01
        assert not triage.signals.from_image


def test_a_picture_only_page_has_no_characters_and_full_coverage() -> None:
    (triage,) = triaged("scanned-page.pdf")

    assert triage.signals.text_characters == 0
    assert triage.signals.image_coverage == 1.0
    assert not triage.signals.from_image


@pytest.mark.parametrize(
    "name",
    [
        "exif-orientation-6.jpg",
        "transparent.png",
        "cmyk.jpg",
        "grey-16-bit.png",
        "palette.png",
    ],
)
def test_an_image_documents_page_is_all_picture_and_says_so(name: str) -> None:
    (triage,) = triaged(name)

    assert triage.signals.from_image
    assert triage.signals.text_characters == 0
    assert triage.signals.image_coverage == 1.0


@pytest.mark.parametrize("name", [path.name for path in ACCEPTED_FIXTURES])
def test_every_page_is_sent_to_be_recognised(name: str) -> None:
    decisions = [triage.decision for triage in triaged(name)]

    assert decisions == [TriageDecision.RECOGNISE] * len(opened(name).pages)


class ReadsPage:
    """A stand-in triage that decides to read one page directly."""

    def __init__(self, number: int) -> None:
        self._number = number

    def triage(self, document: Document, page: DocumentPage) -> Triage:
        signals = RecogniseEveryPage().triage(document, page).signals
        direct = page.number == self._number
        return Triage(
            decision=TriageDecision.READ_DIRECTLY
            if direct
            else TriageDecision.RECOGNISE,
            signals=signals,
        )


def test_the_interface_carries_a_decision_to_read_a_page_directly() -> None:
    decisions = [triage.decision for triage in triaged("two-sizes.pdf", ReadsPage(2))]

    assert decisions == [TriageDecision.RECOGNISE, TriageDecision.READ_DIRECTLY]


def test_the_signals_of_16_pages_take_under_100_ms(
    capsys: pytest.CaptureFixture[str],
) -> None:
    document = opened("sixteen-pages.pdf")
    triage = RecogniseEveryPage()

    start = time.perf_counter()
    results = [triage.triage(document, page) for page in document.pages]
    seconds = time.perf_counter() - start

    # Shown in the log of a run that passes too.
    with capsys.disabled():
        print(f"\npage triage of {len(results)} pages took {seconds * 1000:.1f} ms")
    assert len(results) == 16
    assert seconds < 0.1
