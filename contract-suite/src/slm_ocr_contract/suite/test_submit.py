"""Submitting a document: ``POST /v1/jobs``."""

import httpx
import pytest

from slm_ocr_contract.suite.documents import (
    BODY_ALLOWANCE,
    DOCUMENT_LIMIT,
    MULTIPART,
    Part,
    document_part,
    fixture,
    multipart,
    pdf_of_pages,
    png_of_pixels,
    png_of_size,
)
from slm_ocr_contract.suite.jobs import assert_accepted, assert_refused, post, submit

ACCEPTED = ["one-page.pdf", "image.png", "image.jpg", "png-named.pdf"]


def _with_parameters(part: Part, parameters: str) -> bytes:
    """A body of ``part`` alone, its ``Content-Disposition`` having ``parameters``."""
    written = f'name="{part.name}"; filename="{part.filename}"'.encode()
    body = multipart(part)
    assert written in body
    return body.replace(written, parameters.encode(), 1)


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


def test_a_file_name_need_not_be_utf_8(client: httpx.Client) -> None:
    # A quoted string may hold any byte from 0x80 up (RFC 9110, section 5.6.4),
    # so a name in Latin-1, its `é` the one byte 0xE9, is a file name.
    part = document_part(fixture("one-page.pdf"), filename="scan-X.pdf")
    body = multipart(part).replace(b"scan-X.pdf", b"scan\xe9.pdf")

    assert_accepted(post(client, body, MULTIPART))


@pytest.mark.parametrize(
    "parameters",
    [
        # What another parameter's value says is not a parameter.
        'filename="x name=y"; name="document"',
        # A parameter's name is in any case (RFC 9110, section 5.6.6).
        'Name="document"; filename="scan.pdf"',
    ],
    ids=["after-a-file-name-that-says-name", "name-in-another-case"],
)
def test_the_document_part_is_known_by_its_name_parameter(
    client: httpx.Client, parameters: str
) -> None:
    body = _with_parameters(document_part(fixture("one-page.pdf")), parameters)

    assert_accepted(post(client, body, MULTIPART))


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

    assert_refused(response, "post", "/v1/jobs", 413, "document_too_large")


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

    assert_refused(
        submit(client, part), "post", "/v1/jobs", 415, "unsupported_document_type"
    )


@pytest.mark.parametrize(
    "name", ["truncated.png", "truncated.jpg", "no-structure.pdf", "encrypted.pdf"]
)
def test_a_document_that_cannot_be_opened_is_unreadable(
    client: httpx.Client, name: str
) -> None:
    response = submit(client, document_part(fixture(name), filename=name))

    assert_refused(response, "post", "/v1/jobs", 422, "unreadable_document")


def test_an_image_at_the_pixel_limit_is_accepted(client: httpx.Client) -> None:
    # 89,478,485 pixels, the most an image may have, in a few kilobytes.
    assert_accepted(submit(client, document_part(png_of_pixels(16_385, 5_461))))


def test_an_image_one_pixel_over_the_limit_is_unreadable(
    client: httpx.Client,
) -> None:
    response = submit(client, document_part(png_of_pixels(1_026, 87_211)))

    assert_refused(response, "post", "/v1/jobs", 422, "unreadable_document")


class TestThePageLimit:
    """A target's page limit is its own configuration, given as ``--page-limit``."""

    def test_a_pdf_of_as_many_pages_is_accepted(
        self, client: httpx.Client, page_limit: int
    ) -> None:
        assert_accepted(submit(client, document_part(pdf_of_pages(page_limit))))

    def test_a_pdf_of_one_page_more_has_too_many(
        self, client: httpx.Client, page_limit: int
    ) -> None:
        response = submit(client, document_part(pdf_of_pages(page_limit + 1)))

        assert_refused(response, "post", "/v1/jobs", 422, "too_many_pages")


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
        pytest.param(
            _with_parameters(
                document_part(PDF),
                'note="x name=document y"; name="other"; filename="a.pdf"',
            ),
            MULTIPART,
            id="name-document-inside-another-value",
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
    assert_refused(
        post(client, body, content_type), "post", "/v1/jobs", 400, "missing_document"
    )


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
    assert_refused(
        submit(client, *parts), "post", "/v1/jobs", 400, "multiple_documents"
    )
