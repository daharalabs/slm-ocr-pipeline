"""The committed fixtures are the ones ``core/scripts/make_documents.py`` makes."""

import importlib.util
from collections.abc import Callable
from pathlib import Path

from document_verdicts import verdict_of

CORE = Path(__file__).resolve().parents[1]
DOCUMENTS = CORE / "tests" / "documents"


def generated() -> dict[str, bytes]:
    spec = importlib.util.spec_from_file_location(
        "make_documents", CORE / "scripts" / "make_documents.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    documents: Callable[[], dict[str, bytes]] = module.documents
    return documents()


# Not byte for byte: the pixels and the compression vary with the libraries.
# Each is opened or refused alike, with the same count of pages.
def test_the_script_makes_the_committed_fixtures() -> None:
    made = generated()

    assert set(made) == {path.name for path in DOCUMENTS.iterdir()}
    for name, content in made.items():
        committed = (DOCUMENTS / name).read_bytes()
        assert verdict_of(content) == verdict_of(committed), name
