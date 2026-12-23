"""Recognised text cannot add raw HTML or a link to the Markdown (C27).

The Markdown is read back with a CommonMark parser, with and without the tables
of GitHub's dialect, to see what a renderer would make of it.
"""

import itertools

import pytest

from markdown_support import PARSERS, check_safe, comments
from slm_ocr.pipeline.markdown import to_markdown
from slm_ocr.result import (
    Element,
    ElementError,
    ElementStatus,
    ElementType,
    TextFormat,
)


def element(
    element_type: ElementType,
    text: str,
    *,
    text_format: TextFormat | None = None,
    order: int = 0,
) -> Element:
    return Element(
        id=f"p1-{order + 1}",
        type=element_type,
        page=1,
        bounding_box=(0, 0, 1, 1),
        reading_order=order,
        status=ElementStatus.SUCCEEDED,
        text=text,
        text_format=text_format,
    )


def failed(order: int) -> Element:
    return Element(
        id=f"p1-{order + 1}",
        type=ElementType.PARAGRAPH,
        page=1,
        bounding_box=(0, 0, 1, 1),
        reading_order=order,
        status=ElementStatus.FAILED,
        error=ElementError(message="the engine did not answer"),
    )


# What the acceptance criterion names, and near relations.
ATTACKS = {
    "script": "<script>alert(1)</script>",
    "unclosed-comment": "Costs fell <!-- by half",
    "autolink": "<https://example.com>",
    "email-autolink": "<someone@example.com>",
    "link": "[click](javascript:alert(1))",
    "image": "![pixel](javascript:alert(1))",
    "reference-definition": "[click]\n\n[click]: javascript:alert(1)",
    "escaped-bracket": "\\[click\\](javascript:alert(1)) and \\\\[x](javascript:x)",
    "backslash-before-html": "\\<b> \\\\<i>",
    "backticks": "``` <b>\n[x](y)\n```` <i>",
    "unclosed-fence": "```\nnever closed",
    "unclosed-tilde-fence": "  ~~~~\nnever closed",
    "math-with-a-link": "$[x](javascript:alert(1))$",
    "math-with-a-definition": "$$\n\n[x]: javascript:alert(1)\n$$ [x]",
    "math-with-html": "\\(<img src=x>\\) and $<b>$",
    "math-that-ends-in-less-than": "$<$@example.com>",
    "display-math-with-a-fence": "$$x\n```\n$$",
}

TYPES = [
    (ElementType.TITLE, None),
    (ElementType.PARAGRAPH, None),
    (ElementType.LIST_ITEM, None),
    (ElementType.FIGURE, None),
    (ElementType.FORMULA, TextFormat.LATEX),
    (ElementType.CODE, None),
    (ElementType.TABLE, TextFormat.MARKDOWN),
    (ElementType.TABLE, TextFormat.HTML),
    (ElementType.OTHER, None),
    (ElementType.OTHER, TextFormat.MARKDOWN),
    (ElementType.OTHER, TextFormat.HTML),
    (ElementType.OTHER, TextFormat.LATEX),
]


@pytest.mark.parametrize("attack", ATTACKS.values(), ids=ATTACKS)
@pytest.mark.parametrize(
    ("element_type", "text_format"),
    TYPES,
    ids=[f"{kind}-{markup}" for kind, markup in TYPES],
)
def test_recognised_text_adds_no_html_and_no_link(
    element_type: ElementType, text_format: TextFormat | None, attack: str
) -> None:
    markdown = to_markdown(
        [element(element_type, attack, text_format=text_format), failed(1)]
    )

    check_safe(markdown)
    # Nothing before it swallows the sign of the gap.
    assert comments(markdown) == ["<!-- element p1-2 failed -->"]


def test_recognised_text_adds_nothing_across_elements() -> None:
    elements = [
        element(ElementType.PARAGRAPH, attack, order=order)
        for order, attack in enumerate(ATTACKS.values())
    ]
    elements.append(failed(len(elements)))

    markdown = to_markdown(elements)

    check_safe(markdown)
    assert comments(markdown) == [f"<!-- element {elements[-1].id} failed -->"]


# Pieces of the syntax that could open HTML, a link or a block that runs on.
PIECES = [
    "<", "<a>", "!--", "[", "]", "(", ")", "!", "\\", "`", "```", "~~~", "$",
    "$$", ":", "x", " ", "\n", "\n\n", "> ", "- ", "@b.com>", "/url",
]  # fmt: skip


@pytest.mark.parametrize(
    ("element_type", "text_format"),
    [
        (ElementType.PARAGRAPH, None),
        (ElementType.LIST_ITEM, None),
        (ElementType.FORMULA, TextFormat.LATEX),
        (ElementType.OTHER, TextFormat.MARKDOWN),
    ],
    ids=["paragraph", "list-item", "formula", "page-markdown"],
)
def test_no_three_pieces_of_syntax_get_through(
    element_type: ElementType, text_format: TextFormat | None
) -> None:
    for pieces in itertools.product(PIECES, repeat=3):
        markdown = to_markdown(
            [element(element_type, "".join(pieces), text_format=text_format)]
        )

        check_safe(markdown)


