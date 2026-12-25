"""What ``parse_document`` returns for a job with a result (C142): a summary,
the Markdown and, when asked for, the elements, within a cap on their length."""

import json
from collections.abc import Sequence
from typing import cast

from slm_ocr_mcp.redaction import redact, redacted
from slm_ocr_mcp.target import TargetError


def _objects(value: object) -> list[dict[str, object]]:
    if isinstance(value, list):
        items = cast("list[object]", value)
        if all(isinstance(item, dict) for item in items):
            return cast("list[dict[str, object]]", items)
    raise TargetError("The target's result is not one the tool can read.")


def _array(elements: list[str]) -> str:
    """The JSON array of ``elements``, each already JSON."""
    return f"[{','.join(elements)}]"


def render(
    job_id: str,
    status: str,
    result: dict[str, object],
    *,
    include_elements: bool,
    max_chars: int,
    secrets: Sequence[str],
) -> list[str]:
    """The summary, the Markdown and, with ``include_elements``, the elements as
    a JSON array. The Markdown, the lines of the failed elements and the array
    together hold at most ``max_chars`` characters, and the summary says what was
    cut; with no room for an empty array, there is none.
    None of ``secrets`` is in any of them, whole or cut."""
    markdown = result.get("markdown")
    if not isinstance(markdown, str):
        raise TargetError("The target's result is not one the tool can read.")
    elements = _objects(result.get("elements"))
    pages = len(_objects(result.get("pages")))
    failed = [element for element in elements if element.get("status") == "failed"]

    summary = [
        f"Job ID: {job_id}",
        f"Status: {status}"
        + (" (some elements failed to be recognised)" if status == "partial" else ""),
        f"Pages: {pages}",
        f"Elements: {len(elements)}",
    ]
    markdown = redact(markdown, secrets)
    room = max_chars
    shown = markdown[:room]
    room -= len(shown)
    if len(shown) < len(markdown):
        summary.append(
            f"Markdown cut: the first {len(shown)} of its {len(markdown)} characters "
            "are shown (SLM_OCR_MCP_MAX_CHARS)."
        )

    if failed:
        summary.append(f"Failed elements: {len(failed)}")
        for index, element in enumerate(failed):
            page, element_id = (
                redacted(element.get(name), secrets) for name in ("page", "id")
            )
            line = f"  page {page}: {element_id}"
            if len(line) > room:
                summary.append(f"  and {len(failed) - index} more not listed")
                break
            summary.append(line)
            room -= len(line)

    blocks = [shown]
    if include_elements:
        written = [
            json.dumps(
                redacted(element, secrets), ensure_ascii=False, separators=(",", ":")
            )
            for element in elements
        ]
        kept: list[str] = []
        # The array's brackets count, and each comma.
        length = len("[]")
        for element in written:
            longer = length + len(element) + (1 if kept else 0)
            if longer > room:
                break
            kept.append(element)
            length = longer
        if len(kept) < len(written):
            summary.append(
                f"Elements cut: {len(kept)} of {len(written)} are shown; all of them "
                f"are {len(_array(written))} characters (SLM_OCR_MCP_MAX_CHARS)."
            )
        # Without room for its brackets, there is no array.
        if length <= room:
            blocks.append(_array(kept))
    return ["\n".join(summary), *blocks]
