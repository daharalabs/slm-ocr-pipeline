"""What a document is, judged by its bytes alone."""

from io import BytesIO
from typing import Literal

from PIL import Image
from pypdf import PdfReader

DocumentType = Literal["PDF", "PNG", "JPEG"]

# The signature of each accepted type, at offset 0 (C15).
_SIGNATURES: dict[DocumentType, bytes] = {
    "PDF": b"%PDF-",
    "PNG": b"\x89PNG\r\n\x1a\n",
    "JPEG": b"\xff\xd8\xff",
}


def document_type(document: bytes) -> DocumentType | None:
    """The accepted type whose signature the document begins with, if any."""
    for name, signature in _SIGNATURES.items():
        if document.startswith(signature):
            return name
    return None


def can_be_opened(document: bytes, kind: DocumentType) -> bool:
    """Whether the document parses, and opens without a password (C11)."""
    # The parsers raise many kinds of error on a broken file, not all their own.
    try:
        if kind == "PDF":
            reader = PdfReader(BytesIO(document))
            # A PDF with only an owner password opens with the empty one.
            if reader.is_encrypted and not reader.decrypt(""):
                return False
            # Reads the page tree.
            len(reader.pages)
        else:
            # Pillow's decompression-bomb guard also refuses here an image that
            # is very large when decoded. That is a limit of this implementation,
            # not part of C11: the contract sets no pixel limit, which input
            # validation in milestone 7 decides.
            with Image.open(BytesIO(document), formats=[kind]) as image:
                # Decodes the pixels: a truncated file has an intact header.
                image.load()
    except Exception:
        return False
    return True
