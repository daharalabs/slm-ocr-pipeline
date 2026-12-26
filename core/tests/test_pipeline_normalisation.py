"""Normalising a recogniser's answer by element type: C28.

Each table lists what a recogniser can answer and what the element gets,
with the cases that must come through unchanged.
"""

import time

import pytest

from slm_ocr.pipeline.normalisation import normalise
from slm_ocr.pipeline.recognition import RecognitionKind
from slm_ocr.result import ElementType, TextFormat


def normalised(
    answer: str,
    element_type: ElementType,
    kind: RecognitionKind = RecognitionKind.TEXT,
    table_format: TextFormat = TextFormat.HTML,
) -> tuple[str, TextFormat | None]:
    return normalise(
        answer, element_type=element_type, kind=kind, table_format=table_format
    )


def text_of(answer: str, element_type: ElementType) -> str:
    """What a region read as text becomes in an element without a format."""
    text, text_format = normalised(answer, element_type)
    assert text_format is None
    return text


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("```\nTotal due\n```", "Total due"),
        ("```text\nTotal due\n```", "Total due"),
        ("~~~\nTotal due\n~~~", "Total due"),
        ("````markdown\nTotal due\n````", "Total due"),
        ("\n  ```\nTotal due\n```  \n", "Total due"),
        ("```\r\nTotal\r\ndue\r\n```", "Total\ndue"),
        # A longer run inside does not close a shorter fence's opposite.
        ("````\n```\nx\n```\n````", "```\nx\n```"),
        ("  Total due \n", "Total due"),
        # Not one fence around the whole answer.
        ("```\na\n```\nb\n```\nc\n```", "```\na\n```\nb\n```\nc\n```"),
        ("Run:\n```\nmake\n```", "Run:\n```\nmake\n```"),
        ("```\nnever closed", "```\nnever closed"),
        ("~~~\nx\n```", "~~~\nx\n```"),
        ("```a`b\nx\n```", "```a`b\nx\n```"),
        ("```", "```"),
        ("", ""),
    ],
)
def test_a_code_fence_around_the_whole_answer_is_removed(
    answer: str, expected: str
) -> None:
    assert text_of(answer, ElementType.PARAGRAPH) == expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("```python\ndef f():\n    pass\n```", "def f():\n    pass"),
        # Indentation is the content of code, the first line's too.
        ("```\n    x = 1\n    y = 2\n```\n", "    x = 1\n    y = 2"),
        ("\n\n    indented\nnot\n", "    indented\nnot"),
        ("# comment\n- item\n*ptr\n__init__", "# comment\n- item\n*ptr\n__init__"),
        ("**bold** *x* _y_", "**bold** *x* _y_"),
        ("*ptr*", "*ptr*"),
        ("__init__", "__init__"),
        ("$$x$$", "$$x$$"),
    ],
)
def test_code_keeps_everything_but_a_fence_around_the_whole(
    answer: str, expected: str
) -> None:
    assert text_of(answer, ElementType.CODE) == expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("E = mc^2", "E = mc^2"),
        # Each kind of delimiter.
        ("$$E = mc^2$$", "E = mc^2"),
        ("$E = mc^2$", "E = mc^2"),
        (r"\[E = mc^2\]", "E = mc^2"),
        (r"\(E = mc^2\)", "E = mc^2"),
        ("$$\nE = mc^2\n$$", "E = mc^2"),
        ("```latex\n$$\nE = mc^2\n$$\n```", "E = mc^2"),
        # One wrapping inside another (P4).
        ("$$ $x$ $$", "x"),
        ("$$\n$$\nx\n$$\n$$", "x"),
        (r"\[ $$x$$ \]", "x"),
        (r"$$ \(x\) $$", "x"),
        # Delimited parts side by side: none keeps its delimiters.
        ("$$a = 1$$\n$$b = 2$$", "a = 1\nb = 2"),
        ("$$a = 1$$\n\n$$b = 2$$", "a = 1\nb = 2"),
        ("$a$ + $b$", "a + b"),
        ("$$x$$ (1)", "x (1)"),
        # Inside a group, such as `\text{}`, math delimiters are LaTeX's own.
        (r"$$x \text{ if $y > 0$}$$", r"x \text{ if $y > 0$}"),
        (r"\text{where \(n\) is even}", r"\text{where \(n\) is even}"),
        (r"$\{x : \text{$x$ odd}\}$", r"\{x : \text{$x$ odd}\}"),
        # What only looks like a delimiter.
        (r"\$5 + x", r"\$5 + x"),
        (r"$$\$5$$", r"\$5"),
        (r"a \\[2pt] b", r"a \\[2pt] b"),
        (r"\left[ x \right]", r"\left[ x \right]"),
        # A delimiter with no partner is taken as printed.
        ("price in $", "price in $"),
        (r"x \] y", r"x \] y"),
        ("$$x", "$$x"),
        ("a } $b$", "a } b"),
        # One inside a pair does not keep the pair.
        ("$$ x $ $$", "x $"),
        (r"\[ cost in $ \]", "cost in $"),
        # Braces that do not balance, which a recogniser can well write, hide
        # what follows them. The pair around the whole answer goes all the same.
        (r"$$ \left{ a $$", r"\left{ a"),
        ("$$ x % {\n$$", "x % {"),
        (r"\[ { \]", "{"),
        (r"\( { \)", "{"),
        ("$ { $", "{"),
        (r"\[ $$ { $$ \]", "{"),
        # Not a pair around the whole answer, so it stays as printed.
        ("$$ { x", "$$ { x"),
        ("{ $$x$$", "{ $$x$$"),
        ("$$ { x $", "$$ { x $"),
        (r"$$ { x \$$", r"$$ { x \$$"),
        ("x $$ { $$", "x $$ { $$"),
        ("$$ { $$ (1)", "$$ { $$ (1)"),
        ("$$", "$$"),
    ],
)
def test_a_formula_loses_its_math_delimiters(answer: str, expected: str) -> None:
    assert normalised(answer, ElementType.FORMULA, RecognitionKind.FORMULA) == (
        expected,
        TextFormat.LATEX,
    )


