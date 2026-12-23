r"""Markdown from elements (C27), and the reading of math delimiters.

The Markdown is a pure function of the elements. Recognised text cannot add raw
HTML or a link to it:

- outside math, ``<`` and ``]`` are escaped: no link, image or reference
  definition can do without a ``]``. ``[`` is left as it is, because ``\[`` opens
  displayed math and a printed ``[1]`` would be shown as a formula;
- inside a math span or a formula block, where a backslash would change the
  LaTeX, a space is added after ``<``, and between ``]`` and a following ``(``,
  ``[`` or ``:``. LaTeX ignores it. A ``<`` that ends a ``$…$`` span, where a
  space would end the span, is written ``\lt``;
- a code block's fence is longer than any run of backticks in the code, and no
  other text can open a code block that runs on past it;
- the only raw HTML is a table of nothing but table tags, every one of them
  closed, and the comment that stands for a failed element. Its brackets are
  written as character references, so that it holds no link where a renderer has
  raw HTML turned off and reads it as Markdown.

The Markdown of a whole page, from a single-stage recogniser, keeps its headings,
lists, such tables and closed code blocks, and the rest of it is escaped as above.

Math is found only to keep it intact: what is written for a span taken as math
opens no HTML and no link either way.

Not covered: an element's own ``text``, which is what was recognised; a bare URL
that a renderer turns into a link by itself; and the commands with which a math
renderer makes links. Shown as text rather than as recognised: a table with any
other tag or attribute than a table's, ``colspan`` and ``rowspan``, or with a
``<`` in a cell, or with tags that do not balance; and the backslashes in a
page's code spans, indented code and code blocks in a quote.
"""

