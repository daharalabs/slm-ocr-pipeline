"""Opening and rasterising documents: ``slm_ocr.pipeline.documents``."""

import importlib
import logging
import struct
import tempfile
import zlib
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pytest
from openapi_spec_validator.readers import read_from_filename
from PIL import ExifTags, Image, ImageOps, PngImagePlugin

from slm_ocr.pipeline.documents import (
    DocumentConfig,
    DocumentError,
    ErrorCode,
    PageContent,
    PageImage,
    SourceKind,
    UnreadableDocumentError,
    open_document,
)
from slm_ocr.result import PageUnit

CONTRACT_DOCUMENTS = (
    Path(__file__).resolve().parents[2] / "contracts" / "examples" / "documents"
)
DOCUMENTS = Path(__file__).resolve().parent / "documents"

# The verdict the contract suite expects for each of its fixtures (test_submit.py):
# the error code, or None for a document that is accepted.
VERDICTS = {
    "one-page.pdf": None,
    "image.png": None,
    "image.jpg": None,
    "two-page-text.pdf": None,
    "png-named.pdf": None,
    "encrypted-owner-only.pdf": None,
    "text-named.pdf": "unsupported_document_type",
    "bytes-before-signature.pdf": "unsupported_document_type",
    "truncated.png": "unreadable_document",
    "truncated.jpg": "unreadable_document",
    "no-structure.pdf": "unreadable_document",
    "encrypted.pdf": "unreadable_document",
}


def test_every_error_code_is_one_of_the_contracts() -> None:
    openapi, _ = read_from_filename(str(CONTRACT_DOCUMENTS.parents[1] / "openapi.yaml"))
    codes: Any = openapi["components"]

    assert set(ErrorCode) <= set(codes["schemas"]["ErrorCode"]["enum"])


def test_every_contract_fixture_has_an_expected_verdict() -> None:
    assert {path.name for path in CONTRACT_DOCUMENTS.iterdir()} == set(VERDICTS)


@pytest.mark.parametrize(("name", "code"), VERDICTS.items())
def test_a_contract_fixture_gets_the_contracts_verdict(
    name: str, code: str | None
) -> None:
    data = (CONTRACT_DOCUMENTS / name).read_bytes()

    if code is None:
        assert open_document(data).pages
        return
    with pytest.raises(DocumentError) as raised:
        open_document(data)

    assert raised.value.code == ErrorCode(code)


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"%PDF 1.7\n", id="pdf-signature-without-its-hyphen"),
        pytest.param(b"\x89PNG\n\n", id="png-signature-damaged"),
        pytest.param(b"\xff\xd8", id="jpeg-signature-cut-short"),
    ],
)
def test_a_document_without_a_whole_signature_is_unsupported(data: bytes) -> None:
    with pytest.raises(DocumentError) as raised:
        open_document(data)

    assert raised.value.code == ErrorCode.UNSUPPORTED_DOCUMENT_TYPE


def refusal(data: bytes, config: DocumentConfig | None = None) -> DocumentError:
    with pytest.raises(DocumentError) as raised:
        open_document(data, config)
    return raised.value


def pdf_of(objects: Sequence[bytes]) -> bytes:
    """A PDF of these objects, numbered from 1; the first is the catalogue."""
    out = BytesIO()
    out.write(b"%PDF-1.7\n")
    offsets: list[int] = []
    for number, content in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, content))
    table = out.tell()
    size = len(objects) + 1
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % size)
    out.writelines(b"%010d 00000 n \n" % offset for offset in offsets)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\n" % size)
    out.write(b"startxref\n%d\n%%%%EOF\n" % table)
    return out.getvalue()


CATALOGUE = b"<< /Type /Catalog /Pages 2 0 R >>"
BLANK_PAGE = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 200] >>"


def blank_pdf(pages: int) -> bytes:
    kids = b" ".join(b"%d 0 R" % (3 + index) for index in range(pages))
    tree = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, pages)
    return pdf_of([CATALOGUE, tree, *[BLANK_PAGE] * pages])


def test_a_pdf_lists_its_pages_in_points() -> None:
    document = open_document(blank_pdf(2))

    assert document.source is SourceKind.PDF
    assert [
        (page.number, page.width, page.height, page.unit, page.source)
        for page in document.pages
    ] == [
        (1, 100, 200, PageUnit.POINT, SourceKind.PDF),
        (2, 100, 200, PageUnit.POINT, SourceKind.PDF),
    ]


def test_an_image_is_one_page_in_pixels() -> None:
    document = open_document((CONTRACT_DOCUMENTS / "image.jpg").read_bytes())

    assert document.source is SourceKind.IMAGE
    assert [
        (page.number, page.width, page.height, page.unit, page.source)
        for page in document.pages
    ] == [(1, 32, 32, PageUnit.PIXEL, SourceKind.IMAGE)]


def png_of_size(size: int) -> bytes:
    """A PNG that opens and is exactly ``size`` bytes long, made so by a chunk
    that decoders skip."""
    png = (CONTRACT_DOCUMENTS / "image.png").read_bytes()
    head, end = png[:-12], png[-12:]  # The last 12 bytes are the IEND chunk.
    return head + png_chunk(b"paDd", bytes(size - len(png) - 12)) + end


def png_chunk(name: bytes, data: bytes) -> bytes:
    checked = name + data
    return (
        struct.pack(">I", len(data)) + checked + struct.pack(">I", zlib.crc32(checked))
    )


def test_a_document_of_exactly_10_mib_is_accepted() -> None:
    document = png_of_size(10_485_760)
    assert len(document) == 10_485_760

    assert open_document(document).pages


@pytest.mark.parametrize(
    "document",
    [
        pytest.param(png_of_size(10_485_761), id="a-png"),
        # The size is judged before the type.
        pytest.param(bytes(10_485_761), id="of-no-type"),
    ],
)
def test_a_document_over_10_mib_is_too_large(document: bytes) -> None:
    error = refusal(document)

    assert error.code == ErrorCode.DOCUMENT_TOO_LARGE
    assert "10485761 bytes" in str(error)


