"""The result contract: ``contracts/result.v1.schema.json``, its examples and the
Python types in ``slm_ocr.result``."""

import json
import re
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from pydantic import ValidationError

from slm_ocr.result import (
    SCHEMA_VERSION,
    ElementStatus,
    ElementType,
    PageUnit,
    Result,
    TextFormat,
)

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
SCHEMA_PATH = CONTRACTS / "result.v1.schema.json"
VALID = sorted((CONTRACTS / "examples" / "valid").glob("*.json"))
INVALID = CONTRACTS / "examples" / "invalid"


class SchemaRule(NamedTuple):
    """The one rule an invalid example breaks, and where the schema says so."""

    rule: str
    path: str
    keyword: str  # "not" for a property the schema rules out altogether


# Invalid examples the schema rejects on its own.
BREAKS_THE_SCHEMA = {
    "unknown-element-type": SchemaRule(
        "element types are a closed list", "$.elements[0].type", "enum"
    ),
    "unknown-field": SchemaRule(
        "objects take no other fields", "$.elements[0]", "additionalProperties"
    ),
    "missing-schema-version": SchemaRule(
        "a result states its version", "$", "required"
    ),
    "other-major-version": SchemaRule(
        "this file holds version 1 only", "$.schema_version", "enum"
    ),
    "no-pages": SchemaRule("a document has at least one page", "$.pages", "minItems"),
    "unknown-page-unit": SchemaRule(
        "a page is measured in points or pixels", "$.pages[0].unit", "enum"
    ),
    "zero-page-width": SchemaRule(
        "a page has a positive size", "$.pages[0].width", "exclusiveMinimum"
    ),
    "bounding-box-outside-page": SchemaRule(
        "a bounding box is in fractions of the page",
        "$.elements[0].bounding_box[2]",
        "maximum",
    ),
    "bounding-box-with-three-numbers": SchemaRule(
        "a bounding box is four numbers", "$.elements[0].bounding_box", "minItems"
    ),
    "confidence-above-one": SchemaRule(
        "confidence is in [0, 1]", "$.elements[0].confidence", "maximum"
    ),
    "succeeded-element-without-text": SchemaRule(
        "a succeeded element has text", "$.elements[0]", "required"
    ),
    "succeeded-element-with-error": SchemaRule(
        "a succeeded element has no error", "$.elements[0].error", "not"
    ),
    "failed-element-with-text": SchemaRule(
        "a failed element has no text", "$.elements[0].text", "not"
    ),
    "failed-element-without-error": SchemaRule(
        "a failed element has an error", "$.elements[0]", "required"
    ),
    "table-without-text-format": SchemaRule(
        "a table says its text format", "$.elements[0]", "required"
    ),
    "formula-in-html": SchemaRule(
        "a formula is LaTeX", "$.elements[0].text_format", "const"
    ),
    "paragraph-with-text-format": SchemaRule(
        "only tables and formulas have a text format",
        "$.elements[0].text_format",
        "not",
    ),
}

# Invalid examples that satisfy the schema, because JSON Schema cannot express
# the rule, and that the semantic check of the Python types rejects. The value is
# the message of that rule.
BREAKS_A_SEMANTIC_RULE = {
    "duplicate-element-id": "element IDs must be unique: 'e1'",
    "duplicate-reading-order": "reading-order positions must be unique: 0",
    "duplicate-page-number": "page numbers must be unique: 1",
    "element-on-missing-page": (
        "element 'e1' is on page 2, which is not in the document"
    ),
    "bounding-box-x0-not-below-x1": "element 'e1': a bounding box needs x0 < x1",
    "bounding-box-y0-not-below-y1": "element 'e1': a bounding box needs y0 < y1",
}


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_schema_is_a_valid_draft_2020_12_schema() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    Draft202012Validator.check_schema(schema)


def schema_validator() -> Validator:
    return Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


@pytest.mark.parametrize("path", VALID, ids=lambda path: path.stem)
def test_a_valid_example_satisfies_the_schema(path: Path) -> None:
    schema_validator().validate(load(path))


def test_every_invalid_example_is_named_with_the_rule_it_breaks() -> None:
    on_disk = {path.stem for path in INVALID.glob("*.json")}

    assert on_disk == BREAKS_THE_SCHEMA.keys() | BREAKS_A_SEMANTIC_RULE.keys()


@pytest.mark.parametrize("name", BREAKS_THE_SCHEMA)
def test_the_schema_rejects_an_example_for_the_one_rule_it_breaks(name: str) -> None:
    expected = BREAKS_THE_SCHEMA[name]

    errors = list(schema_validator().iter_errors(load(INVALID / f"{name}.json")))

    found = [(error.json_path, error.validator) for error in errors]
    assert found == [(expected.path, expected.keyword)], expected.rule


@pytest.mark.parametrize("name", BREAKS_A_SEMANTIC_RULE)
def test_a_semantic_rule_is_beyond_the_schema(name: str) -> None:
    schema_validator().validate(load(INVALID / f"{name}.json"))


def parse(body: object) -> Result:
    return Result.model_validate(body)


