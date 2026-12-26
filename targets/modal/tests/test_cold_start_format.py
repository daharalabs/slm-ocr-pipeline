"""The cold-start format (C182): ``results/schema/cold-start.v1.schema.json``,
its models and its writer."""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from pydantic import ValidationError

from cold_start_support import DOCUMENTS, end_to_end_document, engine_document
from slm_ocr_modal import cold_start
from slm_ocr_modal.published import Machine, SecretFoundError, Secrets

SCHEMA_PATH = (
    Path(__file__).resolve().parents[3] / "results/schema/cold-start.v1.schema.json"
)
KINDS = sorted(DOCUMENTS)

type Document = dict[str, Any]


def schema() -> Validator:
    return Draft202012Validator(
        json.loads(SCHEMA_PATH.read_text(encoding="utf-8")),
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )


def by_schema(document: Document) -> bool:
    return schema().is_valid(document)


def by_models(document: Document) -> bool:
    try:
        cold_start.parse(json.dumps(document))
    except ValidationError:
        return False
    return True


def test_the_schema_is_a_valid_schema() -> None:
    Draft202012Validator.check_schema(json.loads(SCHEMA_PATH.read_bytes()))


@pytest.mark.parametrize("kind", KINDS)
def test_an_example_of_each_kind_is_accepted(kind: str) -> None:
    document = DOCUMENTS[kind]()

    assert list(schema().iter_errors(document)) == []
    assert by_models(document)


def test_parsing_gives_the_kind_of_the_file() -> None:
    engine = cold_start.parse(json.dumps(engine_document()))
    end_to_end = cold_start.parse(json.dumps(end_to_end_document()))

    assert (engine.kind, end_to_end.kind) == ("engine", "end-to-end")


def test_the_container_points_of_an_end_to_end_file_may_be_absent() -> None:
    document = end_to_end_document()
    for point in ("container_started", "weights_loaded", "engine_ready"):
        del document["points"][point]

    assert by_schema(document)
    assert by_models(document)


@pytest.mark.parametrize("image", ["base", "uv"])
def test_an_end_to_end_file_names_the_images_the_project_s_own_are_made_of(
    image: str,
) -> None:
    document = end_to_end_document()
    del document["images"][image]

    assert not by_schema(document)
    assert not by_models(document)


@pytest.mark.parametrize("image", ["base", "uv"])
def test_an_engine_file_may_leave_them_out(image: str) -> None:
    document = engine_document()
    del document["images"][image]

    assert by_schema(document)
    assert by_models(document)


def test_a_client_without_a_named_processor_is_accepted() -> None:
    document = engine_document()
    del document["client"]["processor"]

    assert by_schema(document)
    assert by_models(document)


def set_at(document: Document, path: str, value: object) -> None:
    *parents, name = path.split(".")
    at = document
    for parent in parents:
        at = at[parent]
    at[name] = value


def delete_at(document: Document, path: str) -> None:
    *parents, name = path.split(".")
    at = document
    for parent in parents:
        at = at[parent]
    del at[name]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "path",
    [
        "schema_version",
        "kind",
        "id",
        "commit",
        "command",
        "app",
        "engine",
        "engine.name",
        "engine.version",
        "images",
        "images.engine",
        "gpu",
        "client",
        "client.architecture",
        "client.operating_system",
        "compile_cache",
        "points",
        "points.request_sent",
    ],
)
def test_a_file_with_a_fact_missing_is_refused(kind: str, path: str) -> None:
    document = DOCUMENTS[kind]()
    delete_at(document, path)

    assert not by_schema(document)
    assert not by_models(document)