def test_the_page_limit_is_500_by_default() -> None:
    assert len(open_document(blank_pdf(500)).pages) == 500

    error = refusal(blank_pdf(501))

    assert error.code == ErrorCode.TOO_MANY_PAGES
    assert str(error) == "the document has 501 pages, more than 500"


def test_the_page_limit_is_configurable() -> None:
    two_pages = blank_pdf(2)

    assert open_document(two_pages, DocumentConfig(max_pages=2)).pages
    assert refusal(two_pages, DocumentConfig(max_pages=1)).code == "too_many_pages"


def image_header(
    width: int, height: int, depth: int = 8, colour_type: int = 0
) -> bytes:
    """A PNG that says it is this large, with next to no pixel data."""
    header = struct.pack(">IIBBBBB", width, height, depth, colour_type, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", header)
        + png_chunk(b"IDAT", zlib.compress(b""))
        + png_chunk(b"IEND", b"")
    )


def jpeg_header(width: int, height: int) -> bytes:
    """The fixture JPEG, saying it is this large."""
    jpeg = bytearray((CONTRACT_DOCUMENTS / "image.jpg").read_bytes())
    frame = jpeg.index(b"\xff\xc0")  # The frame header: length, precision, size.
    jpeg[frame + 5 : frame + 9] = struct.pack(">HH", height, width)
    return bytes(jpeg)


# Pillow warns above 89,478,485 pixels and raises above twice that. Warnings are
# errors in these tests, so neither escaped if the document is refused as below.
@pytest.mark.parametrize(
    ("document", "size"),
    [
        pytest.param(image_header(9460, 9459), "9460 x 9459", id="just-over"),
        pytest.param(image_header(20000, 10000), "20000 x 10000", id="over-twice"),
        pytest.param(jpeg_header(9460, 9459), "9460 x 9459", id="jpeg-just-over"),
    ],
)
def test_an_image_with_too_many_pixels_is_unreadable_and_named(
    document: bytes, size: str
) -> None:
    error = refusal(document)

    assert error.code == ErrorCode.UNREADABLE_DOCUMENT
    assert str(error) == f"the image is {size} pixels, more than 89478485"


def test_an_image_at_the_pixel_limit_is_judged_on_its_pixels() -> None:
    # 17,895,697 x 5 is the limit exactly; the file then has no pixels to decode.
    error = refusal(image_header(17_895_697, 5))

    assert str(error) == "the image cannot be decoded"


def blank_png(width: int, height: int, depth: int, colour_type: int) -> bytes:
    """A whole PNG of this size, every sample 0, made without holding its pixels."""
    channels = {0: 1, 2: 3, 4: 2, 6: 4}[colour_type]
    # Each row is a filter byte and then its samples.
    remaining = height * (1 + width * channels * depth // 8)
    zeros = bytes(1 << 20)
    compressor = zlib.compressobj()
    pixels = bytearray()
    while remaining:
        chunk = zeros[: min(remaining, len(zeros))]
        pixels += compressor.compress(chunk)
        remaining -= len(chunk)
    pixels += compressor.flush()
    header = struct.pack(">IIBBBBB", width, height, depth, colour_type, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", header)
        + png_chunk(b"IDAT", bytes(pixels))
        + png_chunk(b"IEND", b"")
    )


# The file of issue #86: at the pixel limit, in 700 KB.
def test_a_very_wide_16_bit_image_is_unreadable() -> None:
    error = refusal(blank_png(89_478_485, 1, 16, 6))

    assert error.code == ErrorCode.UNREADABLE_DOCUMENT
    assert str(error) == "the image is 89478485 x 1 pixels, too wide to decode"


# The widest row Pillow decodes, 2,147,483,647 // bits a pixel - 7, for each kind
# of PNG that can be wider than that within the pixel limit.
WIDEST_ROWS = [
    pytest.param(8, 2, 89_478_478, id="rgb"),
    pytest.param(8, 6, 67_108_856, id="rgba"),
    pytest.param(16, 4, 67_108_856, id="16-bit-grey-and-alpha"),
    pytest.param(16, 2, 44_739_235, id="16-bit-rgb"),
    pytest.param(16, 6, 33_554_424, id="16-bit-rgba"),
]


@pytest.mark.parametrize(("depth", "colour_type", "widest"), WIDEST_ROWS)
def test_an_image_one_pixel_too_wide_to_decode_is_unreadable(
    depth: int, colour_type: int, widest: int
) -> None:
    error = refusal(image_header(widest + 1, 1, depth, colour_type))

    assert error.code == ErrorCode.UNREADABLE_DOCUMENT
    assert str(error) == f"the image is {widest + 1} x 1 pixels, too wide to decode"


@pytest.mark.parametrize(("depth", "colour_type", "widest"), WIDEST_ROWS)
def test_an_image_as_wide_as_can_be_decoded_is_accepted(
    depth: int, colour_type: int, widest: int
) -> None:
    document = open_document(blank_png(widest, 1, depth, colour_type))

    assert (document.pages[0].width, document.pages[0].height) == (widest, 1)


@pytest.mark.parametrize(("width", "height"), [(65_500, 8), (8, 65_500)])
def test_a_jpeg_with_a_side_of_65500_pixels_is_accepted(
    width: int, height: int
) -> None:
    buffer = BytesIO()
    Image.new("L", (width, height)).save(buffer, "JPEG")

    document = open_document(buffer.getvalue())

    assert (document.pages[0].width, document.pages[0].height) == (width, height)


# libjpeg writes no side over 65,500, so the header is changed afterwards. The
# blocks of 8 pixels that are coded still cover the longer side.
@pytest.mark.parametrize(("width", "height"), [(65_501, 8), (8, 65_501)])
def test_a_jpeg_with_a_side_over_65500_pixels_is_unreadable(
    width: int, height: int
) -> None:
    buffer = BytesIO()
    Image.new("L", (min(width, 65_500), min(height, 65_500))).save(buffer, "JPEG")
    jpeg = bytearray(buffer.getvalue())
    frame = jpeg.index(b"\xff\xc0")  # The frame header: length, precision, size.
    jpeg[frame + 5 : frame + 9] = struct.pack(">HH", height, width)

    error = refusal(bytes(jpeg))

    assert error.code == ErrorCode.UNREADABLE_DOCUMENT


# An animated PNG's first frame may be narrower than the image, and it is the
# frame's rows that are decoded.
def test_a_wide_image_with_a_narrow_first_frame_is_accepted() -> None:
    # 4 x 1 pixels at the left edge, shown for 1/1 s.
    frame = struct.pack(">IIIIIHHBB", 0, 4, 1, 0, 0, 1, 1, 0, 0)
    document = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 89_478_479, 1, 8, 2, 0, 0, 0))
        + png_chunk(b"acTL", struct.pack(">II", 1, 0))
        + png_chunk(b"fcTL", frame)
        + png_chunk(b"IDAT", zlib.compress(bytes(13)))
        + png_chunk(b"IEND", b"")
    )

    assert open_document(document).pages[0].width == 89_478_479


