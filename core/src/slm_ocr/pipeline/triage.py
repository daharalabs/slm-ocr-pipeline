"""**Page triage**: whether a page needs recognition at all.

``PageTriage`` is the interface, and ``RecogniseEveryPage`` its only
implementation until milestone 11 reads digital pages directly from the file.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from slm_ocr.pipeline.documents import Document, DocumentPage, SourceKind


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
        """The decision on ``page``, a page of ``document``.

        It blocks while it reads the file, so a caller on an event loop runs it
        in a worker thread.
        """
        ...


class RecogniseEveryPage:
    """Page triage that sends every page on to be recognised, and records what a
    later decision will rest on."""

    def triage(self, document: Document, page: DocumentPage) -> Triage:
        content = document.page_content(page.number)
        return Triage(
            decision=TriageDecision.RECOGNISE,
            signals=TriageSignals(
                text_characters=content.text_characters,
                image_coverage=content.image_coverage,
                from_image=page.source is SourceKind.IMAGE,
            ),
        )