@pytest.mark.parametrize(
    ("element_type", "text_format"),
    [(ElementType.PARAGRAPH, None), (ElementType.OTHER, TextFormat.MARKDOWN)],
    ids=["paragraph", "page-markdown"],
)
def test_no_link_or_autolink_of_four_pieces_gets_through(
    element_type: ElementType, text_format: TextFormat | None
) -> None:
    pieces_of_links = ["<", "[", "]", "(", ")", "\\", "$", ":", "x", "@b.co>", "`"]
    for pieces in itertools.product(pieces_of_links, repeat=4):
        text = "".join(pieces)

        check_safe(to_markdown([element(element_type, text, text_format=text_format)]))


@pytest.mark.parametrize(
    "markdown",
    [
        "[x](javascript:alert(1))",
        "![x](javascript:alert(1))",
        "<https://example.com>",
        "[x]: javascript:alert(1)",
        "<script>alert(1)</script>",
        "a <!-- b -->",
    ],
)
def test_the_check_sees_what_it_is_there_to_catch(markdown: str) -> None:
    with pytest.raises(AssertionError):
        check_safe(markdown)


def test_inline_math_stays_one_math_span() -> None:
    markdown = to_markdown([element(ElementType.PARAGRAPH, "where $a<b$ holds")])

    assert markdown == "where $a< b$ holds\n"
    inline = [token for token in PARSERS[0].parse(markdown) if token.type == "inline"]
    (text,) = inline[0].children or []
    assert (text.type, text.content) == ("text", "where $a< b$ holds")


@pytest.mark.parametrize(
    ("text", "markdown"),
    [
        # Outside math, `<` and the brackets of link syntax are escaped.
        ("a < b", "a \\< b"),
        ("see [1](x)", "see \\[1\\](x)"),
        ("\\[not closed", "\\[not closed"),
        ("a \\\\[b", "a \\\\\\[b"),
        ("\\<tag>", "\\<tag>"),
        ("Costs $5 < $10", "Costs $5 \\< $10"),
        ("[x] and `y[0]`", "\\[x\\] and `y\\[0\\]`"),
        # Inside math, a space is added where it matters, and nowhere else.
        ("$a<b$", "$a< b$"),
        ("$a < b$", "$a < b$"),
        ("$$a<b$$", "$$a< b$$"),
        ("\\(a<b\\)", "\\(a< b\\)"),
        ("\\[a<b\\]", "\\[a< b\\]"),
        ("$f[x](y)$", "$f[x] (y)$"),
        ("$a[i][j]$: $x_{[0]}$", "$a[i] [j]$: $x_{[0]}$"),
        ("p $<$ 0.05", "p $\\lt$ 0.05"),
        ("$\\left< x$", "$\\left< x$"),
        # What stays as it was recognised.
        ("x**2 and __init__ > 0 & *a*", "x**2 and __init__ > 0 & *a*"),
        # A line that would open a code block that runs on.
        ("```\nnot code", "\\```\nnot code"),
        ("a\n   ~~~", "a\n   \\~~~"),
    ],
)
def test_how_plain_text_is_escaped(text: str, markdown: str) -> None:
    assert to_markdown([element(ElementType.PARAGRAPH, text)]) == markdown + "\n"


@pytest.mark.parametrize(
    ("latex", "markdown"),
    [
        ("a<b", "$$\na< b\n$$"),
        ("f[x](y)", "$$\nf[x] (y)\n$$"),
        # A blank line would end the block; LaTeX has none in math.
        ("a\n\n \nb", "$$\na\nb\n$$"),
        ("x\n``` y", "$$\nx\n{}``` y\n$$"),
    ],
)
def test_how_a_formula_is_escaped(latex: str, markdown: str) -> None:
    formula = element(ElementType.FORMULA, latex, text_format=TextFormat.LATEX)

    assert to_markdown([formula]) == markdown + "\n"


@pytest.mark.parametrize(
    ("code", "fence"),
    [("a", "```"), ("``", "```"), ("```", "````"), ("x ````` y\n```", "``````")],
)
def test_a_code_fence_is_longer_than_any_run_of_backticks(
    code: str, fence: str
) -> None:
    markdown = to_markdown([element(ElementType.CODE, code)])

    assert markdown == f"{fence}\n{code}\n{fence}\n"
    (token,) = PARSERS[0].parse(markdown)
    assert (token.type, token.content) == ("fence", code + "\n")


