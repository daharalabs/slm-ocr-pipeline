"""``docs/job-store.md`` is what the worker follows, so it names every key and
script the worker uses, as the API's tests hold it to the API's keys."""

from importlib import resources
from pathlib import Path

from slm_ocr_worker.store import Keys

DOCUMENT = Path(__file__).resolve().parents[3] / "docs" / "job-store.md"


def section(heading: str) -> str:
    """The text under the heading ``## <heading>``, up to the next one."""
    text = DOCUMENT.read_text(encoding="utf-8")
    _, found, after = text.partition(f"\n## {heading}\n")
    assert found, f"docs/job-store.md has no `## {heading}` section"
    return after.split("\n## ")[0]


def first_cells(heading: str) -> list[str]:
    return [
        line.removeprefix("| ").split("|")[0].strip()
        for line in section(heading).splitlines()
        if line.startswith("| ")
    ]


def test_the_key_list_names_every_key_the_worker_uses() -> None:
    listed = [cell.strip("`") for cell in first_cells("Keys")]

    for key in Keys("slm-ocr").templates():
        assert key in listed


def test_the_worker_section_names_every_script_and_no_other() -> None:
    lua = resources.files("slm_ocr_worker") / "lua"
    scripts = sorted(entry.name for entry in lua.iterdir())
    # By URL, as the docs site does not hold the sources (just readme-check).
    path = (
        "https://github.com/daharalabs/slm-ocr-pipeline/blob/main/"
        "services/worker/src/slm_ocr_worker/lua/"
    )
    listed = sorted(
        cell.removeprefix("[`").split("`")[0]
        for cell in first_cells("What a worker does")
        if cell.startswith("[`")
    )

    assert listed == scripts
    for script in scripts:
        assert f"[`{script}`]({path}{script})" in section("What a worker does")
