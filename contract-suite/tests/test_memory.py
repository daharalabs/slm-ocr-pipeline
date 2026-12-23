"""What the in-memory implementation does beyond what the suite asks of every
target. The suite covers the rest, over real HTTP (``just contract``)."""

import asyncio
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette

from slm_ocr_contract.memory import app as memory
from slm_ocr_contract.suite.checks import check_response
from slm_ocr_contract.suite.documents import (
    BODY_ALLOWANCE,
    MULTIPART,
    Part,
    document_part,
    fixture,
    multipart,
)

SUBMISSION = multipart(document_part(fixture("one-page.pdf")))


def send(
    app: Starlette,
    method: str,
    path: str,
    body: bytes = b"",
    content_type: str = MULTIPART,
) -> httpx.Response:
    """Send one request to the application, in this process."""

    async def request() -> httpx.Response:
        # A 500 is an answer here, as it is over a network.
        transport = httpx.ASGITransport(app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://memory"
        ) as client:
            headers = {"content-type": content_type}
            return await client.request(method, path, content=body, headers=headers)

    return asyncio.run(request())


def problem(response: httpx.Response) -> dict[str, Any]:
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["status"] == response.status_code
    assert body["title"]
    return body


@pytest.mark.parametrize(
    "path", ["/", "/v1", "/v1/jobs/", "/v2/jobs", "/v1/jobs/j1/unknown"]
)
def test_an_unknown_path_is_a_problem_detail_and_no_redirect(path: str) -> None:
    response = send(memory.create_app(), "POST", path)

    assert response.status_code == 404
    # The contract's codes are for its own operations; this is none of them.
    assert "code" not in problem(response)


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "OPTIONS"])
def test_a_wrong_method_is_a_problem_detail_that_names_the_right_one(
    method: str,
) -> None:
    response = send(memory.create_app(), method, "/v1/jobs")

    assert response.status_code == 405
    assert response.headers["allow"] == "POST"
    assert "code" not in problem(response)


def test_an_unexpected_failure_is_an_internal_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_: object) -> bool:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(memory, "can_be_opened", fail)

    response = send(memory.create_app(), "POST", "/v1/jobs", SUBMISSION)

    body = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (500, "internal_error")
    assert "secret detail" not in response.text


def test_a_body_cut_off_after_the_document_is_not_multipart() -> None:
    # The document part is complete, but the body never ends.
    cut = multipart(document_part(fixture("one-page.pdf")), Part("note", b"n"))[:-60]

    response = send(memory.create_app(), "POST", "/v1/jobs", cut)

    body = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (400, "missing_document")


def test_a_body_over_the_allowance_is_refused_unread() -> None:
    padding = Part("padding", bytes(BODY_ALLOWANCE))
    oversized = multipart(padding, document_part(fixture("one-page.pdf")))

    response = send(memory.create_app(), "POST", "/v1/jobs", oversized)

    body = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (413, "document_too_large")


def test_an_accepted_document_has_its_job_kept_in_memory() -> None:
    app = memory.create_app()

    accepted = send(app, "POST", "/v1/jobs", SUBMISSION).json()
    send(app, "POST", "/v1/jobs", multipart(document_part(b"text")))

    assert list(app.state.jobs) == [accepted["job_id"]]
