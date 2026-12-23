"""What a document is, judged by its bytes alone."""

from io import BytesIO
from typing import Literal

from PIL import JpegImagePlugin, PngImagePlugin
from pypdf import PdfReader

DocumentType = Literal["PDF", "PNG", "JPEG"]

# The most pixels an image may have, its width times its height.
_MAX_IMAGE_PIXELS = 89_478_485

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


def count_pages(document: bytes, kind: DocumentType) -> int | None:
    """The number of pages of the document, one for an image.

    None if it cannot be opened: it does not parse, it is a PDF that needs a
    password (C11), or it is an image over the pixel limit.
    """
    # The parsers raise many kinds of error on a broken file, not all their own.
    try:
        if kind == "PDF":
            reader = PdfReader(BytesIO(document))
            # A PDF with only an owner password opens with the empty one.
            if reader.is_encrypted and not reader.decrypt(""):
                return None
            # Reads the page tree.
            return len(reader.pages)
        # The plugin's own class reads the header alone. `Image.open` would also
        # warn of a large image, or refuse it, by a limit of Pillow's.
        image_class = (
            PngImagePlugin.PngImageFile
            if kind == "PNG"
            else JpegImagePlugin.JpegImageFile
        )
        with image_class(BytesIO(document)) as image:
            width, height = image.size
            if width * height > _MAX_IMAGE_PIXELS:
                return None
            # Decodes the pixels: a truncated file has an intact header.
            image.load()
    except Exception:
        return None
    return 1
