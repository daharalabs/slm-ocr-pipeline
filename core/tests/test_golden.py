"""Golden files for assembly and Markdown (C26).

Each case under ``golden/`` is a document, the regions the stand-in layout
detector finds on its pages and the texts the scripted recogniser reads in them,
with the result and the Markdown that have to come out. After a change meant to
alter them, rewrite them with ``pytest --update-golden`` and read the diff.

A case's files:

- ``case.json``: the document, as a path from the repository root, and the shape
  of the pipeline;
- ``layout.json``: the regions, for a two-stage case (``StandInLayout``);
- ``recognitions.json``: the texts and failures (``ScriptedRecogniser``);
- ``expected.json`` and ``expected.md``: the result and its Markdown.
"""

import asyncio
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator

from golden_support import check_golden
from markdown_support import PARSERS, check_safe, comments, tokens
from pipeline_support import (
    ScriptedRecogniser,
    StandInLayout,
    load_json,
    pipeline_config,
)
from slm_ocr.pipeline.config import Shape
from slm_ocr.pipeline.documents import open_document
from slm_ocr.pipeline.markdown import page_markdown, to_markdown
from slm_ocr.pipeline.parsing import Pipeline
from slm_ocr.result import ElementStatus, ElementType, PageUnit, Result

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = Path(__file__).resolve().parent / "golden"
CASES = sorted(path.name for path in GOLDEN.iterdir() if path.is_dir())
SCHEMA: Validator = Draft202012Validator(
    json.loads(
        (ROOT / "contracts" / "result.v1.schema.json").read_text(encoding="utf-8")
    )
)


def run_case(name: str) -> Result:
    """What ``parse`` makes of the case's document, in the shape it was written
    for, with the stand-ins in place of the layout model and the recogniser."""
    case = GOLDEN / name
    spec = load_json(case / "case.json")
    data = (ROOT / spec["document"]).read_bytes()
    recogniser = ScriptedRecogniser.from_file(case / "recognitions.json")
    shape = Shape(spec["shape"])
    layout = None
    if shape is Shape.TWO_STAGE:
        layout = StandInLayout.from_file(case / "layout.json")
        numbers = {str(page.number) for page in open_document(data).pages}
        assert set(load_json(case / "layout.json")) <= numbers
    config = pipeline_config(shape=shape)
    pipeline = Pipeline(config, layout=layout, recogniser=recogniser)
    outcome = asyncio.run(pipeline.parse(data))
    # An answer that no region asked for would be a mistake in the case.
    assert len(recogniser.calls) == len(load_json(case / "recognitions.json"))
    assert outcome.result is not None
    return outcome.result


def expected(name: str) -> Result:
    text = (GOLDEN / name / "expected.json").read_bytes()
    return Result.model_validate_json(text)


def expected_markdown(name: str) -> str:
    return (GOLDEN / name / "expected.md").read_bytes().decode()


def test_the_cases() -> None:
    assert CASES == [
        "blank-page",
        "exif-jpeg",
        "failed-region",
        "figures",
        "formula-delimiters",
        "page-furniture",
        "raw-html-and-links",
        "rotated-page",
        "single-stage",
        "table-html",
        "table-markdown",
        "two-columns",
        "two-pages",
    ]


@pytest.mark.parametrize("name", CASES)
def test_a_case_gives_its_golden_files(name: str, update_golden: bool) -> None:
    result = run_case(name)

    dumped = json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False)
    check_golden(GOLDEN / name / "expected.json", f"{dumped}\n", update=update_golden)
    check_golden(GOLDEN / name / "expected.md", result.markdown, update=update_golden)


@pytest.mark.parametrize("name", CASES)
def test_a_golden_result_satisfies_the_contract(name: str) -> None:
    committed = json.loads((GOLDEN / name / "expected.json").read_bytes())

    SCHEMA.validate(committed)
    result = expected(name)  # Parsing runs the semantic check.

    assert result.markdown == expected_markdown(name)
    assert to_markdown(result.elements) == expected_markdown(name)


@pytest.mark.parametrize("name", CASES)
def test_no_golden_case_renders_a_failed_element_as_empty_text(name: str) -> None:
    result = expected(name)

    for element in result.elements:
        if element.status is ElementStatus.FAILED:
            assert element.text is None
            assert element.error is not None
            assert f"<!-- element {element.id} failed -->" in comments(result.markdown)


