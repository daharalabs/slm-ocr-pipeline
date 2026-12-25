"""Write the fixture in OmniDocBench's format under
``benchmarks/tests/fixtures/omnidocbench/`` (C125).

Every page is made here and every annotation written here, so the fixture's
licence is the project's own: nothing is copied from the dataset. Run it from
anywhere with
``uv run --locked python benchmarks/scripts/make_omnidocbench_fixture.py``.
"""

import json
import sys
from io import BytesIO
from pathlib import Path
from typing import Any

from slm_ocr.pipeline.documents import DocumentConfig, open_document

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "core" / "scripts"))

import make_documents as documents  # noqa: E402 - found by the line above

FIXTURE = _ROOT / "benchmarks" / "tests" / "fixtures" / "omnidocbench"

# Under 1 MB a page, and large enough for layout detection to read.
_DPI = 100

_VARIANCE = r"\sigma^{2} = \frac{1}{n} \sum_{i=1}^{n} (x_i - \mu)^{2}"
_MEAN = r"\mu = (x_{1} + ... + x_{n}) / n"
_RATE = r"r = p / (t_{end} - t_{start})"


def _annotation(
    anno_id: int, category: str, order: int | None, **content: str
) -> dict[str, Any]:
    annotation: dict[str, Any] = {
        "anno_id": anno_id,
        "category_type": category,
        "ignore": False,
        "poly": [0, 0, 0, 0, 0, 0, 0, 0],
        **content,
    }
    if order is not None:
        annotation["order"] = order
    return annotation


def _page(
    name: str, size: tuple[int, int], layout: str, annotations: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "layout_dets": annotations,
        "extra": {"relation": []},
        "page_info": {
            "page_attribute": {
                "data_source": "fixture",
                "language": "english",
                "layout": layout,
                "special_issue": [],
            },
            "page_no": 0,
            "width": size[0],
            "height": size[1],
            "image_path": name,
        },
    }


def _paragraph(lines: list[str]) -> str:
    return " ".join(lines)


def _table_html(rows: list[list[str]]) -> str:
    cells = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f"<table>{cells}</table>"


def _text_page_annotations() -> list[dict[str, Any]]:
    """What ``make_documents.text_page`` draws, in reading order."""
    left, right = documents.LEFT_COLUMN, documents.RIGHT_COLUMN
    table = documents.TABLE
    items: list[tuple[str, dict[str, str]]] = [
        ("title", {"text": "Reading a Page Region by Region"}),
        ("title", {"text": "1. Finding the regions"}),
        ("text_block", {"text": _paragraph(left[0])}),
        ("text_block", {"text": _paragraph(left[1])}),
        ("title", {"text": "2. Reading them"}),
        ("text_block", {"text": _paragraph(right[0])}),
        ("text_block", {"text": _paragraph(right[1])}),
        (
            "table_caption",
            {"text": "Table 1. Time spent in each step for one document."},
        ),
        ("table", {"html": _table_html(table)}),
        ("text_block", {"text": "The spread of the times is their variance:"}),
        ("equation_isolated", {"latex": f"$$\n{_VARIANCE}\n$$"}),
        ("equation_caption", {"text": "(1)"}),
        (
            "text_block",
            {
                "text": _paragraph(
                    [
                        "Here the times of n pages are compared with their mean. A "
                        "large value",
                        "says that some pages take much longer than others, which is "
                        "what",
                        "decides how many of them are worth working on at once.",
                    ]
                )
            },
        ),
        ("page_number", {"text": "1"}),
    ]
    return [
        _annotation(number, category, number, **content)
        for number, (category, content) in enumerate(items, start=1)
    ]


_MATH_INTRO = [
    "The mean of the times of the pages is found first, and every page",
    "is then compared with it.",
]
_MATH_OUTRO = [
    "The rate of a run is the pages it read divided by the seconds",
    "between the first page's start and the last page's end.",
]
_MATH_TABLE = [["Run", "Pages"], ["First", "40"], ["Second", "88"]]


def _math_page() -> bytes:
    """A page of one column: text, two displayed formulas and a small table."""
    content = documents.text(72, 770, "Timing a Run", 20, "F2")
    content += documents.lines(72, 730, _MATH_INTRO)
    content += documents.text(230, 660, "m", 16, "F4")
    content += documents.text(242, 660, " = (x", 16)
    content += documents.text(275, 656, "1", 9)
    content += documents.text(282, 660, " + ... + x", 16)
    content += documents.text(346, 656, "n", 9, "F3")
    content += documents.text(352, 660, ") / n", 16)
    content += documents.lines(72, 600, _MATH_OUTRO)
    content += documents.text(230, 530, "r = p / (t_end - t_start)", 16, "F3")
    columns, top, height = [72, 222, 372], 470, 26
    for row, cells in enumerate(_MATH_TABLE):
        for left, cell in zip(columns, cells, strict=False):
            content += documents.text(left + 8, top - height * row - 17, cell, 11)
    for row in range(len(_MATH_TABLE) + 1):
        content += documents.rule(72, top - height * row, 372, top - height * row)
    for left in columns:
        content += documents.rule(left, top, left, top - height * len(_MATH_TABLE))
    return documents.pdf([documents.PdfPage(documents.A4, content)])


def _math_page_annotations() -> list[dict[str, Any]]:
    items: list[tuple[str, dict[str, str]]] = [
        ("title", {"text": "Timing a Run"}),
        ("text_block", {"text": _paragraph(_MATH_INTRO)}),
        ("equation_isolated", {"latex": f"$$\n{_MEAN}\n$$"}),
        ("text_block", {"text": _paragraph(_MATH_OUTRO)}),
        ("equation_isolated", {"latex": f"$$\n{_RATE}\n$$"}),
        ("table", {"html": _table_html(_MATH_TABLE)}),
    ]
    return [
        _annotation(number, category, number, **content)
        for number, (category, content) in enumerate(items, start=1)
    ]


def _image(pdf: bytes, image_format: str) -> tuple[bytes, tuple[int, int]]:
    page = open_document(pdf, DocumentConfig(dpi=_DPI)).render(1).image
    buffer = BytesIO()
    options: dict[str, Any] = (
        {"quality": 90} if image_format == "JPEG" else {"optimize": True}
    )
    page.save(buffer, format=image_format, **options)
    return buffer.getvalue(), page.size


def fixture() -> dict[str, bytes]:
    """Every file of the fixture, by its path in it."""
    pages = [
        ("fixture_text-page.png", documents.text_page(), "PNG", "double_column"),
        ("fixture_math-page.jpg", _math_page(), "JPEG", "single_column"),
    ]
    annotations = [_text_page_annotations(), _math_page_annotations()]
    files: dict[str, bytes] = {}
    ground_truth: list[dict[str, Any]] = []
    for (name, pdf, image_format, layout), found in zip(
        pages, annotations, strict=True
    ):
        data, size = _image(pdf, image_format)
        files[f"images/{name}"] = data
        ground_truth.append(_page(name, size, layout, found))
    files["OmniDocBench.json"] = (
        json.dumps(ground_truth, indent=2, ensure_ascii=False) + "\n"
    ).encode()
    files["dataset.json"] = (
        json.dumps(
            {
                "name": "omnidocbench",
                "version": "fixture",
                "repository": "daharalabs/slm-ocr-pipeline-fixture",
                "revision": "0" * 40,
            },
            indent=2,
        )
        + "\n"
    ).encode()
    return files


def main() -> None:
    for path, data in fixture().items():
        target = FIXTURE / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


if __name__ == "__main__":
    main()
