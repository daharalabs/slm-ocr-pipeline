r"""Markdown from elements (C27), and the reading of math delimiters.

The Markdown is a pure function of the elements. Recognised text cannot add raw
HTML or a link to it:

- outside math, ``<`` and the brackets of link syntax are escaped;
- inside a math span or a formula block, where a backslash would change the
  LaTeX, a space is added after ``<``, and between ``]`` and a following ``(``,
  ``[`` or ``:``. LaTeX ignores it. A ``<`` that ends a ``$…$`` span, where a
  space would end the span, is written ``\lt``;
- a code block's fence is longer than any run of backticks in the code, and no
  other text can open a code block that runs on past it;
- the only raw HTML is a table made of nothing but table tags, and the comment
  that stands for a failed element.

Math is found only to keep it intact: what is written for a span taken as math
opens no HTML and no link either way.

Not covered: an element's own ``text``, which is what was recognised; a bare URL
that a renderer turns into a link by itself; and the commands with which a math
renderer makes links.
"""

import re
from collections.abc import Iterable

from slm_ocr.result import Element, ElementStatus, ElementType, TextFormat

# Page furniture (C22) by element type. A footnote is too, unless it is the note
# under a table or figure, and so is side text, whatever its type.
_FURNITURE_TYPES = frozenset(
    {ElementType.PAGE_HEADER, ElementType.PAGE_FOOTER, ElementType.PAGE_NUMBER}
)

# What matters in text, in the order it has to be read in: a backslash escape
# hides what follows it, so `\\[` is an escaped backslash and then a bracket.
_PIECE = re.compile(
    r"""
    # Math does not nest, so a span ends the search at another opening, which
    # keeps unclosed ones from being searched to the end of the text each time.
    (?P<math>
        \\\( (?: \\ [^()] | [^\\] )*? \\\)
      | \\\[ (?: \\ [^\[\]] | [^\\] )*? \\\]
    )
    | (?P<escape> \\. )
    | (?P<dollar_math>
        \$\$ (?: \\. | [^\\$] | \$(?!\$) )+? \$\$
      | \$ (?![\s$]) (?: \\. | [^\\$\n] | \n(?![ \t]*\n) )+? (?<![\s\\]) \$ (?!\d)
    )
    | (?P<special> [<\[\]] )
    """,
    re.VERBOSE | re.DOTALL,
)

# Inside math: an escape, a `<`, or a `]` that could close the text of a link or
# name a definition.
_MATH_PIECE = re.compile(r"\\.|<|\](?=[(\[:])", re.DOTALL)

# A line that could open a code block: its indentation, fence and what follows.
_FENCE_LINE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$", re.MULTILINE)

# A blank line, or several. The group keeps them when text is split on them.
_BLANK_LINES = re.compile(r"(\n(?:[ \t]*\n)+)")

# The tags of a table, with no attributes but `colspan` and `rowspan` (C28). The
# space in one is what CommonMark takes as space, so that a tag matched here
# also starts an HTML block.
_TABLE_TAG = re.compile(
    r"""
    </? (?: table | caption | colgroup | col | thead | tbody | tfoot | tr | th | td )
    (?: [ \t\n]+ (?: colspan | rowspan ) [ \t\n]* = [ \t\n]*
        (?: "[^"<>]*" | '[^'<>]*' | [0-9]+ )
    )*
    [ \t\n]* /?>
    """,
    re.VERBOSE | re.IGNORECASE,
)

_TABLE_START = re.compile(r"<table", re.IGNORECASE)


def to_markdown(elements: Iterable[Element]) -> str:
    """The Markdown of ``elements``, in reading order."""
    blocks = [
        block
        for element in sorted(elements, key=lambda element: element.reading_order)
        if not _is_furniture(element) and (block := _block(element))
    ]
    return "\n\n".join(blocks) + "\n" if blocks else ""


def page_markdown(elements: Iterable[Element], page: int) -> str:
    """The Markdown of the elements on page number ``page``."""
    return to_markdown(element for element in elements if element.page == page)


def _is_furniture(element: Element) -> bool:
    if element.layout_label == "aside_text":
        return True
    if element.type is ElementType.FOOTNOTE:
        return element.layout_label != "vision_footnote"
    return element.type in _FURNITURE_TYPES