def test_many_delimiters_around_an_unbalanced_brace_take_no_quadratic_time() -> None:
    pairs = 100_000
    answer = r"\[ " * pairs + "{" + r" \]" * pairs
    started = time.perf_counter()

    assert normalised(answer, ElementType.FORMULA, RecognitionKind.FORMULA) == (
        "{",
        TextFormat.LATEX,
    )
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(
    "answer", ["Let $x_i$ be a value.", "$$x$$", r"See \(a\) and \[b\]."]
)
def test_math_in_plain_text_is_kept_verbatim(answer: str) -> None:
    assert text_of(answer, ElementType.PARAGRAPH) == answer


@pytest.mark.parametrize(
    "element_type", [ElementType.TITLE, ElementType.SECTION_HEADING]
)
@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("# Methods", "Methods"),
        ("## Methods", "Methods"),
        ("###### Methods", "Methods"),
        ("  ##  Methods", "Methods"),
        ("## **Methods**", "Methods"),
        ("# $L_2$ norms", "$L_2$ norms"),
        # Not a marker.
        ("3. Methods", "3. Methods"),
        ("#1 Results", "#1 Results"),
        ("C# for beginners", "C# for beginners"),
        ("Issue # 4", "Issue # 4"),
        ("####### Seven", "####### Seven"),
        ("- 5 degrees", "- 5 degrees"),
    ],
)
def test_a_heading_loses_its_heading_marker(
    element_type: ElementType, answer: str, expected: str
) -> None:
    assert text_of(answer, element_type) == expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("- Apples", "Apples"),
        ("* Apples", "Apples"),
        ("+ Apples", "Apples"),
        ("  -  Apples", "Apples"),
        ("- **Apples**", "Apples"),
        # Not a bullet.
        ("1. Smith, J.", "1. Smith, J."),
        ("-5 degrees", "-5 degrees"),
        ("*ptr is set", "*ptr is set"),
        ("Apples - and pears", "Apples - and pears"),
        ("# 4 on the list", "# 4 on the list"),
    ],
)
def test_a_list_item_loses_its_bullet(answer: str, expected: str) -> None:
    assert text_of(answer, ElementType.LIST_ITEM) == expected


