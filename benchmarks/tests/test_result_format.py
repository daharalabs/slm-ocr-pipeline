"""The models of a result file and its schema say the same."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from pydantic import ValidationError

from slm_ocr_bench.results import ResultFile, Secrets, Writer

SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "results" / "schema" / "result.v1.schema.json"
)

type Run = dict[str, Any]
type Change = Callable[[Run], None]


@pytest.fixture(scope="module")
def schema() -> Validator:
    document = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(document)
    return Draft202012Validator(
        document, format_checker=Draft202012Validator.FORMAT_CHECKER
    )


@pytest.fixture(params=["accuracy_run", "throughput_run"])
def any_run(request: pytest.FixtureRequest) -> Run:
    return request.getfixturevalue(request.param)


def refused_by_both(document: Run, schema: Validator) -> None:
    assert not schema.is_valid(document)
    with pytest.raises(ValidationError):
        ResultFile.model_validate_json(json.dumps(document))


def test_a_file_the_writer_writes_validates_against_the_schema(
    any_run: Run, schema: Validator, tmp_path: Path
) -> None:
    result = ResultFile.model_validate_json(json.dumps(any_run))

    path = Writer(Secrets()).write_result(result, tmp_path)

    written = json.loads(path.read_text(encoding="utf-8"))
    assert [error.message for error in schema.iter_errors(written)] == []
    assert written == any_run
    assert path.relative_to(tmp_path).parts == (
        "omnidocbench",
        any_run["system"]["name"],
        "2027-01-05-0a1b2c3d.json",
    )
    assert ResultFile.model_validate_json(path.read_text(encoding="utf-8")) == result


def objects(
    value: object, at: tuple[str | int, ...] = ()
) -> list[tuple[str | int, ...]]:
    """Where every object of the format is: not the maps with free keys."""
    free = {"configuration", "pins", "metrics", "attributes", "categories", "terminal"}
    free |= {"retried", "scorer_fallbacks"}
    found: list[tuple[str | int, ...]] = []
    if isinstance(value, dict):
        if not at or at[-1] not in free:
            found.append(at)
            for key, child in cast(dict[str, object], value).items():
                found += objects(child, (*at, key))
    elif isinstance(value, list):
        for index, child in enumerate(cast(list[object], value)):
            found += objects(child, (*at, index))
    return found


def at_path(document: Run, path: tuple[str | int, ...]) -> Any:
    value: Any = document
    for step in path:
        value = value[step]
    return value


def test_an_unknown_field_is_refused_in_every_object(
    any_run: Run, schema: Validator
) -> None:
    for path in objects(any_run):
        document = json.loads(json.dumps(any_run))
        at_path(document, path)["surprise"] = 1

        refused_by_both(document, schema)


# The fields a file may leave out, since what they hold is not always measured
# or does not always exist. Every other field is required, and the engine's
# optional ones are too when it is a modal one, as these runs' are.
OPTIONAL = {
    "benchmark.version",
    "benchmark.scorer.image_digest",
    "client.processor",
    "system.layout_model_revision",
    "scores.overall",
    "scores.overall.interval",
    "elapsed",
    "pages.seconds",
    "failures.formula_renders",
    "failures.scorer_fallbacks",
    "failures.failed_requests",
    "failures.unfinished_pages",
    "throughput.latency_seconds",
    "throughput.layout_seconds",
    "engine_cost",
    "engine_cost.session_metered_usd",
}


def test_a_missing_required_field_is_refused(any_run: Run, schema: Validator) -> None:
    optional = set(OPTIONAL)
    if any_run["run"]["kind"] == "throughput":
        optional.add("benchmark.scorer")
    checked = 0
    for path in objects(any_run):
        for key in at_path(any_run, path):
            name = ".".join([*(step for step in path if isinstance(step, str)), key])
            document = json.loads(json.dumps(any_run))
            del at_path(document, path)[key]
            if name in optional:
                assert schema.is_valid(document), name
                ResultFile.model_validate_json(json.dumps(document))
                continue

            refused_by_both(document, schema)
            checked += 1
    assert checked > 40


@pytest.mark.parametrize(
    "field",
    [
        "version",
        "image_digest",
        "recogniser",
        "app",
        "function",
        "gpu",
        "max_containers",
    ],
)
def test_a_modal_engine_says_what_served_the_run(
    field: str, accuracy_run: Run, schema: Validator
) -> None:
    del accuracy_run["engine"][field]

    refused_by_both(accuracy_run, schema)

    accuracy_run["engine"]["kind"] = "simulator"
    assert schema.is_valid(accuracy_run)
    ResultFile.model_validate_json(json.dumps(accuracy_run))


@pytest.mark.parametrize("field", ["scores", "predictions_sha256"])
def test_an_accuracy_run_holds_what_it_scored(
    field: str, accuracy_run: Run, schema: Validator
) -> None:
    del accuracy_run[field]

    refused_by_both(accuracy_run, schema)


def test_an_accuracy_run_names_its_scorer(accuracy_run: Run, schema: Validator) -> None:
    del accuracy_run["benchmark"]["scorer"]

    refused_by_both(accuracy_run, schema)


def test_a_throughput_run_holds_its_throughput(
    throughput_run: Run, schema: Validator
) -> None:
    del throughput_run["throughput"]

    refused_by_both(throughput_run, schema)


def _set(*path: str) -> Callable[[object], Change]:
    def to(value: object) -> Change:
        def change(document: Run) -> None:
            at_path(document, path[:-1])[path[-1]] = value

        return change

    return to


@pytest.mark.parametrize(
    "change",
    [
        _set("engine", "kind")("local"),
        _set("run", "kind")("speed"),
        _set("run", "id")("../outside"),
        _set("run", "commands")([]),
        _set("run", "started_at")("yesterday"),
        _set("run", "started_at")("2027-01-05T10:00:00"),
        _set("benchmark", "name")("../outside"),
        _set("system", "name")("a/b"),
        _set("system", "kind")("other"),
        _set("system", "commit")("main"),
        _set("run", "harness_commit")("main"),
        _set("engine", "image_digest")("latest"),
        _set("predictions_sha256")("abc"),
        _set("scores", "overall", "value")("1.0"),
        _set("pages_over_10_mib")([{"name": "small.png", "bytes": 10485760}]),
        _set("failures", "terminal")({"cut_off": -1}),
        # An unknown is absent, not null.
        _set("elapsed")(None),
        _set("run", "diagnostic")(None),
    ],
)
def test_a_value_outside_the_format_is_refused(
    change: Change, accuracy_run: Run, schema: Validator
) -> None:
    change(accuracy_run)

    refused_by_both(accuracy_run, schema)


def test_a_throughput_run_states_one_of_its_two_bounds_on_pages_in_flight(
    throughput_run: Run, schema: Validator
) -> None:
    throughput_run["throughput"]["concurrency"] = 32
    refused_by_both(throughput_run, schema)

    del throughput_run["throughput"]["concurrency"]
    del throughput_run["throughput"]["max_workers"]
    refused_by_both(throughput_run, schema)


@pytest.mark.parametrize("run", ["accuracy_run", "throughput_run"])
def test_every_run_names_the_commit_of_this_repository_that_ran_it(
    run: str, request: pytest.FixtureRequest, schema: Validator
) -> None:
    # A baseline's figures depend on this repository too: its driver, the
    # engine's settings and the price table.
    document: Run = request.getfixturevalue(run)
    del document["run"]["harness_commit"]

    refused_by_both(document, schema)
