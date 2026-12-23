"""The **recogniser** an **engine** serves, read through a recogniser profile."""

import asyncio
from io import BytesIO
from typing import Protocol

from PIL import Image

from slm_ocr.engine import EngineClient, EngineError
from slm_ocr.pipeline.normalisation import normalise
from slm_ocr.pipeline.profiles import RecogniserProfile
from slm_ocr.pipeline.recognition import (
    RecognisedText,
    Recognition,
    RecognitionFailure,
    RecognitionKind,
    RegionRef,
)
from slm_ocr.result import ElementType, TextFormat


class _Resizable(Protocol):
    """``Image.resize`` as far as it is used. Pillow's own type names NumPy's,
    which is unknown where NumPy is not installed."""

    def resize(self, size: tuple[int, int], resample: int) -> Image.Image: ...


def _resized(image: _Resizable, size: tuple[int, int]) -> Image.Image:
    # Bicubic, as the recognisers' own processors resize.
    return image.resize(size, Image.Resampling.BICUBIC)


class EngineRecogniser:
    """Sends each image to the engine of ``client``, as ``profile`` says.

    ``max_tokens``, if given, is the token limit in place of the profile's. The
    client is the caller's to close.
    """

    def __init__(
        self,
        client: EngineClient,
        profile: RecogniserProfile,
        *,
        max_tokens: int | None = None,
    ) -> None:
        self._client = client
        self._profile = profile
        self._sampling = profile.sampling.model_dump(exclude_none=True) | {
            "max_tokens": max_tokens or profile.max_tokens
        }

    async def recognise(
        self,
        image: Image.Image,
        *,
        kind: RecognitionKind,
        element_type: ElementType,
        ref: RegionRef,
    ) -> Recognition:
        """``image`` read as ``kind``; see ``Recogniser.recognise``."""
        # In a thread, so that other requests go on while a large crop is encoded.
        encoded = await asyncio.to_thread(self._encode, image)
        try:
            completion = await self._client.complete(
                encoded,
                media_type=f"image/{self._profile.image_format}",
                prompt=getattr(self._profile.prompts, kind.value),
                sampling=self._sampling,
            )
        except EngineError as error:
            # Its message quotes neither the request nor the engine's answer.
            return RecognitionFailure(message=str(error), attempts=error.attempts)
        if completion.cut_off:
            return RecognitionFailure(
                message="the token limit cut off the recogniser's answer",
                cut_off=True,
                attempts=completion.attempts,
            )
        text, text_format = normalise(
            completion.text,
            element_type=element_type,
            kind=kind,
            table_format=TextFormat(self._profile.table_format),
        )
        return RecognisedText(
            text=text, text_format=text_format, attempts=completion.attempts
        )

    def _encode(self, image: Image.Image) -> bytes:
        """``image`` at the profile's size and in its encoding."""
        size = self._profile.geometry.resized(*image.size)
        encoded = BytesIO()
        # The quality is for JPEG; PNG has none.
        _resized(image, size).save(
            encoded, format=self._profile.image_format, quality=95
        )
        return encoded.getvalue()
