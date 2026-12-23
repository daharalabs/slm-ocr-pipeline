"""The stand-ins for layout detection and recognition (C26), and the interfaces
they stand in for."""

import asyncio
import json
from pathlib import Path

import pytest
from PIL import Image

from pipeline_support import RecogniserCall, ScriptedRecogniser, StandInLayout
from slm_ocr.pipeline.documents import (
    Document,
    DocumentPage,
    PageImage,
    SourceKind,
    open_document,
)
from slm_ocr.pipeline.layout import LayoutDetector, Region
from slm_ocr.pipeline.recognition import (
    RecognisedText,
    Recogniser,
    Recognition,
    RecognitionFailure,
    RecognitionKind,
    RegionRef,
)
from slm_ocr.pipeline.triage import PageTriage, Triage, TriageDecision, TriageSignals
from slm_ocr.result import ElementType, PageUnit, TextFormat

DOCUMENTS = Path(__file__).resolve().parent / "documents"


def page_image(number: int) -> PageImage:
    page = DocumentPage(
        number=number,
        width=100,
        height=100,
        unit=PageUnit.PIXEL,
        source=SourceKind.IMAGE,
    )
    return PageImage(page, Image.new("RGB", (100, 100)))


def recognise(recogniser: Recogniser, ref: RegionRef) -> Recognition:
    return asyncio.run(
        recogniser.recognise(
            recogniser.prepare(Image.new("RGB", (8, 8))),
            kind=RecognitionKind.TEXT,
            element_type=ElementType.TITLE,
            ref=ref,
        )
    )


def test_the_stand_in_layout_returns_the_regions_of_its_file(tmp_path: Path) -> None:
    path = tmp_path / "regions.json"
    path.write_text(
        json.dumps(
            {
                "1": [
                    {"label": "doc_title", "box": [1, 2, 30, 8], "score": 0.9},
                    {"label": "table", "box": [1, 10, 90, 40], "score": 0.8},
                ],
                "2": [{"label": "text", "box": [0, 0, 5, 5], "score": 1, "order": 3}],
            }
        ),
        encoding="utf-8",
    )
    detector: LayoutDetector = StandInLayout.from_file(path)

    assert detector.detect(page_image(1)) == [
        Region(label="doc_title", box=(1, 2, 30, 8), score=0.9, order=0),
        Region(label="table", box=(1, 10, 90, 40), score=0.8, order=1),
    ]
    assert detector.detect(page_image(2)) == [
        Region(label="text", box=(0, 0, 5, 5), score=1, order=3)
    ]
    assert detector.detect(page_image(3)) == []  # A blank page.


def test_the_stand_in_layout_refuses_a_key_it_does_not_know(tmp_path: Path) -> None:
    path = tmp_path / "regions.json"
    path.write_text(
        '{"1": [{"label": "text", "box": [0, 0, 1, 1], "score": 1, "odrer": 1}]}',
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match="odrer"):
        StandInLayout.from_file(path)


def test_the_stand_in_layout_refuses_two_regions_of_one_order(tmp_path: Path) -> None:
    region = {"label": "text", "box": [0, 0, 1, 1], "score": 1}
    path = tmp_path / "regions.json"
    # The second says the order that the first has by its position.
    path.write_text(
        json.dumps({"2": [region, region | {"order": 0}]}), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="page 2 has two regions of order 0"):
        StandInLayout.from_file(path)
    with pytest.raises(ValueError, match="page 1 has two regions of order 4"):
        StandInLayout(
            {1: [Region(label="text", box=(0, 0, 1, 1), score=1, order=4)] * 2}
        )


def test_two_pages_can_have_regions_of_one_order() -> None:
    region = Region(label="text", box=(0, 0, 1, 1), score=1, order=0)
    detector = StandInLayout({1: [region], 2: [region]})

    assert detector.detect(page_image(2)) == [region]


def test_the_scripted_recogniser_refuses_a_region_answered_twice(
    tmp_path: Path,
) -> None:
    path = tmp_path / "recognitions.json"
    path.write_text(
        json.dumps(
            [
                {"page": 1, "order": 0, "text": "A title"},
                {"page": 1, "order": 0, "text": "A paragraph"},
            ]
        ),
        encoding="utf-8",
    )
    answer = (RegionRef(3, 2), RecognisedText(text="A", attempts=1))

    with pytest.raises(ValueError, match="page 1, region 0 has two answers"):
        ScriptedRecogniser.from_file(path)
    with pytest.raises(ValueError, match="page 3, region 2 has two answers"):
        ScriptedRecogniser([answer, answer])


