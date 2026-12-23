"""**Layout detection**: finding and labelling the regions of a page.

``LayoutDetector`` is the interface, and ``postprocess`` what is kept of what it
returns. ``LayoutConfig.label_mappings`` says what each label of PP-DocLayoutV3
becomes, and ``LABEL_TABLE`` what it says unless told otherwise.

The order and thresholds of ``postprocess`` follow the layout post-processing of
the GLM-OCR SDK (Apache-2.0); see ``NOTICE``.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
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

    @field_validator("kind")
    @classmethod
    def _not_a_whole_page(cls, kind: RecognitionKind | None) -> RecognitionKind | None:
        if kind is RecognitionKind.PAGE:
            raise ValueError("a region cannot be read as a page")
        return kind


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


Box = tuple[float, float, float, float]

# Not dropped for lying inside another box: a picture, a chart or a seal is read
# apart from the text around it.
_FIGURES = frozenset({"image", "chart", "seal"})

_INLINE_FORMULA = "inline_formula"


def postprocess(
    regions: Sequence[Region], page_size: tuple[int, int], config: LayoutConfig
) -> list[Region]:
    """What is read of the ``regions`` a detector found on a page image of
    ``page_size`` pixels, width first, in reading order.

    In turn: regions scoring under their threshold are dropped; boxes are clamped
    to the page, and those with no area on it dropped; of two boxes that are one,
    the higher score is kept; a ``reference`` list whose entries were found is
    dropped; an ``image`` as large as the page is dropped if anything else is
    there; and a box lying inside another is dropped, as is an inline formula
    lying inside any other region.
    """
    width, height = page_size
    found = [region for region in regions if _scores_enough(region, config)]
    found = [
        clamped
        for region in found
        if (clamped := _clamped(region, width, height)) is not None
    ]
    found = _without_duplicates(found, config)
    found = _without_listed_references(found, config.reference_containment)
    found = _without_page_sized_images(found, width, height, config)
    found = _without_contained(found, config.containment)
    return sorted(found, key=lambda region: region.order)


def _score(region: Region) -> float:
    return 1.0 if region.score is None else region.score


def _scores_enough(region: Region, config: LayoutConfig) -> bool:
    threshold = config.label_score_thresholds.get(
        region.label or "", config.score_threshold
    )
    return _score(region) >= threshold


def _clamped(region: Region, width: int, height: int) -> Region | None:
    """``region`` with its box on the page, or ``None`` if none of it is."""
    if not all(map(math.isfinite, region.box)):
        return None
    x0, y0, x1, y1 = region.box
    box = (max(x0, 0), max(y0, 0), min(x1, width), min(y1, height))
    if not (box[2] > box[0] and box[3] > box[1]):
        return None
    return replace(region, box=box)


def _area(box: Box) -> float:
    return (box[2] - box[0]) * (box[3] - box[1])


def _intersection(first: Box, second: Box) -> float:
    width = min(first[2], second[2]) - max(first[0], second[0])
    height = min(first[3], second[3]) - max(first[1], second[1])
    return max(width, 0) * max(height, 0)


def _iou(first: Box, second: Box) -> float:
    """The intersection of two boxes over their union."""
    shared = _intersection(first, second)
    return shared / (_area(first) + _area(second) - shared)


def _inside(inner: Box, outer: Box) -> float:
    """How much of ``inner`` lies inside ``outer``."""
    return _intersection(inner, outer) / _area(inner)


def _without_duplicates(regions: list[Region], config: LayoutConfig) -> list[Region]:
    kept: list[Region] = []
    for region in sorted(regions, key=lambda r: (-_score(r), r.order)):
        if not any(
            _iou(region.box, other.box)
            >= (
                config.duplicate_iou_same_label
                if region.label == other.label
                else config.duplicate_iou_other_label
            )
            for other in kept
        ):
            kept.append(region)
    return kept


def _without_listed_references(
    regions: list[Region], containment: float
) -> list[Region]:
    """``regions`` without the ``reference`` boxes that hold an entry found on
    its own, so that the list is not read twice."""
    entries = [r for r in regions if r.label == "reference_content"]
    return [
        region
        for region in regions
        if region.label != "reference"
        or not any(_inside(entry.box, region.box) >= containment for entry in entries)
    ]


def _without_page_sized_images(
    regions: list[Region], width: int, height: int, config: LayoutConfig
) -> list[Region]:
    """``regions`` without an ``image`` over nearly all of the page, which would
    swallow the rest; kept if there is nothing else."""
    limit = (
        config.max_image_area_landscape
        if width > height
        else config.max_image_area_portrait
    ) * (width * height)
    others = [r for r in regions if r.label != "image" or _area(r.box) <= limit]
    return others or regions


def _without_contained(regions: list[Region], containment: float) -> list[Region]:
    """``regions`` without the boxes that lie inside another, and without the
    inline formulas that are read with a region around them."""
    given_way: list[Region] = []
    while True:
        kept = _outermost([r for r in regions if r not in given_way], containment)
        # An inline formula inside another region that stays is read with it.
        others = [r for r in kept if r.label != _INLINE_FORMULA]
        inside = [
            region
            for region in kept
            if region.label == _INLINE_FORMULA
            and any(_inside(region.box, other.box) >= containment for other in others)
        ]
        if not inside:
            return kept
        # It takes nothing with it, so what was dropped for it is judged again.
        given_way += inside


def _outermost(regions: list[Region], containment: float) -> list[Region]:
    """``regions`` without those that lie inside another that is kept."""
    # Larger boxes first, so that a box is only dropped for one that is kept.
    kept: list[Region] = []
    for region in sorted(
        regions,
        key=lambda r: (-_area(r.box), r.label == _INLINE_FORMULA, -_score(r), r.order),
    ):
        if region.label in _FIGURES or not any(
            _covers(other, region, containment) for other in kept
        ):
            kept.append(region)
    return kept


def _covers(other: Region, region: Region, containment: float) -> bool:
    """Whether ``region`` is dropped for ``other``, a box at least as large."""
    if _inside(region.box, other.box) < containment:
        return False
    # Where each holds the other, it is the inline formula that gives way.
    return not (
        other.label == _INLINE_FORMULA
        and region.label != _INLINE_FORMULA
        and _inside(other.box, region.box) >= containment
    )
