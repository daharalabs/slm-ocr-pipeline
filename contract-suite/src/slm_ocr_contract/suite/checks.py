"""Check what a target answers against ``contracts/openapi.yaml``."""

import json
import re
from itertools import pairwise
from pathlib import Path
from typing import Any, cast

import httpx
import yaml
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
DOCUMENT_PATH = CONTRACTS / "openapi.yaml"
RESULT_SCHEMA_PATH = CONTRACTS / "result.v1.schema.json"


def _anchored(pattern: str) -> str:
    """The pattern with each ``$`` meaning the very end of the string.

    That is what it means in JSON Schema, whose patterns are ECMA-262. Python's
    ``$`` also matches before a final newline.
    """
    # An escape or a character class is taken whole, so a `$` in it is kept.
    escape_class_or_dollar = r"\\.|\[(?:\\.|[^\]\\])*\]|\$"
    return re.sub(
        escape_class_or_dollar,
        lambda match: r"\Z" if match[0] == "$" else match[0],
        pattern,
    )


def _with_anchored_patterns(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            key: _anchored(value)
            if key == "pattern" and isinstance(value, str)
            else _with_anchored_patterns(value)
            for key, value in cast("dict[str, Any]", node).items()
        }
    if isinstance(node, list):
        return [_with_anchored_patterns(item) for item in cast("list[Any]", node)]
    return node


DOCUMENT: dict[str, Any] = _with_anchored_patterns(
    yaml.safe_load(DOCUMENT_PATH.read_text(encoding="utf-8"))
)

# The result schema is registered under the address that a relative `$ref` in
# the document resolves to. Nothing is fetched.
_REGISTRY = Registry[Any]().with_resources(
    [
        (DOCUMENT_PATH.as_uri(), DRAFT202012.create_resource(DOCUMENT)),
        (
            RESULT_SCHEMA_PATH.as_uri(),
            DRAFT202012.create_resource(
                _with_anchored_patterns(
                    json.loads(RESULT_SCHEMA_PATH.read_text(encoding="utf-8"))
                )
            ),
        ),
    ]
)


# The job states, each with the states it may move to (`x-transitions`). A
# finished state has none.
TRANSITIONS: dict[str, list[str]] = DOCUMENT["components"]["schemas"]["JobStatus"][
    "x-transitions"
]


def is_finished(status: str) -> bool:
    return not TRANSITIONS[status]


def _reachable(status: str) -> set[str]:
    """Every state a job can be in some time after it is in ``status``."""
    found: set[str] = set()
    remaining = [status]
    while remaining:
        for step in TRANSITIONS[remaining.pop()]:
            if step not in found:
                found.add(step)
                remaining.append(step)
    return found


def check_transitions(statuses: list[str]) -> None:
    """Check the states of one job, in the order they were seen.

    A client that polls may not see every state, so a change is allowed if the
    transitions lead from the one state to the other.
    """
    for before, after in pairwise(statuses):
        assert after == before or after in _reachable(before), (
            f"the job was {before} and then {after}, which no transitions lead to; "
            f"seen: {', '.join(statuses)}"
        )


def _pointer(*parts: str) -> str:
    return "".join("/" + part.replace("~", "~0").replace("/", "~1") for part in parts)


def _follow(at: str) -> tuple[str, dict[str, Any]]:
    """The object at a JSON pointer into the document, and where it is, after
    following a ``$ref`` to another part of the document."""
    node: Any = DOCUMENT
    for part in at.split("/")[1:]:
        node = node[part.replace("~1", "/").replace("~0", "~")]
    if "$ref" in node:
        return _follow(node["$ref"].removeprefix("#"))
    return at, node


def _validator(at: str) -> Validator:
    """A validator for the schema at a JSON pointer into the document."""
    # JSON Schema checks a `format` only when it is given a format checker.
    return Draft202012Validator(
        {"$ref": f"{DOCUMENT_PATH.as_uri()}#{at}"},
        registry=_REGISTRY,
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )


def check_response(response: httpx.Response, method: str, path: str) -> Any:
    """The body of ``response``, once it is what the contract describes for the
    operation: a documented status, media type and required headers, and a body
    that satisfies its schema, formats included."""
    operation = f"{method.upper()} {path}"
    status = str(response.status_code)
    documented = DOCUMENT["paths"][path][method]["responses"]
    assert status in documented, (
        f"{operation} answered {status}, which the contract does not document"
    )

    at, described = _follow(_pointer("paths", path, method, "responses", status))
    media_type = response.headers.get("content-type", "").partition(";")[0]
    media_type = media_type.strip().lower()
    assert media_type in described["content"], (
        f"{operation} answered {status} as {media_type!r}, not as one of "
        f"{sorted(described['content'])}"
    )
    for name, header in described.get("headers", {}).items():
        assert name in response.headers or not header.get("required"), (
            f"{operation} answered {status} without a {name} header"
        )

    body = response.json()
    _validator(at + _pointer("content", media_type, "schema")).validate(body)
    return body
