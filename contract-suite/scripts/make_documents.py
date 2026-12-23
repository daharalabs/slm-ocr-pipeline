"""Write the fixture documents under ``contracts/examples/documents/``.

All of them are made here, so their licence is the project's own. Run it from
anywhere with ``uv run --locked python contract-suite/scripts/make_documents.py``.
The text in ``two-page-text.pdf`` is drawn with Pillow's default font, so its
pixels can change with the version of Pillow or FreeType. The two encrypted PDFs
differ from run to run, because their key material is random.
"""

import hashlib
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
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


def pdf(
    user_password: str | None = None,
    owner_password: str | None = None,
    algorithm: str = "RC4-128",
) -> bytes:
    """A one-page PDF, encrypted if it is given a user password.

    An empty user password makes a PDF that opens without one.
    """
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    if user_password is not None:
        # The fixtures protect nothing: their passwords are here.
        writer.encrypt(user_password, owner_password, algorithm=algorithm)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


# The text of ``two-page-text.pdf``: for each page its blocks, set well apart,
# each with the size of its type in pixels and its lines.
TEXT_PAGES = [
    [
        (56, ["Contract suite fixture"]),
        (
            30,
            [
                "This document is submitted by the contract suite to every",
                "target that it checks. Its two pages hold pictures of text",
                "and no text layer, so the words have to be recognised.",
            ],
        ),
        (40, ["What is on each page"]),
        (
            30,
            [
                "Several blocks of text stand apart from one another, so that",
                "a target has more than one piece of work to do, and can do",
                "some of it and fail the rest.",
            ],
        ),
    ],
    [
        (40, ["The second page"]),
        (
            30,
            [
                "A target that reads this page as well as the first one has",
                "worked through the whole document.",
            ],
        ),
        (
            30,
            [
                "1. The first item of a short list.",
                "2. The second item of the list.",
                "3. The third and last item.",
            ],
        ),
        (24, ["Made by make_documents.py for the contract suite."]),
    ],
]

# US Letter at 144 pixels to the inch, and its margin, in pixels.
DPI = 144
PAGE = (1224, 1584)
MARGIN = 144
BLOCK_GAP = 96


def text_page(blocks: list[tuple[int, list[str]]]) -> Image.Image:
    """A black-and-white picture of a page that holds these blocks of text."""
    page = Image.new("1", PAGE, color=1)
    draw = ImageDraw.Draw(page)
    top = MARGIN
    for size, lines in blocks:
        font = ImageFont.load_default(size)
        for line in lines:
            draw.text((MARGIN, top), line, font=font, fill=0)
            top += size * 3 // 2
        top += BLOCK_GAP
    return page


def two_page_text() -> bytes:
    """A PDF of two pages of text that exists only as pixels."""
    first, *rest = [text_page(blocks) for blocks in TEXT_PAGES]
    buffer = BytesIO()
    first.save(
        buffer,
        format="PDF",
        save_all=True,
        append_images=rest,
        resolution=DPI,
        # Left out, so that each run writes the same bytes.
        creationDate=None,
        modDate=None,
    )
    return buffer.getvalue()


def documents() -> dict[str, bytes]:
    png, jpeg, one_page = image("PNG"), image("JPEG"), pdf()
    return {
        # Accepted.
        "one-page.pdf": one_page,
        "image.png": png,
        "image.jpg": jpeg,
        "two-page-text.pdf": two_page_text(),
        "png-named.pdf": png,
        # Encrypted, but it opens without a password. AES-256 is what current
        # tools write when asked only to restrict printing or copying.
        "encrypted-owner-only.pdf": pdf(
            user_password="",
            owner_password="slm-ocr",  # noqa: S106
            algorithm="AES-256",
        ),
        # Not of an accepted type: no accepted signature at offset 0.
        "text-named.pdf": b"A text file. Its name says PDF; its bytes do not.\n",
        "bytes-before-signature.pdf": b"\n\n" + one_page,
        # Of an accepted type, but not to be opened.
        "truncated.png": png[: len(png) // 2],
        "truncated.jpg": jpeg[: len(jpeg) // 2],
        "no-structure.pdf": b"%PDF-1.7\nThe signature of a PDF, and no more.\n%%EOF\n",
        "encrypted.pdf": pdf(user_password="slm-ocr"),  # noqa: S106
    }


def main() -> None:
    DOCUMENTS.mkdir(parents=True, exist_ok=True)
    for name, content in documents().items():
        (DOCUMENTS / name).write_bytes(content)


if __name__ == "__main__":
    main()
