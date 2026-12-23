"""The configuration of a ``Pipeline``.

Every part refuses a key it does not have (P2). The part for each step is
defined with the step: ``DocumentConfig``, ``LayoutConfig`` and
``RecognitionConfig``.
"""

from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import Field, SecretStr, model_validator

from slm_ocr.engine import Timeouts
from slm_ocr.pipeline._model import ConfigModel
from slm_ocr.pipeline.documents import DocumentConfig
from slm_ocr.pipeline.layout import LayoutConfig
from slm_ocr.pipeline.recognition import RecognitionConfig


class Shape(StrEnum):
    """The shape of the pipeline."""

    TWO_STAGE = "two-stage"
    SINGLE_STAGE = "single-stage"


class EngineConfig(ConfigModel):
    """The engine that recognises, and the only host a parse sends to."""

    base_url: str = Field(min_length=1)
    """Without ``/v1``."""

    model: str = Field(min_length=1)
    """The name the engine serves the recogniser under."""

    headers: dict[str, SecretStr] = Field(default_factory=dict[str, SecretStr])
    """Sent with every request. They can be secrets, so they are not shown."""

    read_timeout: float = Field(default=Timeouts.read, gt=0, allow_inf_nan=False)
    """Seconds to wait for the engine to send more, as ``Timeouts.read``."""

    overall_timeout: float = Field(default=Timeouts.overall, gt=0, allow_inf_nan=False)
    """Seconds for one recognition request with all its retries and redirects, as
    ``Timeouts.overall``."""


class PipelineConfig(ConfigModel):
    engine: EngineConfig
    recognition: RecognitionConfig
    documents: DocumentConfig = DocumentConfig()
    layout: LayoutConfig = LayoutConfig()

    shape: Shape = Field(default=Shape.TWO_STAGE, strict=False)

    concurrency: int = Field(default=32, ge=1)
    """Recognition requests in flight, over all the parses of one pipeline."""

    page_images: int = Field(default=2, ge=1)
    """The most page images one parse holds at once."""

    models_dir: Path | None = Field(default=None, strict=False)
    """Where the layout model's weights are; ``None`` is the default place."""

    @model_validator(mode="after")
    def _nothing_without_effect(self) -> Self:
        """A single-stage pipeline detects no layout and crops nothing, so it
        refuses any other value than the default of what configures that (P2)."""
        if self.shape is Shape.TWO_STAGE:
            return self
        defaults = LayoutConfig()
        ignored = [
            f"layout.{name}"
            for name in LayoutConfig.model_fields
            if getattr(self.layout, name) != getattr(defaults, name)
        ]
        if self.recognition.crop_margin:
            ignored.append("recognition.crop_margin")
        if self.models_dir is not None:
            ignored.append("models_dir")
        if ignored:
            raise ValueError(
                "a single-stage pipeline detects no layout and crops nothing, so "
                f"these would do nothing: {', '.join(ignored)}"
            )
        return self
