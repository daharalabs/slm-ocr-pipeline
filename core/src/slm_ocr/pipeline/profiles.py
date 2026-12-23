"""**Recogniser profiles**: what depends on the recogniser (C23).

A profile holds one prompt per recognition kind, the sampling fields, the crop
geometry, the image encoding, the table format asked for and the token limit.
They ship as TOML files in ``recogniser_profiles/``, each naming the model card
it was written from. Every key is read, and an unknown one is refused (P2).
"""

import math
import tomllib
from collections.abc import Mapping
from importlib import resources
from typing import Literal, Self

from pydantic import Field, ValidationError, model_validator

from slm_ocr.pipeline._model import ConfigModel

_SHIPPED = resources.files("slm_ocr.pipeline") / "recogniser_profiles"


class CropGeometry(ConfigModel):
    """The sizes a recogniser takes an image at."""

    multiple: int = Field(ge=1)
    """Each side is a multiple of this."""

    min_pixels: int = Field(ge=1)
    max_pixels: int = Field(ge=1)

    @model_validator(mode="after")
    def _limits_in_order(self) -> Self:
        if self.min_pixels > self.max_pixels:
            raise ValueError("min_pixels is more than max_pixels")
        return self

    def resized(self, width: int, height: int) -> tuple[int, int]:
        """The size an image of ``width`` x ``height`` is resized to.

        Each side goes to the nearest multiple. An image then over the maximum is
        scaled down, and one under the minimum up, keeping its shape as nearly
        as multiples allow.
        """
        m = self.multiple
        new = (max(1, round(width / m)) * m, max(1, round(height / m)) * m)
        area = new[0] * new[1]
        if area > self.max_pixels:
            scale = math.sqrt(self.max_pixels / (width * height))
            new = (
                max(1, math.floor(width * scale / m)) * m,
                max(1, math.floor(height * scale / m)) * m,
            )
        elif area < self.min_pixels:
            scale = math.sqrt(self.min_pixels / (width * height))
            new = (
                math.ceil(width * scale / m) * m,
                math.ceil(height * scale / m) * m,
            )
        return new


class ChatTemplateArguments(ConfigModel):
    """What the engine passes to the recogniser's chat template."""

    enable_thinking: bool


class Sampling(ConfigModel):
    """The sampling fields of a request. One left out is not sent, so the
    engine's own default applies."""

    temperature: float | None = Field(default=None, ge=0)
    top_p: float | None = Field(default=None, gt=0, le=1)
    top_k: int | None = Field(default=None, ge=1)
    min_p: float | None = Field(default=None, ge=0, le=1)
    presence_penalty: float | None = Field(default=None, ge=-2, le=2)
    repetition_penalty: float | None = Field(default=None, gt=0)
    chat_template_kwargs: ChatTemplateArguments | None = None


class Prompts(ConfigModel):
    """One prompt for each recognition kind, under the kind's name."""

    text: str = Field(min_length=1)
    table: str = Field(min_length=1)
    formula: str = Field(min_length=1)
    page: str = Field(min_length=1)


class RecogniserProfile(ConfigModel):
    max_tokens: int = Field(ge=1)
    """The token limit of a response."""

    table_format: Literal["html", "markdown"]
    """What the table prompt asks for, and so what a table is that comes back as
    neither."""

    image_format: Literal["png", "jpeg"]
    """How a crop is encoded."""

    geometry: CropGeometry
    sampling: Sampling
    prompts: Prompts


def profile_names() -> list[str]:
    """The names of the profiles that ship with the package."""
    return sorted(
        entry.name.removesuffix(".toml")
        for entry in _SHIPPED.iterdir()
        if entry.name.endswith(".toml")
    )


def parse_profile(keys: Mapping[str, object], name: str) -> RecogniserProfile:
    """The profile in ``keys``, checked. Raises ``ValueError``."""
    try:
        return RecogniserProfile.model_validate(keys)
    except ValidationError as error:
        found = "; ".join(
            f"{'.'.join(map(str, fault['loc']))}: {fault['msg']}"
            for fault in error.errors(include_input=False, include_url=False)
        )
        raise ValueError(f"recogniser profile {name!r}: {found}") from None


def load_profile(name: str) -> RecogniserProfile:
    """The shipped profile ``name``. Raises ``ValueError`` if there is none."""
    names = profile_names()
    if name not in names:
        # The name is not quoted: it is input, as ``ConfigModel`` has it.
        raise ValueError(
            f"no recogniser profile has that name; the profiles are {', '.join(names)}"
        )
    text = (_SHIPPED / f"{name}.toml").read_text(encoding="utf-8")
    return parse_profile(tomllib.loads(text), name)
