"""The parse report: what a parse used, what it did and how long it took.

No text of the document is in it: it holds counts, times, triage signals, the
configuration without its secrets, and failure messages, which quote nothing of
the document.
"""

import re

from pydantic import BaseModel, ConfigDict, JsonValue

from slm_ocr.pipeline.config import PipelineConfig
from slm_ocr.pipeline.triage import TriageDecision


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class StageSeconds(_Model):
    """How long each stage took, in seconds.

    A stage's figure is the sum over everything it did, pages and requests
    alike. They run side by side, so the sum of the stages can be more than
    ``total``.
    """

    open: float
    """Checking the document and listing its pages."""

    triage: float
    rasterise: float

    layout: float
    """Layout detection and its post-processing; 0 with a single-stage
    pipeline."""

    crop: float
    """Cutting out what is to be read and preparing it to be sent: the resizing
    and encoding. A single-stage pipeline only prepares."""

    recognise: float
    """Each recognition from when it was sent, so without the wait for its turn,
    with its retries and the waits between them."""

    assemble: float

    total: float
    """From the start of the parse to its end."""


class PageSignals(_Model):
    """The page-triage decision on a page, and the signals it rests on (C21)."""

    page: int
    decision: TriageDecision
    text_characters: int
    image_coverage: float
    from_image: bool


class RegionFailure(_Model):
    """A region that could not be read."""

    element_id: str
    page: int

    message: str
    """It quotes nothing of the document."""

    cut_off: bool
    """Whether the token limit ended the answer."""

    attempts: int


class ParseReport(_Model):
    package_version: str
    """Of ``slm-ocr``."""

    profile: str
    """The recogniser profile."""

    layout_model_revision: str | None
    """``None`` if the layout model did not run: a single-stage pipeline, or a
    layout detector of the caller's."""

    configuration: dict[str, JsonValue]
    """The pipeline's configuration. The values of the engine's headers are
    masked, and the engine's URL has no user, password or query."""

    seconds: StageSeconds

    pages: int
    """The pages of the document; 0 if it could not be opened."""

    regions: int
    """The regions that became elements."""

    recognition_requests: int
    """The regions, or whole pages, sent to the recogniser."""

    retries: int
    """The requests sent again, over and above ``recognition_requests``, as the
    answers say: a request cancelled when the parse failed has none counted."""

    failures: tuple[RegionFailure, ...]
    """In reading order."""

    triage: tuple[PageSignals, ...]
    """One for each page triaged, in page order."""


def described(config: PipelineConfig) -> dict[str, JsonValue]:
    """``config`` as the report holds it, without its secrets."""
    dumped: dict[str, JsonValue] = config.model_dump(mode="json")
    engine = config.engine.model_dump(mode="json")
    engine["base_url"] = _without_secrets(config.engine.base_url)
    dumped["engine"] = engine
    return dumped


def _without_secrets(url: str) -> str:
    """``url`` without a user and password, a query or a fragment."""
    url = re.split(r"[?#]", url, maxsplit=1)[0]
    return re.sub(r"^([A-Za-z][A-Za-z0-9+.-]*://)?[^/]*@", r"\1", url)
