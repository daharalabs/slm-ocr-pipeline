"""Submitting a document: ``POST /v1/jobs``."""

from typing import Any
from urllib.parse import urljoin

import httpx
import pytest

from slm_ocr_contract.suite.checks import check_response
from slm_ocr_contract.suite.documents import (
    BODY_ALLOWANCE,
    DOCUMENT_LIMIT,
    MULTIPART,
    Part,
    document_part,
    fixture,
    multipart,
    png_of_size,
)


def post(client: httpx.Client, body: bytes, content_type: str) -> httpx.Response:
    return client.post("/v1/jobs", content=body, headers={"content-type": content_type})


def submit(client: httpx.Client, *parts: Part) -> httpx.Response:
    return post(client, multipart(*parts), MULTIPART)


def assert_accepted(response: httpx.Response) -> str:
    """Check the answer to an accepted document, and give its job ID."""
    body: dict[str, Any] = check_response(response, "post", "/v1/jobs")
    assert response.status_code == 202, body
    # `Location` is resolved against the URL the document was posted to.
    url = str(response.request.url)
    assert urljoin(url, response.headers["location"]) == f"{url}/{body['job_id']}"
    return body["job_id"]


def assert_refused(response: httpx.Response, status: int, code: str) -> None:
    body: dict[str, Any] = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (status, code), body


ACCEPTED = ["one-page.pdf", "image.png", "image.jpg", "png-named.pdf"]


@pytest.mark.parametrize("name", ACCEPTED)
def test_a_document_of_an_accepted_type_gets_a_queued_job(
    client: httpx.Client, name: str
) -> None:
    assert_accepted(submit(client, document_part(fixture(name), filename=name)))


@pytest.mark.parametrize(
    ("name", "filename", "media_type"),
    [
        ("one-page.pdf", "notes.txt", "text/plain"),
        ("image.png", "scan.pdf", "application/pdf"),
        ("image.jpg", "no-extension", "application/octet-stream"),
        ("image.jpg", "", "image/png"),
    ],
    ids=["pdf-as-text", "png-as-pdf", "jpeg-unnamed", "jpeg-empty-filename"],
)
def test_the_type_is_judged_by_content_not_by_name_or_media_type(
    client: httpx.Client, name: str, filename: str, media_type: str
) -> None:
    part = document_part(fixture(name), filename=filename, media_type=media_type)

    assert_accepted(submit(client, part))


def test_a_pdf_that_opens_without_a_password_is_accepted(client: httpx.Client) -> None:
    # Encrypted with an owner password only, which restricts printing or copying.
    part = document_part(fixture("encrypted-owner-only.pdf"))

    assert_accepted(submit(client, part))


def test_each_document_gets_its_own_job(client: httpx.Client) -> None:
    part = document_part(fixture("one-page.pdf"))

    first = assert_accepted(submit(client, part))
    second = assert_accepted(submit(client, part))

    assert first != second


@pytest.mark.parametrize(
    "others",
    [
        [Part("comment", b"ignored")],
        [Part("attachment", fixture("text-named.pdf"), filename="other.txt")],
        # Larger than the 1 MiB that some multipart parsers allow a field.
        [Part("padding", b"x" * (2 * 1024 * 1024))],
    ],
    ids=["a-field", "a-file", "a-large-field"],
)
def test_other_fields_are_ignored(client: httpx.Client, others: list[Part]) -> None:
    part = document_part(fixture("image.png"))

    assert_accepted(submit(client, *others, part))


def test_a_document_of_exactly_10_mib_is_accepted(client: httpx.Client) -> None:
    document = png_of_size(DOCUMENT_LIMIT)
    assert len(document) == 10_485_760

    assert_accepted(submit(client, document_part(document)))


def test_a_body_of_10_mib_and_64_kib_is_judged_on_its_document(
    client: httpx.Client,
) -> None:
    document = document_part(png_of_size(DOCUMENT_LIMIT))
    without_padding = multipart(Part("padding", b""), document)
    padding = Part("padding", b"x" * (BODY_ALLOWANCE - len(without_padding)))
    body = multipart(padding, document)
    assert len(body) == 10_551_296

    assert_accepted(post(client, body, MULTIPART))