# The 16-bit worst cases that task 7.3 of the milestone 7 breakdown has the API
# accept.
@pytest.mark.parametrize(
    ("width", "height"),
    [
        pytest.param(9_459, 9_459, id="square"),
        pytest.param(11_184_810, 8, id="wide"),
        pytest.param(8, 11_184_810, id="tall"),
    ],
)
def test_a_16_bit_rgba_image_at_the_pixel_limit_is_accepted(
    width: int, height: int
) -> None:
    document = open_document(blank_png(width, height, 16, 6))

    assert (document.pages[0].width, document.pages[0].height) == (width, height)


def test_running_out_of_memory_is_not_blamed_on_the_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def exhaust(image: PngImagePlugin.PngImageFile) -> None:
        raise MemoryError

    monkeypatch.setattr(PngImagePlugin.PngImageFile, "load", exhaust)

    with pytest.raises(MemoryError):
        open_document((CONTRACT_DOCUMENTS / "image.png").read_bytes())


@pytest.mark.parametrize(
    "document",
    [
        pytest.param(
            pdf_of([CATALOGUE, b"<< /Type /Pages /Kids [] /Count 0 >>"]),
            id="no-pages",
        ),
        pytest.param(
            pdf_of(
                [
                    CATALOGUE,
                    b"<< /Type /Pages /Kids [3 0 R 9 0 R] /Count 2 >>",
                    BLANK_PAGE,
                ]
            ),
            id="a-page-is-missing",
        ),
        pytest.param(b"\x89PNG\r\n\x1a\n", id="png-signature-alone"),
        pytest.param(b"\xff\xd8\xff", id="jpeg-signature-alone"),
    ],
)
def test_a_broken_document_is_unreadable(document: bytes) -> None:
    assert refusal(document).code == ErrorCode.UNREADABLE_DOCUMENT