import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Iterator
from itertools import accumulate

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
    | (?P<special> [<\]] )
    """,
    re.VERBOSE | re.DOTALL,
)

# Inside math: an escape, a `<`, or a `]` that could close the text of a link or
# name a definition.
_MATH_PIECE = re.compile(r"\\.|<|\](?=[(\[:])", re.DOTALL)

# A line that a reader could take to open a code block, wherever it is: what is
# before the fence, the fence and what follows it. Not one behind a `>`: that
# block ends with the quote, and no line outside the quote closes it.
_FENCE_LINE = re.compile(
    r"([ \t]*(?:(?:[-+*]|[0-9]{1,9}[.)])[ \t]+)*)(`{3,}|~{3,})(.*)"
)

# The marker of a list item that starts a line, with the space after it: the
# item's content starts where this ends.
_ITEM_MARKER = re.compile(r"(?:[-+*]|[0-9]{1,9}[.)]) {1,4}(?=[^ \t])")
# The markers of the lists that can interrupt a paragraph.
_INTERRUPTING = frozenset({"-", "+", "*", "1.", "1)"})
_THEMATIC_BREAK = re.compile(r"([-*_])[ \t]*(?:\1[ \t]*){2,}")

# A blank line, or several. The group keeps them when text is split on them.
_BLANK_LINES = re.compile(r"(\n(?:[ \t]*\n)+)")

# The tags of a table, with no attributes but `colspan` and `rowspan` (C28). The
# space in one is what CommonMark takes as space, so that a tag matched here
# also starts an HTML block.
_TABLE_TAG = re.compile(
    r"""
    <(?P<closing>/?)
    (?P<name> table | caption | colgroup | col | thead | tbody | tfoot | tr | th | td )
    (?: [ \t\n]+ (?: colspan | rowspan ) [ \t\n]* = [ \t\n]*
        (?: "[^"<>]*" | '[^'<>]*' | [0-9]+ )
    )*
    [ \t\n]* /?>
    """,
    re.VERBOSE | re.IGNORECASE,
)

_TABLE_START = re.compile(r"<table", re.IGNORECASE)

# A blank line inside a table, which would end the block of HTML.
_LINE_BREAK_BEFORE_BLANK = re.compile(r"\n[ \t]*(?=\n)")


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
            table = _LINE_BREAK_BEFORE_BLANK.sub("", text)
            return _kept_table(table) if _is_table(table) else _plain(text)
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


def _tags_open(html: str) -> Iterator[tuple[re.Match[str], int]]:
    """Each table tag of ``html`` with the number of tags open after it, which
    is -1 for one that closes nothing or closes out of order."""
    opened: list[str] = []
    for tag in _TABLE_TAG.finditer(html):
        name = tag["name"].lower()
        if name == "col":  # It has no end tag.
            continue
        if not tag["closing"]:
            opened.append(name)
        elif not opened or opened.pop() != name:
            opened.clear()
            yield tag, -1
            continue
        yield tag, len(opened)


def _is_table(html: str) -> bool:
    """Whether ``html`` is a table that can be kept as HTML: it holds no tag but
    a table's, every tag it opens it closes, and no line of it could open a code
    block where a renderer reads it as Markdown."""
    depths = [depth for _, depth in _tags_open(html)]
    return (
        bool(_TABLE_START.match(html))
        and "<" not in _TABLE_TAG.sub("", html)
        and -1 not in depths
        and depths[-1:] == [0]
        and not any(_fence(line) for line in html.split("\n"))
    )


def _kept_table(table: str) -> str:
    # With raw HTML turned off a renderer reads a table's text as Markdown, and
    # a character reference for a bracket is no part of a link.
    return table.replace("[", "&#91;").replace("]", "&#93;")


def _table_ends(markdown: str) -> dict[int, int]:
    """Where each table of ``markdown`` whose tags balance starts, and where it
    ends."""
    ends: dict[int, int] = {}
    starts: list[int] = []  # Those of the tables still open.
    for tag, depth in _tags_open(markdown):
        if depth < 0:
            starts.clear()
        elif tag["name"].lower() == "table":
            if tag["closing"]:
                ends[starts.pop()] = tag.end()
            else:
                starts.append(tag.start())
    return ends


def _fence(line: str) -> re.Match[str] | None:
    """``line`` as the line that opens a code block, if it could be one."""
    found = _FENCE_LINE.fullmatch(line)
    if found is None or (found[2][0] == "`" and "`" in found[3]):
        return None
    return found


def _markdown_text(markdown: str) -> str:
    """Markdown from a recogniser that read a whole page.

    It is read line by line. A table that starts a line is kept as HTML, with a
    blank line before and after it, and a code block that is closed, at the
    start of a line or in a list item, is left as it is. The lines between them
    are escaped.
    """
    lines = markdown.split("\n")
    offsets = list(accumulate((len(line) + 1 for line in lines), initial=0))
    table_ends = _table_ends(markdown)
    written: list[str] = []
    run: list[str] = []  # Lines still to be escaped.
    text_until = 0  # A table that is not kept is text up to where it ends.
    item: int | None = None  # The content column of the list item being read.
    number = 0
    while number < len(lines):
        line = lines[number]
        start = offsets[number]
        end = table_ends.get(start)
        if end is not None and start >= text_until:
            table = _LINE_BREAK_BEFORE_BLANK.sub("", markdown[start:end])
            if _is_table(table):
                written += _escaped(run)
                run = []
                if written and written[-1].strip(" \t"):
                    written.append("")
                written.append(_kept_table(table))
                number = bisect_right(offsets, end - 1) - 1
                rest = lines[number][end - offsets[number] :].lstrip(" \t")
                if rest:
                    # What follows on the last line of the table is read next.
                    offsets[number] += len(lines[number]) - len(rest)
                    lines[number] = rest
                else:
                    number += 1
                if number < len(lines) and lines[number].strip(" \t"):
                    written.append("")
                item = None
                continue
            text_until = end
        after_blank = number == 0 or not lines[number - 1].strip(" \t")
        item = _item_column(line, item, after_blank=after_blank)
        closed_at = _closed_at(lines, number, item)
        if closed_at is None:
            run.append(line)
            number += 1
        else:
            written += _escaped(run)
            run = []
            written += lines[number : closed_at + 1]
            number = closed_at + 1
    written += _escaped(run)
    return "\n".join(written)


def _item_column(line: str, item: int | None, *, after_blank: bool) -> int | None:
    """The content column of the list item that holds ``line``, of the lists
    that start a line, given that of the line before; ``None`` if in doubt."""
    if not line.strip(" \t"):
        return item
    marker = _ITEM_MARKER.match(line)
    if marker and not _THEMATIC_BREAK.fullmatch(line):
        # A list numbered from another number than 1 starts only where there is
        # no paragraph for it to be part of.
        starts = marker[0].split()[0] in _INTERRUPTING
        return marker.end() if starts or after_blank or item is not None else None
    # A line that is not indented can go on with the item's paragraph, and is
    # taken to end the item: a block after it is then escaped.
    return item if item is not None and line.startswith(" " * item) else None


def _closed_at(lines: list[str], number: int, item: int | None) -> int | None:
    """The line that closes the code block that ``lines[number]`` opens, if it
    opens one that is to be kept.

    A block is kept if it starts a line, or is in a list item (``item`` is the
    content column), and a line closes it that a reader of the Markdown is sure
    to close it at.
    """
    opening = _fence(lines[number])
    if opening is None:
        return None
    before, fence = opening[1], opening[2]
    closes = rf"{fence[0]}{{{len(fence)},}}[ \t]*"
    if not before:
        closing = re.compile(f" {{0,3}}{closes}")
        return next(
            (
                later
                for later in range(number + 1, len(lines))
                if closing.fullmatch(lines[later])
            ),
            None,
        )
    indent = len(before)
    on_marker_line = indent == item and _ITEM_MARKER.match(before + fence) is not None
    if item is None or not (
        on_marker_line or (before == " " * indent and item <= indent <= item + 3)
    ):
        return None
    # The list item, and the block with it, ends at a line that is indented
    # less than the block. A line that could close the block at another
    # indentation than its own leaves in doubt where it ends.
    closing = re.compile(rf"[ \t]*{closes}")
    for later in range(number + 1, len(lines)):
        line = lines[later]
        if closing.fullmatch(line):
            return later if line.startswith(" " * indent + fence[0]) else None
        if line.strip(" \t") and not line.startswith(" " * indent):
            return None
    return None


def _escaped(run: list[str]) -> list[str]:
    """``run``, lines of a page outside its tables and code blocks, escaped. A
    line that could open a code block is escaped too: every code block that a
    reader finds outside a quote is then one that was kept."""
    if not run:
        return []
    text = "".join(_escape(piece) for piece in _BLANK_LINES.split("\n".join(run)))
    return [
        f"{found[1]}\\{line[len(found[1]) :]}" if (found := _fence(line)) else line
        for line in text.split("\n")
    ]


# What matters in LaTeX for finding math delimiters. An escaped character, `\\`
# among them, is matched so that what follows it is not read as a delimiter.
_LATEX_TOKEN = re.compile(
    r"(?P<delimiter>\$\$|\$|\\[\[\]()])|\\.|(?P<brace>[{}])", re.DOTALL
)

# Each closing delimiter's opening one.
_OPENED_BY = {"$": "$", "$$": "$$", r"\]": r"\[", r"\)": r"\("}
_OPENERS = frozenset(_OPENED_BY.values())


def without_math_delimiters(latex: str) -> str:
    """``latex`` without its math delimiters, surrounding space and blank lines.

    A pair of delimiters outside every group is removed, however the pairs nest
    or follow one another. Those inside braces are LaTeX's own, as in
    ``\\text{if $x > 0$}``, and a delimiter with no partner is printed text.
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
    kept: list[str] = []
    end = 0
    for start, stop in sorted(removed):
        kept.append(latex[end:start])
        end = stop
    kept.append(latex[end:])
    # A blank line would end the block the formula is shown in.
    return re.sub(r"\n\s*\n", "\n", "".join(kept).strip())
