"""Assembly: each page's regions and recognitions become a ``result.v1`` result."""

import pytest
from PIL import Image

from slm_ocr.pipeline.assembly import ReadPage, ReadRegion, assemble
from slm_ocr.pipeline.documents import DocumentPage, PageImage, SourceKind
from slm_ocr.pipeline.layout import (
    LABEL_TABLE,
    LabelMapping,
    LayoutConfig,
    Region,
)
from slm_ocr.pipeline.recognition import (
    RecognisedText,
    RecognitionFailure,
    RecognitionKind,
)
from slm_ocr.result import (
    Element,
    ElementError,
    ElementStatus,
    ElementType,
    Page,
    PageUnit,
    TextFormat,
)


def document_page(number: int = 1) -> DocumentPage:
    return DocumentPage(
        number=number,
        width=612,
        height=792,
        unit=PageUnit.POINT,
        source=SourceKind.PDF,
    )


def region(label: str | None, order: int = 0, box: tuple[float, ...] = ()) -> Region:
    x0, y0, x1, y1 = box or (100, 200, 300, 400)
    return Region(label=label, box=(x0, y0, x1, y1), score=0.9, order=order)


def read(text: str, label: str | None = "text", order: int = 0) -> ReadRegion:
    return ReadRegion(
        region=region(label, order), recognition=RecognisedText(text=text, attempts=1)
    )


def read_page(*regions: ReadRegion, number: int = 1) -> ReadPage:
    return ReadPage(page=document_page(number), size=(1000, 2000), regions=regions)


def test_a_recognised_region_becomes_an_element() -> None:
    result = assemble([read_page(read("Output rose."))], LABEL_TABLE)

    assert result.pages == (Page(number=1, width=612, height=792, unit=PageUnit.POINT),)
    assert result.elements == (
        Element(
            id="p1-1",
            type=ElementType.PARAGRAPH,
            layout_label="text",
            page=1,
            bounding_box=(0.1, 0.1, 0.3, 0.2),
            reading_order=0,
            status=ElementStatus.SUCCEEDED,
            text="Output rose.",
        ),
    )
    assert result.schema_version == "1.0.0"
    assert result.markdown == "Output rose.\n"


def test_reading_order_runs_through_the_document_page_by_page() -> None:
    # Neither the pages nor a page's regions need to arrive in order, and a
    # page's positions need not be consecutive.
    second = read_page(read("third", order=2), number=2)
    first = read_page(read("second", order=7), read("first", order=3))

    result = assemble([second, first], LABEL_TABLE)

    assert [page.number for page in result.pages] == [1, 2]
    assert [
        (element.id, element.page, element.reading_order, element.text)
        for element in result.elements
    ] == [
        ("p1-1", 1, 0, "first"),
        ("p1-2", 1, 1, "second"),
        ("p2-1", 2, 2, "third"),
    ]


def test_a_box_that_reaches_past_the_page_is_clamped_to_it() -> None:
    answered = ReadRegion(
        region=region("text", box=(-5, -0.5, 1200, 2000.5)),
        recognition=RecognisedText(text="A", attempts=1),
    )

    (element,) = assemble([read_page(answered)], LABEL_TABLE).elements

    assert element.bounding_box == (0, 0, 1, 1)


@pytest.mark.parametrize(
    "box",
    [
        (10, 10, 10, 50),
        (10, 50, 90, 10),
        (1001, 10, 1100, 50),
        (10, -20, 90, -1),
    ],
    ids=["no-width", "upside-down", "right-of-the-page", "above-the-page"],
)
def test_an_empty_box_is_never_in_a_result(box: tuple[float, ...]) -> None:
    # Layout post-processing drops such a region, so one that gets here is a bug.
    answered = ReadRegion(
        region=region("text", box=box),
        recognition=RecognisedText(text="A", attempts=1),
    )

    with pytest.raises(ValueError, match="a bounding box needs"):
        assemble([read_page(answered)], LABEL_TABLE)


def test_a_failed_region_is_a_failed_element_with_no_text() -> None:
    failed = ReadRegion(
        region=region("table"),
        recognition=RecognitionFailure(
            message="the response was cut off at the token limit",
            cut_off=True,
            attempts=1,
        ),
    )

    (element,) = assemble([read_page(failed)], LABEL_TABLE).elements

    assert element.status is ElementStatus.FAILED
    assert element.type is ElementType.TABLE
    assert element.error == ElementError(
        message="the response was cut off at the token limit"
    )
    assert (element.text, element.text_format) == (None, None)


def test_the_text_format_is_the_recognitions() -> None:
    table = ReadRegion(
        region=region("table"),
        recognition=RecognisedText(
            text="| a |\n|---|\n| 1 |", text_format=TextFormat.MARKDOWN, attempts=1
        ),
    )

    (element,) = assemble([read_page(table)], LABEL_TABLE).elements

    assert element.text == "| a |\n|---|\n| 1 |"
    assert element.text_format is TextFormat.MARKDOWN


