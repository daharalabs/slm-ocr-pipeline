"""What Schemathesis cannot work out from ``contracts/openapi.yaml``.

The schema of the ``document`` part has no type, so Schemathesis would send it as
a plain field, which every target refuses, and it cannot make a PDF, PNG or JPEG
in any case: no submission would get a job, and no job would be read. This says,
for the copy of the document it loads, that the part is a file, and what to fill
it with. Loaded through ``schemathesis.toml``.
"""

from pathlib import Path
from typing import Any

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
    body = raw_schema["paths"]["/v1/jobs"]["post"]["requestBody"]
    content = body["content"]["multipart/form-data"]
    content["schema"]["properties"]["document"]["contentMediaType"] = (
        "application/octet-stream"
    )
    content["encoding"] = {"document": {"contentType": _DOCUMENT_TYPE}}
