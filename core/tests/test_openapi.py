"""The HTTP contract: ``contracts/openapi.yaml`` and its examples."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from openapi_spec_validator import validate
from openapi_spec_validator.readers import read_from_filename
from referencing import Registry
from referencing.jsonschema import DRAFT202012

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
DOCUMENT_PATH = CONTRACTS / "openapi.yaml"
HTTP_EXAMPLES = CONTRACTS / "examples" / "http"
RESULT_SCHEMA_PATH = CONTRACTS / "result.v1.schema.json"

_read, DOCUMENT_URI = read_from_filename(str(DOCUMENT_PATH))
DOCUMENT = cast("dict[str, Any]", _read)

SUBMIT = ("post", "/v1/jobs")
STATUS = ("get", "/v1/jobs/{job_id}")
RESULT = ("get", "/v1/jobs/{job_id}/result")

# Every status each operation can return, and for an error the codes it can
# carry. The 4xx rows follow task 2.2 of the milestone 2 breakdown and C5, C6,
# C10, C11 and C13; the breakdown does not list the 500 and 503 rows.
SERVER_ERRORS = {"500": {"internal_error"}, "503": {"service_unavailable"}}
RESPONSES: dict[tuple[str, str], dict[str, set[str]]] = {
    SUBMIT: {
        "202": set(),
        "400": {"missing_document", "multiple_documents"},
        "413": {"document_too_large"},
        "415": {"unsupported_document_type"},
        "422": {"unreadable_document", "too_many_pages"},
        **SERVER_ERRORS,
    },
    STATUS: {
        "200": set(),
        "404": {"job_not_found"},
        **SERVER_ERRORS,
    },
    RESULT: {
        "200": set(),
        "404": {"job_not_found"},
        "409": {"job_not_finished", "job_failed"},
        **SERVER_ERRORS,
    },
}

ERRORS = [
    (method, path, status)
    for (method, path), statuses in RESPONSES.items()
    for status in statuses
    if int(status) >= 400
]


def pointer(*parts: str) -> str:
    return "".join("/" + part.replace("~", "~0").replace("/", "~1") for part in parts)


def follow(at: str) -> tuple[str, dict[str, Any]]:
    """The object at a JSON pointer into the document, and where it is, after
    following a ``$ref`` to another part of the document."""
    node: Any = DOCUMENT
    for part in at.split("/")[1:]:
        node = node[part.replace("~1", "/").replace("~0", "~")]
    if "$ref" in node:
        return follow(node["$ref"].removeprefix("#"))
    return at, node


def response(method: str, path: str, status: str) -> tuple[str, dict[str, Any]]:
    return follow(pointer("paths", path, method, "responses", status))


# The result schema is registered under the address a relative `$ref` in the
# document resolves to. Nothing is fetched.
REGISTRY = Registry[Any]().with_resources(
    [
        (DOCUMENT_URI, DRAFT202012.create_resource(DOCUMENT)),
        (
            RESULT_SCHEMA_PATH.as_uri(),
            DRAFT202012.create_resource(
                json.loads(RESULT_SCHEMA_PATH.read_text(encoding="utf-8"))
            ),
        ),
    ]
)


def validator_at(at: str) -> Validator:
    """A validator for the schema at a JSON pointer into the document."""
    # JSON Schema checks a `format` only when it is given a format checker.
    return Draft202012Validator(
        {"$ref": f"{DOCUMENT_URI}#{at}"},
        registry=REGISTRY,
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )


def body_validator(method: str, path: str, status: str, media_type: str) -> Validator:
    at, _ = response(method, path, status)
    return validator_at(at + pointer("content", media_type, "schema"))


def bodies() -> list[tuple[str, str, str, str]]:
    """Every body the document describes: method, path, status, media type."""
    return [
        (method, path, status, media_type)
        for path, item in DOCUMENT["paths"].items()
        for method, operation in item.items()
        if method != "parameters"
        for status in operation["responses"]
        for media_type in response(method, path, status)[1]["content"]
    ]


def examples_of(method: str, path: str, status: str, media_type: str) -> list[Path]:
    """The files a body's examples point at."""
    at, _ = response(method, path, status)
    _, media = follow(at + pointer("content", media_type))
    return [
        CONTRACTS
        / follow(at + pointer("content", media_type, "examples", name))[1][
            "externalValue"
        ]
        for name in media.get("examples", {})
    ]