@pytest.mark.parametrize(
    "document",
    [
        pytest.param(png_of_size(DOCUMENT_LIMIT + 1), id="one-byte-over"),
        # The size is judged before the type.
        pytest.param(bytes(DOCUMENT_LIMIT + 1), id="one-byte-over-of-no-type"),
        # The body is over the allowance, so it may be refused unread.
        pytest.param(png_of_size(DOCUMENT_LIMIT + 1024 * 1024), id="1-mib-over"),
    ],
)
def test_a_document_over_10_mib_is_too_large(
    client: httpx.Client, document: bytes
) -> None:
    response = submit(client, document_part(document))

    assert_refused(response, 413, "document_too_large")


@pytest.mark.parametrize(
    "document",
    [
        pytest.param(fixture("text-named.pdf"), id="text-named-pdf"),
        pytest.param(fixture("bytes-before-signature.pdf"), id="pdf-not-at-offset-0"),
        pytest.param(b"", id="empty"),
        # A signature is matched whole, not by its first bytes.
        pytest.param(b"%PDF 1.7\n", id="pdf-signature-without-its-hyphen"),
        pytest.param(b"\x89PNG\n\n", id="png-signature-damaged-after-four-bytes"),
    ],
)
def test_a_document_of_no_accepted_type_is_unsupported(
    client: httpx.Client, document: bytes
) -> None:
    part = document_part(document, "document.pdf", "application/pdf")

    assert_refused(submit(client, part), 415, "unsupported_document_type")


@pytest.mark.parametrize(
    "name", ["truncated.png", "truncated.jpg", "no-structure.pdf", "encrypted.pdf"]
)
def test_a_document_that_cannot_be_opened_is_unreadable(
    client: httpx.Client, name: str
) -> None:
    response = submit(client, document_part(fixture(name), filename=name))

    assert_refused(response, 422, "unreadable_document")


PDF = fixture("one-page.pdf")


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        pytest.param(multipart(), MULTIPART, id="no-parts"),
        pytest.param(
            multipart(Part("file", PDF, filename="a.pdf")), MULTIPART, id="other-name"
        ),
        pytest.param(
            multipart(Part("document", PDF)), MULTIPART, id="a-field-not-a-file"
        ),
        pytest.param(PDF, "application/pdf", id="not-multipart"),
        pytest.param(b"", "application/json", id="empty-body"),
        pytest.param(b"not multipart at all", MULTIPART, id="malformed"),
        pytest.param(
            multipart(document_part(PDF)), "multipart/form-data", id="no-boundary"
        ),
    ],
)
def test_a_request_without_a_document_file_part_is_missing_a_document(
    client: httpx.Client, body: bytes, content_type: str
) -> None:
    assert_refused(post(client, body, content_type), 400, "missing_document")


@pytest.mark.parametrize(
    "parts",
    [
        [document_part(PDF), document_part(PDF)],
        [document_part(PDF), Part("document", b"a plain field")],
        [Part("document", b"a plain field"), document_part(PDF)],
        [Part("document", b"one"), Part("document", b"two")],
        # The number of documents is judged before what they are.
        [document_part(b"text"), document_part(b"text")],
        # And before their size. The body is within the allowance, so a target
        # has to read the fields.
        [document_part(png_of_size(DOCUMENT_LIMIT + 1)), document_part(PDF)],
    ],
    ids=[
        "two-files",
        "a-file-and-a-field",
        "a-field-and-a-file",
        "two-fields",
        "two-unsupported-files",
        "one-file-over-10-mib",
    ],
)
def test_more_than_one_part_named_document_is_refused(
    client: httpx.Client, parts: list[Part]
) -> None:
    assert_refused(submit(client, *parts), 400, "multiple_documents")
