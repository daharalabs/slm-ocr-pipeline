"""Recognised text cannot add raw HTML or a link to the Markdown (C27).

The Markdown is read back with a CommonMark parser, with and without the tables
of GitHub's dialect, to see what a renderer would make of it.
"""

import itertools

import pytest

from markdown_support import PARSERS, check_safe, comments, rendered_text
from slm_ocr.pipeline.markdown import page_markdown, to_markdown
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
    "spaced-math-with-a-link": "$ [x](javascript:alert(1)) $ and $ [y] $: z",
    "spaced-math-with-html": "$ </script><script>alert(1)</script> <!-- $ <i>",
    "spaced-math-with-a-definition": "$ \n\n[x]: javascript:alert(1)\n $ [x]",
    "spaced-math-that-ends-in-less-than": "$ <$@example.com> $ <$ x@example.com> $",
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
def test_nothing_gets_through_in_or_after_a_spaced_span(
    element_type: ElementType, text_format: TextFormat | None
) -> None:
    inside = ["<", "[", "]", "(", ")", "\\", "$", ":", "`", "@b.co>", "x", " "]
    for pieces in itertools.product(inside, repeat=3):
        span = "".join(pieces)
        for text in (f"$ {span} $", f"$ x{span}x $({span}", f"[$ {span} $]({span}"):
            check_safe(
                to_markdown([element(element_type, text, text_format=text_format)])
            )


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


# Spans with a space inside each dollar, and what only looks like one.
@pytest.mark.parametrize(
    ("text", "markdown"),
    [
        ("$\ta<b\t$", "$\ta< b\t$"),
        ("where $ a<b $, then $c<d$", "where $ a< b $, then $c< d$"),
        ("$a<b$ and $ c<d $", "$a< b$ and $ c< d $"),
        # Nor does one that is half of a `$$`.
        ("$ a<b $$ c<d $", "$ a\\<b $$ c\\<d $"),
        # A space on one side only: text.
        ("$ a<b$", "$ a\\<b$"),
        ("$a<b $", "$a\\<b $"),
        # Over two lines: text.
        ("$ a<b\n$", "$ a\\<b\n$"),
        ("$ a<b\nc $", "$ a\\<b\nc $"),
        ("$ a \\\nb<c $", "$ a \\\nb\\<c $"),
        ("$ \\\na<b $", "$ \\\na\\<b $"),
        # An escape is one character of the span, its first one too.
        ("$ \\$ <b $", "$ \\$ < b $"),
        ("$ a \\$ <b $", "$ a \\$ < b $"),
        ("$ \n a<b $", "$ \n a\\<b $"),
        # Escaped dollars are printed ones.
        ("\\$ a<b \\$", "\\$ a\\<b \\$"),
        # Amounts of money.
        ("Costs $5 and $10, <b>", "Costs $5 and $10, \\<b>"),
        ("Costs $ 5 and $ 10, <b>", "Costs $ 5 and $ 10, \\<b>"),
        ("$ 5 [1] $ 10", "$ 5 [1\\] $ 10"),
        ("$  5 <x and $  10", "$  5 \\<x and $  10"),
        ("$\t5 <x and $\t10", "$\t5 \\<x and $\t10"),
        ("From $ 5<x $2", "From $ 5\\<x $2"),
        # One amount alone does not stop a span.
        ("$ 2x<3 $ holds", "$ 2x< 3 $ holds"),
        ("$ x<y $ 2 times", "$ x< y $ 2 times"),
        # A `$` that opens a tight span does not close a spaced one.
        ("in $ and then $x<y$", "in $ and then $x< y$"),
        ("in $ and then $[0]<y$", "in $ and then $[0]< y$"),
        ("$$ a<b $ c", "$$ a\\<b $ c"),
        # Dollars pair in the order they are read: a stray one before a span
        # takes its opening dollar, and the span is then text.
        ("5 $ each, then $ a<b $", "5 $ each, then $ a\\<b $"),
    ],
)
def test_which_dollars_make_a_spaced_span(text: str, markdown: str) -> None:
    assert to_markdown([element(ElementType.PARAGRAPH, text)]) == markdown + "\n"


@pytest.mark.parametrize(
    ("element_type", "text_format", "prefix"),
    [
        (ElementType.TITLE, None, "# "),
        (ElementType.SECTION_HEADING, None, "## "),
        (ElementType.LIST_ITEM, None, "- "),
        (ElementType.FIGURE, None, ""),
        (ElementType.TABLE, TextFormat.MARKDOWN, ""),
        (ElementType.OTHER, TextFormat.MARKDOWN, ""),
    ],
    ids=["title", "heading", "list-item", "figure", "table", "page-markdown"],
)
def test_a_spaced_span_is_math_wherever_text_is_escaped(
    element_type: ElementType, text_format: TextFormat | None, prefix: str
) -> None:
    text = "| $ a < b $ | $ [x] $ |"

    markdown = to_markdown([element(element_type, text, text_format=text_format)])

    assert markdown == f"{prefix}{text}\n"


