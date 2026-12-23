"""**Recognition**: turning the pixels of a region or page into text.

``crop_region`` cuts a region out of its page image. ``Recogniser`` is the
interface the pipeline reads a crop through: it prepares the pixels as a
payload, and recognises from the payload. What comes back is a
``Recognition``: text, or a failure that says why. A failure is never an empty
text.
"""

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from PIL import Image
from pydantic import Field, field_validator

from slm_ocr.pipeline._model import ConfigModel
from slm_ocr.pipeline.profiles import load_profile
from slm_ocr.result import ElementType, TextFormat


class RecognitionKind(StrEnum):
    """What a region or page is to be read as."""

    TEXT = "text"
    TABLE = "table"
    FORMULA = "formula"
    PAGE = "page"
    """A whole page, read by a single-stage recogniser."""


@dataclass(frozen=True)
class RegionRef:
    """Which region a recognition is of. It is never sent to the engine.

    A whole page read by a single-stage recogniser is its page's region 0.
    """

    page: int
    """The page's number, from 1."""

    order: int
    """The region's position in the page's reading order: ``Region.order``."""


def _check_attempts(attempts: int) -> None:
    if attempts < 1:
        raise ValueError("a recognition needs at least one attempt")


@dataclass(frozen=True, kw_only=True)
class RecognisedText:
    """What was read, normalised for the element it becomes."""

    text: str
    text_format: TextFormat | None = None
    """Of a table, a formula or a whole page; ``None`` for plain text."""

    attempts: int
    """How often the request was sent."""

    def __post_init__(self) -> None:
        _check_attempts(self.attempts)


@dataclass(frozen=True, kw_only=True)
class RecognitionFailure:
    """Why a region could not be read."""

    message: str
    """It reaches the result and the logs, so it quotes nothing of the document."""

    cut_off: bool = False
    """Whether the token limit ended the answer before the recogniser had."""

    attempts: int

    def __post_init__(self) -> None:
        if not self.message:
            raise ValueError("a failure needs a message")
        _check_attempts(self.attempts)


Recognition = RecognisedText | RecognitionFailure


class Recogniser(Protocol):
    """Reads one image, in two steps: ``prepare``, then ``recognise``.

    They are apart so that what waits its turn to be sent is the payload and not
    the pixels, which are many times its size (C29).
    """

    def prepare(self, image: Image.Image) -> bytes:
        """``image`` as ``recognise`` takes it, resized and encoded as it will be
        sent.

        ``image`` is the crop of a region, or a whole page image, in RGB. It
        blocks, so the pipeline calls it in a worker thread, from more than one
        at a time.
        """
        ...

    async def recognise(
        self,
        payload: bytes,
        *,
        kind: RecognitionKind,
        element_type: ElementType,
        ref: RegionRef,
    ) -> Recognition:
        """What the image behind ``payload`` holds, read as ``kind``.

        ``payload`` is what ``prepare`` gave for it. The answer is normalised for
        an element of ``element_type``. ``ref`` names the region for the caller's
        own use and is not sent anywhere.

        A request that fails comes back as a ``RecognitionFailure``; any other
        exception is a bug and propagates. Calls run concurrently.
        """
        ...


def crop_region(
    image: Image.Image, box: tuple[float, float, float, float], *, margin: int = 0
) -> Image.Image:
    """The part of ``image`` inside ``box``, with ``margin`` pixels around it, as
    far as the page goes.

    ``box`` is ``(x0, y0, x1, y1)`` in pixels. A pixel it covers in part is
    taken whole. Raises ``ValueError`` if it covers no pixel of the page.
    """
    width, height = image.size
    x0, y0 = math.floor(box[0]), math.floor(box[1])
    x1, y1 = math.ceil(box[2]), math.ceil(box[3])
    # Checked before the margin, which would give an inverted box, or one just
    # off the page, some pixels of its own.
    if max(0, x0) >= min(width, x1) or max(0, y0) >= min(height, y1):
        raise ValueError(f"the box {box} covers no pixel of the page")
    return image.crop(
        (
            max(0, x0 - margin),
            max(0, y0 - margin),
            min(width, x1 + margin),
            min(height, y1 + margin),
        )
    )


class RecognitionConfig(ConfigModel):
    """How regions are cropped and read."""

    profile: str = Field(min_length=1)
    """The name of the recogniser profile. It has no default: a profile is
    tuned for one recogniser."""

    crop_margin: int = Field(default=0, ge=0)
    """Pixels of the page image added around a region's box when it is cropped."""

    max_tokens: int | None = Field(default=None, ge=1)
    """The token limit, if not the profile's."""

    @field_validator("profile")
    @classmethod
    def _profile_loads(cls, name: str) -> str:
        load_profile(name)
        return name
