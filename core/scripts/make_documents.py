"""Write the pipeline's fixture documents under ``core/tests/documents/``.

All of them are made here, so their licence is the project's own. Some are
damaged on purpose. Run it from
anywhere with ``uv run --locked python core/scripts/make_documents.py``. The
PDFs use the standard fonts, which are not embedded. The pixels of
``scanned-page.pdf`` come from Pillow's default font, and the compressed bytes
of the images from Pillow's libraries, so they can change with their versions.
``text-page.png`` is ``text-page.pdf`` as the pipeline renders it, so its pixels
can also change with PDFium's.
"""

import hashlib
import struct
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from slm_ocr.pipeline.documents import DocumentConfig, open_document

DOCUMENTS = Path(__file__).resolve().parents[1] / "tests" / "documents"

# Page sizes in points.
A4 = (595, 842)
LETTER_LANDSCAPE = (792, 612)

# The fonts every PDF page can name.
_FONTS = {
    "F1": "Helvetica",
    "F2": "Helvetica-Bold",
    "F3": "Times-Italic",
    "F4": "Symbol",
}


@dataclass(frozen=True)
class PdfImage:
    """A black-and-white picture, drawn over the whole page."""

    image: Image.Image


@dataclass(frozen=True)
class PdfPage:
    size: tuple[int, int]
    content: str = ""
    rotate: int = 0
    picture: PdfImage | None = None


def _stream(dictionary: str, data: bytes) -> bytes:
    head = f"<< {dictionary} /Length {len(data)} >>\nstream\n"
    return head.encode("ascii") + data + b"\nendstream"


def pdf(pages: Sequence[PdfPage]) -> bytes:
    """A PDF of these pages, the same bytes on every run."""
    objects: list[bytes] = [b""] * 2  # The catalogue and the page tree.

    def add(content: bytes) -> int:
        objects.append(content)
        return len(objects)

    fonts = " ".join(f"/{name} {add(_font(base))} 0 R" for name, base in _FONTS.items())
    kids: list[int] = []
    for page in pages:
        content = page.content
        resources = f"/Font << {fonts} >>"
        if page.picture is not None:
            picture = page.picture.image
            width, height = picture.size
            number = add(
                _stream(
                    "/Type /XObject /Subtype /Image "
                    f"/Width {width} /Height {height} /ColorSpace /DeviceGray "
                    "/BitsPerComponent 1 /Filter /FlateDecode",
                    zlib.compress(picture.tobytes(), 9),
                )
            )
            resources += f" /XObject << /Im1 {number} 0 R >>"
            content += f"q {page.size[0]} 0 0 {page.size[1]} 0 0 cm /Im1 Do Q\n"
        stream = add(_stream("", content.encode("ascii")))
        kids.append(
            add(
                (
                    "<< /Type /Page /Parent 2 0 R "
                    f"/MediaBox [0 0 {page.size[0]} {page.size[1]}] "
                    f"/Rotate {page.rotate} /Resources << {resources} >> "
                    f"/Contents {stream} 0 R >>"
                ).encode("ascii")
            )
        )
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    references = " ".join(f"{kid} 0 R" for kid in kids)
    objects[1] = f"<< /Type /Pages /Kids [{references}] /Count {len(kids)} >>".encode(
        "ascii"
    )
    return _file(objects)


def _font(base: str) -> bytes:
    encoding = "" if base == "Symbol" else " /Encoding /WinAnsiEncoding"
    return f"<< /Type /Font /Subtype /Type1 /BaseFont /{base}{encoding} >>".encode()


def _file(objects: Sequence[bytes]) -> bytes:
    out = BytesIO()
    out.write(b"%PDF-1.7\n")
    offsets: list[int] = []
    for number, content in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + content + b"\nendobj\n")
    table = out.tell()
    size = len(objects) + 1
    out.write(f"xref\n0 {size}\n0000000000 65535 f \n".encode())
    out.write("".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode())
    out.write(f"trailer\n<< /Size {size} /Root 1 0 R >>\n".encode())
    out.write(f"startxref\n{table}\n%%EOF\n".encode())
    return out.getvalue()