@pytest.mark.parametrize(
    ("kind", "point"),
    [(kind, point) for kind in KINDS for point in DOCUMENTS[kind]()["points"]],
)
def test_every_point_that_is_not_the_container_s_is_required(
    kind: str, point: str
) -> None:
    document = DOCUMENTS[kind]()
    del document["points"][point]
    optional = kind == "end-to-end" and point in (
        "container_started",
        "weights_loaded",
        "engine_ready",
    )

    assert by_schema(document) is optional
    assert by_models(document) is optional


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("commit", "0123abc"),
        ("images.engine", "sha256:123"),
        ("images.base", "latest"),
        ("compile_cache", "cold"),
        ("app", "Slm Ocr"),
        ("app", "someone--app-api.modal.run"),
        ("engine.name", "vllm.modal.run"),
        ("id", "A/b"),
        ("points.request_sent", "2027-01-05T10:00:00+01:00"),
        ("points.request_sent", "2027-01-05 10:00:00Z"),
        ("points.request_sent", "2027-02-30T10:00:00Z"),
        ("kind", "warm-start"),
        ("schema_version", "2.0.0"),
        ("headers", {"Modal-Key": "planted-id"}),
        ("url", "example.test"),
        ("engine.base_url", "example.test"),
        ("points.first_byte", "2027-01-05T10:00:00Z"),
    ],
)
def test_a_file_that_says_something_else_is_refused(
    kind: str, path: str, value: object
) -> None:
    document = DOCUMENTS[kind]()
    set_at(document, path, value)

    assert not by_schema(document)
    assert not by_models(document)


# Where a file has free text, which a URL, a header or a path could be written in.
FREE_TEXT = (
    "command",
    "engine.version",
    "gpu",
    "client.architecture",
    "client.processor",
    "client.operating_system",
)


@pytest.mark.parametrize("path", FREE_TEXT)
@pytest.mark.parametrize(
    "text",
    [
        "https://someone--app-api.modal.run",
        "http://example.test/v1/jobs",
        "someone--app-api.modal.run/v1/jobs",
        "SOMEONE--APP-API.MODAL.RUN",
        "127.0.0.1:18040",
        "localhost:18040",
        "Modal-Key: planted-id",
        "modal-secret planted",
        "Authorization: planted",
        "Bearer planted",
        "Cookie: planted",
        "X-Api-Key: planted",
        "--header 'X: planted'",
        "--engine-header=X:planted",
        "/Users/someone/weights",
        "/home/someone/weights",
        "C:\\Users\\someone\\weights",
        "c:/users/someone",
    ],
)
def test_a_url_a_header_or_a_home_path_is_refused_in_any_text(
    path: str, text: str
) -> None:
    document = engine_document()
    set_at(document, path, f"before {text}")

    assert not by_schema(document)
    assert not by_models(document)


@pytest.mark.parametrize(
    "text",
    [
        "just modal-target-cold-start '<base-url>' --gpu 'NVIDIA L4'",
        "just modal-cold-start vllm-glm-ocr <elsewhere>/notes.txt",
        "~/notes",
        "Intel(R) Xeon(R) CPU @ 2.20GHz",
        "vllm/vllm-openai:v0.35.0",
        "0.35.0+cu132",
    ],
)
def test_ordinary_text_is_accepted(text: str) -> None:
    document = engine_document()
    document["command"] = text

    assert by_schema(document)
    assert by_models(document)


def test_the_schema_refuses_what_the_models_refuse_in_text() -> None:
    refused = json.loads(SCHEMA_PATH.read_bytes())["$defs"]["text"]["not"]["anyOf"]

    assert [each["pattern"] for each in refused] == list(cold_start.REFUSED_IN_TEXT)


def at_time(point: str) -> str:
    return f"2027-01-05T10:00:{point}Z"


