"""Opening, checking and rasterising a **document**.

``open_document`` judges a document's bytes by the contract's rules and lists
its **pages**. A document it refuses raises a ``DocumentError`` that carries the
contract's error code. ``Document.render`` then makes the image of one page, and
``Document.page_content`` says what the file holds for one without rendering it.

Nothing is written to disk, and no PDFium object outlives the call that made it.
"""

import math
import threading
from contextlib import closing
from dataclasses import dataclass, field
from enum import StrEnum
from io import BytesIO
from typing import ClassVar

import pypdfium2 as pdfium
from PIL import ExifTags, Image, ImageFile, JpegImagePlugin, PngImagePlugin
from pydantic import Field

from slm_ocr.pipeline._model import ConfigModel
from slm_ocr.result import PageUnit

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
"""The contract's limit on a document."""

MAX_IMAGE_PIXELS = 89_478_485
"""An image with more pixels is refused before they are decoded. It is Pillow's
own limit, above which Pillow warns of a decompression bomb."""

# Pillow counts the bits of a row in a C int: for a row of more than
# `_C_INT_MAX // bits - 7` pixels it raises `MemoryError`, however much memory
# there is (`_setimage` in its `src/decode.c`). `bits` is what a pixel takes in the
# raw mode that the file is decoded from. These are the raw modes of a PNG with
# more than 16. No other can reach such a row within `MAX_IMAGE_PIXELS`, and nor
# can a JPEG, which is at most 65,535 pixels wide.
_C_INT_MAX = 2**31 - 1
_ROW_BITS = {"RGB": 24, "RGBA": 32, "LA;16B": 32, "RGB;16B": 48, "RGBA;16B": 64}

# PDFium renders `ceil(size * scale)` pixels, and floating point can put a whole
# number of pixels a hair over. A scale this much smaller keeps it whole.
_SCALE_GUARD = 1 - 1e-6

# PDFium is not thread-safe, not even for two different documents.
_PDFIUM_LOCK = threading.Lock()

# The lines that each side of a page is cut into to measure what pictures cover.
_COVERAGE_GRID = 256

# Left, bottom, right and top in the coordinates of a PDF page, before rotation.
type _Box = tuple[float, float, float, float]


class ErrorCode(StrEnum):
    """The contract's codes that a parse can end with."""

    DOCUMENT_TOO_LARGE = "document_too_large"
    UNSUPPORTED_DOCUMENT_TYPE = "unsupported_document_type"
    UNREADABLE_DOCUMENT = "unreadable_document"
    TOO_MANY_PAGES = "too_many_pages"
    PROCESSING_FAILED = "processing_failed"


class DocumentError(Exception):
    """A document that cannot be parsed. ``code`` is the contract's."""

    code: ClassVar[ErrorCode]


class DocumentTooLargeError(DocumentError):
    """The document is larger than ``DocumentConfig.max_document_bytes``."""

    code = ErrorCode.DOCUMENT_TOO_LARGE


class UnsupportedDocumentTypeError(DocumentError):
    """The document does not begin with the signature of an accepted type."""

    code = ErrorCode.UNSUPPORTED_DOCUMENT_TYPE


class UnreadableDocumentError(DocumentError):
    """The document cannot be opened or rasterised."""

    code = ErrorCode.UNREADABLE_DOCUMENT


class TooManyPagesError(DocumentError):
    """The document has more pages than the configured limit."""

    code = ErrorCode.TOO_MANY_PAGES


class DocumentConfig(ConfigModel):
    """How a document is checked and rasterised."""

    max_document_bytes: int = Field(default=MAX_DOCUMENT_BYTES, ge=1)
    """A larger document is refused. The default is the contract's limit. Only a
    library caller can set another: no flag or variable of ``slm-ocr parse`` or of
    the worker does, and the API has its own (C117)."""

    max_pages: int = Field(default=500, ge=1)
    """A PDF with more pages is refused."""

    dpi: float = Field(default=200, gt=0)
    """The resolution a PDF page is rendered at."""

    max_long_side: int = Field(default=3500, ge=1, le=100_000)
    """The most pixels the longer side of a page image has."""


class SourceKind(StrEnum):
    """What a page comes from."""

    PDF = "pdf"
    IMAGE = "image"