def test_the_document_is_a_valid_openapi_3_1_document() -> None:
    assert DOCUMENT["openapi"].startswith("3.1.")
    validate(DOCUMENT, base_uri=DOCUMENT_URI)


def test_the_version_of_the_interface_is_1_2_0() -> None:
    assert DOCUMENT["info"]["version"] == "1.2.0"


def test_a_submission_links_to_the_reads_of_its_job() -> None:
    links = DOCUMENT["paths"]["/v1/jobs"]["post"]["responses"]["202"]["links"]

    assert {link["operationId"]: link["parameters"] for link in links.values()} == {
        "getJob": {"job_id": "$response.body#/job_id"},
        "getJobResult": {"job_id": "$response.body#/job_id"},
    }


def references(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in cast("dict[str, object]", node).items():
            if key == "$ref" and isinstance(value, str):
                yield value
            else:
                yield from references(value)
    elif isinstance(node, list):
        for item in cast("list[object]", node):
            yield from references(item)


def test_every_reference_in_the_document_resolves() -> None:
    resolver = REGISTRY.resolver(DOCUMENT_URI)
    found = set(references(DOCUMENT))

    assert "result.v1.schema.json" in found
    for reference in found:
        resolver.lookup(reference)


def test_each_operation_documents_every_status_it_can_return() -> None:
    documented = {
        (method, path): set(operation["responses"])
        for path, item in DOCUMENT["paths"].items()
        for method, operation in item.items()
        if method != "parameters"
    }

    assert documented == {key: set(value) for key, value in RESPONSES.items()}


@pytest.mark.parametrize(("method", "path", "status"), ERRORS)
def test_an_error_response_is_a_problem_detail(
    method: str, path: str, status: str
) -> None:
    _, node = response(method, path, status)

    assert set(node["content"]) == {"application/problem+json"}
    schema = node["content"]["application/problem+json"]["schema"]
    assert {"$ref": "#/components/schemas/Problem"} in schema["allOf"]


@pytest.mark.parametrize(("method", "path", "status"), ERRORS)
def test_an_error_response_carries_only_its_own_status_and_codes(
    method: str, path: str, status: str
) -> None:
    validator = body_validator(method, path, status, "application/problem+json")
    every_code = DOCUMENT["components"]["schemas"]["ErrorCode"]["enum"]

    accepted = {
        code
        for code in every_code
        if validator.is_valid({"title": "t", "status": int(status), "code": code})
    }

    assert accepted == RESPONSES[method, path][status]
    for code in accepted:
        assert not validator.is_valid({"title": "t", "status": 418, "code": code})


def test_the_error_codes_are_a_closed_list() -> None:
    assert sorted(DOCUMENT["components"]["schemas"]["ErrorCode"]["enum"]) == [
        "document_too_large",
        "internal_error",
        "job_failed",
        "job_not_finished",
        "job_not_found",
        "missing_document",
        "multiple_documents",
        "processing_failed",
        "service_unavailable",
        "too_many_pages",
        "unreadable_document",
        "unsupported_document_type",
    ]


PROBLEM = {"title": "Not Found", "status": 404, "code": "job_not_found"}


@pytest.mark.parametrize(
    "body",
    [
        {key: value for key, value in PROBLEM.items() if key != "title"},
        {key: value for key, value in PROBLEM.items() if key != "status"},
        {key: value for key, value in PROBLEM.items() if key != "code"},
        {**PROBLEM, "result": {}},
    ],
    ids=["no-title", "no-status", "no-code", "unknown-member"],
)
def test_a_problem_detail_has_a_title_a_status_a_code_and_nothing_unknown(
    body: dict[str, Any],
) -> None:
    validator = body_validator(*STATUS, "404", "application/problem+json")

    assert validator.is_valid(PROBLEM)
    assert not validator.is_valid(body)


def test_a_document_is_submitted_as_the_multipart_field_document() -> None:
    body = DOCUMENT["paths"]["/v1/jobs"]["post"]["requestBody"]

    assert body["required"] is True
    assert set(body["content"]) == {"multipart/form-data"}
    schema = body["content"]["multipart/form-data"]["schema"]
    assert schema["required"] == ["document"]
    assert "document" in schema["properties"]


def test_the_document_part_is_raw_binary_not_a_text_field() -> None:
    body = DOCUMENT["paths"]["/v1/jobs"]["post"]["requestBody"]
    part = body["content"]["multipart/form-data"]["schema"]["properties"]["document"]

    # OpenAPI 3.1 makes a multipart property with `type: string` and no
    # `contentEncoding` a text/plain part; one with no `type` is binary.
    assert "type" not in part


def test_an_accepted_document_is_answered_with_the_job_id_status_and_location() -> None:
    validator = body_validator(*SUBMIT, "202", "application/json")
    _, accepted = response(*SUBMIT, "202")

    assert validator.is_valid({"job_id": "j1", "status": "queued"})
    assert not validator.is_valid({"status": "queued"})
    assert not validator.is_valid({"job_id": "j1"})
    assert not validator.is_valid({"job_id": "j1", "status": "running"})
    assert not validator.is_valid({"job_id": "j1", "status": "queued", "result": {}})
    assert accepted["headers"]["Location"]["required"] is True


CREATED = "2026-01-01T09:00:00Z"
STARTED = "2026-01-01T09:00:01Z"
FINISHED = "2026-01-01T09:00:09Z"
JOB_ERROR = {"code": "processing_failed", "message": "no page could be read"}
QUEUED = {"job_id": "j1", "status": "queued", "created_at": CREATED}
RUNNING = {**QUEUED, "status": "running", "started_at": STARTED}
SUCCEEDED = {**RUNNING, "status": "succeeded", "finished_at": FINISHED}
PARTIAL = {**SUCCEEDED, "status": "partial"}
FAILED = {**SUCCEEDED, "status": "failed", "error": JOB_ERROR}
FAILED_UNSTARTED = {key: FAILED[key] for key in FAILED if key != "started_at"}


def without(body: dict[str, Any], key: str) -> dict[str, Any]:
    return {name: value for name, value in body.items() if name != key}


@pytest.mark.parametrize(
    "body",
    [QUEUED, RUNNING, SUCCEEDED, PARTIAL, FAILED, FAILED_UNSTARTED],
    ids=["queued", "running", "succeeded", "partial", "failed", "failed-unstarted"],
)
def test_a_job_in_each_state_can_be_read(body: dict[str, Any]) -> None:
    body_validator(*STATUS, "200", "application/json").validate(body)


@pytest.mark.parametrize(
    "body",
    [
        {**SUCCEEDED, "result": {}},
        {**QUEUED, "document": "aGVsbG8="},
        without(QUEUED, "job_id"),
        without(QUEUED, "status"),
        without(QUEUED, "created_at"),
        {**QUEUED, "status": "done"},
        {**QUEUED, "started_at": STARTED},
        {**QUEUED, "finished_at": FINISHED},
        {**QUEUED, "error": JOB_ERROR},
        without(RUNNING, "started_at"),
        {**RUNNING, "finished_at": FINISHED},
        {**RUNNING, "error": JOB_ERROR},
        without(SUCCEEDED, "started_at"),
        without(SUCCEEDED, "finished_at"),
        {**SUCCEEDED, "error": JOB_ERROR},
        without(PARTIAL, "finished_at"),
        {**PARTIAL, "error": JOB_ERROR},
        without(FAILED, "error"),
        without(FAILED, "finished_at"),
        {**FAILED, "error": {"code": "job_failed", "message": "m"}},
        {**FAILED, "error": {"code": "processing_failed"}},
        {**FAILED, "error": {**JOB_ERROR, "traceback": "..."}},
    ],
)
def test_a_job_read_rejects_what_its_state_rules_out(body: dict[str, Any]) -> None:
    assert not body_validator(*STATUS, "200", "application/json").is_valid(body)


@pytest.mark.parametrize("member", ["created_at", "started_at", "finished_at"])
@pytest.mark.parametrize(
    "value",
    [
        "yesterday",
        "",
        "2026-02-30T09:00:00Z",
        "2026-01-01T09:00:00",
        "2026-01-01T14:30:00+05:30",
    ],
    ids=["a-word", "empty", "no-such-day", "no-offset", "not-utc"],
)
def test_a_job_timestamp_is_an_rfc_3339_date_and_time_in_utc(
    member: str, value: str
) -> None:
    validator = body_validator(*STATUS, "200", "application/json")

    assert validator.is_valid(SUCCEEDED)
    assert not validator.is_valid({**SUCCEEDED, member: value})


def test_the_job_states_and_their_transitions_are_listed() -> None:
    status = DOCUMENT["components"]["schemas"]["JobStatus"]

    assert status["enum"] == ["queued", "running", "succeeded", "partial", "failed"]
    assert status["x-transitions"] == {
        "queued": ["running", "failed"],
        "running": ["succeeded", "partial", "failed"],
        "succeeded": [],
        "partial": [],
        "failed": [],
    }


def test_the_result_is_the_one_the_result_schema_describes() -> None:
    _, node = response(*RESULT, "200")
    validator = body_validator(*RESULT, "200", "application/json")
    examples = CONTRACTS / "examples"

    assert node["content"]["application/json"]["schema"] == {
        "$ref": "result.v1.schema.json"
    }
    for path in sorted((examples / "valid").glob("*.json")):
        validator.validate(json.loads(path.read_text(encoding="utf-8")))
    unknown_field = examples / "invalid" / "unknown-field.json"
    assert not validator.is_valid(json.loads(unknown_field.read_text("utf-8")))


def test_the_contract_has_no_authentication() -> None:
    assert DOCUMENT["security"] == []
    assert "securitySchemes" not in DOCUMENT["components"]


@pytest.mark.parametrize(
    ("job_id", "accepted"),
    [
        ("0b6a3f0e-8f53-4f43-9c1e-2a1f0f6d9d11", True),
        ("fc-01JAB_3", True),
        ("", False),
        ("a/b", False),
        ("..", False),
    ],
)
def test_a_job_id_is_a_string_that_fits_in_a_path_segment(
    job_id: str, accepted: bool
) -> None:
    validator = validator_at(pointer("components", "parameters", "JobId", "schema"))

    assert validator.is_valid(job_id) is accepted


@pytest.mark.parametrize(("method", "path", "status", "media_type"), bodies())
def test_the_examples_of_a_body_match_its_schema(
    method: str, path: str, status: str, media_type: str
) -> None:
    validator = body_validator(method, path, status, media_type)
    examples = examples_of(method, path, status, media_type)

    assert examples
    for example in examples:
        validator.validate(json.loads(example.read_text(encoding="utf-8")))


@pytest.mark.parametrize(("method", "path", "status"), ERRORS)
def test_an_error_response_has_an_example_of_every_code_in_use(
    method: str, path: str, status: str
) -> None:
    shown = {
        json.loads(example.read_text(encoding="utf-8"))["code"]
        for example in examples_of(method, path, status, "application/problem+json")
    }

    assert shown == RESPONSES[method, path][status]


def test_the_status_read_has_an_example_of_every_state() -> None:
    shown = {
        json.loads(example.read_text(encoding="utf-8"))["status"]
        for example in examples_of(*STATUS, "200", "application/json")
    }

    assert shown == set(DOCUMENT["components"]["schemas"]["JobStatus"]["enum"])


def test_every_http_example_is_shown_by_the_document() -> None:
    shown = {example for body in bodies() for example in examples_of(*body)}

    assert set(HTTP_EXAMPLES.glob("*.json")) <= shown
    assert set(HTTP_EXAMPLES.glob("*.json"))
