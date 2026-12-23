"""The in-memory implementation: a Starlette application.

It implements ``contracts/openapi.yaml`` with no engine and no storage, so that
the contract suite has something to run against. No document is worked on: every
job ends with the outcome given at startup, after the delays given there, and a
result is one of the examples in ``contracts/examples/valid/``.
"""

import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Literal, cast

from python_multipart.multipart import parse_options_header
from starlette.applications import Starlette
from starlette.datastructures import FormData, Headers, UploadFile
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from slm_ocr_contract.memory.documents import count_pages, document_type

# The limit on a document (C5).
DOCUMENT_LIMIT = 10 * 1024 * 1024
# The largest request body that is read (C14). A larger one is refused unread.
BODY_ALLOWANCE = DOCUMENT_LIMIT + 64 * 1024
# The most pages a PDF may have, unless another limit is given.
PAGE_LIMIT = 500

# How a job ends.
Outcome = Literal["succeeded", "partial", "failed"]

_EXAMPLES = Path(__file__).resolve().parents[4] / "contracts" / "examples" / "valid"
# The result of each outcome that has one.
_RESULTS: dict[Outcome, str] = {
    "succeeded": "two-stage-pdf.json",
    "partial": "partial-with-failed-elements.json",
}


@dataclass(frozen=True)
class Job:
    """A job and its schedule, fixed when its document is accepted. Its state at
    any moment follows from the two, so nothing runs in the background."""

    job_id: str
    created_at: datetime
    started_at: datetime
    finished_at: datetime
    outcome: Outcome

    def status(self, now: datetime) -> str:
        if now < self.started_at:
            return "queued"
        if now < self.finished_at:
            return "running"
        return self.outcome


def _timestamp(moment: datetime) -> str:
    """A moment in UTC as the contract writes it, ending in ``Z``."""
    return moment.isoformat().removesuffix("+00:00") + "Z"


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


async def _read_document(request: Request) -> bytes:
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
        return await parts[0].read()
    finally:
        await form.close()


def _check(document: bytes, page_limit: int) -> None:
    """Refuse a document that gets no job, in the order the contract gives."""
    if len(document) > DOCUMENT_LIMIT:
        raise _too_large()
    kind = document_type(document)
    if kind is None:
        raise RefusalError(
            415,
            "unsupported_document_type",
            "The document's signature is not that of a PDF, a PNG or a JPEG.",
        )
    pages = count_pages(document, kind)
    if pages is None:
        raise RefusalError(
            422,
            "unreadable_document",
            "The document does not parse, is a PDF that needs a password, or is an "
            "image over the pixel limit.",
        )
    if pages > page_limit:
        raise RefusalError(
            422,
            "too_many_pages",
            f"The document has {pages} pages, more than the limit of {page_limit}.",
        )


async def submit(request: Request) -> Response:
    _check(await _read_document(request), request.app.state.page_limit)
    created_at = datetime.now(UTC)
    started_at = created_at + request.app.state.delay_before_running
    job = Job(
        job_id=str(uuid.uuid4()),
        created_at=created_at,
        started_at=started_at,
        finished_at=started_at + request.app.state.delay_before_end,
        outcome=request.app.state.outcome,
    )
    jobs: dict[str, Job] = request.app.state.jobs
    jobs[job.job_id] = job
    return JSONResponse(
        {"job_id": job.job_id, "status": "queued"},
        status_code=202,
        headers={"location": f"/v1/jobs/{job.job_id}"},
    )


def _job(request: Request) -> Job:
    jobs: dict[str, Job] = request.app.state.jobs
    job = jobs.get(request.path_params["job_id"])
    if job is None:
        raise RefusalError(404, "job_not_found", "No job has this ID.")
    return job


async def read_job(request: Request) -> Response:
    job = _job(request)
    now = datetime.now(UTC)
    status = job.status(now)
    # A member that does not apply is absent.
    body: dict[str, object] = {
        "job_id": job.job_id,
        "status": status,
        "created_at": _timestamp(job.created_at),
    }
    if now >= job.started_at:
        body["started_at"] = _timestamp(job.started_at)
    if now >= job.finished_at:
        body["finished_at"] = _timestamp(job.finished_at)
    if status == "failed":
        body["error"] = {
            "code": "processing_failed",
            "message": "The in-memory implementation was started to fail every job.",
        }
    return JSONResponse(body)


async def read_result(request: Request) -> Response:
    job = _job(request)
    status = job.status(datetime.now(UTC))
    if status in ("queued", "running"):
        raise RefusalError(409, "job_not_finished", f"The job is {status}.")
    if job.outcome == "failed":
        raise RefusalError(409, "job_failed", "The job failed, so it has no result.")
    results: dict[Outcome, bytes] = request.app.state.results
    return Response(results[job.outcome], media_type="application/json")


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


def create_app(
    outcome: Outcome = "succeeded",
    delay_before_running: float = 0.0,
    delay_before_end: float = 0.0,
    page_limit: int = PAGE_LIMIT,
) -> Starlette:
    """The application, with no jobs yet.

    Every job ends with ``outcome``. It is queued for ``delay_before_running``
    seconds and then running for ``delay_before_end`` seconds. A PDF of more
    than ``page_limit`` pages is refused.
    """
    app = Starlette(
        routes=[
            Route("/v1/jobs", submit, methods=["POST"]),
            Route("/v1/jobs/{job_id}", read_job, methods=["GET"]),
            Route("/v1/jobs/{job_id}/result", read_result, methods=["GET"]),
        ],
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
    app.state.outcome = outcome
    app.state.delay_before_running = timedelta(seconds=delay_before_running)
    app.state.delay_before_end = timedelta(seconds=delay_before_end)
    app.state.page_limit = page_limit
    app.state.results = {
        name: (_EXAMPLES / file).read_bytes() for name, file in _RESULTS.items()
    }
    return app
