"""Write the fixture documents under ``contracts/examples/documents/``.

All of them are made here, so their licence is the project's own. Run it from
anywhere with ``uv run --locked python contract-suite/scripts/make_documents.py``.
The encrypted PDF differs from run to run, because its key material is random.
"""

import hashlib
from io import BytesIO
from pathlib import Path

from PIL import Image
from pypdf import PdfWriter

DOCUMENTS = Path(__file__).resolve().parents[2] / "contracts" / "examples" / "documents"

SIDE = 32
# Noise, so that the image data is long enough to be cut in the middle.
PIXELS = b"".join(
    hashlib.sha256(index.to_bytes(4, "big")).digest()
    for index in range(SIDE * SIDE * 3 // 32)
)


def image(image_format: str) -> bytes:
    buffer = BytesIO()
    Image.frombytes("RGB", (SIDE, SIDE), PIXELS).save(buffer, format=image_format)
    return buffer.getvalue()


def pdf(password: str | None = None) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    if password is not None:
        # RC4 needs no cryptography library; the fixture protects nothing.
        writer.encrypt(password, algorithm="RC4-128")
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def documents() -> dict[str, bytes]:
    png, jpeg, one_page = image("PNG"), image("JPEG"), pdf()
    return {
        # Accepted.
        "one-page.pdf": one_page,
        "image.png": png,
        "image.jpg": jpeg,
        "png-named.pdf": png,
        # Not of an accepted type: no accepted signature at offset 0.
        "text-named.pdf": b"A text file. Its name says PDF; its bytes do not.\n",
        "bytes-before-signature.pdf": b"\n\n" + one_page,
        # Of an accepted type, but not to be opened.
        "truncated.png": png[: len(png) // 2],
        "truncated.jpg": jpeg[: len(jpeg) // 2],
        "no-structure.pdf": b"%PDF-1.7\nThe signature of a PDF, and no more.\n%%EOF\n",
        "encrypted.pdf": pdf(password="slm-ocr"),  # noqa: S106
    }


def main() -> None:
    DOCUMENTS.mkdir(parents=True, exist_ok=True)
    for name, content in documents().items():
        (DOCUMENTS / name).write_bytes(content)


if __name__ == "__main__":
    main()