@pytest.mark.parametrize(
    ("kind", "earlier", "later"),
    [
        ("engine", "request_sent", "container_started"),
        ("engine", "container_started", "engine_process_started"),
        ("engine", "engine_process_started", "weights_loaded"),
        ("engine", "weights_loaded", "engine_ready"),
        ("engine", "engine_ready", "first_token_received"),
        ("engine", "first_token_received", "last_token_received"),
        ("end-to-end", "request_sent", "accepted"),
        ("end-to-end", "accepted", "result_received"),
        ("end-to-end", "request_sent", "job_started"),
        ("end-to-end", "job_started", "job_finished"),
        ("end-to-end", "job_finished", "result_received"),
        ("end-to-end", "request_sent", "container_started"),
        ("end-to-end", "container_started", "weights_loaded"),
        ("end-to-end", "weights_loaded", "engine_ready"),
        ("end-to-end", "engine_ready", "job_started"),
    ],
)
def test_a_point_out_of_order_is_refused(kind: str, earlier: str, later: str) -> None:
    document = DOCUMENTS[kind]()
    points = document["points"]
    points[earlier], points[later] = points[later], points[earlier]

    assert not by_models(document)
    with pytest.raises(ValidationError, match="out of order"):
        cold_start.parse(json.dumps(document))


def test_the_client_s_points_of_an_engine_file_are_ordered_among_themselves() -> None:
    # Each neighbour is within the second two clocks may differ by, and the
    # client's own points still go backwards.
    document = engine_document()
    points = document["points"]
    points["request_sent"] = at_time("00.000")
    for point in cold_start.CONTAINER_POINTS:
        points[point] = "2027-01-05T09:59:59Z"
    for point in ("first_token_received", "last_token_received"):
        points[point] = "2027-01-05T09:59:58Z"

    with pytest.raises(ValidationError, match="first_token_received is before"):
        cold_start.parse(json.dumps(document))


def test_two_points_of_one_clock_may_be_equal_and_never_go_backwards() -> None:
    document = engine_document()
    document["points"]["container_started"] = at_time("20.000")
    document["points"]["engine_process_started"] = at_time("20.000")
    assert by_models(document)

    document["points"]["engine_process_started"] = at_time("19.999")
    assert not by_models(document)


def test_two_clocks_may_differ_by_up_to_a_second() -> None:
    document = end_to_end_document()
    document["points"]["result_received"] = at_time("29.500")
    document["points"]["job_finished"] = at_time("30.400")
    document["points"]["job_started"] = at_time("10.000")
    document["points"]["engine_ready"] = at_time("09.500")
    for point in ("container_started", "weights_loaded", "accepted"):
        document["points"][point] = at_time("05.000")
    assert by_models(document)

    document["points"]["job_finished"] = at_time("31.000")
    assert not by_models(document)


def test_a_point_is_compared_with_the_next_one_that_is_there() -> None:
    document = end_to_end_document()
    del document["points"]["engine_ready"]
    document["points"]["weights_loaded"] = "2027-01-05T10:02:10Z"

    assert not by_models(document)


def test_the_accepted_answer_and_the_start_of_the_job_are_not_ordered() -> None:
    # The job may start before the client has its 202: each is after the request.
    document = end_to_end_document()
    document["points"]["accepted"] = "2027-01-05T10:02:10Z"

    assert by_models(document)


def test_the_models_take_a_time_in_utc_only() -> None:
    utc = datetime(2027, 1, 5, 10, tzinfo=UTC)
    points = dict.fromkeys(engine_document()["points"], utc)

    assert cold_start.EnginePoints.model_validate(points).request_sent == utc
    points["request_sent"] = utc.astimezone(timezone(timedelta(hours=1)))
    with pytest.raises(ValidationError, match="a time is in UTC"):
        cold_start.EnginePoints.model_validate(points)


# Values, as JSON writes them, that one of the two might read and the other not.
ODD_VALUES = (
    "null",
    "true",
    "0",
    "1.5",
    "[]",
    "{}",
    *(
        json.dumps(text)
        for text in (
            "",
            "0",
            "abc",
            "engine",
            "filled",
            "1.0.0",
            "20270105",
            "2027-01-05",
            "2027-02-30T10:00:00Z",
            "2027-01-05T10:00Z",
            "2027-01-05T10:00:00",
            "2027-01-05T10:00:00z",
            "2027-01-05t10:00:00Z",
            "2027-01-05T10:00:00+00:00",
            "2027-01-05T10:00:00.1234567Z",
            "2027-01-05T10:00:60Z",
            "0000-01-01T00:00:00Z",
            "0" * 40,
            "sha256:" + "0" * 64,
        )
    ),
)

