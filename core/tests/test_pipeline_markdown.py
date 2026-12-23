"""Markdown from elements (C27)."""

import pytest

from slm_ocr.pipeline.markdown import page_markdown, to_markdown
from slm_ocr.result import (
    Element,
    ElementError,
    ElementStatus,
    ElementType,
    TextFormat,
)


def element(
    element_type: ElementType,
    text: str,
    *,
    label: str | None = None,
    text_format: TextFormat | None = None,
    page: int = 1,
    order: int = 0,
) -> Element:
    return Element(
        id=f"p{page}-{order + 1}",
        type=element_type,
        layout_label=label,
        page=page,
        bounding_box=(0, 0, 1, 1),
        reading_order=order,
        status=ElementStatus.SUCCEEDED,
        text=text,
        text_format=text_format,
    )


def failed(element_type: ElementType, *, page: int = 1, order: int = 0) -> Element:
    return Element(
        id=f"p{page}-{order + 1}",
        type=element_type,
        page=page,
        bounding_box=(0, 0, 1, 1),
        reading_order=order,
        status=ElementStatus.FAILED,
        error=ElementError(message="the engine did not answer"),
    )


@pytest.mark.parametrize(
    ("element_type", "text", "text_format", "markdown"),
    [
        (ElementType.TITLE, "A report", None, "# A report"),
        (ElementType.SECTION_HEADING, "1. Method", None, "## 1. Method"),
        (ElementType.TITLE, "A report\nin two lines", None, "# A report in two lines"),
        (ElementType.LIST_ITEM, "an item", None, "- an item"),
        (ElementType.LIST_ITEM, "an item\ngoes on", None, "- an item\n  goes on"),
        (ElementType.PARAGRAPH, "Some text.\n", None, "Some text."),
        (ElementType.CAPTION, "Table 1", None, "Table 1"),
        (ElementType.FIGURE, "Output, 2026", None, "Output, 2026"),
        (ElementType.OTHER, "(1)", None, "(1)"),
        (
            ElementType.TABLE,
            "| a |\n|---|\n| 1 |",
            TextFormat.MARKDOWN,
            "| a |\n|---|\n| 1 |",
        ),
        (
            ElementType.TABLE,
            '<table><tr><th colspan="2">a</th></tr></table>',
            TextFormat.HTML,
            '<table><tr><th colspan="2">a</th></tr></table>',
        ),
        (ElementType.FORMULA, "x^2", TextFormat.LATEX, "$$\nx^2\n$$"),
        (ElementType.CODE, "def f():\n    pass", None, "```\ndef f():\n    pass\n```"),
        (ElementType.CODE, "  indented\n", None, "```\n  indented\n```"),
    ],
)
def test_each_type_has_its_markdown(
    element_type: ElementType,
    text: str,
    text_format: TextFormat | None,
    markdown: str,
) -> None:
    assert to_markdown([element(element_type, text, text_format=text_format)]) == (
        markdown + "\n"
    )


def test_blocks_are_in_reading_order_with_a_blank_line_between() -> None:
    elements = [
        element(ElementType.PARAGRAPH, "Second.", order=5),
        element(ElementType.TITLE, "First", order=2),
    ]

    assert to_markdown(elements) == "# First\n\nSecond.\n"


@pytest.mark.parametrize(
    "element_type",
    [ElementType.FIGURE, ElementType.TITLE, ElementType.CODE, ElementType.LIST_ITEM],
)
def test_an_element_with_no_text_leaves_nothing(element_type: ElementType) -> None:
    elements = [
        element(ElementType.PARAGRAPH, "A"),
        element(element_type, " \n", order=1),
        element(ElementType.PARAGRAPH, "B", order=2),
    ]

    assert to_markdown(elements) == "A\n\nB\n"


def test_no_elements_are_an_empty_string() -> None:
    assert to_markdown([]) == ""


def test_a_failed_element_is_a_comment() -> None:
    elements = [
        element(ElementType.PARAGRAPH, "A"),
        failed(ElementType.TABLE, order=1),
    ]

    assert to_markdown(elements) == "A\n\n<!-- element p1-2 failed -->\n"


@pytest.mark.parametrize(
    ("element_type", "label"),
    [
        (ElementType.PAGE_HEADER, "header"),
        (ElementType.PAGE_HEADER, "header_image"),
        (ElementType.PAGE_HEADER, None),
        (ElementType.PAGE_FOOTER, "footer"),
        (ElementType.PAGE_FOOTER, "footer_image"),
        (ElementType.PAGE_NUMBER, "number"),
        (ElementType.FOOTNOTE, "footnote"),
        (ElementType.FOOTNOTE, None),
        (ElementType.OTHER, "aside_text"),
        # By its label, whatever the configuration made of it.
        (ElementType.PARAGRAPH, "aside_text"),
    ],
)
def test_page_furniture_is_left_out(
    element_type: ElementType, label: str | None
) -> None:
    elements = [element(element_type, "furniture", label=label)]

    assert to_markdown(elements) == ""


def test_the_note_under_a_table_stays() -> None:
    note = element(ElementType.FOOTNOTE, "Unaudited.", label="vision_footnote")

    assert to_markdown([note]) == "Unaudited.\n"


def test_failed_page_furniture_is_left_out_too() -> None:
    assert to_markdown([failed(ElementType.PAGE_HEADER)]) == ""


def test_one_page_has_its_own_elements_only() -> None:
    elements = [
        element(ElementType.PARAGRAPH, "one", page=1, order=0),
        failed(ElementType.PARAGRAPH, page=2, order=1),
        element(ElementType.PARAGRAPH, "three", page=3, order=2),
    ]

    assert page_markdown(elements, 1) == "one\n"
    assert page_markdown(elements, 2) == "<!-- element p2-2 failed -->\n"
    assert page_markdown(elements, 4) == ""
