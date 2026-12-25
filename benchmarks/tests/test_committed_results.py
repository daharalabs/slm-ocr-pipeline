"""Every committed result file validates and is from a run on Modal (C112).

A result file is one that matches ``results/<benchmark>/<system>/*.json``. No
figure from the simulator or a laptop can be committed as a result (D15, C66).
Milestone 4's ``results/cold-start/`` and ``results/smoke/`` keep formats of
their own, and ``results/schema/`` holds the schema.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator

RESULTS = Path(__file__).resolve().parents[2] / "results"
SCHEMA_PATH = RESULTS / "schema" / "result.v1.schema.json"

# Folders of results/ that hold no result file, however deep.
OTHER_FORMATS = frozenset({"cold-start", "schema", "smoke"})

type Run = dict[str, Any]


def schema_validator() -> Validator:
    return Draft202012Validator(
        json.loads(SCHEMA_PATH.read_text(encoding="utf-8")),
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )


def problems(results: Path) -> list[str]:
    """What is wrong with the result files under ``results``."""
    validator = schema_validator()
    found: list[str] = []
    for path in sorted(results.glob("*/*/*.json")):
        benchmark, system, name = path.relative_to(results).parts
        if benchmark in OTHER_FORMATS:
            continue
        where = f"{benchmark}/{system}/{name}"
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            found.append(f"{where}: not JSON")
            continue
        errors = [error.message for error in validator.iter_errors(document)]
        if errors:
            found.extend(f"{where}: {error}" for error in errors)
            continue
        kind = document["engine"]["kind"]
        if kind != "modal":
            found.append(f"{where}: engine kind {kind!r}; only modal is committed")
        started = datetime.fromisoformat(document["run"]["started_at"])
        place = (
            f"{document['benchmark']['name']}/{document['system']['name']}/"
            f"{started:%Y-%m-%d}-{document['run']['id']}.json"
        )
        if where != place:
            found.append(f"{where}: its contents say it is {place}")
    return found


def test_the_committed_result_files_are_valid_and_from_modal() -> None:
    assert problems(RESULTS) == []


def put(results: Path, where: str, document: object) -> None:
    path = results / where
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


WHERE = "omnidocbench/slm-ocr/2027-01-05-0a1b2c3d.json"


def test_a_valid_file_from_modal_passes(accuracy_run: Run, tmp_path: Path) -> None:
    put(tmp_path, WHERE, accuracy_run)

    assert problems(tmp_path) == []


@pytest.mark.parametrize("kind", ["simulator", "mac-local"])
def test_a_file_from_another_engine_fails(
    kind: str, accuracy_run: Run, tmp_path: Path
) -> None:
    accuracy_run["engine"]["kind"] = kind
    put(tmp_path, WHERE, accuracy_run)

    assert problems(tmp_path) == [
        f"{WHERE}: engine kind '{kind}'; only modal is committed"
    ]


def test_a_file_that_does_not_validate_fails(accuracy_run: Run, tmp_path: Path) -> None:
    del accuracy_run["client"]
    put(tmp_path, WHERE, accuracy_run)

    assert problems(tmp_path) == [f"{WHERE}: 'client' is a required property"]


def test_a_file_that_is_not_json_fails(tmp_path: Path) -> None:
    put(tmp_path, WHERE, {})
    (tmp_path / WHERE).write_text("{", encoding="utf-8")

    assert problems(tmp_path) == [f"{WHERE}: not JSON"]


def test_a_file_in_another_runs_place_fails(accuracy_run: Run, tmp_path: Path) -> None:
    put(tmp_path, "olmocr-bench/slm-ocr/2027-01-05-0a1b2c3d.json", accuracy_run)

    assert problems(tmp_path) == [
        f"olmocr-bench/slm-ocr/2027-01-05-0a1b2c3d.json: its contents say it is {WHERE}"
    ]


def test_files_outside_the_pattern_are_not_checked(tmp_path: Path) -> None:
    for where in (
        "notes.json",
        "cold-start/vllm-glm-ocr.json",
        "cold-start/vllm-glm-ocr/1.json",
        "smoke/vllm-glm-ocr/two-stage.json",
        "schema/drafts/result.json",
        "omnidocbench/notes.json",
        "omnidocbench/slm-ocr/raw/page.json",
        "omnidocbench/slm-ocr/notes.md",
    ):
        put(tmp_path, where, {"engine": {"kind": "simulator"}})

    assert problems(tmp_path) == []