_HERE = "<here>"


def changed(value: Any) -> Iterator[tuple[tuple[str, ...], str]]:
    """Each value of a document, and the odd values to put in its place."""
    if not isinstance(value, dict):
        return
    for step, child in cast("dict[str, Any]", value).items():
        texts = [*ODD_VALUES]
        if isinstance(child, str):
            texts.append(json.dumps(child + "\n"))
        for text in texts:
            yield (step,), text
        for path, text in changed(child):
            yield (step, *path), text


@pytest.mark.parametrize("kind", KINDS)
def test_the_schema_and_the_models_agree_on_every_value(kind: str) -> None:
    document = DOCUMENTS[kind]()
    validator = schema()
    disagreements: list[str] = []
    for path, odd in changed(document):
        copy = json.loads(json.dumps(document))
        set_at(copy, ".".join(path), _HERE)
        text = json.dumps(copy).replace(json.dumps(_HERE), odd)
        valid = validator.is_valid(json.loads(text))
        try:
            cold_start.parse(text)
            accepted = True
        except ValidationError as error:
            # Order is the models' alone: a schema cannot say it.
            accepted = "out of order" in str(error)
        if valid != accepted:
            disagreements.append(f"{'.'.join(path)}={odd}: schema {valid}")

    assert disagreements == []


def machine() -> Machine:
    return Machine(Path("/Users/someone"), "Someones-MacBook.local")


def built(change: Callable[[Document], None] = lambda document: None) -> Any:
    document = end_to_end_document()
    change(document)
    return cold_start.parse(json.dumps(document))


# Made up. The host of a Modal URL names the workspace.
PLANTED = "planted-id-0a1b2c3d"
SECRETS = Secrets("https://someone--app-api.modal.run", {"Modal-Key": PLANTED})


def test_the_writer_puts_a_file_under_its_app_by_the_day_and_the_id(
    tmp_path: Path,
) -> None:
    path = cold_start.write(built(), tmp_path, secrets=SECRETS, machine=machine())

    assert path == tmp_path / "slm-ocr-target/2027-01-05-0a1b2c3d.json"
    text = path.read_text(encoding="utf-8")
    assert text.endswith("}\n")
    assert json.loads(text) == end_to_end_document()


def test_a_point_that_is_absent_is_not_written(tmp_path: Path) -> None:
    def without(document: Document) -> None:
        del document["points"]["engine_ready"]

    path = cold_start.write(
        built(without), tmp_path, secrets=SECRETS, machine=machine()
    )

    assert "engine_ready" not in path.read_text(encoding="utf-8")
    assert "null" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "leak",
    [PLANTED, PLANTED.upper(), "someone--app", "Someones-MacBook"],
    ids=["value", "value-in-capitals", "workspace-and-app", "machine-name"],
)
def test_the_writer_refuses_a_secret_of_the_run_and_the_machine_s_name(
    leak: str, tmp_path: Path
) -> None:
    def leaking(document: Document) -> None:
        document["gpu"] = f"NVIDIA {leak}"

    results = tmp_path / "results"

    with pytest.raises(SecretFoundError) as refusal:
        cold_start.write(built(leaking), results, secrets=SECRETS, machine=machine())

    assert leak.casefold() not in str(refusal.value).casefold()
    assert not results.exists()


def test_the_home_directory_is_written_as_a_tilde(tmp_path: Path) -> None:
    home = Machine(Path("/opt/someone"), "host")

    def under_home(document: Document) -> None:
        document["gpu"] = "/opt/someone/gpu"

    path = cold_start.write(
        built(under_home), tmp_path, secrets=Secrets(), machine=home
    )

    assert json.loads(path.read_text())["gpu"] == "~/gpu"
