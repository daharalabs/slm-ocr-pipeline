"""Every committed result file validates and is from a run on Modal (C112).

A result file is one that matches ``results/<benchmark>/<system>/*.json``, or
``results/<benchmark>/<system>/superseded/*.json`` once it is retired. No
figure from the simulator or a laptop can be committed as a result (D15, C66).
Milestone 4's ``results/cold-start/`` and ``results/smoke/`` keep formats of
their own, and ``results/schema/`` holds the schema. A file has to satisfy both
the schema and the models that read it, and the two have to agree.
"""

import json
import math
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from pydantic import ValidationError

from slm_ocr_bench.results import ResultFile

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


def _not_a_number(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise ValueError(f"{text} is not a JSON number")
    return number


def parsed(text: str) -> Any:
    """``text`` as JSON, which has no ``NaN`` and no ``Infinity``: Python's
    parser would take them, and the schema cannot refuse them."""
    return json.loads(text, parse_constant=_not_a_number, parse_float=_not_a_number)


def problems(results: Path, validator: Validator | None = None) -> list[str]:
    """What is wrong with the result files under ``results``."""
    validator = validator or schema_validator()
    found: list[str] = []
    patterns = ("*/*/*.json", "*/*/superseded/*.json")
    for path in sorted(p for pattern in patterns for p in results.glob(pattern)):
        relative = path.relative_to(results)
        if relative.parts[0] in OTHER_FORMATS:
            continue
        where = relative.as_posix()
        retired = "superseded/" if relative.parent.name == "superseded" else ""
        text = path.read_text(encoding="utf-8")
        try:
            document = parsed(text)
        except ValueError:
            found.append(f"{where}: not JSON")
            continue
        errors = [error.message for error in validator.iter_errors(document)]
        if errors:
            found.extend(f"{where}: {error}" for error in errors)
            continue
        try:
            ResultFile.model_validate_json(text)
        except ValidationError as refused:
            found.extend(
                f"{where}: {'.'.join(map(str, error['loc']))}: {error['msg']}"
                for error in refused.errors()
            )
            continue
        kind = document["engine"]["kind"]
        if kind != "modal":
            found.append(f"{where}: engine kind {kind!r}; only modal is committed")
        started = datetime.fromisoformat(document["run"]["started_at"])
        place = (
            f"{document['benchmark']['name']}/{document['system']['name']}/"
            f"{retired}{started:%Y-%m-%d}-{document['run']['id']}.json"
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


# Made-up files, which the chart's tests copy into a temporary directory, say
# so in their names; nothing else tells them from a run on Modal.
MADE_UP = Path(__file__).resolve().parent / "fixtures" / "made-up-results"
MARKS = ("fixture", "made-up", "made up")


def _identified_by(document: Any) -> Iterator[str]:
    """What a result file says it is of: its run, system, dataset and
    recogniser."""
    for part, keys in (
        ("run", ("id", "commands")),
        ("system", ("name", "version")),
        ("benchmark", ("dataset",)),
        ("engine", ("recogniser",)),
    ):
        for key in keys:
            yield json.dumps(document.get(part, {}).get(key, ""))


def made_up(results: Path) -> list[str]:
    """The files under ``results`` that say they are made up."""
    found: list[str] = []
    for path in sorted(results.rglob("*.json")):
        relative = path.relative_to(results)
        if relative.parts[0] in OTHER_FORMATS:
            continue
        said = [relative.as_posix(), *_identified_by(json.loads(path.read_bytes()))]
        if any(mark in words.lower() for words in said for mark in MARKS):
            found.append(relative.as_posix())
    return found


def test_no_made_up_file_is_committed_as_a_result() -> None:
    assert made_up(RESULTS) == []


def test_every_made_up_file_of_the_charts_tests_would_be_caught(
    tmp_path: Path,
) -> None:
    files = sorted(MADE_UP.glob("*/*/*.json"))
    assert files
    copied: list[str] = []
    for path in files:
        # Renamed, and one of them retired: its contents still say it.
        benchmark, system, _ = path.relative_to(MADE_UP).parts
        folder = "superseded/" if not copied else ""
        where = f"{benchmark}/{system}/{folder}2027-01-05-{len(copied)}.json"
        put(tmp_path, where, json.loads(path.read_bytes()))
        copied.append(where)

    assert made_up(tmp_path) == sorted(copied)


@pytest.mark.parametrize(
    "where",
    [
        "omnidocbench/slm-ocr/2027-01-05-fixture.json",
        "omnidocbench/made-up/2027-01-05-0a1b2c3d.json",
    ],
)
def test_a_file_whose_name_says_it_is_made_up_is_caught(
    where: str, accuracy_run: Run, tmp_path: Path
) -> None:
    put(tmp_path, where, accuracy_run)

    assert made_up(tmp_path) == [where]


def test_a_file_that_says_nothing_of_the_sort_is_not_caught(
    accuracy_run: Run, tmp_path: Path
) -> None:
    put(tmp_path, WHERE, accuracy_run)

    assert made_up(tmp_path) == []


RETIRED = "omnidocbench/slm-ocr/superseded/2027-01-05-0a1b2c3d.json"


def test_a_retired_file_is_held_to_the_same(accuracy_run: Run, tmp_path: Path) -> None:
    put(tmp_path, RETIRED, accuracy_run)
    assert problems(tmp_path) == []

    accuracy_run["engine"]["kind"] = "simulator"
    put(tmp_path, RETIRED, accuracy_run)

    assert problems(tmp_path) == [
        f"{RETIRED}: engine kind 'simulator'; only modal is committed"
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


def test_a_file_the_models_refuse_fails_even_where_the_schema_would_pass_it(
    accuracy_run: Run, tmp_path: Path
) -> None:
    del accuracy_run["client"]
    put(tmp_path, WHERE, accuracy_run)

    assert problems(tmp_path, Draft202012Validator({})) == [
        f"{WHERE}: client: Field required"
    ]


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_a_file_with_a_number_json_does_not_have_fails(
    number: str, accuracy_run: Run, tmp_path: Path
) -> None:
    put(tmp_path, WHERE, accuracy_run)
    path = tmp_path / WHERE
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('"seconds": 5.0', f'"seconds": {number}'))

    assert problems(tmp_path) == [f"{WHERE}: not JSON"]


# Values, as JSON writes them, that one of the two might read and the other not.
ODD_VALUES = (
    "null",
    "true",
    "0",
    "-1",
    "1.0",
    "1.5",
    "1e20",
    "1e400",
    "NaN",
    "Infinity",
    "[]",
    "{}",
    "10485761",
    *(
        json.dumps(text)
        for text in (
            "",
            "0",
            "1",
            "abc",
            "20270105",
            "2027-01-05",
            "2027-02-30",
            "2027-01-05T10:00Z",
            "2027-01-05T10:00:00",
            "2027-01-05 10:00:00Z",
            "2027-01-05t10:00:00z",
            "2027-01-05T10:00:00+0100",
            "2027-01-05T10:00:00+01:00",
            "2027-01-05T10:00:00+24:00",
            "2027-01-05T10:00:00.1234567Z",
            "2027-01-05T10:00:60Z",
            "2027-02-30T10:00:00Z",
            "0000-01-01T00:00:00Z",
        )
    ),
)

_HERE = "<here>"


def changed(value: Any) -> Iterator[tuple[tuple[str | int, ...], str]]:
    """Each value of a document, and the odd values to put in its place."""
    if isinstance(value, dict):
        children = list(cast(dict[str | int, Any], value).items())
    elif isinstance(value, list):
        children = list(enumerate(cast(list[Any], value)))
    else:
        children = []
    for step, child in children:
        texts = [*ODD_VALUES]
        if isinstance(child, str):
            texts.append(json.dumps(child + "\n"))
        if isinstance(child, int) and not isinstance(child, bool):
            texts.append(f"{child}.0")
        for text in texts:
            yield (step,), text
        for path, text in changed(child):
            yield (step, *path), text


@pytest.mark.parametrize("fixture", ["accuracy_run", "throughput_run"])
def test_the_schema_and_the_models_agree_on_every_value(
    fixture: str, request: pytest.FixtureRequest
) -> None:
    run: Run = request.getfixturevalue(fixture)
    validator = schema_validator()
    disagreements: list[str] = []
    for path, odd in changed(run):
        document = json.loads(json.dumps(run))
        at: Any = document
        for step in path[:-1]:
            at = at[step]
        at[path[-1]] = _HERE
        text = json.dumps(document).replace(json.dumps(_HERE), odd)
        try:
            by_schema = validator.is_valid(parsed(text))
        except ValueError:
            by_schema = False
        try:
            ResultFile.model_validate_json(text)
            by_models = True
        except ValidationError:
            by_models = False
        if by_schema != by_models:
            name = ".".join(map(str, path))
            disagreements.append(f"{name}={odd}: schema {by_schema}")

    assert disagreements == []