# Too large for the 32-bit float PDFium holds it in, which makes it infinite.
def test_a_pdf_page_without_a_finite_size_is_unreadable() -> None:
    huge = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1%s 10] >>" % (b"0" * 39)
    document = pdf_of([CATALOGUE, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>", huge])

    error = refusal(document)

    assert error.code == ErrorCode.UNREADABLE_DOCUMENT
    assert str(error) == "a page of the PDF has no finite size"


# A page is what its crop box keeps of its media box, and these keep nothing: the
# first misses the media box, the second only touches one of its edges. A result
# cannot describe such a page, so the whole document is refused.
@pytest.mark.parametrize(
    "crop_box",
    [
        pytest.param(b"[200 200 300 300]", id="misses-the-media-box"),
        pytest.param(b"[100 0 200 100]", id="touches-one-edge"),
    ],
)
def test_a_pdf_with_a_page_of_no_area_is_unreadable(crop_box: bytes) -> None:
    empty = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /CropBox %s >>"
    tree = b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>"
    document = pdf_of([CATALOGUE, tree, BLANK_PAGE, empty % crop_box])

    error = refusal(document)

    assert error.code == ErrorCode.UNREADABLE_DOCUMENT
    assert str(error) == "a page of the PDF has no area"


def palette_png(*chunks: bytes) -> bytes:
    """A palette PNG of four pixels of colour 0, with these chunks before them."""
    header = struct.pack(">IIBBBBB", 4, 1, 8, 3, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", header)
        + b"".join(chunks)
        + png_chunk(b"IDAT", zlib.compress(bytes(5)))
        + png_chunk(b"IEND", b"")
    )


# Both decode: what is wrong with them shows when their colours are converted.
@pytest.mark.parametrize(
    "document",
    [
        pytest.param(palette_png(), id="no-palette"),
        pytest.param(
            palette_png(png_chunk(b"PLTE", bytes(6)), png_chunk(b"tRNS", bytes(257))),
            id="more-transparencies-than-a-palette-holds",
        ),
    ],
)
def test_an_image_whose_colours_cannot_be_converted_is_unreadable(
    document: bytes,
) -> None:
    error = refusal(document)

    assert error.code == ErrorCode.UNREADABLE_DOCUMENT
    assert str(error) == "the image cannot be decoded"


def render(
    name: str, number: int = 1, config: DocumentConfig | None = None
) -> PageImage:
    return open_document((DOCUMENTS / name).read_bytes(), config).render(number)


def colour(page_image: PageImage, x: int, y: int) -> tuple[int, ...]:
    pixel = page_image.image.getpixel((x, y))
    assert isinstance(pixel, tuple)
    return pixel


def near(found: tuple[int, ...], expected: tuple[int, int, int], by: int) -> bool:
    return all(abs(a - b) <= by for a, b in zip(found, expected, strict=True))


BLACK = (0, 0, 0)
WHITE = (255, 255, 255)


@pytest.mark.parametrize(
    "path",
    sorted(DOCUMENTS.iterdir())
    + [CONTRACT_DOCUMENTS / name for name, code in VERDICTS.items() if code is None],
    ids=lambda path: path.name,
)
def test_every_page_of_a_fixture_renders_as_8_bit_rgb(path: Path) -> None:
    document = open_document(path.read_bytes())

    for page in document.pages:
        rendered = document.render(page.number)
        assert rendered.page == page
        assert rendered.image.mode == "RGB"
        assert min(rendered.image.size) > 0


# 595 x 842 points at 200 DPI is 1652.8 x 2338.9 pixels.
@pytest.mark.parametrize(
    ("dpi", "size"),
    [(200, (1653, 2339)), (100, (827, 1170)), (72, (595, 842))],
)
def test_a_pdf_page_is_rendered_at_the_configured_dpi(
    dpi: float, size: tuple[int, int]
) -> None:
    rendered = render("two-sizes.pdf", config=DocumentConfig(dpi=dpi))

    assert rendered.image.size == size


def test_the_dpi_is_200_by_default() -> None:
    assert render("two-sizes.pdf").image.size == (1653, 2339)


# 792 x 612 points are exactly 1650 x 1275 pixels at 150 DPI, which floating
# point puts a hair over.
def test_a_size_that_is_a_whole_number_of_pixels_is_not_rounded_up() -> None:
    rendered = render("two-sizes.pdf", 2, DocumentConfig(dpi=150))

    assert rendered.image.size == (1650, 1275)


def test_pages_of_two_sizes_keep_their_own() -> None:
    document = open_document((DOCUMENTS / "two-sizes.pdf").read_bytes())

    assert [(page.width, page.height) for page in document.pages] == [
        (595, 842),
        (792, 612),
    ]
    assert document.render(2).image.size == (2200, 1700)


def test_the_long_side_of_a_pdf_page_is_capped_exactly() -> None:
    upright = render("two-sizes.pdf", 1, DocumentConfig(max_long_side=1000))
    on_its_side = render("two-sizes.pdf", 2, DocumentConfig(max_long_side=1000))

    # 1000 x 595 / 842 is 706.7, and 1000 x 612 / 792 is 772.7.
    assert upright.image.size == (707, 1000)
    assert on_its_side.image.size == (1000, 773)


def test_the_long_side_is_capped_at_3500_by_default() -> None:
    rendered = render("two-sizes.pdf", config=DocumentConfig(dpi=600))

    assert max(rendered.image.size) == 3500


def test_a_rotated_page_is_reported_and_rendered_as_displayed() -> None:
    document = open_document((DOCUMENTS / "rotated-page.pdf").read_bytes())

    # Stored as 595 x 842 and turned by 90 degrees.
    assert (document.pages[0].width, document.pages[0].height) == (842, 595)
    rendered = document.render(1)
    assert rendered.image.size == (2339, 1653)
    # The square that is shown at the top left, 20 to 60 points from both edges.
    assert colour(rendered, 110, 110) == BLACK
    assert colour(rendered, 2339 - 110, 110) == WHITE
    assert colour(rendered, 110, 1653 - 110) == WHITE


def test_an_image_page_keeps_its_size() -> None:
    rendered = render("palette.png")

    assert rendered.image.size == (200, 50)


def test_an_image_over_the_cap_is_scaled_and_its_page_is_not() -> None:
    document = open_document(
        (DOCUMENTS / "palette.png").read_bytes(), DocumentConfig(max_long_side=120)
    )

    assert document.render(1).image.size == (120, 30)
    assert (document.pages[0].width, document.pages[0].height) == (200, 50)


def test_a_very_thin_image_keeps_a_pixel_of_its_short_side() -> None:
    data = BytesIO()
    Image.new("L", (3000, 1)).save(data, "PNG")

    document = open_document(data.getvalue(), DocumentConfig(max_long_side=1000))

    assert document.render(1).image.size == (1000, 1)


def test_a_jpeg_is_reported_and_rendered_at_its_exif_orientation() -> None:
    document = open_document((DOCUMENTS / "exif-orientation-6.jpg").read_bytes())

    # Stored as 300 x 200.
    assert (document.pages[0].width, document.pages[0].height) == (200, 300)
    rendered = document.render(1)
    assert rendered.image.size == (200, 300)
    assert near(colour(rendered, 20, 20), (255, 0, 0), 8)
    assert near(colour(rendered, 180, 20), WHITE, 8)
    assert near(colour(rendered, 20, 280), WHITE, 8)


# `ImageOps.exif_transpose` is the judge of which way each orientation turns.
@pytest.mark.parametrize("orientation", range(1, 9))
def test_an_image_is_turned_as_each_exif_orientation_says(orientation: int) -> None:
    # Six pixels of six colours, so that no turn or flip leaves it as it was.
    stored = Image.frombytes("RGB", (3, 2), bytes(range(0, 180, 10)))
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = orientation
    data = BytesIO()
    stored.save(data, "PNG", exif=exif)
    expected = ImageOps.exif_transpose(Image.open(data))

    document = open_document(data.getvalue())

    assert (document.pages[0].width, document.pages[0].height) == expected.size
    rendered = document.render(1).image
    assert rendered.size == expected.size
    assert rendered.tobytes() == expected.tobytes()


def test_the_orientation_is_applied_beside_a_malformed_exif_tag() -> None:
    jpeg = (DOCUMENTS / "exif-orientation-6.jpg").read_bytes()
    # A second EXIF block: orientation 6, and a description that is a number,
    # which Pillow cannot write back.
    tags = struct.pack(">HHI4s", 0x0112, 3, 1, b"\0\6\0\0") + struct.pack(
        ">HHI4s", 0x010E, 11, 1, b"\0\0\0\0"
    )
    exif = b"Exif\0\0MM\0*\0\0\0\x08\0\2" + tags + bytes(4)
    segment = b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif
    start = jpeg.index(b"\xff\xe1")
    length = struct.unpack(">H", jpeg[start + 2 : start + 4])[0]

    document = open_document(jpeg[:start] + segment + jpeg[start + 2 + length :])

    assert (document.pages[0].width, document.pages[0].height) == (200, 300)
    assert document.render(1).image.size == (200, 300)


def test_exif_that_cannot_be_read_does_not_refuse_the_image() -> None:
    png = (CONTRACT_DOCUMENTS / "image.png").read_bytes()
    head, end = png[:-12], png[-12:]

    document = open_document(head + png_chunk(b"eXIf", b"not a TIFF block") + end)

    assert document.render(1).image.size == (32, 32)


def test_transparent_pixels_are_white() -> None:
    rendered = render("transparent.png")

    assert colour(rendered, 5, 5) == WHITE
    assert colour(rendered, 100, 50) == WHITE
    assert colour(rendered, 150, 50) == (0, 0, 255)
    assert near(colour(rendered, 50, 50), (255, 127, 127), 1)


def test_16_bit_greys_are_scaled_to_8_bits() -> None:
    rendered = render("grey-16-bit.png")

    # 0, 30,000, 65,535 and 10,000 of 65,535.
    for x, grey in [(25, 0), (75, 117), (125, 255), (175, 39)]:
        assert near(colour(rendered, x, 25), (grey, grey, grey), 1)


def test_palette_pixels_have_their_palette_colours() -> None:
    rendered = render("palette.png")

    assert [colour(rendered, x, 25) for x in (25, 75, 125, 175)] == [
        (10, 200, 30),
        (250, 5, 90),
        (17, 17, 17),
        (255, 255, 255),
    ]


def test_cmyk_patches_come_out_in_their_rgb_colours() -> None:
    rendered = render("cmyk.jpg")

    expected = [
        (0, 255, 255),
        (255, 0, 255),
        (255, 255, 0),
        (0, 0, 0),
        (255, 0, 0),
        (127, 127, 127),
    ]
    for index, rgb in enumerate(expected):
        assert near(colour(rendered, 64 * index + 32, 32), rgb, 8)


def png(depth: int, colour_type: int, row: bytes, width: int, key: bytes) -> bytes:
    """A PNG of one row of pixels, with ``key`` as its transparent colour."""
    header = struct.pack(">IIBBBBB", width, 1, depth, colour_type, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", header)
        + png_chunk(b"tRNS", key)
        + png_chunk(b"IDAT", zlib.compress(b"\0" + row))
        + png_chunk(b"IEND", b"")
    )


GREY, RGB = 0, 2


# Each has two pixels: the first is the transparent colour, the second is not.
@pytest.mark.parametrize(
    ("document", "second"),
    [
        pytest.param(
            png(
                16,
                GREY,
                struct.pack(">HH", 30_000, 10_000),
                2,
                struct.pack(">H", 30_000),
            ),
            39,
            id="16-bit-grey",
        ),
        pytest.param(
            png(8, GREY, bytes([10, 200]), 2, struct.pack(">H", 10)),
            200,
            id="8-bit-grey",
        ),
        pytest.param(
            png(4, GREY, bytes([0x5A]), 2, struct.pack(">H", 5)),
            170,
            id="4-bit-grey",
        ),
        pytest.param(
            png(
                16,
                RGB,
                struct.pack(">6H", 30_000, 30_000, 30_000, 0, 0, 0),
                2,
                struct.pack(">3H", 30_000, 30_000, 30_000),
            ),
            0,
            id="16-bit-colour",
        ),
        pytest.param(
            png(8, RGB, bytes([9, 9, 9, 4, 4, 4]), 2, struct.pack(">3H", 9, 9, 9)),
            4,
            id="8-bit-colour",
        ),
    ],
)
def test_a_transparent_colour_is_white(document: bytes, second: int) -> None:
    rendered = open_document(document).render(1)

    assert colour(rendered, 0, 0) == WHITE
    assert colour(rendered, 1, 0) == (second, second, second)


def grey_by_the_loop(image: Image.Image) -> Image.Image:
    """The reference for a 16-bit grey image in 8 bits, pixel by pixel: the high
    byte of each sample, and white where the sample is the transparent grey."""
    samples = image.tobytes()
    greys = bytearray(samples[1::2])
    key = image.info.get("transparency")
    if key is not None:
        for position, (sample,) in enumerate(struct.iter_unpack("<H", samples)):
            if sample == key:
                greys[position] = 255
    return Image.frombytes("L", image.size, bytes(greys))


def grey_16_bit_png(
    width: int, samples: Sequence[int], key: int | None, chunks: bytes = b""
) -> bytes:
    """A 16-bit greyscale PNG of these samples, row by row. ``key`` is its
    transparent grey, and ``chunks`` go before the pixels."""
    height = len(samples) // width
    header = struct.pack(">IIBBBBB", width, height, 16, 0, 0, 0, 0)
    rows = b"".join(
        b"\0" + struct.pack(f">{width}H", *samples[start : start + width])
        for start in range(0, len(samples), width)
    )
    transparency = b"" if key is None else png_chunk(b"tRNS", struct.pack(">H", key))
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", header)
        + transparency
        + chunks
        + png_chunk(b"IDAT", zlib.compress(rows))
        + png_chunk(b"IEND", b"")
    )


def assert_converted_as_by_the_loop(document: bytes) -> None:
    with Image.open(BytesIO(document)) as decoded:
        assert decoded.mode == "I;16"
        expected = grey_by_the_loop(decoded).convert("RGB")

    found = open_document(document).render(1).image

    assert (found.mode, found.size) == (expected.mode, expected.size)
    assert found.info == expected.info
    assert found.has_transparency_data == expected.has_transparency_data
    assert found.tobytes() == expected.tobytes()


def greys_around(grey: int) -> list[int]:
    """``grey``, its neighbours, the two ends, and greys that share only one of
    its two bytes."""
    near = [grey, grey - 1, grey + 1, 0, 65_535, grey ^ 0x0001, grey ^ 0x0100]
    return [sample % 65_536 for sample in near]


TRANSPARENT_GREYS = [None, 0, 1, 255, 256, 0x1234, 30_000, 65_534, 65_535]


@pytest.mark.parametrize("key", TRANSPARENT_GREYS)
@pytest.mark.parametrize(
    ("width", "height"), [(1, 1), (2, 1), (1, 9), (9, 1), (7, 3), (64, 33)]
)
def test_16_bit_greys_of_any_size_are_converted_as_by_the_loop(
    width: int, height: int, key: int | None
) -> None:
    near = greys_around(30_000 if key is None else key)
    # Each of them first in turn, so that the smallest image holds every one.
    for first in range(len(near)):
        samples = [near[(first + at) % len(near)] for at in range(width * height)]

        assert_converted_as_by_the_loop(grey_16_bit_png(width, samples, key))


@pytest.mark.parametrize("key", TRANSPARENT_GREYS)
def test_every_16_bit_grey_is_converted_as_by_the_loop(key: int | None) -> None:
    assert_converted_as_by_the_loop(grey_16_bit_png(256, range(65_536), key))


# Pillow keeps a text chunk in the same place as the transparent grey, under the
# chunk's keyword, so this one takes its place with a string that no sample is.
@pytest.mark.parametrize("key", [None, 30_000])
def test_a_text_chunk_called_transparency_makes_no_grey_white(
    key: int | None,
) -> None:
    text = png_chunk(b"tEXt", b"transparency\x0030000")
    document = grey_16_bit_png(3, [29_999, 30_000, 30_001], key, text)

    assert_converted_as_by_the_loop(document)


@pytest.mark.parametrize("number", [0, 3])
def test_a_page_the_document_does_not_have_is_an_error(number: int) -> None:
    document = open_document(blank_pdf(2))

    with pytest.raises(ValueError, match="pages 1 to 2"):
        document.render(number)


def test_the_values_of_a_filled_form_are_drawn() -> None:
    mark = b"0 0 60 60 re f"
    form = pdf_of(
        [
            b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [4 0 R] >> >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            BLANK_PAGE[:-2] + b"/Annots [4 0 R] >>",
            b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (name) /V (x) "
            b"/Rect [20 20 80 80] /P 3 0 R /AP << /N 5 0 R >> >>",
            b"<< /Type /XObject /Subtype /Form /BBox [0 0 60 60] /Length %d >>\n"
            b"stream\n%s\nendstream" % (len(mark), mark),
        ]
    )

    rendered = open_document(form, DocumentConfig(dpi=72)).render(1)

    # The middle of the field, 20 to 80 points from the bottom of a 200-point page.
    assert colour(rendered, 50, 150) == BLACK


def test_opening_reading_and_rendering_create_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    documents = [path.read_bytes() for path in sorted(DOCUMENTS.iterdir())]
    temporary, working = tmp_path / "temporary", tmp_path / "working"
    temporary.mkdir()
    working.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    monkeypatch.chdir(working)

    for data in documents:
        document = open_document(data)
        for page in document.pages:
            document.render(page.number)
            document.page_content(page.number)

    assert list(temporary.iterdir()) == []
    assert list(working.iterdir()) == []


@pytest.fixture
def pdfium_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make pypdfium2 report, on standard error, every object it closes and
    whether it was closed by a call or left for the garbage collector."""
    configuration: Any = importlib.import_module("pypdfium2_cfg")
    monkeypatch.setattr(configuration.DEBUG_AUTOCLOSE, "value", logging.DEBUG)


@pytest.mark.usefixtures("pdfium_closes")
def test_no_pdfium_object_is_left_open(capfd: pytest.CaptureFixture[str]) -> None:
    document = open_document((DOCUMENTS / "two-sizes.pdf").read_bytes())
    document.render(2)
    document.page_content(2)
    content_of(picture_in_forms())  # Page objects, some of them inside forms.
    with pytest.raises(DocumentError):
        open_document(blank_pdf(2), DocumentConfig(max_pages=1))

    closes = capfd.readouterr().err

    assert "Close (explicit) <PdfDocument" in closes
    assert "Close (explicit) <PdfPage" in closes
    assert "Close (explicit) <PdfTextPage" in closes
    assert "Close (auto)" not in closes


@pytest.mark.usefixtures("pdfium_closes")
def test_a_page_that_cannot_be_rendered_is_unreadable_and_left_closed(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    document = open_document(blank_pdf(1))

    def fail(page: pdfium.PdfPage, *, scale: float) -> pdfium.PdfBitmap:
        raise pdfium.PdfiumError("Failed to render page.")

    monkeypatch.setattr(pdfium.PdfPage, "render", fail)
    capfd.readouterr()

    with pytest.raises(UnreadableDocumentError, match="cannot be rendered"):
        document.render(1)

    closes = capfd.readouterr().err
    assert "Close (explicit) <PdfPage" in closes
    assert "Close (auto)" not in closes


# PDFium is not thread-safe, and a call made without the lock would show only as
# an occasional crash under concurrent parses.
def test_pdfium_is_only_called_under_its_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    documents: Any = importlib.import_module("slm_ocr.pipeline.documents")
    calls: list[tuple[str, bool]] = []
    get_page_size = pdfium.PdfDocument.get_page_size
    render_page = pdfium.PdfPage.render

    def size(pdf: pdfium.PdfDocument, index: int) -> tuple[float, float]:
        calls.append(("get_page_size", documents._PDFIUM_LOCK.locked()))
        return get_page_size(pdf, index)

    def rasterise(page: pdfium.PdfPage, *, scale: float) -> pdfium.PdfBitmap:
        calls.append(("render", documents._PDFIUM_LOCK.locked()))
        return render_page(page, scale=scale)

    monkeypatch.setattr(pdfium.PdfDocument, "get_page_size", size)
    monkeypatch.setattr(pdfium.PdfPage, "render", rasterise)

    open_document(blank_pdf(1)).render(1)

    assert calls == [("get_page_size", True), ("render", True)]


def test_pdfium_reads_what_a_page_holds_only_under_its_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    documents: Any = importlib.import_module("slm_ocr.pipeline.documents")
    calls: set[tuple[str, bool]] = set()

    def watch(owner: type, name: str) -> None:
        call = getattr(owner, name)
        # With the class, as three of them have a ``close``.
        watched_as = f"{owner.__name__}.{name}"

        def watched(*args: Any, **kwargs: Any) -> Any:
            calls.add((watched_as, documents._PDFIUM_LOCK.locked()))
            return call(*args, **kwargs)

        monkeypatch.setattr(owner, name, watched)

    watch(pdfium.PdfDocument, "__init__")
    watch(pdfium.PdfDocument, "__getitem__")
    watch(pdfium.PdfDocument, "close")
    watch(pdfium.PdfPage, "get_textpage")
    watch(pdfium.PdfTextPage, "count_chars")
    watch(pdfium.PdfTextPage, "close")
    watch(pdfium.PdfPage, "get_bbox")
    watch(pdfium.PdfPage, "close")
    watch(pdfium.PdfObject, "get_bounds")
    watch(pdfium.PdfObject, "get_matrix")
    get_objects = pdfium.PdfPage.get_objects

    def objects(*args: Any, **kwargs: Any) -> Any:
        # A generator, which calls PDFium each time it is asked for the next.
        for item in get_objects(*args, **kwargs):
            calls.add(("PdfPage.get_objects", documents._PDFIUM_LOCK.locked()))
            yield item

    monkeypatch.setattr(pdfium.PdfPage, "get_objects", objects)

    document = open_document(picture_in_forms())
    calls.clear()  # So that only the calls that read the page are judged.

    document.page_content(1)

    assert calls == {
        (name, True)
        for name in (
            "PdfDocument.__init__",
            "PdfDocument.__getitem__",
            "PdfDocument.close",
            "PdfPage.get_textpage",
            "PdfTextPage.count_chars",
            "PdfTextPage.close",
            "PdfPage.get_bbox",
            "PdfPage.close",
            "PdfPage.get_objects",
            "PdfObject.get_bounds",
            "PdfObject.get_matrix",
        )
    }


def test_the_representation_of_a_document_does_not_hold_it() -> None:
    document = open_document(blank_pdf(1))

    assert "%PDF" not in repr(document)


def stream(dictionary: bytes, data: bytes) -> bytes:
    return b"<< %s /Length %d >>\nstream\n%s\nendstream" % (dictionary, len(data), data)


# One grey pixel, which a page draws at whatever size it likes.
PIXEL = stream(
    b"/Type /XObject /Subtype /Image /Width 1 /Height 1 "
    b"/ColorSpace /DeviceGray /BitsPerComponent 8",
    b"\x80",
)
HELVETICA = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"


def picture(x: float, y: float, width: float, height: float) -> bytes:
    """Draws ``PIXEL`` over this rectangle, from the page's bottom left."""
    return b"q %g 0 0 %g %g %g cm /I Do Q\n" % (width, height, x, y)


def page_of(content: bytes, page: bytes = b"/MediaBox [0 0 100 200]") -> bytes:
    """A PDF of one page that draws ``content``, which can name the picture
    ``/I`` and the font ``/F``. ``page`` is what else the page says."""
    return pdf_of(
        [
            CATALOGUE,
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R %s /Contents 4 0 R "
            b"/Resources << /XObject << /I 5 0 R >> /Font << /F 6 0 R >> >> >>" % page,
            stream(b"", content),
            PIXEL,
            HELVETICA,
        ]
    )


def content_of(document: bytes) -> PageContent:
    return open_document(document).page_content(1)


def coverage(document: bytes) -> float:
    return content_of(document).image_coverage


# The page is 100 x 200 points.
@pytest.mark.parametrize(
    ("content", "share"),
    [
        pytest.param(b"", 0, id="nothing"),
        pytest.param(picture(0, 0, 100, 200), 1, id="the-whole-page"),
        pytest.param(picture(0, 0, 50, 100), 0.25, id="a-quarter"),
        pytest.param(
            picture(0, 0, 100, 50) + picture(0, 150, 100, 50), 0.5, id="two-apart"
        ),
        pytest.param(
            picture(0, 0, 100, 100) + picture(0, 50, 100, 100), 0.75, id="overlapping"
        ),
        pytest.param(picture(0, 0, 100, 100) * 3, 0.5, id="drawn-three-times"),
        pytest.param(picture(-50, -100, 100, 200), 0.25, id="hanging-off-a-corner"),
        pytest.param(picture(500, 500, 100, 200), 0, id="off-the-page"),
        pytest.param(b"q -100 0 0 -200 100 200 cm /I Do Q", 1, id="flipped"),
        pytest.param(b"q 50 0 0 200 0 0 cm BI /W 1 /H 1 /CS /G /BPC 8 ID x EI Q", 0.5),
    ],
)
def test_the_image_coverage_is_the_share_of_the_page_under_pictures(
    content: bytes, share: float
) -> None:
    assert coverage(page_of(content)) == pytest.approx(share, abs=0.01)


# A scanner's software can store one picture as many thin strips. 1000 strips
# are each thinner than the grid the coverage is measured on.
def test_a_picture_cut_into_thin_strips_still_covers_the_page() -> None:
    strips = b"".join(picture(0, row / 5, 100, 1 / 5) for row in range(1000))

    assert coverage(page_of(strips)) == 1


def picture_in_forms(page: bytes = b"") -> bytes:
    """A 100 x 200 page whose only picture is drawn by a form inside a form.

    The picture is 20 x 40 points in the inner form. The page draws the outer
    form at twice its size, so on the page it is 40 x 80 points, from (16, 34).
    ``page`` is what else the page says.
    """
    resources = b"/Resources << /XObject << /%s %d 0 R >> >>"
    form = b"/Type /XObject /Subtype /Form /BBox [0 0 100 200] /Matrix [%s] "
    return pdf_of(
        [
            CATALOGUE,
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 200] %s " % page
            + resources % (b"Outer", 6)
            + b" /Contents 4 0 R >>",
            stream(b"", b"q 2 0 0 2 4 6 cm /Outer Do Q"),
            PIXEL,
            stream(
                form % b"1 0 0 1 1 2" + resources % (b"Inner", 7),
                b"q 1 0 0 1 5 12 cm /Inner Do Q",
            ),
            stream(
                form % b"1 0 0 1 0 0" + resources % (b"I", 5),
                picture(0, 0, 20, 40),
            ),
        ]
    )