@pytest.mark.parametrize(
    "answer",
    [
        "- a paragraph that starts with a dash",
        "* a paragraph that starts with an asterisk",
        "# 4 of the series",
        "3. Methods",
    ],
)
def test_other_types_keep_what_only_headings_and_lists_lose(answer: str) -> None:
    assert text_of(answer, ElementType.PARAGRAPH) == answer


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        # `**` pairs, wherever they are.
        ("**Total**", "Total"),
        ("The **total** is **due**.", "The total is due."),
        ("**Total:** 42", "Total: 42"),
        ('(**bold**), and "**this**"', '(bold), and "this"'),
        ("**two\nlines**", "two\nlines"),
        ("***both***", "both"),
        ("结果**重要**。", "结果重要。"),
        ("**$5 to $10**", "$5 to $10"),
        ("**the value $x$**", "the value $x$"),
        # One pair of `*` or `_` around the whole text.
        ("*Total*", "Total"),
        ("_Total_", "Total"),
        ("*see page 3*", "see page 3"),
        ("_$x_i$_", "$x_i$"),
        # A `**` that closed a pair opens no other.
        ("**Note.**, see**", "Note., see**"),
        # Printed text.
        ("(***)", "(***)"),
        ("x**2 + y**2", "x**2 + y**2"),
        ("2**10 and 3**5", "2**10 and 3**5"),
        ("(a+b)**2 + (c)**2", "(a+b)**2 + (c)**2"),
        ("pass **kwargs on", "pass **kwargs on"),
        ("**kwargs and **args", "**kwargs and **args"),
        ("f(**a) or f(**b)", "f(**a) or f(**b)"),
        ("src/**/*.py and lib/**", "src/**/*.py and lib/**"),
        ("a ** b ** c", "a ** b ** c"),
        ("**one\n\ntwo**", "**one\n\ntwo**"),
        ("__init__", "__init__"),
        ("*args", "*args"),
        ("*Corresponding author", "*Corresponding author"),
        ("* p < 0.05, ** p < 0.01", "* p < 0.05, ** p < 0.01"),
        ("*p<0.05 and *q<0.01", "*p<0.05 and *q<0.01"),
        ("*a* and *b*", "*a* and *b*"),
        ("_see table_a_", "_see table_a_"),
        ("a * b", "a * b"),
        ("* spaced *", "* spaced *"),
        ("**", "**"),
        # Markers inside math spans.
        ("$a_i * b$", "$a_i * b$"),
        ("$x_i$", "$x_i$"),
        (r"\(a**b**\)", r"\(a**b**\)"),
        (r"\[**x**\]", r"\[**x**\]"),
        ("$$**x**$$", "$$**x**$$"),
        ("**a** where $**b**$ holds", "a where $**b**$ holds"),
        (r"\$**a**\$", r"\$a\$"),
        # A span with a space inside each dollar is math too.
        ("$ x^{**} $ and $ y^{**} $", "$ x^{**} $ and $ y^{**} $"),
        ("$ x^{**} + y^{**} $", "$ x^{**} + y^{**} $"),
        ("$ a^{**} $ is **significant**", "$ a^{**} $ is significant"),
        ("$x^{**}$ and $y^{**}$", "$x^{**}$ and $y^{**}$"),
        # So is what prose between two amounts reads as, which keeps its marks.
        ("Paid $ 5 and **net** $ (3)", "Paid $ 5 and **net** $ (3)"),
    ],
)
def test_emphasis_is_removed_and_printed_characters_are_kept(
    answer: str, expected: str
) -> None:
    assert text_of(answer, ElementType.PARAGRAPH) == expected


def test_a_footnote_keeps_its_leading_asterisk() -> None:
    answer = "* Equal contribution."

    assert text_of(answer, ElementType.FOOTNOTE) == answer


@pytest.mark.parametrize(
    "element_type",
    sorted(
        set(ElementType) - {ElementType.TABLE, ElementType.FORMULA, ElementType.CODE}
    ),
)
def test_every_type_without_a_format_loses_emphasis(element_type: ElementType) -> None:
    assert text_of("The **total**", element_type) == "The total"


def test_a_whole_page_keeps_its_markdown() -> None:
    page = "# Title\n\n- **one**\n\n$$x$$"

    assert normalised(
        f"```markdown\n{page}\n```", ElementType.OTHER, RecognitionKind.PAGE
    ) == (page, TextFormat.MARKDOWN)