def test_the_scripted_recogniser_answers_by_page_and_region(tmp_path: Path) -> None:
    path = tmp_path / "recognitions.json"
    path.write_text(
        json.dumps(
            [
                {"page": 1, "order": 0, "text": "A title"},
                {
                    "page": 1,
                    "order": 1,
                    "text": "<td>",
                    "text_format": "html",
                },
                {"page": 2, "order": 0, "failure": "cut off", "cut_off": True},
            ]
        ),
        encoding="utf-8",
    )
    recogniser: Recogniser = ScriptedRecogniser.from_file(path)

    assert recognise(recogniser, RegionRef(1, 0)) == RecognisedText(
        text="A title", attempts=1
    )
    assert recognise(recogniser, RegionRef(1, 1)) == RecognisedText(
        text="<td>", text_format=TextFormat.HTML, attempts=1
    )
    assert recognise(recogniser, RegionRef(2, 0)) == RecognitionFailure(
        message="cut off", cut_off=True, attempts=1
    )


def test_a_region_can_be_made_to_fail() -> None:
    ref = RegionRef(1, 0)
    recogniser = ScriptedRecogniser({ref: RecognisedText(text="A", attempts=1)})

    recogniser.fail(ref, "the engine rejected the request")

    assert recognise(recogniser, ref) == RecognitionFailure(
        message="the engine rejected the request", attempts=1
    )


def test_the_scripted_recogniser_records_what_it_was_asked() -> None:
    recogniser = ScriptedRecogniser(
        {RegionRef(1, 0): RecognisedText(text="", attempts=1)}
    )

    recognise(recogniser, RegionRef(1, 0))

    assert recogniser.calls == [
        RecogniserCall(
            size=(8, 8),
            kind=RecognitionKind.TEXT,
            element_type=ElementType.TITLE,
            ref=RegionRef(1, 0),
        )
    ]


def test_a_region_the_script_does_not_have_is_a_fault_of_the_test() -> None:
    with pytest.raises(AssertionError, match="page 1, region 0"):
        recognise(ScriptedRecogniser({}), RegionRef(1, 0))


@pytest.mark.parametrize(
    ("message", "attempts"), [("", 1), ("failed", 0)], ids=["no-message", "no-attempt"]
)
def test_a_failure_has_a_message_and_an_attempt(message: str, attempts: int) -> None:
    with pytest.raises(ValueError, match="needs"):
        RecognitionFailure(message=message, attempts=attempts)


def test_a_recognised_text_has_an_attempt() -> None:
    with pytest.raises(ValueError, match="needs"):
        RecognisedText(text="A", attempts=0)


def test_a_triage_is_a_decision_with_its_signals() -> None:
    class ReadDirectly:
        def triage(self, document: Document, page: DocumentPage) -> Triage:
            return Triage(
                decision=TriageDecision.READ_DIRECTLY,
                signals=TriageSignals(
                    text_characters=7, image_coverage=0, from_image=False
                ),
            )

    triage: PageTriage = ReadDirectly()
    document = open_document((DOCUMENTS / "two-sizes.pdf").read_bytes())

    decided = triage.triage(document, document.pages[0])

    assert decided.decision is TriageDecision.READ_DIRECTLY
    assert decided.signals.text_characters == 7


def test_a_key_written_twice_in_a_stand_ins_file_is_refused(tmp_path: Path) -> None:
    # The JSON parser would otherwise keep the last one and say nothing.
    regions = tmp_path / "regions.json"
    regions.write_text('{"1": [], "2": [], "1": []}', encoding="utf-8")
    answers = tmp_path / "recognitions.json"
    answers.write_text(
        '[{"page": 1, "order": 0, "text": "A", "text": "B"}]', encoding="utf-8"
    )

    with pytest.raises(ValueError, match="the key '1' is written twice"):
        StandInLayout.from_file(regions)
    with pytest.raises(ValueError, match="the key 'text' is written twice"):
        ScriptedRecogniser.from_file(answers)
