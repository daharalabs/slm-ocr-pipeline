"""What Schemathesis cannot work out from ``contracts/openapi.yaml``, and the
headers of ``SLM_OCR_CONTRACT_HEADERS``.

The schema of the ``document`` part has no type, so Schemathesis would send it as
a plain field, which every target refuses, and it cannot make a PDF, PNG or JPEG
in any case: no submission would get a job, and no job would be read. This says,
for the copy of the document it loads, that the part is a file, and what to fill
it with. It also keeps the name of a generated field to what a part's header may
hold. The variable's headers are added to those of ``--header``, which win, and
every header's value is hidden in the requests Schemathesis prints. A response is
printed as the target sent it, so one that repeats a value is printed with it.
Loaded through ``schemathesis.toml``.
"""

import os
from pathlib import Path
from typing import Any, cast

import schemathesis
from hypothesis import strategies as st

from slm_ocr_contract.suite import headers

# Read as the hooks load, so that a variable that cannot be used stops the run
# before any request. The error quotes no value.
_VARIABLE = headers.given([], os.environ)

_DOCUMENTS = (
    Path(__file__).resolve().parents[1] / "contracts" / "examples" / "documents"
)

# Documents that get a job, and documents that are refused, as files.
_FIXTURES = [
    "one-page.pdf",
    "image.png",
    "image.jpg",
    "encrypted.pdf",
    "truncated.png",
    "text-named.pdf",
]
_DOCUMENT_TYPE = "application/x-contract-document"

# A field's name goes into its part's header, where HTTP allows no control
# character but the tab (RFC 9110, section 5.5). The contract lets a target
# answer a header with one 400, as the API does, which would fail the check that
# valid requests are accepted, so none is sent.
_NOT_IN_A_HEADER = str.maketrans(
    dict.fromkeys(map(chr, [*range(0, 9), *range(10, 32), 127]), "_")
)

schemathesis.openapi.media_type(
    _DOCUMENT_TYPE,
    st.sampled_from([(_DOCUMENTS / name).read_bytes() for name in _FIXTURES])
    | st.binary(),
)


# Schemathesis leaves part of this decorator's type unannotated.
@schemathesis.hook  # pyright: ignore[reportUnknownMemberType]
def before_load_schema(
    context: schemathesis.HookContext, raw_schema: dict[str, Any]
) -> None:
    submission = raw_schema["paths"]["/v1/jobs"]["post"]
    content = submission["requestBody"]["content"]["multipart/form-data"]
    content["schema"]["properties"]["document"]["contentMediaType"] = (
        "application/octet-stream"
    )
    content["encoding"] = {"document": {"contentType": _DOCUMENT_TYPE}}


@schemathesis.hook  # pyright: ignore[reportUnknownMemberType]
def before_call(
    context: schemathesis.HookContext,
    case: schemathesis.Case[Any],
    kwargs: dict[str, Any],
) -> None:
    # Only a submission has a body, and only one of fields has names.
    if isinstance(case.body, dict):
        fields = cast("dict[str, Any]", case.body).items()
        case.body = {name.translate(_NOT_IN_A_HEADER): value for name, value in fields}


@schemathesis.hook  # pyright: ignore[reportUnknownMemberType]
def after_load_schema(context: schemathesis.HookContext, schema: Any) -> None:
    given: dict[str, str] = dict(schema.config.headers or {})
    named = {name.lower() for name in given}
    given.update(
        (name, value) for name, value in _VARIABLE if name.lower() not in named
    )
    schema.config.headers = given or None
    # Schemathesis hides a header only where its name looks secret.
    schema.config.output.sanitization.add_keys(given)
