"""Write the fixture in olmOCR-bench's format under
``benchmarks/tests/fixtures/olmocrbench/`` (C125).

Every page is made here and every test written here, so the fixture's licence is
the project's own: nothing is copied from the dataset. Its three categories have
different sizes, so that a mean over the categories differs from the share of all
tests that pass. None is a math test, which would need a browser. Run it from
anywhere with
``uv run --locked python benchmarks/scripts/make_olmocrbench_fixture.py``.
"""

import json
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "core" / "scripts"))

import make_documents as documents  # noqa: E402 - found by the line above

FIXTURE = _ROOT / "benchmarks" / "tests" / "fixtures" / "olmocrbench"

COLUMNS = "multi_column/fixture_columns.pdf"
STEPS = "tables/fixture_steps.pdf"
RUNNING_HEAD = "headers_footers/fixture_running-head.pdf"

# What the running-head page says: its header and footer, which a good conversion
# leaves out, and its body.
HEADER = "Quarterly Timing Report, Volume Nine"
FOOTER = "Internal copy, do not circulate"
STEPS_TITLE = "Where the time of one document goes"
BODY = [
    "The slowest page of a document decides how long its reader waits,",
    "so it is found first and looked at on its own, before the average",
    "of all the pages is taken and compared between two runs.",
]


def steps_page() -> bytes:
    """A page with a title and the table of ``make_documents``."""
    content = documents.text(72, 770, STEPS_TITLE, 16, "F2")
    columns, top, height = [72, 222, 322, 422, 522], 730, 26
    for row, cells in enumerate(documents.TABLE):
        for left, cell in zip(columns, cells, strict=False):
            content += documents.text(left + 8, top - height * row - 17, cell, 11)
    for row in range(len(documents.TABLE) + 1):
        content += documents.rule(72, top - height * row, 522, top - height * row)
    for left in columns:
        content += documents.rule(left, top, left, top - height * len(documents.TABLE))
    return documents.pdf([documents.PdfPage(documents.A4, content)])


def running_head_page() -> bytes:
    """A page of body text under a running header and over a footer."""
    content = documents.text(72, 815, HEADER, 9)
    content += documents.lines(72, 700, BODY)
    content += documents.text(72, 30, FOOTER, 9)
    return documents.pdf([documents.PdfPage(documents.A4, content)])


def _test(pdf: str, identifier: str, kind: str, **fields: Any) -> dict[str, Any]:
    return {"pdf": pdf, "page": 1, "id": identifier, "type": kind, **fields}


def tests() -> dict[str, list[dict[str, Any]]]:
    """The tests of each category, by the name of its file."""
    left, right = documents.LEFT_COLUMN, documents.RIGHT_COLUMN
    order = [
        (left[0][0], left[1][0]),
        (left[1][0], right[0][0]),
        (right[0][0], right[1][0]),
        ("1. Finding the regions", "2. Reading them"),
    ]
    header, *rows = documents.TABLE
    return {
        "headers_footers": [
            _test(RUNNING_HEAD, f"fixture_absent_{number}", "absent", text=text)
            for number, text in enumerate([HEADER, FOOTER, "Volume Nine"], start=1)
        ],
        "multi_column": [
            _test(
                COLUMNS,
                f"fixture_order_{number}",
                "order",
                before=before,
                after=after,
                max_diffs=2,
            )
            for number, (before, after) in enumerate(order, start=1)
        ],
        "table_tests": [
            _test(
                STEPS,
                "fixture_table_1",
                "table",
                cell=rows[1][2],
                left=rows[1][1],
                top_heading=header[2],
            ),
            _test(
                STEPS,
                "fixture_table_2",
                "table",
                cell=rows[2][0],
                up=rows[1][0],
                right=rows[2][1],
            ),
        ],
    }


def fixture() -> dict[str, bytes]:
    """Every file of the fixture, by its path in it."""
    files = {
        f"bench_data/pdfs/{COLUMNS}": documents.text_page(),
        f"bench_data/pdfs/{STEPS}": steps_page(),
        f"bench_data/pdfs/{RUNNING_HEAD}": running_head_page(),
    }
    for category, found in tests().items():
        lines = "".join(json.dumps(test) + "\n" for test in found)
        files[f"bench_data/{category}.jsonl"] = lines.encode()
    files["dataset.json"] = (
        json.dumps(
            {
                "name": "olmocr-bench",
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
