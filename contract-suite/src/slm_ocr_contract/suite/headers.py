"""The headers a run sends with every request: those of ``--header``, and those
of ``SLM_OCR_CONTRACT_HEADERS``, which keeps a perimeter's token off the command
line."""

from collections.abc import Mapping, Sequence

from slm_ocr.pipeline.settings import read_header_variable

# One ``Name: value`` a line, as ``SLM_OCR_ENGINE_HEADERS``.
HEADERS_VARIABLE = "SLM_OCR_CONTRACT_HEADERS"


def given(options: Sequence[str], environ: Mapping[str, str]) -> list[tuple[str, str]]:
    """The headers of ``options``, each ``NAME:VALUE``, then those of the
    variable that no option names: an option wins over the variable. A variable
    that cannot be used raises ``SettingsError``, which quotes no value."""
    headers: list[tuple[str, str]] = []
    for option in options:
        name, _, value = option.partition(":")
        headers.append((name.strip(), value.strip()))
    named = {name.lower() for name, _ in headers}
    headers.extend(
        (name, value.get_secret_value())
        for name, value in read_header_variable(environ, HEADERS_VARIABLE).items()
        if name.lower() not in named
    )
    return headers


# A value shorter than this is not taken for a token: a status, a flag or a
# count would be hidden everywhere.
_SHORTEST_HIDDEN = 4


def hidden(text: str, headers: Sequence[tuple[str, str]]) -> str:
    """``text`` without the value of any of ``headers``, or the token a value
    such as ``Bearer <token>`` ends with, or what a shortened representation
    keeps of either: its start before ``...``, or its end after."""
    values = {part for _, value in headers for part in (value, *value.split()[-1:])}
    # Longest first, so that a whole value goes before the token inside it.
    for value in sorted(values, key=len, reverse=True):
        if len(value) < _SHORTEST_HIDDEN:
            continue
        text = text.replace(value, "<hidden>")
        # pytest shortens a long value by cutting out its middle, and the cut can
        # fall inside a header's.
        for kept in range(len(value) - 1, _SHORTEST_HIDDEN - 1, -1):
            text = text.replace(f"{value[:kept]}...", "<hidden>...")
            text = text.replace(f"...{value[-kept:]}", "...<hidden>")
    return text