@pytest.mark.parametrize(
    ("page", "share"),
    [
        pytest.param(b"", 0.16, id="on-the-whole-page"),
        pytest.param(b"/CropBox [16 34 56 114]", 1, id="cropped-to-where-it-is"),
    ],
)
def test_a_picture_inside_forms_counts_where_it_is_on_the_page(
    page: bytes, share: float
) -> None:
    assert coverage(picture_in_forms(page)) == pytest.approx(share, abs=0.01)


# The picture covers the left half of the media box.
@pytest.mark.parametrize(
    ("page", "share"),
    [
        pytest.param(b"/MediaBox [0 0 100 200]", 0.5, id="uncropped"),
        pytest.param(
            b"/MediaBox [0 0 100 200] /CropBox [25 0 75 200]", 0.5, id="cropped-around"
        ),
        pytest.param(
            b"/MediaBox [0 0 100 200] /CropBox [0 0 50 100]", 1, id="cropped-within"
        ),
        pytest.param(
            b"/MediaBox [0 0 100 200] /CropBox [50 0 100 200]", 0, id="cropped-away"
        ),
        pytest.param(b"/MediaBox [0 0 100 200] /Rotate 90", 0.5, id="rotated"),
    ],
)
def test_the_coverage_is_of_the_part_of_the_page_that_shows(
    page: bytes, share: float
) -> None:
    document = page_of(picture(0, 0, 50, 200), page)

    assert coverage(document) == pytest.approx(share, abs=0.01)


