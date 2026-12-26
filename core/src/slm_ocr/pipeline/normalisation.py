"""Turning a recogniser's answer into an element's text, by element type (C28).

``normalise`` removes what a recogniser adds around or into what it read: code
fences, math delimiters and markup. Everything else is taken as printed text and
kept.
"""

import re
from collections import Counter
from collections.abc import Iterable

from slm_ocr.pipeline._table_html import reduce_table_html
from slm_ocr.pipeline.recognition import RecognitionKind
from slm_ocr.result import ElementType, TextFormat

_OPENING_FENCE = re.compile(r" {0,3}(?P<fence>`{3,}(?=[^`]*$)|~{3,}).*")

# What matters in LaTeX for finding math delimiters. An escaped character, `\\`
# among them, is matched so that what follows it is not read as a delimiter.
_LATEX_TOKEN = re.compile(
    r"(?P<delimiter>\$\$|\$|\\[\[\]()])|\\.|(?P<brace>[{}])", re.S
)

# Each closing delimiter's opening one.
_OPENED_BY = {"$": "$", "$$": "$$", r"\]": r"\[", r"\)": r"\("}
_OPENERS = frozenset(_OPENED_BY.values())

# The patterns below run on whatever a recogniser wrote, so none may take time
# that grows with the square of its length: a search for a closing mark stops at
# the next opening one.

# The two `$…$` math spans, as verbose patterns that need `re.DOTALL`: what no
# marker rule alters here is what the Markdown writer keeps as math (C27, C28).

# A span with no space just inside its dollars, by the rule of pandoc: nor is its
# closing `$` before a digit, so that amounts of money open none.
TIGHT_SPAN = r"""
    \$ (?![\s$]) (?: \\. | [^\\$\n] | \n(?![ \t]*\n) )+? (?<![\s\\]) \$ (?!\d)
"""

# A span with a space just inside each dollar, as some recognisers write inline
# math. It is on one line, and neither dollar is half of a `$$`. Its closing `$`
# is not before a digit and does not open a tight span, and it does not run from
# one amount, as in `$ 5`, to another.
SPACED_SPAN = rf"""
    (?<!\$) \$ [ \t]+ (?: (?P<amount>(?=\d)) | (?!\d) )
    (?: \\[^\n] | [^\\$\s] ) (?: \\[^\n] | [^\\$\n] )*?
    [ \t] (?!{TIGHT_SPAN}) \$ (?![\d$]) (?(amount) (?![ \t]+\d) )
"""

# A math span in text, which no marker rule alters, or an escaped character,
# which is no marker.
_MATH_OR_ESCAPE = re.compile(
    rf"""
    \$\$ (?:\\.|[^\\])+? \$\$
    | \\\[ (?:(?!\\\[).)+? \\\]
    | \\\( (?:(?!\\\().)+? \\\)
    | {TIGHT_SPAN}
    | {SPACED_SPAN}
    | \\.
    """,
    re.S | re.X,
)

_HEADING_MARKER = re.compile(r"\A#{1,6}(?:[ \t]+|\Z)")
_BULLET = re.compile(r"\A[-*+][ \t]+")

# Where a `**…**` pair can open and close. The characters that cannot stand
# before the first `**` or after the second are what keeps `x**2 + y**2`,
# `f(**a)` and `src/**/*.py`. A pair lies within one paragraph.
_STRONG_OPENS = re.compile(r"(?<![A-Za-z0-9*\\/)\]}_])\*\*(?=[^\s*]|\*[^\s*])")
_STRONG_CLOSES = re.compile(
    r"(?:(?<=[^\s*])|(?<=[^\s*]\*))\*\*(?![A-Za-z0-9*\\/(\[{_])"
)
_BLANK_LINE = re.compile(r"\n[ \t]*\n")

