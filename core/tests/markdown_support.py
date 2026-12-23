"""Reading Markdown back with a CommonMark parser, to see what a renderer would
make of it."""

import re
from collections.abc import Iterator
from html.parser import HTMLParser

from markdown_it import MarkdownIt
from markdown_it.token import Token


def _parser() -> MarkdownIt:
    parser = MarkdownIt("commonmark")
    # By default the parser refuses some destinations, `javascript:` among
    # them, and would report no link where CommonMark has one.
    parser.validateLink = lambda url: True
    return parser


# With and without the tables of GitHub's dialect.
PARSERS = (_parser(), _parser().enable("table"))

# A renderer with raw HTML turned off reads the inside of a table as Markdown.
_WITHOUT_HTML = tuple(_parser() for _ in PARSERS)
_WITHOUT_HTML[1].enable("table")
for _renderer in _WITHOUT_HTML:
    _renderer.disable(["html_block", "html_inline"])

_ALLOWED_TAG = re.compile(
    r"</?(?:table|caption|colgroup|col|thead|tbody|tfoot|tr|th|td)"
    r"(?: (?:colspan|rowspan)=\"[0-9]+\")*/?>",
    re.IGNORECASE,
)
_FAILED_COMMENT = re.compile(r"<!-- element [a-z0-9-]+ failed -->")


def tokens(found: list[Token]) -> Iterator[Token]:
    """``found`` and everything inside it."""
    for token in found:
        yield token
        yield from tokens(token.children or [])


def check_safe(markdown: str) -> None:
    """No link, no image and no HTML but table tags and failed-element comments,
    with raw HTML read and with it turned off."""
    for parser in (*PARSERS, *_WITHOUT_HTML):
        env: dict[str, object] = {}
        for token in tokens(parser.parse(markdown, env)):
            assert token.type not in ("link_open", "image"), markdown
            if token.type in ("html_block", "html_inline"):
                rest = _FAILED_COMMENT.sub("", _ALLOWED_TAG.sub("", token.content))
                assert "<" not in rest, markdown
        assert not env.get("references"), markdown


def comments(markdown: str) -> list[str]:
    """The HTML blocks that are failed-element comments."""
    return [
        token.content.strip()
        for token in PARSERS[0].parse(markdown)
        if token.type == "html_block"
        and _FAILED_COMMENT.fullmatch(token.content.strip())
    ]


class _Nesting(HTMLParser):
    """How many tables are open where each piece of text is."""

    def __init__(self) -> None:
        super().__init__()
        self.open_tables = 0
        self.text: list[tuple[str, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.open_tables += tag == "table"

    def handle_endtag(self, tag: str) -> None:
        self.open_tables -= tag == "table"

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.text.append((data.strip(), self.open_tables))


def rendered_text(markdown: str) -> list[tuple[str, int]]:
    """Each piece of text of the rendered page, in order, with the number of
    tables it is inside."""
    nesting = _Nesting()
    nesting.feed(PARSERS[0].render(markdown))
    nesting.close()
    return nesting.text