# 10^38 twice over, which the 32-bit floats PDFium works in cannot hold.
def test_a_picture_without_finite_bounds_is_left_out() -> None:
    huge = b"1" + b"0" * 38
    scale = b"q %s 0 0 %s 0 0 cm " % (huge, huge)

    content = scale * 2 + b"/I Do Q Q\n" + picture(0, 0, 50, 200)

    assert coverage(page_of(content)) == 0.5


def words(text: bytes, mode: int = 0, x: int = 10) -> bytes:
    """Draws ``text`` in the given text rendering mode."""
    return b"BT /F 10 Tf %d Tr %d 100 Td (%s) Tj ET\n" % (mode, x, text)


@pytest.mark.parametrize(
    ("content", "characters"),
    [
        pytest.param(words(b"Total"), 5, id="a-word"),
        # What a scanner's OCR lays over its picture, to be searched for.
        pytest.param(words(b"Total", mode=3), 5, id="invisible"),
        pytest.param(words(b"Total", x=500), 5, id="off-the-page"),
        # PDFium ends the first line with a carriage return and a line feed.
        pytest.param(
            words(b"Total") + b"BT /F 10 Tf 10 50 Td (due) Tj ET",
            10,
            id="two-lines",
        ),
    ],
)
def test_the_characters_of_the_text_layer_are_counted(
    content: bytes, characters: int
) -> None:
    assert content_of(page_of(content)).text_characters == characters