# One `*…*` or `_…_` pair around the whole text, with no other inside it.
_WHOLE_PAIR = re.compile(
    r"""
    ([*_]) (?![\s*_])
    (?:(?!\1|\n[ \t]*\n).)*
    (?<![\s*_]) (\1)
    """,
    re.S | re.X,
)

# A table's first tag, a table anywhere, and a Markdown table's header with the
# delimiter row under it.
_STARTS_AS_HTML = re.compile(
    r"<(?:table|caption|colgroup|col|thead|tbody|tfoot|tr|th|td)\b", re.I
)
_HOLDS_HTML = re.compile(r"<(?:table|tr)\b", re.I)
_MARKDOWN_TABLE = re.compile(
    r"""
    ^[^\n|]*\|[^\n]*\n
    (?=[^\n|]*\|) [ \t]*(?:\|[ \t]*)? :?-+:?[ \t]*
    (?:\|[ \t]*:?-+:?[ \t]*)* (?:\|[ \t]*)?$
    """,
    re.M | re.X,
)


def normalise(
    answer: str,
    *,
    element_type: ElementType,
    kind: RecognitionKind,
    table_format: TextFormat,
) -> tuple[str, TextFormat | None]:
    """The text and text format of an element of ``element_type`` whose region
    was read as ``kind``, given what the recogniser answered.

    ``table_format`` is the format the recogniser was asked for, and is the
    format of a table that is recognisably neither HTML nor Markdown.
    """
    text = _without_fence(answer.replace("\r\n", "\n").replace("\r", "\n"))
    # An `other` element can hold anything, and is what it was read as.
    other = element_type is ElementType.OTHER
    if element_type is ElementType.TABLE or (other and kind is RecognitionKind.TABLE):
        return _table(text.strip(), table_format)
    if element_type is ElementType.FORMULA or (
        other and kind is RecognitionKind.FORMULA
    ):
        return without_math_delimiters(text), TextFormat.LATEX
    if other and kind is RecognitionKind.PAGE:
        return text.strip(), TextFormat.MARKDOWN
    if element_type is ElementType.CODE:
        return _without_blank_lines_around(text), None
    return _without_markup(text.strip(), element_type), None