@dataclass(frozen=True, kw_only=True)
class DocumentPage:
    """One page of a document, as displayed.

    The size is after PDF rotation or image orientation, in points for a PDF and
    in pixels for an image, whatever the size of the page image.
    """

    number: int
    """1 for the first page."""

    width: float
    height: float
    unit: PageUnit
    source: SourceKind


@dataclass(frozen=True, eq=False)
class PageImage:
    """A page rasterised: an upright 8-bit RGB image."""

    page: DocumentPage
    image: Image.Image


@dataclass(frozen=True, kw_only=True)
class PageContent:
    """What a document's file says one of its pages holds.

    Neither field counts annotations or form fields, although ``render`` draws
    them: the values of a filled form, or a picture in a stamp, can show on the
    page image of a page for which both are 0.
    """

    text_characters: int
    """In the text layer of a PDF page, as PDFium counts them: with the spaces
    and line breaks it puts between words and lines, and with text that is
    invisible or off the page. 0 for an image."""

    image_coverage: float
    """The share of the page as it shows (its crop box) that the bounding boxes
    of its image objects cover, in [0, 1], to the nearest 1/256 of each side.
    An image document's page is all picture, so 1.

    A clip path is not applied, so a clipped picture counts its whole box, and a
    picture turned by other than a right angle counts its upright box. Pictures
    in tiling patterns are not counted, nor are those inside more than 14 nested
    forms (pypdfium2's default depth of 15)."""


class _Type(StrEnum):
    PDF = "pdf"
    PNG = "png"
    JPEG = "jpeg"


# Each at offset 0, and nowhere else (C15).
_SIGNATURES = {
    _Type.PDF: b"%PDF-",
    _Type.PNG: b"\x89PNG\r\n\x1a\n",
    _Type.JPEG: b"\xff\xd8\xff",
}


@dataclass(frozen=True, eq=False)
class Document:
    """An opened document. Make one with ``open_document``."""

    pages: tuple[DocumentPage, ...]
    """Every page, in order."""

    # Left out of the representation, so that no log can hold the document.
    _data: bytes = field(repr=False)
    _type: _Type
    _config: DocumentConfig

    @property
    def source(self) -> SourceKind:
        """What the pages come from."""
        return self.pages[0].source

    def render(self, number: int) -> PageImage:
        """The image of page ``number``, counted from 1.

        A PDF page is rendered at the configured DPI. An image keeps its pixels.
        Either is scaled down until its long side is at most ``max_long_side``.
        Raises ``UnreadableDocumentError`` for a page that cannot be rendered.
        """
        self._check_number(number)
        if self._type is _Type.PDF:
            image = _render_pdf_page(self._data, number - 1, self._config)
        else:
            image = _fit(
                _load_image(self._data, self._type), self._config.max_long_side
            )
        return PageImage(self.pages[number - 1], image)

    def page_content(self, number: int) -> PageContent:
        """What page ``number``, counted from 1, holds, read from the file.

        Raises ``UnreadableDocumentError`` for a page that cannot be read.
        """
        self._check_number(number)
        if self._type is _Type.PDF:
            return _pdf_page_content(self._data, number - 1)
        return PageContent(text_characters=0, image_coverage=1.0)

    def _check_number(self, number: int) -> None:
        if not 1 <= number <= len(self.pages):
            raise ValueError(
                f"the document has pages 1 to {len(self.pages)}, not {number}"
            )


def too_large(size: int, limit: int) -> DocumentTooLargeError:
    """Why a document of ``size`` bytes, more than ``limit``, is refused."""
    return DocumentTooLargeError(f"the document is {size} bytes, more than {limit}")


def open_document(data: bytes, config: DocumentConfig | None = None) -> Document:
    """The document in ``data``, checked. Raises ``DocumentError``."""
    config = config or DocumentConfig()
    if len(data) > config.max_document_bytes:
        raise too_large(len(data), config.max_document_bytes)
    document_type = next(
        (name for name, start in _SIGNATURES.items() if data.startswith(start)), None
    )
    if document_type is None:
        raise UnsupportedDocumentTypeError("the document is not a PDF, PNG or JPEG")
    if document_type is _Type.PDF:
        pages = _pdf_pages(data, config)
    else:
        width, height = _load_image(data, document_type).size
        pages = (
            DocumentPage(
                number=1,
                width=width,
                height=height,
                unit=PageUnit.PIXEL,
                source=SourceKind.IMAGE,
            ),
        )
    return Document(pages, data, document_type, config)


def _unreadable_pdf() -> UnreadableDocumentError:
    return UnreadableDocumentError("the PDF does not parse, or needs a password")


