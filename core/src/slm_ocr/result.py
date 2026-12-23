"""The result of one job, as ``contracts/result.v1.schema.json`` describes it.

The schema holds producers to one version's closed list of element types and
fields. These types read as a consumer: an element type they do not know is
``other``, and a field they do not know is ignored, so that a result from a newer
minor version still parses (``contracts/README.md``).

Parsing also runs the semantic check, the rules JSON Schema cannot express:
pages are numbered 1 to n in order, element IDs and reading-order positions are
unique, every element is on a page of the document, and ``x0 < x1`` and
``y0 < y1``.
"""

from collections import Counter
from collections.abc import Iterable
from enum import StrEnum
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

SCHEMA_VERSION = "1.0.0"
"""The version a producer built on these types writes."""

# Any version 1: a newer minor version must still parse.
_VERSION_1 = r"^1\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"


class ElementType(StrEnum):
    """What kind of content an element is."""

    TITLE = "title"
    SECTION_HEADING = "section_heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE = "table"
    FORMULA = "formula"
    FIGURE = "figure"
    CAPTION = "caption"
    PAGE_HEADER = "page_header"
    PAGE_FOOTER = "page_footer"
    PAGE_NUMBER = "page_number"
    FOOTNOTE = "footnote"
    CODE = "code"
    OTHER = "other"


class ElementStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class TextFormat(StrEnum):
    """The markup of an element's text."""

    HTML = "html"
    MARKDOWN = "markdown"
    LATEX = "latex"


class PageUnit(StrEnum):
    POINT = "point"
    """1/72 inch, for a PDF page."""
    PIXEL = "pixel"
    """For an image."""


_TEXT_FORMATS = {
    ElementType.TABLE: (TextFormat.HTML, TextFormat.MARKDOWN),
    ElementType.FORMULA: (TextFormat.LATEX,),
}


def _is_none(value: object) -> bool:
    return value is None


def _whole_float_as_int(value: object) -> object:
    # JSON Schema counts 1.0 as an integer; strict mode does not.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


Integer = Annotated[int, BeforeValidator(_whole_float_as_int)]
"""A whole number, as JSON Schema's ``integer`` reads it."""


class _Model(BaseModel):
    # Strict, so that "1" or true is not read as a number.
    model_config = ConfigDict(
        frozen=True, strict=True, extra="ignore", allow_inf_nan=False
    )


Fraction = Annotated[float, Field(ge=0, le=1)]
"""A position as a fraction of the page, or a confidence."""

# Strict mode would ask for a tuple, and JSON has only arrays.
BoundingBox = Annotated[
    tuple[Fraction, Fraction, Fraction, Fraction], Field(strict=False)
]
"""``(x0, y0, x1, y1)`` as fractions of the page as displayed, origin top left."""


class Page(_Model):
    number: Integer = Field(ge=1)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    unit: PageUnit = Field(strict=False)


class ElementError(_Model):
    message: str = Field(min_length=1)


class Element(_Model):
    """One typed piece of a document.

    An absent optional field stays absent when the element is dumped: the schema
    has no nulls.
    """

    id: str = Field(min_length=1)
    type: ElementType = Field(strict=False)
    layout_label: str | None = Field(default=None, min_length=1, exclude_if=_is_none)
    page: Integer = Field(ge=1)
    bounding_box: BoundingBox
    reading_order: Integer = Field(ge=0)
    status: ElementStatus = Field(strict=False)
    text: str | None = Field(default=None, exclude_if=_is_none)
    text_format: TextFormat | None = Field(
        default=None, strict=False, exclude_if=_is_none
    )
    confidence: Fraction | None = Field(default=None, exclude_if=_is_none)
    error: ElementError | None = Field(default=None, exclude_if=_is_none)

    @field_validator("type", mode="before")
    @classmethod
    def _read_an_unknown_type_as_other(cls, value: object) -> object:
        if isinstance(value, str) and value not in ElementType:
            return ElementType.OTHER
        return value

    @model_validator(mode="after")
    def _status_decides_the_fields(self) -> Self:
        if self.status is ElementStatus.FAILED:
            if self.error is None:
                raise ValueError("a failed element has an error")
            if (self.text, self.text_format, self.confidence) != (None, None, None):
                raise ValueError(
                    "a failed element has no text, text format or confidence"
                )
            return self
        if self.error is not None:
            raise ValueError("a succeeded element has no error")
        if self.text is None:
            raise ValueError("a succeeded element has text")
        allowed = _TEXT_FORMATS.get(self.type)
        if allowed is not None:
            if self.text_format not in allowed:
                raise ValueError(
                    f"the text format of a {self.type} is {' or '.join(allowed)}"
                )
        # `other` may carry one: a whole page read by a single-stage recogniser,
        # or a newer type read as `other`.
        elif self.text_format is not None and self.type is not ElementType.OTHER:
            raise ValueError("only a table, a formula or other has a text format")
        return self


def _repeated[T](values: Iterable[T]) -> list[T]:
    return [value for value, count in Counter(values).items() if count > 1]


class Result(_Model):
    """The result of one job."""

    schema_version: str = Field(pattern=_VERSION_1)
    # Tuples, so that what the semantic check passed cannot be changed afterwards.
    # Strict mode would ask for tuples, and JSON has only arrays.
    pages: tuple[Page, ...] = Field(strict=False)
    markdown: str
    elements: tuple[Element, ...] = Field(strict=False)

    # Not Field(min_length=1): on a tuple, pydantic also reports "not 0 items" when
    # the only page is invalid.
    @field_validator("pages")
    @classmethod
    def _has_a_page(cls, pages: tuple[Page, ...]) -> tuple[Page, ...]:
        if not pages:
            raise ValueError("a document has at least one page")
        return pages

    @model_validator(mode="after")
    def _semantic_check(self) -> Self:
        numbers = [page.number for page in self.pages]
        misnumbered = [
            (number, expected)
            for expected, number in enumerate(numbers, start=1)
            if number != expected
        ]
        broken = [
            # The first is enough: one missing page shifts all that follow.
            *(
                "pages must be numbered 1 to n in order: "
                f"found page {number} where page {expected} belongs"
                for number, expected in misnumbered[:1]
            ),
            *(
                f"element IDs must be unique: {element_id!r}"
                for element_id in _repeated(element.id for element in self.elements)
            ),
            *(
                f"reading-order positions must be unique: {position}"
                for position in _repeated(
                    element.reading_order for element in self.elements
                )
            ),
        ]
        for element in self.elements:
            name = f"element {element.id!r}"
            if element.page not in numbers:
                broken.append(
                    f"{name} is on page {element.page}, which is not in the document"
                )
            x0, y0, x1, y1 = element.bounding_box
            if x0 >= x1:
                broken.append(f"{name}: a bounding box needs x0 < x1")
            if y0 >= y1:
                broken.append(f"{name}: a bounding box needs y0 < y1")
        if broken:
            raise ValueError("; ".join(broken))
        return self
