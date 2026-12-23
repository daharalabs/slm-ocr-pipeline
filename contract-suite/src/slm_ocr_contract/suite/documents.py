"""The documents the suite submits, and the requests that carry them."""

import struct
import zlib
from dataclasses import dataclass
from io import BytesIO

from pypdf import PdfWriter

from slm_ocr_contract.suite.checks import CONTRACTS

_DOCUMENTS = CONTRACTS / "examples" / "documents"

# The limit on a document (C5), and the request body that every target accepts
# (C14).
DOCUMENT_LIMIT = 10 * 1024 * 1024
BODY_ALLOWANCE = DOCUMENT_LIMIT + 64 * 1024


def fixture(name: str) -> bytes:
    """A fixture document from ``contracts/examples/documents/``."""
    return (_DOCUMENTS / name).read_bytes()


def pdf_of_pages(pages: int) -> bytes:
    """A PDF of this many blank pages."""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _chunk(kind: bytes, data: bytes) -> bytes:
    """A PNG chunk: its length, its name, its data and their checksum."""
    name_and_data = kind + data
    return (
        struct.pack(">I", len(data))
        + name_and_data
        + struct.pack(">I", zlib.crc32(name_and_data))
    )


def png_of_pixels(width: int, height: int) -> bytes:
    """A PNG of this width and height, black and of one bit a pixel, so that
    even one of many millions of pixels is a few kilobytes."""
    # Greyscale, not interlaced.
    header = struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0)
    # Each row is a filter type, none, and then its pixels.
    rows = bytes(1 + (width + 7) // 8) * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(rows))
        + _chunk(b"IEND", b"")
    )


def png_of_size(size: int) -> bytes:
    """A PNG that opens and is exactly ``size`` bytes long.

    It is the fixture PNG with a chunk added that decoders skip, so that it is
    large without being large to decode.
    """
    png = fixture("image.png")
    # The last 12 bytes are the IEND chunk; a chunk adds 12 to its own data.
    head, end = png[:-12], png[-12:]
    return head + _chunk(b"paDd", bytes(size - len(png) - 12)) + end


@dataclass(frozen=True)
class Part:
    """One part of a multipart body. It is a file part if it has a filename."""

    name: str
    data: bytes
    filename: str | None = None
    media_type: str | None = None


def document_part(
    data: bytes,
    filename: str = "document",
    media_type: str = "application/octet-stream",
) -> Part:
    """The file part named ``document``."""
    return Part("document", data, filename, media_type)


_BOUNDARY = "contract-suite-boundary-7d5b1c3f"
MULTIPART = f"multipart/form-data; boundary={_BOUNDARY}"


def multipart(*parts: Part) -> bytes:
    """A ``multipart/form-data`` body, to be sent as ``MULTIPART``.

    It is built here, not by the HTTP client, so that its size is exact.
    """
    body: list[bytes] = []
    for part in parts:
        disposition = f'form-data; name="{part.name}"'
        if part.filename is not None:
            disposition += f'; filename="{part.filename}"'
        headers = f"Content-Disposition: {disposition}\r\n"
        if part.media_type is not None:
            headers += f"Content-Type: {part.media_type}\r\n"
        body += [f"--{_BOUNDARY}\r\n{headers}\r\n".encode(), part.data, b"\r\n"]
    body.append(f"--{_BOUNDARY}--\r\n".encode())
    return b"".join(body)