def _pdf_pages(data: bytes, config: DocumentConfig) -> tuple[DocumentPage, ...]:
    try:
        with _PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as pdf:
            count = len(pdf)
            if count > config.max_pages:
                raise TooManyPagesError(
                    f"the document has {count} pages, more than {config.max_pages}"
                )
            # The size as displayed, so with the page's rotation applied.
            sizes = [pdf.get_page_size(index) for index in range(count)]
            # A size too large for PDFium's 32-bit floats comes back infinite,
            # and such a page can be neither described nor rendered.
            if not all(math.isfinite(side) for size in sizes for side in size):
                raise UnreadableDocumentError("a page of the PDF has no finite size")
            # A crop box that misses the media box, or only touches it, leaves
            # nothing to render or to describe in a result.
            if any(side <= 0 for size in sizes for side in size):
                raise UnreadableDocumentError("a page of the PDF has no area")
    except pdfium.PdfiumError as error:
        raise _unreadable_pdf() from error
    return tuple(
        DocumentPage(
            number=number,
            width=width,
            height=height,
            unit=PageUnit.POINT,
            source=SourceKind.PDF,
        )
        for number, (width, height) in enumerate(sizes, start=1)
    )


def _render_pdf_page(data: bytes, index: int, config: DocumentConfig) -> Image.Image:
    try:
        with _PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as pdf:
            # So that the values of a filled form are drawn. Before any page is
            # loaded, as PDFium asks.
            pdf.init_forms()
            with closing(pdf[index]) as page:
                scale = min(
                    config.dpi / 72, config.max_long_side / max(page.get_size())
                )
                with closing(page.render(scale=scale * _SCALE_GUARD)) as bitmap:
                    # A copy, which outlives the bitmap.
                    return bitmap.to_pil().convert("RGB")
    except pdfium.PdfiumError as error:
        raise UnreadableDocumentError("a page of the PDF cannot be rendered") from error


def _pdf_page_content(data: bytes, index: int) -> PageContent:
    try:
        with (
            _PDFIUM_LOCK,
            closing(pdfium.PdfDocument(data)) as pdf,
            closing(pdf[index]) as page,
        ):
            with closing(page.get_textpage()) as textpage:
                characters = textpage.count_chars()
            boxes = [
                _box_on_page(item)
                for item in page.get_objects()
                if isinstance(item, pdfium.PdfImage)
            ]
            page_box = page.get_bbox()
    except pdfium.PdfiumError as error:
        raise UnreadableDocumentError("a page of the PDF cannot be read") from error
    # Outside the lock, as it is our own work and not PDFium's.
    return PageContent(
        text_characters=characters, image_coverage=_coverage(boxes, page_box)
    )


def _box_on_page(item: pdfium.PdfObject) -> _Box:
    """The box around ``item``, in its page's coordinates."""
    # PDFium gives the bounds of what a form draws in the form's own
    # coordinates, so each form around the item moves them out by one.
    box = item.get_bounds()
    form = item.container
    while form is not None:
        box = form.get_matrix().on_rect(*box)
        form = form.container
    return box


def _coverage(boxes: list[_Box], page: _Box) -> float:
    """The share of ``page`` that ``boxes`` cover, what overlaps counted once."""
    left, bottom, right, top = page
    # Marked on a grid, so that the work a page can ask for grows only in step
    # with its boxes. Each edge goes to the nearest line, so that pictures that
    # share an edge leave no gap, however thin they are.
    side = _COVERAGE_GRID
    cells = bytearray(side * side)

    def line(position: float, start: float, end: float) -> int:
        return round(side * min(max((position - start) / (end - start), 0.0), 1.0))

    for x0, y0, x1, y1 in boxes:
        # What is drawn at a scale too large for PDFium's floats has no bounds.
        if any(map(math.isnan, (x0, y0, x1, y1))):
            continue
        first, last = line(x0, left, right), line(x1, left, right)
        covered = b"\x01" * (last - first)
        for row in range(line(y0, bottom, top), line(y1, bottom, top)):
            cells[row * side + first : row * side + last] = covered
    return cells.count(1) / len(cells)


def _to_rgb(image: Image.Image) -> Image.Image:
    """``image`` in 8-bit RGB, with what is transparent composited on white."""
    if image.mode == "I;16":
        return _grey_in_8_bits(image).convert("RGB")
    if image.has_transparency_data:
        white = Image.new("RGBA", image.size, "white")
        return Image.alpha_composite(white, image.convert("RGBA")).convert("RGB")
    return image.convert("RGB")


