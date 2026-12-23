"""The in-memory implementation: a Starlette application.

It implements ``contracts/openapi.yaml`` with no engine and no storage, so that
the contract suite has something to run against.
"""

import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from typing import cast

from python_multipart.multipart import parse_options_header
from starlette.applications import Starlette
from starlette.datastructures import FormData, Headers, UploadFile
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from slm_ocr_contract.memory.documents import DocumentType, can_be_opened

# The limit on a document (C5).
DOCUMENT_LIMIT = 10 * 1024 * 1024
# The largest request body that is read (C14). A larger one is refused unread.
BODY_ALLOWANCE = DOCUMENT_LIMIT + 64 * 1024


@dataclass(frozen=True)
class Job:
    job_id: str
    created_at: datetime


class RefusalError(Exception):
    """A request that is answered with one of the contract's errors."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def _missing_document() -> RefusalError:
    return RefusalError(
        400, "missing_document", "The request has no file part named document."
    )


def _too_large() -> RefusalError:
    return RefusalError(
        413, "document_too_large", "The document is over the limit of 10485760 bytes."
    )


async def _read_body(request: Request) -> bytes:
    body = bytearray()
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        # What is over the allowance is read, so that the client can finish
        # sending and read the answer, but it is not kept.
        if received <= BODY_ALLOWANCE:
            body += chunk
    if received > BODY_ALLOWANCE:
        raise _too_large()
    return bytes(body)


class _Parser(MultiPartParser):
    """Starlette's parser, which also says whether the body came to its end."""

    ended = False

    def on_end(self) -> None:
        self.ended = True


async def _replay(body: bytes) -> AsyncGenerator[bytes, None]:
    yield body


async def _parse_multipart(headers: Headers, body: bytes) -> FormData:
    media_type, _ = parse_options_header(headers.get("content-type"))
    if media_type != b"multipart/form-data":
        raise _missing_document()
    parser = _Parser(
        headers,
        _replay(body),
        # The body is already bounded. The parser's own limits are lower, and
        # would refuse fields that the contract says are ignored.
        max_files=BODY_ALLOWANCE,
        max_fields=BODY_ALLOWANCE,
        max_part_size=BODY_ALLOWANCE,
    )
    try:
        form = await parser.parse()
    except MultiPartException:
        raise _missing_document() from None
    if not parser.ended:
        await form.close()
        raise _missing_document()
    return form


async def _read_document(request: Request) -> tuple[bytes, str]:
    """The content of the one file part named ``document``."""
    form = await _parse_multipart(request.headers, await _read_body(request))
    try:
        parts = form.getlist("document")
        if len(parts) > 1:
            raise RefusalError(
                400,
                "multiple_documents",
                "The request has more than one part named document.",
            )
        if not parts or not isinstance(parts[0], UploadFile):
            raise _missing_document()
        return await parts[0].read(), parts[0].filename or ""
    finally:
        await form.close()


def _check(document: bytes, filename: str) -> None:
    """Refuse a document that gets no job, in the order the contract gives."""
    if len(document) > DOCUMENT_LIMIT:
        raise _too_large()
    # MUTATION: the type is taken from the file name (R7). To be reverted.
    types: dict[str, DocumentType] = {"pdf": "PDF", "png": "PNG", "jpg": "JPEG"}
    kind = types.get(filename.rpartition(".")[2])
    if kind is None:
        raise RefusalError(
            415,
            "unsupported_document_type",
            "The document's signature is not that of a PDF, a PNG or a JPEG.",
        )
    if not can_be_opened(document, kind):
        raise RefusalError(
            422,
            "unreadable_document",
            "The document does not parse, or it is an encrypted PDF.",
        )


async def submit(request: Request) -> Response:
    _check(*await _read_document(request))
    job = Job(job_id=str(uuid.uuid4()), created_at=datetime.now(UTC))
    jobs: dict[str, Job] = request.app.state.jobs
    jobs[job.job_id] = job
    return JSONResponse(
        {"job_id": job.job_id, "status": "queued"},
        status_code=202,
        headers={"location": f"/v1/jobs/{job.job_id}"},
    )


def _problem(
    status: int,
    detail: str,
    code: str | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    body: dict[str, str | int] = {
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": detail,
    }
    if code is not None:
        body["code"] = code
    return JSONResponse(
        body,
        status_code=status,
        headers=headers,
        media_type="application/problem+json",
    )


def _refused(_: Request, error: Exception) -> Response:
    # Starlette calls a handler only with the exception it is registered for.
    refusal = cast("RefusalError", error)
    return _problem(refusal.status, refusal.detail, refusal.code)


def _not_an_operation(_: Request, error: Exception) -> Response:
    """An unknown path or a wrong method. No code of the contract says that."""
    exception = cast("HTTPException", error)
    headers = dict(exception.headers) if exception.headers else None
    return _problem(exception.status_code, exception.detail, headers=headers)


def _failed(_: Request, __: Exception) -> Response:
    return _problem(500, "The request could not be answered.", "internal_error")


def create_app() -> Starlette:
    """The application, with no jobs yet."""
    app = Starlette(
        routes=[Route("/v1/jobs", submit, methods=["POST"])],
        exception_handlers={
            RefusalError: _refused,
            HTTPException: _not_an_operation,
            Exception: _failed,
        },
    )
    # A path with a slash too many is unknown, not redirected.
    app.router.redirect_slashes = False
    jobs: dict[str, Job] = {}
    app.state.jobs = jobs
    return app
