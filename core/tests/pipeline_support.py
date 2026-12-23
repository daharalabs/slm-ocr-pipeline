"""Stand-ins for layout detection and recognition (C26).

The stand-in layout detector returns the regions written in a JSON file, and the
scripted recogniser answers from a table keyed by page and region. A region is
named by its page number and its position in the page's reading order.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

from PIL import Image

from slm_ocr.pipeline.documents import PageImage
from slm_ocr.pipeline.layout import Region
from slm_ocr.pipeline.recognition import (
    RecognisedText,
    Recognition,
    RecognitionFailure,
    RecognitionKind,
    RegionRef,
)
from slm_ocr.result import ElementType, TextFormat


def load_json(path: Path) -> Any:
    """The JSON in ``path``. A key written twice in one object is refused, where
    the parser would keep the last and drop the others."""

    def keys_once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for key, value in pairs:
            if key in found:
                raise ValueError(f"{path.name}: the key {key!r} is written twice")
            found[key] = value
        return found

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=keys_once)


class StandInLayout:
    """A layout detector that returns the regions it was given for each page.

    A page it has no regions for is blank. Two regions of a page with one
    ``order`` are refused.
    """

    def __init__(self, regions: Mapping[int, Sequence[Region]]) -> None:
        for page, found in regions.items():
            orders: set[int] = set()
            for region in found:
                if region.order in orders:
                    raise ValueError(
                        f"page {page} has two regions of order {region.order}"
                    )
                orders.add(region.order)
        self._regions = regions

    @classmethod
    def from_file(cls, path: Path) -> Self:
        """From ``{"<page>": [{"label", "box", "score"}, ...]}``, the boxes in
        the page image's pixels. A region's ``order`` is its position in the
        list, unless it says otherwise."""
        pages = load_json(path)
        return cls(
            {
                int(page): [
                    Region(**{"order": order} | entry | {"box": tuple(entry["box"])})
                    for order, entry in enumerate(entries)
                ]
                for page, entries in pages.items()
            }
        )

    def detect(self, page_image: PageImage) -> list[Region]:
        return list(self._regions.get(page_image.page.number, ()))


@dataclass(frozen=True, kw_only=True)
class RecogniserCall:
    """What the scripted recogniser was asked once."""

    size: tuple[int, int]
    """Of the image it was given."""

    kind: RecognitionKind
    element_type: ElementType
    ref: RegionRef


class ScriptedRecogniser:
    """A recogniser that answers each region as its table says."""

    def __init__(
        self,
        table: Mapping[RegionRef, Recognition]
        | Sequence[tuple[RegionRef, Recognition]],
    ) -> None:
        """A table given as pairs is refused if it names a region twice."""
        self._table: dict[RegionRef, Recognition] = {}
        for ref, answer in table if isinstance(table, Sequence) else table.items():
            if ref in self._table:
                raise ValueError(f"page {ref.page}, region {ref.order} has two answers")
            self._table[ref] = answer
        self.calls: list[RecogniserCall] = []

    @classmethod
    def from_file(cls, path: Path) -> Self:
        """From a list of ``{"page", "order", "text", "text_format"}``, or for a
        region that fails ``{"page", "order", "failure", "cut_off"}``."""
        table: list[tuple[RegionRef, Recognition]] = []
        for entry in load_json(path):
            ref = RegionRef(entry.pop("page"), entry.pop("order"))
            if "failure" in entry:
                message = entry.pop("failure")
                failure = RecognitionFailure(message=message, attempts=1, **entry)
                table.append((ref, failure))
            else:
                if "text_format" in entry:
                    entry["text_format"] = TextFormat(entry["text_format"])
                table.append((ref, RecognisedText(attempts=1, **entry)))
        return cls(table)

    def fail(self, ref: RegionRef, message: str) -> None:
        """Make the region at ``ref`` fail from now on."""
        self._table[ref] = RecognitionFailure(message=message, attempts=1)

    async def recognise(
        self,
        image: Image.Image,
        *,
        kind: RecognitionKind,
        element_type: ElementType,
        ref: RegionRef,
    ) -> Recognition:
        self.calls.append(
            RecogniserCall(
                size=image.size, kind=kind, element_type=element_type, ref=ref
            )
        )
        # A fault of the test, not a failed region, so it is raised.
        if ref not in self._table:
            raise AssertionError(f"no answer for page {ref.page}, region {ref.order}")
        return self._table[ref]