HTML_TABLE = "<table><tr><td>1</td></tr></table>"
MARKDOWN_TABLE = "| a | b |\n|---|---|\n| 1 | 2 |"


@pytest.mark.parametrize(
    ("answer", "expected_format", "expected"),
    [
        (HTML_TABLE, TextFormat.HTML, HTML_TABLE),
        (f"```html\n{HTML_TABLE}\n```", TextFormat.HTML, HTML_TABLE),
        (
            "<TABLE><TR><TD>1</TD></TR></TABLE>",
            TextFormat.HTML,
            HTML_TABLE,
        ),
        (MARKDOWN_TABLE, TextFormat.MARKDOWN, MARKDOWN_TABLE),
        (f"```markdown\n{MARKDOWN_TABLE}\n```", TextFormat.MARKDOWN, MARKDOWN_TABLE),
        ("a | b\n:--|--:\n1 | 2", TextFormat.MARKDOWN, "a | b\n:--|--:\n1 | 2"),
        ("| a |\n|---|", TextFormat.MARKDOWN, "| a |\n|---|"),
        # A cell of a Markdown table can talk about HTML.
        (
            "| tag |\n|---|\n| <tr> |",
            TextFormat.MARKDOWN,
            "| tag |\n|---|\n| <tr> |",
        ),
    ],
)
@pytest.mark.parametrize("asked_for", [TextFormat.HTML, TextFormat.MARKDOWN])
def test_a_table_is_in_the_format_that_came_back(
    asked_for: TextFormat, answer: str, expected_format: TextFormat, expected: str
) -> None:
    assert normalised(
        answer, ElementType.TABLE, RecognitionKind.TABLE, table_format=asked_for
    ) == (expected, expected_format)


@pytest.mark.parametrize(
    "answer",
    [
        "Revenue 5, costs 3",
        "a | b",
        # A line of dashes under text is no delimiter row without a `|`.
        "a | b\n---",
    ],
)
def test_a_table_in_no_recognisable_format_is_in_the_one_asked_for(
    answer: str,
) -> None:
    assert normalised(
        answer,
        ElementType.TABLE,
        RecognitionKind.TABLE,
        table_format=TextFormat.MARKDOWN,
    ) == (answer, TextFormat.MARKDOWN)

    text, text_format = normalised(
        answer, ElementType.TABLE, RecognitionKind.TABLE, table_format=TextFormat.HTML
    )

    assert text_format is TextFormat.HTML
    assert text == f"<table><tr><td>{answer}</td></tr></table>"


