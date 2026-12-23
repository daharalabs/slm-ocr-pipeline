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

from slm_ocr.pipeline.config import EngineConfig, PipelineConfig, Shape
from slm_ocr.pipeline.documents import DocumentConfig, PageImage
from slm_ocr.pipeline.layout import LayoutConfig, Region
from slm_ocr.pipeline.recognition import (
    RecognisedText,
    Recognition,
    RecognitionConfig,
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


ENGINE = EngineConfig(base_url="http://engine:8000", model="test/recogniser")
"""An engine that is never reached: a test that sends to it gives a transport."""


def pipeline_config(
    *,
    shape: Shape = Shape.TWO_STAGE,
    engine: EngineConfig = ENGINE,
    recognition: RecognitionConfig | None = None,
    documents: DocumentConfig | None = None,
    layout: LayoutConfig | None = None,
    concurrency: int = 32,
    page_images: int = 2,
) -> PipelineConfig:
    """A configuration of the defaults but for what a test names."""
    return PipelineConfig(
        engine=engine,
        recognition=recognition or RecognitionConfig(profile="glm-ocr"),
        documents=documents or DocumentConfig(),
        layout=layout or LayoutConfig(),
        shape=shape,
        concurrency=concurrency,
        page_images=page_images,
    )


def completion(content: str, finish_reason: str = "stop") -> dict[str, object]:
    """An engine's answer to a chat completion, as JSON."""
    return {
        "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }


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
    """A recogniser that answers each region as its table says.

    What it prepares of an image is its size, which is all it records of one.
    """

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

    @property
    def table(self) -> Mapping[RegionRef, Recognition]:
        """What it answers, by region."""
        return self._table

    def fail(self, ref: RegionRef, message: str) -> None:
        """Make the region at ``ref`` fail from now on."""
        self._table[ref] = RecognitionFailure(message=message, attempts=1)

    def prepare(self, image: Image.Image) -> bytes:
        return b"%d %d" % image.size

    async def recognise(
        self,
        payload: bytes,
        *,
        kind: RecognitionKind,
        element_type: ElementType,
        ref: RegionRef,
    ) -> Recognition:
        width, height = (int(side) for side in payload.split())
        self.calls.append(
            RecogniserCall(
                size=(width, height), kind=kind, element_type=element_type, ref=ref
            )
        )
        # A fault of the test, not a failed region, so it is raised.
        if ref not in self._table:
            raise AssertionError(f"no answer for page {ref.page}, region {ref.order}")
        return self._table[ref]


def small_pdf(pages: Sequence[str], size: int = 200) -> bytes:
    """A PDF with one square page of ``size`` points for each string, which is
    written on it in the text layer. Rendered at 72 DPI, a page is ``size``
    pixels a side."""
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    objects = [b"", b"", font]  # The catalogue, the page tree and the font.
    kids: list[int] = []
    for words in pages:
        content = f"BT /F1 6 Tf 10 {size - 20} Td ({words}) Tj ET".encode("ascii")
        length = f"<< /Length {len(content)} >>\nstream\n".encode("ascii")
        objects.append(length + content + b"\nendstream")
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {size} {size}] "
                f"/Resources << /Font << /F1 3 0 R >> >> "
                f"/Contents {len(objects)} 0 R >>"
            ).encode("ascii")
        )
        kids.append(len(objects))
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    references = " ".join(f"{kid} 0 R" for kid in kids)
    objects[1] = f"<< /Type /Pages /Kids [{references}] /Count {len(kids)} >>".encode(
        "ascii"
    )
    out = bytearray(b"%PDF-1.7\n")
    offsets: list[int] = []
    for number, content in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode("ascii") + content + b"\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode("ascii")
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode("ascii")
    out += f"startxref\n{start}\n%%EOF\n".encode("ascii")
    return bytes(out)


def grid_of_regions(count: int, label: str = "text", size: int = 200) -> list[Region]:
    """``count`` regions that do not touch, on a page image ``size`` pixels a
    side, in a grid of four across."""
    side = size // 4
    assert count <= 4 * 4
    return [
        Region(
            label=label,
            box=(
                column * side + 2,
                row * side + 2,
                (column + 1) * side - 2,
                (row + 1) * side - 2,
            ),
            score=0.9,
            order=order,
        )
        for order, (row, column) in enumerate(
            divmod(index, 4) for index in range(count)
        )
    ]