def test_a_scan_with_hidden_text_shows_both_signals() -> None:
    document = page_of(picture(0, 0, 100, 200) + words(b"Total", mode=3))

    assert content_of(document) == PageContent(text_characters=5, image_coverage=1)


def test_each_page_has_its_own_content() -> None:
    document = open_document((DOCUMENTS / "two-sizes.pdf").read_bytes())

    assert [document.page_content(number).text_characters for number in (1, 2)] == [
        len("An A4 page, upright."),
        len("A Letter page, on its side."),
    ]


@pytest.mark.parametrize("number", [0, 3, -1])
def test_a_page_outside_the_document_has_no_content_to_give(number: int) -> None:
    document = open_document(blank_pdf(2))

    with pytest.raises(ValueError, match="pages 1 to 2"):
        document.page_content(number)


@pytest.mark.usefixtures("pdfium_closes")
def test_a_page_whose_content_cannot_be_read_is_unreadable_and_left_closed(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    document = open_document(blank_pdf(1))

    def fail(page: pdfium.PdfPage) -> pdfium.PdfTextPage:
        raise pdfium.PdfiumError("Failed to load text page.")

    monkeypatch.setattr(pdfium.PdfPage, "get_textpage", fail)
    capfd.readouterr()

    with pytest.raises(UnreadableDocumentError, match="cannot be read"):
        document.page_content(1)

    closes = capfd.readouterr().err
    assert "Close (explicit) <PdfPage" in closes
    assert "Close (auto)" not in closes
