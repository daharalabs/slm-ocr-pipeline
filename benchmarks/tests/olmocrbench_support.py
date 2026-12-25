"""The olmOCR-bench-format fixture (C125), and predictions that hold what its
tests expect."""

import shutil
from pathlib import Path

import make_documents as documents

from make_olmocrbench_fixture import BODY, COLUMNS, RUNNING_HEAD, STEPS, STEPS_TITLE

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "olmocrbench"
BENCH = FIXTURE / "bench_data"

PDFS = (RUNNING_HEAD, COLUMNS, STEPS)
CATEGORIES = ("headers_footers", "multi_column", "table_tests")


def prediction_of(pdf: str) -> str:
    """Where the prediction of ``pdf`` goes in a candidate's folder."""
    return f"{pdf.removesuffix('.pdf')}_pg1_repeat1.md"


def _columns() -> str:
    left, right = documents.LEFT_COLUMN, documents.RIGHT_COLUMN
    parts = [
        "# Reading a Page Region by Region",
        "## 1. Finding the regions",
        *(" ".join(paragraph) for paragraph in left),
        "## 2. Reading them",
        *(" ".join(paragraph) for paragraph in right),
    ]
    return "\n\n".join(parts) + "\n"


def _steps() -> str:
    header, *rows = documents.TABLE
    lines = [header, ["---"] * len(header), *rows]
    table = "".join(f"| {' | '.join(cells)} |\n" for cells in lines)
    return f"# {STEPS_TITLE}\n\n{table}"


PERFECT = {
    COLUMNS: _columns(),
    STEPS: _steps(),
    # The body alone: the header and the footer are left out, as they should be.
    RUNNING_HEAD: " ".join(BODY) + "\n",
}


def write_predictions(directory: Path, predictions: dict[str, str]) -> None:
    """Each PDF's prediction, as olmOCR-bench's scorer looks for it."""
    for pdf, markdown in predictions.items():
        path = directory / prediction_of(pdf)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown, encoding="utf-8")


def bench_with(directory: Path, predictions: dict[str, str]) -> Path:
    """A folder the scorer can score: the fixture's tests and PDFs, and the
    candidate ``slm-ocr`` with ``predictions``."""
    shutil.copytree(BENCH, directory)
    write_predictions(directory / "slm-ocr", predictions)
    return directory
