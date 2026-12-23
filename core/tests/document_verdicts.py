"""The verdicts of ``services/api/tests/verdicts.json``, for the tests."""

import json
from pathlib import Path

from slm_ocr.pipeline.documents import DocumentError, open_document

ROOT = Path(__file__).resolve().parents[2]

type Verdict = dict[str, str | int]

VERDICTS: dict[str, Verdict] = json.loads(
    (ROOT / "services" / "api" / "tests" / "verdicts.json").read_bytes()
)
"""Each document, by its path from the root of the repository."""


def verdict_of(document: bytes) -> Verdict:
    """What ``open_document`` says of ``document``, as the table writes it."""
    try:
        opened = open_document(document)
    except DocumentError as error:
        return {"verdict": error.code.value}
    return {"verdict": "accepted", "pages": len(opened.pages)}


ACCEPTED_FIXTURES: tuple[Path, ...] = tuple(
    ROOT / name
    for name, verdict in VERDICTS.items()
    if name.startswith("core/tests/documents/") and verdict["verdict"] == "accepted"
)
"""The pipeline's own fixtures that open, as some of them are damaged."""
