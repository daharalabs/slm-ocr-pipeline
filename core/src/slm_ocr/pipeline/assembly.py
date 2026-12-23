"""Assembly: each page's regions and recognitions become a ``result.v1`` result.

A region whose label is configured with no recognition kind is not sent to the
recogniser. It stays an element, ``succeeded`` with empty ``text``: it claims
nothing to read, whatever the region holds, because the result has no way to say
"not read". ``docs/pipeline.md`` will say so.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from slm_ocr.pipeline.documents import DocumentPage
from slm_ocr.pipeline.layout import LabelMapping, Region
from slm_ocr.pipeline.markdown import to_markdown
from slm_ocr.pipeline.normalisation import without_math_delimiters
from slm_ocr.pipeline.recognition import (
    Recognition,
    RecognitionFailure,
    RecognitionKind,
)
from slm_ocr.result import (
    SCHEMA_VERSION,
    Element,
    ElementError,
    ElementStatus,
    ElementType,
    Page,
    Result,
    TextFormat,
)

# The text format a succeeded element of these types has to have, for one that
# was not read and so came with none.
_UNREAD_TEXT_FORMATS = {
    ElementType.TABLE: TextFormat.HTML,
    ElementType.FORMULA: TextFormat.LATEX,
}


@dataclass(frozen=True, kw_only=True)
class ReadRegion:
    """A region of a page, and what was read in it."""

    region: Region

    recognition: Recognition | None
    """``None`` if the region's label is not sent to the recogniser."""


@dataclass(frozen=True, kw_only=True)
class ReadPage:
    """A page and what was read on it.

    It holds the size of the page image and not the image, which the pipeline
    lets go of once the regions are cropped.
    """

    page: DocumentPage

    size: tuple[int, int]
    """The page image's width and height, in the pixels of the regions' boxes."""

    regions: Sequence[ReadRegion]


def _fractions(
    box: tuple[float, float, float, float], size: tuple[int, int]
) -> tuple[float, float, float, float]:
    """``box``, in the pixels of a page image of ``size``, as fractions of the
    page, clamped to it."""
    width, height = size
    x0, y0, x1, y1 = box

    def clamp(fraction: float) -> float:
        return min(max(fraction, 0.0), 1.0)

    return (
        clamp(x0 / width),
        clamp(y0 / height),
        clamp(x1 / width),
        clamp(y1 / height),
    )


def element_id(page_number: int, position: int) -> str:
    """The ID of the element at ``position`` in the reading order of page
    ``page_number``, both counted from 1."""
    return f"p{page_number}-{position}"


def assemble(
    pages: Iterable[ReadPage],
    label_mappings: Mapping[str, LabelMapping],
) -> Result:
    """The result of a document, from what was read on each of its pages.

    ``pages`` holds every page, in any order, and each page's regions in any
    order: the reading order is that of the regions' ``order`` within a page,
    and of page numbers between pages. ``label_mappings`` is
    ``LayoutConfig.label_mappings``, as it was when the regions were read.
    """
    pages = sorted(pages, key=lambda read_page: read_page.page.number)
    elements: list[Element] = []
    for read_page in pages:
        in_order = sorted(read_page.regions, key=lambda read: read.region.order)
        for position, read in enumerate(in_order, start=1):
            elements.append(
                _element(
                    read,
                    read_page,
                    label_mappings,
                    identifier=element_id(read_page.page.number, position),
                    reading_order=len(elements),
                )
            )
    return Result(
        schema_version=SCHEMA_VERSION,
        pages=tuple(
            Page(
                number=read_page.page.number,
                width=read_page.page.width,
                height=read_page.page.height,
                unit=read_page.page.unit,
            )
            for read_page in pages
        ),
        markdown=to_markdown(elements),
        elements=tuple(elements),
    )


def _element(
    read: ReadRegion,
    read_page: ReadPage,
    label_mappings: Mapping[str, LabelMapping],
    *,
    identifier: str,
    reading_order: int,
) -> Element:
    label = read.region.label
    if label is None:
        # A whole page, read by a single-stage recogniser.
        element_type, kind = ElementType.OTHER, RecognitionKind.PAGE
    else:
        mapping = label_mappings[label]
        element_type, kind = mapping.element_type, mapping.kind
    name = f"page {read_page.page.number}, region {read.region.order}"
    recognition = read.recognition
    if recognition is None and kind is not None:
        raise ValueError(f"{name} has no recognition")
    if recognition is not None and kind is None:
        raise ValueError(f"{name} is not to be read, and has a recognition")

    error = text = text_format = None
    if recognition is None:
        # Not sent to the recogniser, as the configuration asked: the element
        # keeps its place and box, with nothing read in it.
        text, text_format = "", _UNREAD_TEXT_FORMATS.get(element_type)
    elif isinstance(recognition, RecognitionFailure):
        error = ElementError(message=recognition.message)
    else:
        text, text_format = recognition.text, recognition.text_format
        if element_type is ElementType.FORMULA:
            text = without_math_delimiters(text)
    return Element(
        id=identifier,
        type=element_type,
        layout_label=label,
        page=read_page.page.number,
        bounding_box=_fractions(read.region.box, read_page.size),
        reading_order=reading_order,
        status=ElementStatus.SUCCEEDED if error is None else ElementStatus.FAILED,
        text=text,
        text_format=text_format,
        error=error,
    )
