"""What Schemathesis cannot work out from ``contracts/openapi.yaml``.

The schema of the ``document`` part has no type, so Schemathesis would send it as
a plain field, which every target refuses, and it cannot make a PDF, PNG or JPEG
in any case: no submission would get a job, and no job would be read. This says,
for the copy of the document it loads, that the part is a file, and what to fill
it with. It also says which reads follow a submission, and keeps the name of a
generated field to what a part's header may hold. Loaded through
``schemathesis.toml``.
"""

from pathlib import Path
from typing import Any, cast

import schemathesis
from hypothesis import strategies as st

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

# The job of an accepted submission is what the two reads are of. Without this,
# Schemathesis works that out from `Location`, which it can follow only as a
# path from the root; the contract also allows a relative reference.
_READS_OF_A_JOB = {
    operation: {
        "operationId": operation,
        "parameters": {"job_id": "$response.body#/job_id"},
    }
    for operation in ("getJob", "getJobResult")
}

# A field's name goes into its part's header, where HTTP allows no control
# character but the tab (RFC 9110, section 5.5). The API answers a body with one
# 400, which the contract does not settle (issue #101), so none is sent.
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
    submission["responses"]["202"]["links"] = _READS_OF_A_JOB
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