def _grey_in_8_bits(image: Image.Image) -> Image.Image:
    """A 16-bit greyscale image in 8 bits, its transparent grey white."""
    # Pillow's own conversion clips at 255 instead of scaling. So each sample is
    # looked up in a table of its high byte, as Pillow scales 16-bit colour.
    greys = [sample >> 8 for sample in range(65_536)]
    key = image.info.get("transparency")
    # A text chunk of this name leaves a string here, which is no sample.
    if isinstance(key, int):
        greys[key] = 255
    # Pillow takes a table of this size only from mode "I".
    converted = image.convert("I").point(greys, "L")
    # Or the transparent grey would follow the pixels into RGB.
    converted.info.clear()
    return converted


def _fit(image: Image.Image, max_long_side: int) -> Image.Image:
    """``image``, scaled down if need be so that its long side is at most this."""
    # In place, and it only ever scales down.
    image.thumbnail((max_long_side, max_long_side), Image.Resampling.LANCZOS)
    return image


def _rescale_transparent_colour(image: Image.Image, bit_depth: int) -> None:
    """Put a PNG's transparent colour on the scale of the decoded pixels.

    Pillow scales 2-, 4- and 16-bit samples to 8 bits, but leaves the colour
    that ``tRNS`` names as the file has it.
    """
    key = image.info.get("transparency")
    if key is None:
        return
    if image.mode == "L" and bit_depth in (2, 4):
        image.info["transparency"] = key * (255 // (2**bit_depth - 1))
    elif image.mode == "RGB" and bit_depth == 16:
        image.info["transparency"] = tuple(sample >> 8 for sample in key)


def _too_wide_to_decode(image: ImageFile.ImageFile) -> bool:
    """Whether ``image``, opened but not yet decoded, has a row longer than
    Pillow can decode."""
    for tile in image.tile:
        # A tile is what is decoded, and an animated PNG can make its first frame
        # narrower than the image. Its raw mode says how the file holds it.
        left, _, right, _ = tile.extents or (0, 0, *image.size)
        if right - left > _C_INT_MAX // _ROW_BITS.get(str(tile.args), 16) - 7:
            return True
    return False


def _load_image(data: bytes, document_type: _Type) -> Image.Image:
    """The image in ``data``: upright, in 8-bit RGB."""
    # The plugin's own class, not `Image.open`, which warns about or refuses a
    # large image before its size can be read and named.
    reader = (
        PngImagePlugin.PngImageFile
        if document_type is _Type.PNG
        else JpegImagePlugin.JpegImageFile
    )
    unreadable = "the image cannot be decoded"
    try:
        image = reader(BytesIO(data))
    # Pillow raises many kinds of error on a broken file, not all its own.
    except Exception as error:
        raise UnreadableDocumentError(unreadable) from error
    width, height = image.size
    if width * height > MAX_IMAGE_PIXELS:
        raise UnreadableDocumentError(
            f"the image is {width} x {height} pixels, more than {MAX_IMAGE_PIXELS}"
        )
    if _too_wide_to_decode(image):
        raise UnreadableDocumentError(
            f"the image is {width} x {height} pixels, too wide to decode"
        )
    try:
        # Decodes the pixels: a truncated file has an intact header.
        image.load()
        if document_type is _Type.PNG:
            _rescale_transparent_colour(image, data[24])  # The bit depth in IHDR.
        # Converted here, so when the document is opened: a palette that is
        # missing or does not fit its transparencies shows only now.
        return _to_rgb(_upright(image))
    except MemoryError:
        raise
    except Exception as error:
        raise UnreadableDocumentError(unreadable) from error


# What turns an image of each EXIF orientation upright.
_TRANSPOSITIONS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


def _upright(image: Image.Image) -> Image.Image:
    """``image`` turned as its EXIF orientation says."""
    # Not `ImageOps.exif_transpose`, which also writes the EXIF block back and
    # raises on a malformed tag that has nothing to do with the orientation.
    try:
        method = _TRANSPOSITIONS.get(image.getexif().get(ExifTags.Base.Orientation, 1))
    except Exception:
        # EXIF that cannot be read says nothing about the orientation; the
        # image itself is sound.
        return image
    return image if method is None else image.transpose(method)