def text(x: float, y: float, words: str, size: float = 10, font: str = "F1") -> str:
    """A line of text, its baseline starting at (x, y) from the bottom left.

    ``words`` is printable ASCII, or a PDF escape such as ``\\345``.
    """
    escaped = words.replace("(", "\\(").replace(")", "\\)")
    return f"BT /{font} {size} Tf 1 0 0 1 {x} {y} Tm ({escaped}) Tj ET\n"


def lines(x: float, top: float, words: Sequence[str], leading: float = 13) -> str:
    """Lines of text, one under the other from ``top``."""
    return "".join(text(x, top - leading * row, line) for row, line in enumerate(words))


def rule(x0: float, y0: float, x1: float, y1: float) -> str:
    return f"{x0} {y0} m {x1} {y1} l S\n"


def rotated_page() -> bytes:
    """One page stored upright and shown rotated by 90 degrees clockwise.

    As shown it is 842 x 595 points, with a black square at its top left and a
    line of text that reads left to right.
    """
    # A point shown at (x, y) from the top left is stored at (y, x) from the
    # bottom left, and a line that reads rightwards is drawn upwards.
    square = "20 20 40 40 re f\n"
    words = "This page is stored upright and shown rotated by 90 degrees."
    line = f"BT /F1 18 Tf 0 1 -1 0 50 80 Tm ({words}) Tj ET\n"
    return pdf([PdfPage(A4, square + line, rotate=90)])


def two_sizes() -> bytes:
    """An A4 page, then a US Letter page on its side."""
    return pdf(
        [
            PdfPage(A4, text(72, 760, "An A4 page, upright.", 14)),
            PdfPage(LETTER_LANDSCAPE, text(72, 540, "A Letter page, on its side.", 14)),
        ]
    )


def sixteen_pages() -> bytes:
    """Sixteen A4 pages, with a text layer on every one."""
    return pdf(
        [
            PdfPage(
                A4,
                text(72, 770, f"Page {number} of 16", 16, "F2")
                + lines(
                    72,
                    730,
                    [
                        f"Line {row} of page {number} is here to be counted."
                        for row in range(1, 21)
                    ],
                ),
            )
            for number in range(1, 17)
        ]
    )


def scanned_page() -> bytes:
    """A page that holds only a picture of text, with no text layer."""
    picture = Image.new("1", (1240, 1754), color=1)
    draw = ImageDraw.Draw(picture)
    draw.text((140, 140), "A scanned page", font=ImageFont.load_default(56), fill=0)
    for row in range(12):
        draw.text(
            (140, 280 + 48 * row),
            "These words exist only as pixels, so they have to be recognised.",
            font=ImageFont.load_default(28),
            fill=0,
        )
    return pdf([PdfPage(A4, picture=PdfImage(picture))])


_LEFT_COLUMN = [
    [
        "A page is read by first finding its regions and",
        "then recognising each one. The two steps fail",
        "in different ways, so they are timed apart. A",
        "region that is missed loses its text, and a",
        "region that is found twice repeats it, which is",
        "why the boxes are compared before anything",
        "else is done with them.",
    ],
    [
        "The order of the regions matters as much as",
        "their number. A reader goes down the first",
        "column and then down the second, and a result",
        "that crosses from one to the other in the",
        "middle of a sentence is of little use to the",
        "programs that read it afterwards.",
    ],
]

_RIGHT_COLUMN = [
    [
        "Each region is cut out of the page and sent on",
        "its own. Small crops are quick to read and can",
        "be read side by side, up to a limit that keeps",
        "the engine busy without filling its queue. The",
        "limit is set once, for the whole run, and every",
        "document shares it.",
    ],
    [
        "A region that cannot be read is reported as",
        "failed, never as empty. A page with no words",
        "and a page whose words were lost must not",
        "look the same to the program that receives",
        "the result.",
    ],
]

_TABLE = [
    ["Step", "Pages", "Seconds", "Share"],
    ["Rasterise", "128", "3.1", "4 %"],
    ["Layout", "128", "41.7", "49 %"],
    ["Recognition", "128", "40.2", "47 %"],
]


