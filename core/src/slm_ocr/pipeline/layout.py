"""**Layout detection**: finding and labelling the regions of a page.

``LayoutDetector`` is the interface. ``LayoutConfig.label_mappings`` says what
each label of PP-DocLayoutV3 becomes, and ``LABEL_TABLE`` what it says unless
told otherwise.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol, Self

from pydantic import Field, field_validator

from slm_ocr.pipeline._model import ConfigModel
from slm_ocr.pipeline.documents import PageImage
from slm_ocr.pipeline.recognition import RecognitionKind
from slm_ocr.result import ElementType


class LabelMapping(ConfigModel):
    """What a region with one label becomes."""

    element_type: ElementType = Field(strict=False)

    kind: RecognitionKind | None = Field(strict=False)
    """What the region is read as; ``None`` if it is not sent to the
    recogniser. It has no default, so that no region goes unread by omission.

    The element of a region that is not sent is ``succeeded`` with empty
    ``text``. It claims nothing to read, whatever the region holds: the result
    has no way to say "not read". ``docs/pipeline.md`` will say so."""


def _text(element_type: ElementType) -> LabelMapping:
    return LabelMapping(element_type=element_type, kind=RecognitionKind.TEXT)


_FORMULA = LabelMapping(element_type=ElementType.FORMULA, kind=RecognitionKind.FORMULA)

LABEL_TABLE: Mapping[str, LabelMapping] = MappingProxyType(
    {
        "abstract": _text(ElementType.PARAGRAPH),
        "algorithm": _text(ElementType.CODE),
        "aside_text": _text(ElementType.OTHER),
        "chart": _text(ElementType.FIGURE),
        "content": _text(ElementType.OTHER),  # A table of contents.
        "display_formula": _FORMULA,
        "doc_title": _text(ElementType.TITLE),
        "figure_title": _text(ElementType.CAPTION),
        "footer": _text(ElementType.PAGE_FOOTER),
        "footer_image": _text(ElementType.PAGE_FOOTER),
        "footnote": _text(ElementType.FOOTNOTE),
        "formula_number": _text(ElementType.OTHER),
        "header": _text(ElementType.PAGE_HEADER),
        "header_image": _text(ElementType.PAGE_HEADER),
        "image": _text(ElementType.FIGURE),
        "inline_formula": _FORMULA,
        "number": _text(ElementType.PAGE_NUMBER),
        "paragraph_title": _text(ElementType.SECTION_HEADING),
        "reference": _text(ElementType.PARAGRAPH),
        "reference_content": _text(ElementType.PARAGRAPH),
        "seal": _text(ElementType.FIGURE),
        "table": LabelMapping(
            element_type=ElementType.TABLE, kind=RecognitionKind.TABLE
        ),
        "text": _text(ElementType.PARAGRAPH),
        "vertical_text": _text(ElementType.PARAGRAPH),
        "vision_footnote": _text(ElementType.FOOTNOTE),
    }
)


def _check_label(label: str) -> None:
    if label not in LABEL_TABLE:
        raise ValueError(f"{label!r} is not a layout label")


@dataclass(frozen=True, kw_only=True)
class Region:
    """An area of a page image, or the whole of it."""

    label: str | None
    """The layout model's label, a key of ``LABEL_TABLE`` and so of
    ``LayoutConfig.label_mappings``; ``None`` for a whole page, which no layout
    detection labelled."""

    box: tuple[float, float, float, float]
    """``(x0, y0, x1, y1)`` in the page image's pixels, origin top left. As a
    detector returns it, it can reach past the page or be empty."""

    score: float | None
    """The detector's confidence in [0, 1]; ``None`` for a whole page."""

    order: int
    """The position in the page's reading order, lower first. No two regions of
    a page share one; positions need not be consecutive."""

    def __post_init__(self) -> None:
        if self.label is not None:
            _check_label(self.label)

    @classmethod
    def whole_page(cls, page_image: PageImage) -> Self:
        width, height = page_image.image.size
        return cls(label=None, box=(0, 0, width, height), score=None, order=0)


class LayoutDetector(Protocol):
    """Finds the regions of a page image."""

    def detect(self, page_image: PageImage) -> Sequence[Region]:
        """The regions of ``page_image``, as the model sees them: thresholds and
        the removal of duplicate and nested boxes come after.

        It blocks, so the pipeline calls it in a worker thread, from more than
        one at a time when parses run concurrently.
        """
        ...


class LayoutConfig(ConfigModel):
    """How layout detection runs, what is kept of what it finds, and what that
    becomes."""

    label_mappings: dict[str, LabelMapping] = Field(
        default_factory=lambda: dict(LABEL_TABLE)
    )
    """What each label becomes. A mapping given for a label takes the place of
    ``LABEL_TABLE``'s; every other label keeps the table's, so this always has
    all of them."""

    score_threshold: float = Field(default=0.3, ge=0, le=1)
    """A region that scores less is dropped."""

    label_score_thresholds: dict[str, float] = Field(default_factory=dict[str, float])
    """Thresholds of their own for the labels named."""

    duplicate_iou_same_label: float = Field(default=0.6, ge=0, le=1)
    duplicate_iou_other_label: float = Field(default=0.98, ge=0, le=1)
    """Two boxes that overlap this much (intersection over union) are one."""

    reference_containment: float = Field(default=0.8, ge=0, le=1)
    """How much of a ``reference_content`` box lies inside a ``reference`` box
    for the latter to be dropped."""

    containment: float = Field(default=0.8, ge=0, le=1)
    """How much of a box lies inside a larger one for it to be dropped."""

    max_image_area_landscape: float = Field(default=0.82, ge=0, le=1)
    max_image_area_portrait: float = Field(default=0.93, ge=0, le=1)
    """An ``image`` box over more of the page than this is dropped when the page
    has other regions."""

    threads: int | None = Field(default=None, ge=1)
    """The threads layout detection uses; ``None`` leaves it to the runtime."""

    @field_validator("label_mappings")
    @classmethod
    def _over_the_table(
        cls, mappings: dict[str, LabelMapping]
    ) -> dict[str, LabelMapping]:
        for label in mappings:
            _check_label(label)
        return {**LABEL_TABLE, **mappings}

    @field_validator("label_score_thresholds")
    @classmethod
    def _labels_exist(cls, thresholds: dict[str, float]) -> dict[str, float]:
        for label, threshold in thresholds.items():
            _check_label(label)
            if not 0 <= threshold <= 1:
                raise ValueError(f"the threshold of {label!r} is not in [0, 1]")
        return thresholds
