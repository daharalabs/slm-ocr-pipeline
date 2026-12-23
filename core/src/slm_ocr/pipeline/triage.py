"""**Page triage**: whether a page needs recognition at all.

``PageTriage`` is the interface. Every page is recognised until milestone 11
reads digital pages directly from the file.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from slm_ocr.pipeline.documents import Document, DocumentPage


class TriageDecision(StrEnum):
    RECOGNISE = "recognise"
    """Send the page through layout detection or recognition."""

    READ_DIRECTLY = "read_directly"
    """Take the page's text from the file."""


@dataclass(frozen=True, kw_only=True)
class TriageSignals:
    """What a page shows about how it can be read (C21)."""

    text_characters: int
    """In the text layer of a PDF page; 0 for an image."""

    image_coverage: float
    """The share of the page that image objects cover, in [0, 1]."""

    from_image: bool
    """Whether the page is an image document's."""


@dataclass(frozen=True, kw_only=True)
class Triage:
    """The decision on one page, with the signals it rests on."""

    decision: TriageDecision
    signals: TriageSignals


class PageTriage(Protocol):
    def triage(self, document: Document, page: DocumentPage) -> Triage:
        """The decision on ``page``, a page of ``document``."""
        ...