def _formula(x: float, y: float) -> str:
    """The variance, set as a displayed formula, with its number."""
    return (
        text(x, y, "s", 16, "F4")
        + text(x + 11, y + 8, "2", 9)
        + text(x + 22, y, "=", 16, "F4")
        + text(x + 44, y + 12, "1", 13)
        + rule(x + 40, y + 7, x + 56, y + 7)
        + text(x + 44, y - 7, "n", 13, "F3")
        + text(x + 62, y - 4, "\\345", 24, "F4")
        + text(x + 66, y + 20, "n", 8, "F3")
        + text(x + 62, y - 14, "i = 1", 8, "F3")
        + text(x + 86, y, "(", 16)
        + text(x + 93, y, "x", 15, "F3")
        + text(x + 101, y - 4, "i", 8, "F3")
        + text(x + 110, y, "-", 16, "F4")
        + text(x + 122, y, "m", 16, "F4")
        + text(x + 132, y, ")", 16)
        + text(x + 138, y + 8, "2", 9)
        + text(500, y, "(1)", 11)
    )


def text_page() -> bytes:
    """A page for layout detection to find things on: a title, two columns, a
    table with its caption, and a displayed formula."""
    content = text(112, 780, "Reading a Page Region by Region", 22, "F2")
    content += text(56, 735, "1. Finding the regions", 12, "F2")
    content += lines(56, 716, _LEFT_COLUMN[0])
    content += lines(56, 612, _LEFT_COLUMN[1])
    content += text(312, 735, "2. Reading them", 12, "F2")
    content += lines(312, 716, _RIGHT_COLUMN[0])
    content += lines(312, 625, _RIGHT_COLUMN[1])

    content += text(56, 480, "Table 1. Time spent in each step for one document.")
    columns, top, height = [56, 236, 341, 441, 539], 468, 24
    for row, cells in enumerate(_TABLE):
        for left, cell in zip(columns, cells, strict=False):
            font = "F2" if row == 0 else "F1"
            content += text(left + 8, top - height * row - 16, cell, 10, font)
    for row in range(len(_TABLE) + 1):
        content += rule(56, top - height * row, 539, top - height * row)
    for left in columns:
        content += rule(left, top, left, top - height * len(_TABLE))

    content += text(56, 325, "The spread of the times is their variance:")
    content += _formula(200, 275)
    content += lines(
        56,
        225,
        [
            "Here the times of n pages are compared with their mean. A large value",
            "says that some pages take much longer than others, which is what",
            "decides how many of them are worth working on at once.",
        ],
    )
    content += text(294, 40, "1")
    return pdf([PdfPage(A4, content)])


def _encode(image: Image.Image, image_format: str, **options: object) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format=image_format, **options)
    return buffer.getvalue()


def text_page_png() -> bytes:
    """The text page as a PNG, at 100 DPI, for a parse of an image to find the
    same things on."""
    document = open_document(text_page(), DocumentConfig(dpi=100))
    return _encode(document.render(1).image, "PNG", optimize=True)


def exif_orientation_6() -> bytes:
    """A JPEG stored 300 x 200 that says to be shown rotated, as 200 x 300.

    As shown, it is white with a red square at the top left.
    """
    shown = Image.new("RGB", (200, 300), "white")
    shown.paste((255, 0, 0), (0, 0, 64, 64))
    stored = shown.transpose(Image.Transpose.ROTATE_90)
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: turn 90 degrees clockwise to show.
    return _encode(stored, "JPEG", quality=95, exif=exif)


def transparent_png() -> bytes:
    """Transparent but for an opaque blue square and a half-transparent red one.

    The transparent pixels are black underneath.
    """
    image = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    image.paste((255, 0, 0, 128), (20, 20, 80, 80))
    image.paste((0, 0, 255, 255), (120, 20, 180, 80))
    return _encode(image, "PNG")


# Cyan, magenta, yellow, black, red and grey, as CMYK.
CMYK_PATCHES = [
    (255, 0, 0, 0),
    (0, 255, 0, 0),
    (0, 0, 255, 0),
    (0, 0, 0, 255),
    (0, 255, 255, 0),
    (0, 0, 0, 128),
]