def test_a_whole_page_is_one_other_element_with_the_whole_page_as_its_box() -> None:
    page = document_page()
    whole = Region.whole_page(PageImage(page, Image.new("RGB", (1000, 2000))))
    answered = ReadRegion(
        region=whole,
        recognition=RecognisedText(
            text="# Note\n", text_format=TextFormat.MARKDOWN, attempts=1
        ),
    )

    (element,) = assemble([read_page(answered)], LABEL_TABLE).elements

    assert element.type is ElementType.OTHER
    assert element.layout_label is None
    assert element.bounding_box == (0, 0, 1, 1)
    assert element.text_format is TextFormat.MARKDOWN


@pytest.mark.parametrize(
    ("label", "element_type", "text_format"),
    [
        ("image", ElementType.FIGURE, None),
        ("table", ElementType.TABLE, TextFormat.HTML),
        ("display_formula", ElementType.FORMULA, TextFormat.LATEX),
    ],
)
def test_a_region_that_is_not_read_is_an_element_with_empty_text(
    label: str, element_type: ElementType, text_format: TextFormat | None
) -> None:
    unread = LabelMapping(element_type=element_type, kind=None)
    config = LayoutConfig(label_mappings={label: unread})

    (element,) = assemble(
        [read_page(ReadRegion(region=region(label), recognition=None))],
        config.label_mappings,
    ).elements

    assert element.status is ElementStatus.SUCCEEDED
    assert element.type is element_type
    assert (element.text, element.text_format) == ("", text_format)


def test_the_configured_mapping_gives_the_element_type() -> None:
    config = LayoutConfig(
        label_mappings={
            "text": LabelMapping(
                element_type=ElementType.LIST_ITEM, kind=RecognitionKind.TEXT
            )
        }
    )

    (element,) = assemble([read_page(read("A"))], config.label_mappings).elements

    assert element.type is ElementType.LIST_ITEM


@pytest.mark.parametrize(
    "broken",
    [
        ReadRegion(region=region("text"), recognition=None),
        ReadRegion(region=region(None), recognition=None),
    ],
    ids=["region", "whole-page"],
)
def test_a_region_to_be_read_without_a_recognition_is_a_bug(
    broken: ReadRegion,
) -> None:
    with pytest.raises(ValueError, match="page 1, region 0 has no recognition"):
        assemble([read_page(broken)], LABEL_TABLE)


def test_a_recognition_of_a_region_that_is_not_read_is_a_bug() -> None:
    config = LayoutConfig(
        label_mappings={
            "text": LabelMapping(element_type=ElementType.PARAGRAPH, kind=None)
        }
    )

    with pytest.raises(ValueError, match="page 1, region 0 is not to be read"):
        assemble([read_page(read("A"))], config.label_mappings)


@pytest.mark.parametrize(
    ("given", "latex"),
    [
        ("x^2", "x^2"),
        ("$$x^2$$", "x^2"),
        ("\\[x^2\\]", "x^2"),
        ("$x^2$", "x^2"),
        ("\\(x^2\\)", "x^2"),
        ("\\[\n$$\nx^2\n$$\n\\]", "x^2"),  # Wrapped twice (P4).
        ("  $$ x^2 $$\n", "x^2"),
        ("$$$$", ""),
        # Every pair goes, side by side too.
        ("$a$ + $b$", "a + b"),
        ("$$a$$ = $$b$$", "a = b"),
        ("\\(a\\) + \\[b\\]", "a + b"),
        # An escaped dollar is printed, and delimiters inside braces are LaTeX's.
        ("\\text{\\$5}", "\\text{\\$5}"),
        ("$\\$$", "\\$"),
        ("$\\text{if $x > 0$}$", "\\text{if $x > 0$}"),
        # A delimiter with no partner is printed text.
        ("$a", "$a"),
        ("a \\) + $b$", "a \\) + b"),
        ("\\[ $x \\]", "$x"),
        # A blank line would end the block the formula is shown in.
        ("$a$\n\n$b$", "a\nb"),
        # A brace that is never closed does not keep the pair around it all.
        ("$\\frac{a$", "\\frac{a"),
    ],
)
def test_a_formula_is_latex_without_math_delimiters(given: str, latex: str) -> None:
    formula = ReadRegion(
        region=region("display_formula"),
        recognition=RecognisedText(
            text=given, text_format=TextFormat.LATEX, attempts=1
        ),
    )

    (element,) = assemble([read_page(formula)], LABEL_TABLE).elements

    assert element.text == latex


def test_only_a_formula_loses_math_delimiters() -> None:
    (element,) = assemble([read_page(read("$x$"))], LABEL_TABLE).elements

    assert element.text == "$x$"
