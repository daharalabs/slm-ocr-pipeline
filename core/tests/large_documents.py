"""Large images, made when a test needs them: those at the pixel limit that the
**checker** must accept (task 7.3), and two just over it. None is committed.

Run as a script, ``python large_documents.py DIRECTORY [NAME ...]`` writes the
ones named, or every one, each to a file of its name, for the API's tests.
"""

import struct
import sys
import zlib
from collections.abc import Callable
from io import BytesIO
from pathlib import Path

from PIL import Image


def png_chunk(name: bytes, data: bytes) -> bytes:
    checked = name + data
    return (
        struct.pack(">I", len(data)) + checked + struct.pack(">I", zlib.crc32(checked))
    )


def blank_png(
    width: int, height: int, depth: int, colour_type: int, key: bytes | None = None
) -> bytes:
    """A whole PNG of this size, every sample 0, made without holding its pixels.
    ``key`` is its transparent colour."""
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
        + (b"" if key is None else png_chunk(b"tRNS", key))
        + png_chunk(b"IDAT", bytes(pixels))
        + png_chunk(b"IEND", b"")
    )


def _jpeg(mode: str, width: int, height: int, *, progressive: bool) -> bytes:
    buffer = BytesIO()
    Image.new(mode, (width, height)).save(
        buffer, "JPEG", progressive=progressive, subsampling=0
    )
    return buffer.getvalue()


AT_THE_PIXEL_LIMIT: dict[str, Callable[[], bytes]] = {
    # 16,385 x 5,461 is 89,478,485 pixels, the limit exactly.
    "rgb-at-limit.png": lambda: blank_png(16_385, 5_461, 8, 2),
    "rgb-at-limit.jpg": lambda: _jpeg("RGB", 16_385, 5_461, progressive=False),
    # The worst cases for the checker's time and memory.
    "rgba16-square.png": lambda: blank_png(9_459, 9_459, 16, 6),
    "rgba16-wide.png": lambda: blank_png(11_184_810, 8, 16, 6),
    "rgba16-tall.png": lambda: blank_png(8, 11_184_810, 16, 6),
    "cmyk-progressive.jpg": lambda: _jpeg("CMYK", 9_459, 9_459, progressive=True),
    "grey16-transparent.png": lambda: blank_png(9_459, 9_459, 16, 0, bytes(2)),
}

OVER_THE_PIXEL_LIMIT: dict[str, Callable[[], bytes]] = {
    "rgb-1026x87211.png": lambda: blank_png(1_026, 87_211, 8, 2),
    "rgb-9460x9459.png": lambda: blank_png(9_460, 9_459, 8, 2),
}


def main() -> None:
    directory = Path(sys.argv[1])
    every = AT_THE_PIXEL_LIMIT | OVER_THE_PIXEL_LIMIT
    for name in sys.argv[2:] or every:
        (directory / name).write_bytes(every[name]())


if __name__ == "__main__":
    main()
