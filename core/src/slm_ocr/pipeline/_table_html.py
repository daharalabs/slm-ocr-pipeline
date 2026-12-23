"""Table HTML reduced to an allow-list: the part of C28 that keeps a
recogniser's table from carrying anything but a table.

What comes out is built here from the tags of the allow-list and escaped text,
so nothing of the answer reaches it unchecked. It starts with ``<table>`` and
has no blank line, so a Markdown reader takes all of it as one block of HTML.
"""

import re
from html import escape
from html.parser import HTMLParser

_TABLE_TAGS = frozenset(
    {"table", "caption", "colgroup", "col", "thead", "tbody", "tfoot", "tr", "th", "td"}
)
_SPANS = ("colspan", "rowspan")
# Elements whose content is code, not text. Of any other dropped tag, the text
# inside stays.
_DROPPED_WITH_CONTENT = frozenset({"script", "style"})
# Dropped tags that part one word from the next. The first two have no end tag.
_VOID_SEPARATORS = frozenset({"br", "hr"})
_SEPARATORS = _VOID_SEPARATORS | frozenset(
    {"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6"}
)

# A `<` that does not open a tag, a closed comment or a declaration. It is
# printed text, as in `p<n`, which the parser would otherwise read as a tag. The
# search for a comment's end stops at the next comment, so it stays linear.
_LONE_LESS_THAN = re.compile(
    r"""<(?!
        /?[A-Za-z][A-Za-z0-9:-]* (?:\s(?:"[^"]*"|'[^']*'|[^<>"'])*)? /?>
        | !--(?=(?:(?!<!--).)*?-->)
        | !DOCTYPE\b
        | !\[
        | \?
    )""",
    re.I | re.S | re.X,
)


class _Table(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.written: list[str] = []
        self._open: list[str] = []
        self._dropping = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _DROPPED_WITH_CONTENT:
            # The parser reads no tag inside one, up to its end tag.
            self._dropping = True
            return
        if tag in _SEPARATORS:
            self.written.append(" ")
        if tag not in _TABLE_TAGS:
            return
        spans = ""
        if tag in ("th", "td"):
            given = dict(attrs)
            spans = "".join(
                f' {name}="{value}"'
                for name in _SPANS
                if (value := given.get(name)) and re.fullmatch("[0-9]{1,4}", value)
            )
        self.written.append(f"<{tag}{spans}>")
        if tag != "col":  # It has no end tag.
            self._open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in _DROPPED_WITH_CONTENT:
            self._dropping = False
            return
        if tag in _SEPARATORS - _VOID_SEPARATORS:
            self.written.append(" ")
        if tag in self._open:
            while (inner := self._open.pop()) != tag:
                self.written.append(f"</{inner}>")
            self.written.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if not self._dropping:
            self.written.append(escape(data, quote=False))

    def close(self) -> None:
        super().close()
        self.written += (f"</{tag}>" for tag in reversed(self._open))


def reduce_table_html(html: str) -> str:
    """``html`` as a table of nothing but the allow-listed tags, the ``colspan``
    and ``rowspan`` of a cell, and text. Empty if it holds neither."""
    parser = _Table()
    parser.feed(_LONE_LESS_THAN.sub("&lt;", html))
    parser.close()
    # A character reference can have made a carriage return.
    written = "".join(parser.written).replace("\r", "\n")
    written = re.sub(r"\n\s*\n", "\n", written).strip()
    if not written:
        return ""
    before, opening, rest = written.partition("<table>")
    if opening:
        # Text ahead of the table would be read as Markdown: it is the caption.
        caption = f"<caption>{before.strip()}</caption>" if before.strip() else ""
        return f"{opening}{caption}{rest}"
    if "<" not in written:
        written = f"<tr><td>{written}</td></tr>"
    return f"<table>{written}</table>"