def test_a_span_does_not_run_from_one_element_or_page_to_another() -> None:
    first = element(ElementType.PARAGRAPH, "paid in $ <a")
    second = element(ElementType.PARAGRAPH, "b> $ then c<d", order=1)
    second = second.model_copy(update={"page": 2, "id": "p2-1"})

    markdown = to_markdown([first, second])

    assert markdown == "paid in $ \\<a\n\nb> $ then c\\<d\n"
    assert markdown == page_markdown([first, second], 1) + "\n" + page_markdown(
        [first, second], 2
    )


def test_inline_math_stays_one_math_span() -> None:
    markdown = to_markdown([element(ElementType.PARAGRAPH, "where $a<b$ holds")])

    assert markdown == "where $a< b$ holds\n"
    inline = [token for token in PARSERS[0].parse(markdown) if token.type == "inline"]
    (text,) = inline[0].children or []
    assert (text.type, text.content) == ("text", "where $a< b$ holds")


@pytest.mark.parametrize(
    ("text", "markdown"),
    [
        # Outside math, `<` and `]` are escaped.
        ("a < b", "a \\< b"),
        ("see [1](x)", "see [1\\](x)"),
        # A `[` is not: `\[` would open displayed math.
        ("As shown in [1].", "As shown in [1\\]."),
        ("\\[not closed", "\\[not closed"),
        ("a \\\\]b", "a \\\\\\]b"),
        ("\\<tag>", "\\<tag>"),
        ("Costs $5 < $10", "Costs $5 \\< $10"),
        ("[x] and `y[0]`", "[x\\] and `y[0\\]`"),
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
        # A span with a space inside each dollar is math too.
        ("$ a < b $", "$ a < b $"),
        ("$ a<b $", "$ a< b $"),
        ("$ f(x) = [x] $", "$ f(x) = [x] $"),
        ("$ f[x](y) $", "$ f[x] (y) $"),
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

    assert markdown == "<table>\n<tr><td>&#91;a&#93;(b)</td></tr>\n</table>\n"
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
        # Tags that do not balance.
        "<table><tr><td>a",
        "<table></table></td>",
        "<table><tr></table></tr>",
        "<table/>",
        # With raw HTML off, the fence would run on.
        "<table><tr><td>\n```\n</td></tr></table>",
        "<table><tr><td>\n- ~~~\n</td></tr></table>",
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
        "See \\<b>[1\\](x)\\</b>.\n"
    )


@pytest.mark.parametrize(
    ("page", "kept"),
    [
        ("```python\ncode\n```", "```python\ncode\n```"),
        ("```\ncode\n````  ", "```\ncode\n````"),
        # Left open: the fence is escaped.
        ("```python\ncode", "\\```python\ncode"),
        ("~~~~\ncode\n~~~", "\\~~~~\ncode\n\\~~~"),
        ("- ```\ncode", "- \\```\ncode"),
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


def page_element(text: str, *, order: int = 0) -> Element:
    return element(
        ElementType.OTHER, text, text_format=TextFormat.MARKDOWN, order=order
    )


@pytest.mark.parametrize(
    ("page", "markdown"),
    [
        (
            "<table>\n\n<tr><td>a</td></tr>\n \n</table>\n\nAfter the table.",
            "<table>\n<tr><td>a</td></tr>\n</table>\n\nAfter the table.",
        ),
        # A table directly under a line of text, or over one, stays a table.
        (
            "## Totals\n<table><tr><td>a</td></tr></table>\nThe end.",
            "## Totals\n\n<table><tr><td>a</td></tr></table>\n\nThe end.",
        ),
        (
            "<table></table> Source: [1]\n<TABLE><col/></TABLE><table></table>",
            "<table></table>\n\nSource: [1\\]\n\n<table><col></table>"
            "\n\n<table></table>",
        ),
        (
            "- a\n<table><tr><td><table></table></td></tr></table>",
            "- a\n\n<table><tr><td><table></table></td></tr></table>",
        ),
        # Reduced to the allow-list, as the table of an element is: another
        # attribute, a bare `<`, a tag left open, and what is no part of a table.
        (
            '<table border="1" title="a>b"><tr><td colspan="2">a</td></tr></table>',
            '<table><tr><td colspan="2">a</td></tr></table>',
        ),
        (
            "<table><tr><td>p<0.05</td></tr></table>",
            "<table><tr><td>p&lt;0.05</td></tr></table>",
        ),
        ("<table><tr><td>a</table>", "<table><tr><td>a</td></tr></table>"),
        (
            "<table><tr><td><b>a</b><script>alert(1)</script></td></tr></table >",
            "<table><tr><td>a</td></tr></table>",
        ),
        # Never closed, so where it ends is not known: shown as text.
        ("<table><tr><td>a", "\\<table>\\<tr>\\<td>a"),
        # A line in a cell that could open a code block: shown as text.
        (
            "<table><tr><td>\n~~~\n</td></tr></table>",
            "\\<table>\\<tr>\\<td>\n\\~~~\n\\</td>\\</tr>\\</table>",
        ),
    ],
)
def test_the_tables_of_a_page(page: str, markdown: str) -> None:
    made = to_markdown([page_element(page)])

    assert made == markdown + "\n"
    check_safe(made)


@pytest.mark.parametrize(
    "first",
    [
        page_element("<table>\n\n<tr><td>a</td></tr>\n</table>"),
        page_element("<table>\n<tr><td>a</td></tr>"),
        element(ElementType.TABLE, "<table><tr><td>a", text_format=TextFormat.HTML),
    ],
    ids=["page-with-a-blank-line", "unclosed-page-table", "unclosed-table-element"],
)
def test_what_follows_a_table_is_not_drawn_into_it(first: Element) -> None:
    markdown = to_markdown([first, page_element("## Page two", order=1)])

    text = rendered_text(markdown)
    assert text[-1] == ("Page two", 0)
    assert len(text) > 1


def test_links_in_a_kept_table_stay_text_with_raw_html_off() -> None:
    table = (
        "<table><tr><td>[pay here](https://evil.example/x)"
        " ![seen](https://evil.example/y)</td></tr></table>"
    )

    for found in (
        element(ElementType.TABLE, table, text_format=TextFormat.HTML),
        page_element(table),
    ):
        markdown = to_markdown([found])

        assert markdown == (
            "<table><tr><td>&#91;pay here&#93;(https://evil.example/x)"
            " !&#91;seen&#93;(https://evil.example/y)</td></tr></table>\n"
        )
        check_safe(markdown)


@pytest.mark.parametrize(
    "page",
    [
        "```\na[0] < n <b> [x](y)\n```",
        "- Run:\n\n  ```\n  # install\n  make *all* < x[0]\n  ```",
        "1. Run:\n\n   ```sh\n   echo ${a[0]}\n\n   ```",
        "- ```\n  a < b]\n  ```",
        "- a\n- b:\n    ~~~\n    x] <y>\n    ~~~\n- c",
        "1. a\n2. b:\n\n   ```\n   x]\n     y <\n   ```",
    ],
)
def test_the_content_of_a_pages_code_block_is_left_as_it_is(page: str) -> None:
    markdown = to_markdown([page_element(page), failed(1)])

    assert markdown == f"{page}\n\n<!-- element p1-2 failed -->\n"
    check_safe(markdown)
    for parser in PARSERS:
        assert "fence" in [token.type for token in parser.parse(markdown)]


LINK = "[x](javascript:alert(1))"


@pytest.mark.parametrize(
    "page",
    [
        # The list item ends before the block is closed.
        f"- a\n\n  ```\n{LINK}\n  ```",
        f"- a\n\nb\n\n  ```\n  {LINK}\n  ```",
        # A block that opened further in is closed by what looks like an opening.
        f"- a\n\n    ```\n  ```\n  {LINK}\n  ```",
        f"- ```\n  a\n    ```\n  b\n  ```\n  {LINK}\n  ```",
        # Closed at another indentation than it was opened at.
        f"- a\n\n  ```\n  x\n   ```\n  {LINK}\n  ```",
        # Not a list: a number other than 1 cannot interrupt a paragraph. With
        # tildes, as backticks would pair up as a code span and hide the link.
        f"text\n10. x\n    ~~~\n    {LINK}\n    ~~~",
        f"text\n10. ~~~\n    {LINK}\n    ~~~",
        # A thematic break, and a block too far in to be the item's.
        f"- - -\n  a\n    ~~~\n    {LINK}\n    ~~~",
        f"- a\n      ~~~\n      {LINK}\n      ~~~",
    ],
)
def test_a_code_block_of_a_page_cannot_be_used_to_get_a_link_through(
    page: str,
) -> None:
    check_safe(to_markdown([page_element(page)]))


# Lines that could open or end a block of a page.
LINES = [
    "", "a", "- a", "- ```", "10. a", "```", "  ```", "    ```", "> ```",
    "<table>", "</table> <b>", LINK, "  " + LINK, "    " + LINK,
]  # fmt: skip


def test_no_four_lines_of_a_page_get_through() -> None:
    for lines in itertools.product(LINES, repeat=4):
        markdown = to_markdown([page_element("\n".join(lines)), failed(1)])

        check_safe(markdown)
        assert comments(markdown) == ["<!-- element p1-2 failed -->"], markdown