def _block(element: Element) -> str:
    """What ``element`` is in Markdown; empty if it leaves no trace."""
    # A reader of the Markdown alone sees the gap.
    if element.status is ElementStatus.FAILED:
        return f"<!-- element {element.id} failed -->"
    text = (element.text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return ""
    if element.type is ElementType.CODE:
        return _code_block(text)
    text = text.strip()
    match element.type, element.text_format:
        case ElementType.FORMULA, _:
            return _formula_block(text)
        case _, TextFormat.LATEX:
            return _formula_block(without_math_delimiters(text))
        case _, TextFormat.HTML:
            table = re.sub(r"\n[ \t]*(?=\n)", "", text)
            return table if _is_table(table) else _plain(text)
        case ElementType.OTHER, TextFormat.MARKDOWN:
            return _markdown_text(text)
        case ElementType.TITLE, _:
            return f"# {_one_line(_plain(text))}"
        case ElementType.SECTION_HEADING, _:
            return f"## {_one_line(_plain(text))}"
        case ElementType.LIST_ITEM, _:
            return "- " + _plain(text).replace("\n", "\n  ")
        case _:
            return _plain(text)


def _one_line(text: str) -> str:
    return " ".join(line.strip() for line in text.split("\n") if line.strip())


def _plain(text: str) -> str:
    """Text that is not meant as Markdown, or a Markdown table: no line of it
    may open a code block."""
    return re.sub(r"(?m)^( {0,3})(?=```|~~~)", r"\1\\", _escape(text))


def _escape(text: str) -> str:
    """``text`` with nothing in it that opens HTML or a link."""

    def piece(found: re.Match[str]) -> str:
        if found["special"]:
            return "\\" + found[0]
        if found["escape"]:
            return found[0]
        return _escape_math(found[0])

    return _PIECE.sub(piece, text)


def _escape_math(math: str) -> str:
    def piece(found: re.Match[str]) -> str:
        if found[0] == "]":
            return "] "
        if found[0] != "<":
            return found[0]
        following = math[found.end() : found.end() + 1]
        if following == "$":
            return "\\lt"
        return "<" if following.isspace() or not following else "< "

    return _MATH_PIECE.sub(piece, math)


def _formula_block(latex: str) -> str:
    # A blank line would end the block, and LaTeX allows none in math.
    latex = _escape_math(re.sub(r"\n[ \t]*(?=\n)", "", latex))
    # An empty group keeps a line from opening a code block.
    latex = re.sub(r"(?m)^( {0,3})(?=```|~~~)", r"\1{}", latex)
    return f"$$\n{latex}\n$$"


def _code_block(code: str) -> str:
    longest = max((len(run) for run in re.findall("`+", code)), default=0)
    fence = "`" * max(3, longest + 1)
    end = "" if code.endswith("\n") else "\n"
    return f"{fence}\n{code}{end}{fence}"


def _is_table(html: str) -> bool:
    """Whether ``html`` is a table and holds no tag but a table's."""
    return bool(_TABLE_START.match(html)) and "<" not in _TABLE_TAG.sub("", html)


def _markdown_text(markdown: str) -> str:
    """Markdown from a recogniser that read a whole page.

    Its headings, lists, tables and code blocks stay. Everything is escaped but
    a table that stands on its own, so code that holds ``<`` or a bracket shows
    the backslash. A table with a line that looks like a fence is escaped too:
    in a code block, that line would end it.
    """
    escaped = "".join(
        piece if _is_table(piece) and not _FENCE_LINE.search(piece) else _escape(piece)
        for piece in _BLANK_LINES.split(markdown)
    )
    return _escape_open_fences(escaped)


def _escape_open_fences(markdown: str) -> str:
    """``markdown`` with no code block that could run on past its end.

    A fence at the start of a line that another closes is kept. Any other that
    could open a code block outside a list or a quote is escaped: inside one,
    the block ends with the list or the quote.
    """
    lines = markdown.split("\n")
    number = 0
    while number < len(lines):
        line = lines[number]
        if _TABLE_START.match(line):
            # A table kept as HTML: up to the blank line, no line is a fence.
            while number < len(lines) and lines[number].strip(" \t"):
                number += 1
            continue
        opening = _FENCE_LINE.match(line)
        number += 1
        if opening is None:
            continue
        indent, fence, info = opening.groups()
        if fence[0] == "`" and "`" in info:
            continue
        closing = re.compile(rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*")
        closed_at = next(
            (
                later
                for later in range(number, len(lines))
                if closing.fullmatch(lines[later])
            ),
            None,
        )
        if not indent and closed_at is not None:
            number = closed_at + 1
        else:
            lines[number - 1] = f"{indent}\\{line[len(indent) :]}"
    return "\n".join(lines)


# A pair of math delimiters around the whole of a formula, with none of the
# same kind left unescaped between them.
_WRAPPED_FORMULA = re.compile(
    r"""
    \$\$ (?P<display> (?: \\. | (?!\$\$) [^\\] )* ) \$\$
    | \$ (?P<inline> (?: \\. | [^\\$] )* ) \$
    | \\\[ (?P<bracket> (?: \\[^\]] | [^\\] )* ) \\\]
    | \\\( (?P<paren> (?: \\[^)] | [^\\] )* ) \\\)
    """,
    re.VERBOSE | re.DOTALL,
)


def without_math_delimiters(formula: str) -> str:
    """``formula`` without the math delimiters around it, however many times it
    is wrapped, and without surrounding space."""
    formula = formula.strip()
    while wrapped := _WRAPPED_FORMULA.fullmatch(formula):
        formula = next(inner for inner in wrapped.groups() if inner is not None).strip()
    return formula