def _without_fence(text: str) -> str:
    """``text`` without the code fence around all of it, if there is one."""
    lines = _without_blank_lines_around(text).split("\n")
    opening = _OPENING_FENCE.fullmatch(lines[0])
    if opening is None:
        return text
    fence = opening["fence"]
    closing = re.compile(rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*")
    # The first line that closes the fence has to be the last one: otherwise the
    # answer holds more than one block.
    closed_at = next(
        (n for n, line in enumerate(lines[1:], start=1) if closing.fullmatch(line)),
        None,
    )
    if closed_at != len(lines) - 1:
        return text
    return "\n".join(lines[1:-1])


def _table(text: str, asked_for: TextFormat) -> tuple[str, TextFormat]:
    if _STARTS_AS_HTML.match(text):
        text_format = TextFormat.HTML
    elif _MARKDOWN_TABLE.search(text):
        text_format = TextFormat.MARKDOWN
    elif _HOLDS_HTML.search(text):
        text_format = TextFormat.HTML
    else:
        text_format = asked_for
    if text_format is TextFormat.HTML:
        text = reduce_table_html(text)
    return text, text_format


def without_math_delimiters(latex: str) -> str:
    """``latex`` without its math delimiters.

    A pair of delimiters outside every group is removed, however the pairs nest
    or follow one another. Those inside braces are LaTeX's own, as in
    ``\\text{if $x > 0$}``, and a delimiter with no partner is printed text. If
    a brace is never closed, a pair around the whole of ``latex`` still goes.
    """
    depth = 0
    opened: list[re.Match[str]] = []
    waiting: Counter[str] = Counter()  # How many of each are in `opened`.
    removed: list[tuple[int, int]] = []
    for token in _LATEX_TOKEN.finditer(latex):
        if brace := token["brace"]:
            depth = depth + 1 if brace == "{" else max(0, depth - 1)
        elif (delimiter := token["delimiter"]) and depth == 0:
            opener = _OPENED_BY.get(delimiter)
            if opener and waiting[opener]:
                # What opened after the partner has none, and is dropped.
                while (partner := opened.pop()).group() != opener:
                    waiting[partner.group()] -= 1
                waiting[opener] -= 1
                removed += (partner.span(), token.span())
            elif delimiter in _OPENERS:
                opened.append(token)
                waiting[delimiter] += 1
    latex = _without(latex, sorted(removed))
    if depth:  # Everything after the brace was taken to be inside its group.
        latex = _without_outer_delimiters(latex)
    # A blank line would end the block the formula is rendered in.
    return re.sub(r"\n\s*\n", "\n", latex.strip())


def _without_outer_delimiters(latex: str) -> str:
    """``latex`` without the pairs of delimiters that open at its start and close
    at its end, whatever its braces."""
    latex = latex.strip()
    found = [token for token in _LATEX_TOKEN.finditer(latex) if token["delimiter"]]
    start, end = 0, len(latex)
    # From both ends inwards, in one pass however many pairs there are.
    inwards = zip(found[: len(found) // 2], reversed(found), strict=False)
    for opening, closing in inwards:
        if (
            _OPENED_BY.get(closing[0]) != opening[0]
            or latex[start : opening.start()].strip()
            or latex[closing.end() : end].strip()
        ):
            break
        start, end = opening.end(), closing.start()
    return latex[start:end]


def _without_markup(text: str, element_type: ElementType) -> str:
    """``text`` of an element without a text format, less the markup that a
    recogniser adds."""
    # The same length as the text, with what no rule may read blanked out.
    masked = _MATH_OR_ESCAPE.sub(lambda found: "\0" * len(found[0]), text)
    marker = None
    if element_type in (ElementType.TITLE, ElementType.SECTION_HEADING):
        marker = _HEADING_MARKER.match(masked)
    elif element_type is ElementType.LIST_ITEM:
        marker = _BULLET.match(masked)
    if marker:
        text, masked = text[marker.end() :], masked[marker.end() :]
    pairs = _strong_pairs(masked)
    text, masked = _without(text, pairs), _without(masked, pairs)
    if pair := _WHOLE_PAIR.fullmatch(masked):
        text = _without(text, (pair.span(1), pair.span(2)))
    return text.strip()


def _strong_pairs(text: str) -> list[tuple[int, int]]:
    """Where the ``**`` of each pair in ``text`` are, in order.

    An opening one pairs with the first that can close it.
    """
    marks = sorted(
        [(found.start(), "blank") for found in _BLANK_LINE.finditer(text)]
        + [(found.start(), "close") for found in _STRONG_CLOSES.finditer(text)]
        + [(found.start(), "open") for found in _STRONG_OPENS.finditer(text)]
    )
    pairs: list[tuple[int, int]] = []
    opened: int | None = None
    for at, mark in marks:
        if mark == "blank":
            opened = None
        elif mark == "open":
            used = pairs and at < pairs[-1][1]
            if opened is None and not used:
                opened = at
        elif opened is not None and at > opened + 2:  # Something is inside.
            pairs += ((opened, opened + 2), (at, at + 2))
            opened = None
    return pairs


def _without(text: str, spans: Iterable[tuple[int, int]]) -> str:
    """``text`` without ``spans``, which are in order and do not overlap."""
    kept: list[str] = []
    end = 0
    for start, stop in spans:
        kept.append(text[end:start])
        end = stop
    return "".join([*kept, text[end:]])


def _without_blank_lines_around(text: str) -> str:
    """``text`` without blank lines at its start and whitespace at its end. The
    indentation of the first line stays."""
    return re.sub(r"\A(?:[ \t]*\n)+", "", text).rstrip()
