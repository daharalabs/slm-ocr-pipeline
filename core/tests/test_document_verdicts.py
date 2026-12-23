"""The table of verdicts that the pipeline shares with the API,
``services/api/tests/verdicts.json`` (task 7.3).

It holds every document of the contract's examples and of the pipeline's
fixtures, with the verdict it gets. This test holds ``open_document`` to it, and
``services/api/tests/checks.rs`` holds the API's check to it. Both run the same
code, so the table has one verdict for each document.
"""

from pathlib import Path

import pytest

from document_verdicts import ROOT, VERDICTS, verdict_of

DIRECTORIES = ("contracts/examples/documents", "core/tests/documents")


def test_the_table_holds_every_document_and_no_other() -> None:
    documents = {
        path.relative_to(ROOT).as_posix()
        for directory in DIRECTORIES
        for path in (ROOT / directory).iterdir()
    }

    assert set(VERDICTS) == documents


@pytest.mark.parametrize("name", VERDICTS)
def test_the_pipeline_gives_every_document_its_verdict(name: str) -> None:
    assert verdict_of((Path(ROOT) / name).read_bytes()) == VERDICTS[name]
