"""Every file under ``results/cold-start/`` is a cold-start file (C182): it
satisfies the schema and the models, sits where its contents say, and was not
made on the simulator, of which no figure is published (D15)."""

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from pydantic import ValidationError

from cold_start_support import end_to_end_document, engine_document
from slm_ocr_modal import cold_start

RESULTS = Path(__file__).resolve().parents[3] / "results"
SCHEMA_PATH = RESULTS / "schema" / "cold-start.v1.schema.json"
COLD_STARTS = RESULTS / "cold-start"

WHERE = "slm-ocr-target/2027-01-05-0a1b2c3d.json"


def schema_validator() -> Validator:
    return Draft202012Validator(
        json.loads(SCHEMA_PATH.read_text(encoding="utf-8")),
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )


def problems(cold_starts: Path) -> list[str]:
    """What is wrong with the files under ``cold_starts``."""
    validator = schema_validator()
    found: list[str] = []
    for path in sorted(p for p in cold_starts.rglob("*") if not p.is_dir()):
        where = path.relative_to(cold_starts).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
            document: Any = json.loads(text)
        except ValueError:
            found.append(f"{where}: not JSON")
            continue
        # A message of the schema can quote the value, which may be the secret.
        errors = sorted(
            f"{where}: {error.json_path} is not as the schema says"
            for error in validator.iter_errors(document)
        )
        if errors:
            found.extend(errors)
            continue
        try:
            file = cold_start.parse(text)
        except ValidationError as refused:
            found.extend(f"{where}: {error['msg']}" for error in refused.errors())
            continue
        if file.engine.name == "simulator":
            found.append(f"{where}: made on the simulator, which is not published")
        elif where != cold_start.place(file):
            found.append(f"{where}: its contents say it is {cold_start.place(file)}")
    return found


def test_the_committed_cold_start_files_are_valid() -> None:
    assert problems(COLD_STARTS) == []


def put(cold_starts: Path, where: str, document: object) -> None:
    path = cold_starts / where
    path.parent.mkdir(parents=True, exist_ok=True)
    text = document if isinstance(document, str) else json.dumps(document)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("document", [engine_document(), end_to_end_document()])
def test_a_valid_file_passes(document: dict[str, Any], tmp_path: Path) -> None:
    put(tmp_path, WHERE, document)

    assert problems(tmp_path) == []


def with_change(path: str, value: object) -> dict[str, Any]:
    document = end_to_end_document()
    *parents, name = path.split(".")
    at = document
    for parent in parents:
        at = at[parent]
    at[name] = value
    return document


@pytest.mark.parametrize(
    "document",
    [
        with_change("command", "see https://someone--app-api.modal.run"),
        with_change("gpu", "someone--app-api.modal.run"),
        with_change("command", "--header 'Modal-Key: planted'"),
        with_change("headers", {"Modal-Key": "planted"}),
        with_change("command", "read /Users/someone/weights"),
    ],
    ids=["url", "host", "header", "headers", "home-path"],
)
def test_a_file_with_a_url_a_header_or_a_home_path_fails(
    document: dict[str, Any], tmp_path: Path
) -> None:
    put(tmp_path, WHERE, document)

    found = problems(tmp_path)

    assert found
    assert "planted" not in "".join(found)
    assert "someone" not in "".join(found)


def test_a_file_with_a_point_out_of_order_fails(tmp_path: Path) -> None:
    put(tmp_path, WHERE, with_change("points.job_finished", "2027-01-05T09:00:00Z"))

    [found] = problems(tmp_path)

    assert "points out of order" in found


@pytest.mark.parametrize("missing", ["commit", "images", "command"])
def test_a_file_without_a_fact_fails(missing: str, tmp_path: Path) -> None:
    document = end_to_end_document()
    del document[missing]
    put(tmp_path, WHERE, document)

    assert problems(tmp_path) == [f"{WHERE}: $ is not as the schema says"]


@pytest.mark.parametrize("content", ["{", "\udcff"], ids=["not-json", "not-utf-8"])
def test_a_file_that_is_not_json_fails(content: str, tmp_path: Path) -> None:
    path = tmp_path / "slm-ocr-target/notes.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(content.encode("utf-8", "surrogateescape"))

    assert problems(tmp_path) == ["slm-ocr-target/notes.md: not JSON"]


def test_a_file_in_another_run_s_place_fails(tmp_path: Path) -> None:
    put(tmp_path, "2027-01-05-0a1b2c3d.json", end_to_end_document())

    assert problems(tmp_path) == [
        f"2027-01-05-0a1b2c3d.json: its contents say it is {WHERE}"
    ]


def test_a_file_made_on_the_simulator_fails(tmp_path: Path) -> None:
    put(tmp_path, WHERE, with_change("engine.name", "simulator"))

    assert problems(tmp_path) == [
        f"{WHERE}: made on the simulator, which is not published"
    ]