@pytest.mark.parametrize("path", VALID, ids=lambda path: path.stem)
def test_a_valid_example_survives_a_round_trip_through_the_types(path: Path) -> None:
    original = load(path)

    result = Result.model_validate_json(path.read_text(encoding="utf-8"))
    dumped = json.loads(result.model_dump_json())

    schema_validator().validate(dumped)
    assert dumped == original
    assert result.model_dump(mode="json") == original
    assert parse(original) == result


def from_a_newer_minor_version() -> dict[str, Any]:
    """A result with an element type and fields that version 1.0.0 does not have."""
    return {
        "schema_version": "1.7.0",
        "pages": [{"number": 1, "width": 612, "height": 792, "unit": "point"}],
        "markdown": "",
        "language": "en",
        "elements": [
            {
                "id": "e1",
                "type": "chart",
                "page": 1,
                "bounding_box": [0.1, 0.1, 0.9, 0.5],
                "reading_order": 0,
                "status": "succeeded",
                "text": "a,b\n1,2",
                "text_format": "markdown",
                "series": 2,
            }
        ],
    }


def test_a_consumer_reads_an_unknown_type_as_other_and_ignores_unknown_fields() -> None:
    result = parse(from_a_newer_minor_version())

    assert result.elements[0].type is ElementType.OTHER
    assert result.elements[0].text == "a,b\n1,2"
    dumped = result.model_dump(mode="json")
    assert "language" not in dumped
    assert "series" not in dumped["elements"][0]


def test_the_schema_holds_a_producer_to_the_current_version() -> None:
    errors = schema_validator().iter_errors(from_a_newer_minor_version())

    assert {(error.json_path, error.validator) for error in errors} >= {
        ("$", "additionalProperties"),
        ("$.schema_version", "enum"),
        ("$.elements[0]", "additionalProperties"),
        ("$.elements[0].type", "enum"),
    }


@pytest.mark.parametrize("version", ["2.0.0", "0.9.0", "1.0", "1.01.0", "v1.0.0"])
def test_the_types_read_version_1_only(version: str) -> None:
    body = from_a_newer_minor_version() | {"schema_version": version}

    with pytest.raises(ValidationError, match="schema_version"):
        parse(body)


# Rules only the producer's schema holds: a consumer reads past them (C9).
CONSUMERS_READ = {"unknown-element-type", "unknown-field"}


@pytest.mark.parametrize("name", BREAKS_THE_SCHEMA)
def test_the_types_reject_what_the_schema_rejects_except_what_is_newer(
    name: str,
) -> None:
    body = load(INVALID / f"{name}.json")

    if name in CONSUMERS_READ:
        parse(body)
    else:
        with pytest.raises(ValidationError):
            parse(body)


@pytest.mark.parametrize("name", BREAKS_A_SEMANTIC_RULE)
def test_the_semantic_check_rejects_an_example_for_the_one_rule_it_breaks(
    name: str,
) -> None:
    with pytest.raises(ValidationError) as raised:
        parse(load(INVALID / f"{name}.json"))

    messages = [error["msg"] for error in raised.value.errors()]
    assert messages == [f"Value error, {BREAKS_A_SEMANTIC_RULE[name]}"]


def test_an_integer_written_as_a_float_is_read_as_the_schema_reads_it() -> None:
    body = from_a_newer_minor_version() | {
        "schema_version": "1.0.0",
        "pages": [{"number": 1.0, "width": 612, "height": 792, "unit": "point"}],
    }

    assert parse(body).pages[0].number == 1


@pytest.mark.parametrize(
    "number", ["1", True, 1.5], ids=["a string", "a boolean", "a fraction"]
)
def test_only_a_whole_number_is_a_page_number(number: object) -> None:
    body = from_a_newer_minor_version() | {
        "pages": [{"number": number, "width": 612, "height": 792, "unit": "point"}]
    }

    with pytest.raises(ValidationError, match="number"):
        parse(body)


def definitions() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))["$defs"]


def test_the_types_and_the_schema_hold_the_same_closed_lists() -> None:
    defs = definitions()
    element = defs["element"]["properties"]

    assert list(ElementType) == defs["element_type"]["enum"]
    assert list(ElementStatus) == element["status"]["enum"]
    assert list(TextFormat) == element["text_format"]["enum"]
    assert list(PageUnit) == defs["page"]["properties"]["unit"]["enum"]


def test_the_types_write_a_version_the_schema_accepts() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert SCHEMA_VERSION in schema["properties"]["schema_version"]["enum"]


def test_the_schema_closes_every_object() -> None:
    objects: list[dict[str, Any]] = []

    def collect(node: dict[str, Any]) -> dict[str, Any]:
        if node.get("type") == "object":
            objects.append(node)
        return node

    json.loads(SCHEMA_PATH.read_text(encoding="utf-8"), object_hook=collect)

    assert objects
    assert all(node.get("additionalProperties") is False for node in objects)


def test_the_valid_examples_use_every_element_type() -> None:
    used = {
        element.type
        for path in VALID
        for element in Result.model_validate_json(path.read_bytes()).elements
    }

    assert used == set(ElementType)


def test_the_readme_describes_every_element_type() -> None:
    readme = (CONTRACTS / "README.md").read_text(encoding="utf-8")

    described = re.findall(r"^\| `([a-z_]+)` \|", readme, flags=re.MULTILINE)

    assert described == list(ElementType)