def cmyk_jpeg() -> bytes:
    """Squares of 64 pixels in a row, one for each of ``CMYK_PATCHES``."""
    image = Image.new("CMYK", (64 * len(CMYK_PATCHES), 64))
    for index, patch in enumerate(CMYK_PATCHES):
        image.paste(patch, (64 * index, 0, 64 * (index + 1), 64))
    return _encode(image, "JPEG", quality=95)


def grey_16_bit_png() -> bytes:
    """Four squares of 50 pixels in a row, of 16-bit greys."""
    greys = [0, 30_000, 65_535, 10_000]
    row = b"".join(struct.pack("<H", grey) * 50 for grey in greys)
    return _encode(Image.frombytes("I;16", (200, 50), row * 50), "PNG")


PALETTE = [(10, 200, 30), (250, 5, 90), (17, 17, 17), (255, 255, 255)]


def palette_png() -> bytes:
    """Four squares of 50 pixels in a row, one for each colour of ``PALETTE``."""
    image = Image.new("P", (200, 50))
    image.putpalette([channel for colour in PALETTE for channel in colour])
    for index in range(len(PALETTE)):
        image.paste(index, (50 * index, 0, 50 * (index + 1), 50))
    return _encode(image, "PNG")


def _noise_jpeg(**options: object) -> bytes:
    """A 64 x 64 JPEG of noise, which codes to many blocks of scan data."""
    pixels = hashlib.shake_256(b"slm-ocr noise").digest(64 * 64 * 3)
    return _encode(Image.frombytes("RGB", (64, 64), pixels), "JPEG", **options)


def _mid_scan(jpeg: bytes) -> bytes:
    """``jpeg`` cut halfway through."""
    return jpeg[: len(jpeg) // 2]


def _without_end_marker(jpeg: bytes) -> bytes:
    return jpeg.removesuffix(b"\xff\xd9")


def stray_bytes_jpeg() -> bytes:
    """A whole JPEG with three bytes between two of its header segments, which
    decoders skip."""
    jpeg = _noise_jpeg()
    # The first segment after the signature, its length counting itself.
    second = 4 + int.from_bytes(jpeg[4:6], "big")
    return jpeg[:second] + bytes(3) + jpeg[second:]


def no_end_chunk_png() -> bytes:
    """A PNG whose end chunk is missing, so that its pixels are all there."""
    png = _encode(Image.new("RGB", (64, 64), "white"), "PNG")
    # The end chunk has no data: a length, its name and a checksum, 12 bytes.
    return png[:-12]


def damaged_images() -> dict[str, bytes]:
    """Images damaged in ways that the pipeline refuses or accepts, held to the
    verdicts of ``services/api/tests/verdicts.json``."""
    baseline, progressive = _noise_jpeg(), _noise_jpeg(progressive=True)
    return {
        "truncated-baseline.jpg": _mid_scan(baseline),
        "truncated-progressive.jpg": _mid_scan(progressive),
        "no-end-marker-baseline.jpg": _without_end_marker(baseline),
        "no-end-marker-progressive.jpg": _without_end_marker(progressive),
        "closed-mid-scan.jpg": _mid_scan(baseline) + b"\xff\xd9",
        "stray-bytes.jpg": stray_bytes_jpeg(),
        "no-end-chunk.png": no_end_chunk_png(),
    }


def documents() -> dict[str, bytes]:
    return {
        "rotated-page.pdf": rotated_page(),
        "two-sizes.pdf": two_sizes(),
        "sixteen-pages.pdf": sixteen_pages(),
        "scanned-page.pdf": scanned_page(),
        "text-page.pdf": text_page(),
        "text-page.png": text_page_png(),
        "exif-orientation-6.jpg": exif_orientation_6(),
        "transparent.png": transparent_png(),
        "cmyk.jpg": cmyk_jpeg(),
        "grey-16-bit.png": grey_16_bit_png(),
        "palette.png": palette_png(),
        **damaged_images(),
    }


def main() -> None:
    DOCUMENTS.mkdir(parents=True, exist_ok=True)
    for name, content in documents().items():
        (DOCUMENTS / name).write_bytes(content)


if __name__ == "__main__":
    main()