def test_code_is_kept_as_it_is() -> None:
    code = "if a < b:\n\n    print(x[0])  # <!-- [y](z)"

    markdown = to_markdown([element(ElementType.CODE, code)])

    assert markdown == f"```\n{code}\n```\n"
    check_safe(markdown)


def test_windows_line_endings_become_newlines() -> None:
    markdown = to_markdown([element(ElementType.PARAGRAPH, "a\r\nb\rc")])

    assert markdown == "a\nb\nc\n"


@pytest.mark.parametrize(
    "table",
    [
        "<table><tr><td rowspan='2'>a</td></tr></table>",
        "<TABLE>\n<thead><tr><th colspan=2>a</th></tr></thead>\n</TABLE>",
        "<table><caption>c</caption><colgroup><col></colgroup></table>",
    ],
)
def test_a_table_of_allowed_tags_is_html_as_it_is(table: str) -> None:
    markdown = to_markdown(
        [element(ElementType.TABLE, table, text_format=TextFormat.HTML)]
    )

    assert markdown == table + "\n"


def test_a_blank_line_in_a_table_is_left_out() -> None:
    table = "<table>\n\n<tr><td>[a](b)</td></tr>\n \n</table>"

    markdown = to_markdown(
        [element(ElementType.TABLE, table, text_format=TextFormat.HTML)]
    )

    assert markdown == "<table>\n<tr><td>[a](b)</td></tr>\n</table>\n"
    check_safe(markdown)


@pytest.mark.parametrize(
    "table",
    [
        "<table><tr><td><script>alert(1)</script></td></tr></table>",
        '<table onload="alert(1)"><tr><td>a</td></tr></table>',
        '<table><tr><td><a href="javascript:x">a</a></td></tr></table>',
        "<table><tr><td><!-- a</td></tr></table>",
        "| <table> |",
        "See [x](y) <table></table>",
    ],
)
def test_a_table_with_anything_else_is_shown_and_not_rendered(table: str) -> None:
    markdown = to_markdown(
        [element(ElementType.TABLE, table, text_format=TextFormat.HTML), failed(1)]
    )

    check_safe(markdown)
    assert "<t" not in markdown.replace("\\<t", "")
    assert comments(markdown) == ["<!-- element p1-2 failed -->"]


def test_a_pages_markdown_keeps_its_blocks_and_its_tables() -> None:
    page = (
        "# Delivery note\n\n"
        "<table><tr><td>Crates</td><td>3</td></tr></table>\n\n"
        "```\ncount = 3\n```\n\n"
        "See <b>[1](x)</b>."
    )

    markdown = to_markdown(
        [element(ElementType.OTHER, page, text_format=TextFormat.MARKDOWN)]
    )

    assert markdown == (
        "# Delivery note\n\n"
        "<table><tr><td>Crates</td><td>3</td></tr></table>\n\n"
        "```\ncount = 3\n```\n\n"
        "See \\<b>\\[1\\](x)\\</b>.\n"
    )


@pytest.mark.parametrize(
    ("page", "kept"),
    [
        ("```python\ncode\n```", "```python\ncode\n```"),
        ("```\ncode\n````  ", "```\ncode\n````"),
        ("- ```\ncode", "- ```\ncode"),
        # Left open: the fence is escaped.
        ("```python\ncode", "\\```python\ncode"),
        ("~~~~\ncode\n~~~", "\\~~~~\ncode\n\\~~~"),
        ("a\n  ```\ncode\n  ```", "a\n  \\```\ncode\n  \\```"),
        # Not a fence: a backtick in what follows it.
        ("``` `a` ```", "``` `a` ```"),
        # A table on its own is HTML, so what looks like a fence in the text
        # before it has to close before it.
        ("```\n\n<table></table>", "\\```\n\n<table></table>"),
    ],
)
def test_no_fence_of_a_page_is_left_open(page: str, kept: str) -> None:
    markdown = to_markdown(
        [
            element(ElementType.OTHER, page, text_format=TextFormat.MARKDOWN),
            failed(1),
        ]
    )

    assert markdown == f"{kept}\n\n<!-- element p1-2 failed -->\n"
    assert comments(markdown) == ["<!-- element p1-2 failed -->"]


@pytest.mark.parametrize(
    "page",
    [
        # A code block that a line of a table would end, leaving the rest of the
        # table to be read as Markdown.
        "```\n\n<table>\n```\n[x](javascript:alert(1))\n</table>",
        "~~~\n\n<table>\n~~~\n<td>\n[x](javascript:alert(1))\n\n~~~",
        # Tags that do not start an HTML block.
        "<table\x0b>[x](javascript:alert(1))</table>",
        "<table\x0bcolspan=1>[x](javascript:alert(1))</table>",
    ],
)
def test_a_table_cannot_be_used_to_get_a_link_through(page: str) -> None:
    markdown = to_markdown(
        [element(ElementType.OTHER, page, text_format=TextFormat.MARKDOWN)]
    )

    check_safe(markdown)