@pytest.mark.parametrize("name", CASES)
def test_no_golden_markdown_holds_html_or_a_link(name: str) -> None:
    check_safe(expected_markdown(name))


def test_the_failed_region_case() -> None:
    result = expected("failed-region")

    failed = [e for e in result.elements if e.status is ElementStatus.FAILED]
    assert [(e.id, e.type, e.text) for e in failed] == [
        ("p1-2", ElementType.PARAGRAPH, None),
        ("p1-4", ElementType.TABLE, None),
    ]
    assert [e.error.message for e in failed if e.error] == [
        "the engine did not answer within 120 s",
        "the response was cut off at the token limit",
    ]
    assert comments(result.markdown) == [
        "<!-- element p1-2 failed -->",
        "<!-- element p1-4 failed -->",
    ]


def test_page_furniture_is_elements_and_not_markdown() -> None:
    result = expected("page-furniture")
    texts = {element.layout_label: element.text for element in result.elements}

    furniture = [
        "header",
        "header_image",
        "footer",
        "footer_image",
        "number",
        "footnote",
        "aside_text",
    ]
    assert set(texts) == {*furniture, "vision_footnote", "text"}
    for label in furniture:
        assert texts[label]
        assert str(texts[label]) not in result.markdown
    assert str(texts["vision_footnote"]) in result.markdown


def test_reading_order_runs_across_pages() -> None:
    result = expected("two-pages")

    assert [(e.page, e.reading_order) for e in result.elements] == [
        (1, 0),
        (1, 1),
        (2, 2),
        (2, 3),
    ]
    assert page_markdown(result.elements, 2) in result.markdown


def test_the_rotated_pages_boxes_are_fractions_of_the_page_as_displayed() -> None:
    result = expected("rotated-page")

    (page,) = result.pages
    assert (page.width, page.height, page.unit) == (842, 595, PageUnit.POINT)
    # The square of the fixture, 40 points a side, 20 from the top and left as
    # displayed (core/scripts/make_documents.py).
    square = result.elements[0]
    assert square.bounding_box == pytest.approx(
        (20 / 842, 20 / 595, 60 / 842, 60 / 595), abs=0.001
    )


def test_the_exif_jpegs_boxes_are_fractions_of_the_page_as_displayed() -> None:
    result = expected("exif-jpeg")

    (page,) = result.pages
    assert (page.width, page.height, page.unit) == (200, 300, PageUnit.PIXEL)
    assert result.elements[0].bounding_box == (0, 0, 64 / 200, 64 / 300)


def test_a_single_stage_page_is_one_element() -> None:
    result = expected("single-stage")

    assert [(e.type, e.layout_label, e.bounding_box) for e in result.elements] == [
        (ElementType.OTHER, None, (0, 0, 1, 1)),
        (ElementType.OTHER, None, (0, 0, 1, 1)),
    ]


def test_recognised_html_and_links_stay_text() -> None:
    result = expected("raw-html-and-links")

    check_safe(result.markdown)
    # The failed element after the unclosed comment is still marked.
    assert comments(result.markdown) == ["<!-- element p1-4 failed -->"]
    inline = [
        child.content
        for token in tokens(PARSERS[0].parse(result.markdown))
        if token.type == "inline"
        for child in token.children or []
        if child.type == "text"
    ]
    # One run of text, so one math span.
    assert "Here $a< b$ holds." in inline
    # The elements keep what was recognised; escaping it is the Markdown's.
    assert result.elements[1].text == "<script>alert(1)</script>"


def test_golden_files_are_written_only_when_asked(
    pytestconfig: pytest.Config, update_golden: bool
) -> None:
    assert update_golden == ("--update-golden" in pytestconfig.invocation_params.args)


@pytest.mark.parametrize("before", ["old\n", None], ids=["differs", "missing"])
def test_without_the_option_no_golden_file_is_written(
    tmp_path: Path, before: str | None
) -> None:
    path = tmp_path / "expected.md"
    if before is not None:
        path.write_bytes(before.encode())

    with pytest.raises(AssertionError, match="--update-golden"):
        check_golden(path, "new\n", update=False)

    assert (path.read_bytes().decode() if path.exists() else None) == before
    check_golden(path, "new\n", update=True)
    check_golden(path, "new\n", update=False)