def table(answer: str) -> str:
    text, text_format = normalised(answer, ElementType.TABLE, RecognitionKind.TABLE)
    assert text_format is TextFormat.HTML
    return text


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        # A script element goes with its content.
        (
            "<table><script>alert(1)</script><tr><td>1</td></tr></table>",
            HTML_TABLE,
        ),
        (
            "<table><tr><td>1<style>td{}</style></td></tr></table>",
            HTML_TABLE,
        ),
        ("<table><tr><td>1<script/></td></tr></table>", HTML_TABLE),
        # Another element loses its tags and keeps its text.
        (
            "<table><tr><td><svg><text>1</text></svg></td></tr></table>",
            HTML_TABLE,
        ),
        ("<table><template><tr><td>1</td></tr></table>", HTML_TABLE),
        ("<table><tr><td>1</td></tr></table><script>alert(1)", HTML_TABLE),
        # Event attributes, and every other attribute but the two spans.
        (
            '<table onload="x()" class="t"><tr onclick="x()">'
            '<td style="a" onmouseover="x()">1</td></tr></table>',
            HTML_TABLE,
        ),
        (
            '<table><tr><th colspan="2" rowspan=\'3\' scope="col">h</th></tr></table>',
            '<table><tr><th colspan="2" rowspan="3">h</th></tr></table>',
        ),
        # A number is no reason to keep another attribute, or a span on anything
        # but a cell.
        (
            '<table width="100" colspan="2"><tr height="1" rowspan="2">'
            '<td width="100" onclick="1" data-n="2">1</td></tr></table>',
            HTML_TABLE,
        ),
        # A span is a number, and only a cell has one.
        (
            '<table colspan="2"><tr><td colspan="2;x" rowspan>1</td></tr></table>',
            HTML_TABLE,
        ),
        # A link, an image and other tags go; their text stays.
        (
            '<table><tr><td><a href="javascript:x()">1</a></td></tr></table>',
            HTML_TABLE,
        ),
        (
            '<table><tr><td><img src="x" onerror="x()">1</td></tr></table>',
            HTML_TABLE,
        ),
        (
            "<table><tr><td><b>1</b></td><td>a<br/>b</td><td><p>c</p><p>d</p></td>"
            "</tr></table>",
            "<table><tr><td>1</td><td>a b</td><td> c  d </td></tr></table>",
        ),
        (
            "<html><body><table><tr><td>1</td></tr></table></body></html>",
            HTML_TABLE,
        ),
        ("<!DOCTYPE html><!-- note --><table><tr><td>1</td></tr></table>", HTML_TABLE),
        # The whole of the allow-list.
        (
            "<table><caption>c</caption><colgroup><col></colgroup><thead><tr>"
            "<th>h</th></tr></thead><tbody><tr><td>1</td></tr></tbody><tfoot></tfoot>"
            "</table>",
            "<table><caption>c</caption><colgroup><col></colgroup><thead><tr>"
            "<th>h</th></tr></thead><tbody><tr><td>1</td></tr></tbody><tfoot></tfoot>"
            "</table>",
        ),
        # No blank line, which would end the block of HTML in Markdown.
        (
            "<table>\n\n<tr>\r\n\r\n<td>a\n \n\nb&#13;&#13;c</td>\n</tr>\n\n</table>",
            "<table>\n<tr>\n<td>a\nb\nc</td>\n</tr>\n</table>",
        ),
        # Text is escaped, so that it stays text.
        (
            "<table><tr><td>&lt;script&gt; a &amp; b</td></tr></table>",
            "<table><tr><td>&lt;script&gt; a &amp; b</td></tr></table>",
        ),
        # A `<` that opens no tag is printed text.
        (
            "<table><tr><td>p<n</td><td><LOD</td><td>a </ b <3 <!x</td></tr></table>",
            "<table><tr><td>p&lt;n</td><td>&lt;LOD</td>"
            "<td>a &lt;/ b &lt;3 &lt;!x</td></tr></table>",
        ),
        (
            "<table><tr><td>a<!-- b</td><td>2</td></tr></table>",
            "<table><tr><td>a&lt;!-- b</td><td>2</td></tr></table>",
        ),
        (
            '<table><tr><td title="a>b">1</td></tr></table>',
            HTML_TABLE,
        ),
        # What is left open is closed, and a stray end tag is dropped.
        ("<table><tr><td>1", HTML_TABLE),
        ("<table></td><tr><td>1</td></tr></th></table>", HTML_TABLE),
        ("<table><tr><td>1</table>", HTML_TABLE),
        # The answer begins with a table, whatever comes with it.
        ("<tr><td>1</td></tr>", HTML_TABLE),
        (
            "See [x](javascript:x):\n<table><tr><td>1</td></tr></table>",
            "<table><caption>See [x](javascript:x):</caption>"
            "<tr><td>1</td></tr></table>",
        ),
        (
            "<table><tr><td>1</td></tr></table>\nNote.\n<table></table>",
            "<table><tr><td>1</td></tr></table>\nNote.\n<table></table>",
        ),
        # A caption ahead of the table is the table's caption, not one inside
        # another, and what a table's own caption does not hold joins it.
        (
            "<caption>T</caption>\n<table><tr><td>1</td></tr></table>",
            "<table><caption>T</caption><tr><td>1</td></tr></table>",
        ),
        (
            "Table 1\n<table><caption>c</caption><tr><td>1</td></tr></table>",
            "<table><caption>Table 1 c</caption><tr><td>1</td></tr></table>",
        ),
        (
            "<caption>T</caption><table><caption>c</caption></table>",
            "<table><caption>T c</caption></table>",
        ),
        (
            "Table 1 <caption>T</caption> (cont.) <table></table>",
            "<table><caption>Table 1 T (cont.)</caption></table>",
        ),
        ("<caption></caption><table></table>", "<table></table>"),
        # The caption of a later table, or of a nested one, is not the first's.
        (
            "Note\n<table></table><table><caption>c</caption></table>",
            "<table><caption>Note</caption></table><table><caption>c</caption></table>",
        ),
        (
            "Note\n<table><tr><td><table><caption>c</caption></table></td></tr></table>",
            "<table><caption>Note</caption><tr><td><table><caption>c</caption>"
            "</table></td></tr></table>",
        ),
        # Rows that hold a table, with no table around them.
        (
            "<tr><td><table><tr><td>in</td></tr></table></td></tr>",
            "<table><tr><td><table><tr><td>in</td></tr></table></td></tr></table>",
        ),
        (
            "<caption>T</caption><tr><td><table></table></td></tr>",
            "<table><caption>T</caption><tr><td><table></table></td></tr></table>",
        ),
        # A caption left open holds what follows it, and is not split.
        (
            "<caption>T<table><tr><td>1</td></tr></table>",
            "<table><caption>T<table><tr><td>1</td></tr></table></caption></table>",
        ),
        # A declaration or a processing instruction goes, if it ends before the
        # next tag. If not, it is printed text, like a comment left open.
        (
            "<table><tr><td>a<?x?><![CDATA[y]]></td></tr></table>",
            "<table><tr><td>a</td></tr></table>",
        ),
        (
            "<table><tr><td>a <? b</td><td>2</td></tr></table>",
            "<table><tr><td>a &lt;? b</td><td>2</td></tr></table>",
        ),
        (
            "<table><tr><td>a <![ b</td><td>2</td></tr></table>",
            "<table><tr><td>a &lt;![ b</td><td>2</td></tr></table>",
        ),
        (
            "<table><tr><td>a <!DOCTYPE b</td><td>2</td></tr></table>",
            "<table><tr><td>a &lt;!DOCTYPE b</td><td>2</td></tr></table>",
        ),
        ("<p></p>", ""),
        ("", ""),
    ],
)
def test_table_html_is_reduced_to_table_tags_and_spans(
    answer: str, expected: str
) -> None:
    assert table(answer) == expected


# Elements whose content an HTML parser reads as text, up to an end tag that a
# recogniser's table does not have.
@pytest.mark.parametrize(
    "name",
    ["title", "textarea", "plaintext", "xmp", "iframe", "noembed", "noframes"],
)
@pytest.mark.parametrize("attributes", ["", ' class="a>b"', "/"])
def test_a_printed_tag_takes_no_rows_with_it(name: str, attributes: str) -> None:
    answer = f"<table><tr><td><{name.upper()}{attributes}>1</td><td>2</td></tr></table>"

    assert table(answer) == "<table><tr><td>1</td><td>2</td></tr></table>"


def test_an_other_element_read_as_a_table_is_a_table() -> None:
    assert normalised(
        "<table><tr onclick='x'><td>1</td></tr></table>",
        ElementType.OTHER,
        RecognitionKind.TABLE,
    ) == (HTML_TABLE, TextFormat.HTML)


def test_an_other_element_read_as_a_formula_is_latex() -> None:
    assert normalised("$x$", ElementType.OTHER, RecognitionKind.FORMULA) == (
        "x",
        TextFormat.LATEX,
    )


@pytest.mark.parametrize(
    "unit",
    [
        " **a",
        "\\(a ",
        "\\[a ",
        "$$a ",
        "$${",
        "<!--",
        "<a ",
        "<? ",
        "<![ ",
        "<title ",
        "<caption></caption>",
        "|-",
        "| |\n",
        "` ",
        "$a ",
        "$ a ",
        "$ 5 ",
    ],
)
@pytest.mark.parametrize(
    ("element_type", "kind"),
    [
        (ElementType.PARAGRAPH, RecognitionKind.TEXT),
        (ElementType.FORMULA, RecognitionKind.FORMULA),
        (ElementType.TABLE, RecognitionKind.TABLE),
    ],
)
def test_a_long_repetitive_answer_takes_no_quadratic_time(
    unit: str, element_type: ElementType, kind: RecognitionKind
) -> None:
    # A recogniser that repeats itself writes answers like these, and they are
    # normalised on the event loop. Time that grows with the square of the
    # length is far over the limit at this size.
    answer = unit * (400_000 // len(unit))
    started = time.perf_counter()

    normalised(answer, element_type, kind)

    assert time.perf_counter() - started < 5
