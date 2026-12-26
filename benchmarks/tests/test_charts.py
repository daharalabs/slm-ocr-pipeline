"""The chart and the benchmark page, drawn from result files alone (C123).

Every result file here is made up (``fixtures/made-up-results``): the tests
copy them into a temporary directory laid out as the repository is, and nothing
they draw is committed.
"""

import json
import re
import shutil
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator

from slm_ocr_bench import charts, cli
from slm_ocr_bench.results import ResultFile

REPOSITORY = Path(__file__).resolve().parents[2]
MADE_UP = Path(__file__).resolve().parent / "fixtures" / "made-up-results"
SVG = "{http://www.w3.org/2000/svg}"

PAGE = "docs/benchmarks.md"
# The page is read on GitHub and on the docs site, which does not hold results/,
# so it links a result file by its URL.
RESULTS_ON_GITHUB = "https://github.com/daharalabs/slm-ocr-pipeline/blob/main/results"
CHARTS = ("docs/assets/accuracy-cost-light.svg", "docs/assets/accuracy-cost-dark.svg")

OURS_ACCURACY = "omnidocbench/slm-ocr/2000-01-01-fixture-accuracy.json"
OURS_32 = "omnidocbench/slm-ocr/2000-01-01-fixture-throughput-32.json"
OURS_64 = "omnidocbench/slm-ocr/2000-01-01-fixture-throughput-64.json"
THEIRS_ACCURACY = "omnidocbench/glmocr/2000-01-01-fixture-accuracy.json"
THEIRS_THROUGHPUT = "omnidocbench/glmocr/2000-01-01-fixture-throughput.json"
OLMOCR = "olmocr-bench/slm-ocr/2000-01-01-fixture-accuracy.json"
EVERY_FILE = (
    OURS_ACCURACY,
    OURS_32,
    OURS_64,
    THEIRS_ACCURACY,
    THEIRS_THROUGHPUT,
    OLMOCR,
)

EMPTY_PAGE = """# Benchmarks

Written by hand, above.

<!-- gen:results -->
<!-- /gen:results -->

Written by hand, below.
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A repository with a benchmark page and no result file."""
    (tmp_path / "docs").mkdir()
    (tmp_path / PAGE).write_text(EMPTY_PAGE, encoding="utf-8")
    (tmp_path / "results").mkdir()
    return tmp_path


def add(root: Path, *files: str) -> None:
    for name in files:
        target = root / "results" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(MADE_UP / name, target)


type Edit = Callable[[dict[str, Any]], None]


def put(*where: str, value: object) -> Edit:
    """An edit that puts ``value`` at ``where`` in a result file."""

    def edit(document: dict[str, Any]) -> None:
        at = document
        for step in where[:-1]:
            at = at[step]
        at[where[-1]] = value

    return edit


def without(*where: str) -> Edit:
    """An edit that takes away what is at ``where`` in a result file."""

    def edit(document: dict[str, Any]) -> None:
        at = document
        for step in where[:-1]:
            at = at[step]
        del at[where[-1]]

    return edit


def change(root: Path, name: str, edit: Edit) -> None:
    path = root / "results" / name
    document = json.loads(path.read_text(encoding="utf-8"))
    edit(document)
    path.write_text(json.dumps(document), encoding="utf-8")


def draw(root: Path) -> int:
    return cli.main(["charts", "--root", str(root)])


def page(root: Path) -> str:
    return (root / PAGE).read_text(encoding="utf-8")


def chart(root: Path, which: str = CHARTS[0]) -> str:
    return (root / which).read_text(encoding="utf-8")


def words(svg: str) -> str:
    """Every word a reader of the chart can see."""
    drawn = ET.fromstring(svg).iter(f"{SVG}text")  # noqa: S314 - our own output
    return "\n".join("".join(element.itertext()) for element in drawn)


def test_with_no_result_file_the_chart_and_the_page_say_so(root: Path) -> None:
    assert draw(root) == 0

    for which in CHARTS:
        assert "No figures yet" in words(chart(root, which))
        assert "$" not in words(chart(root, which))
        assert "Published" not in words(chart(root, which))
    written = page(root)
    assert "No result file is committed yet" in written
    assert written.startswith("# Benchmarks\n\nWritten by hand, above.\n")
    assert written.endswith("<!-- /gen:results -->\n\nWritten by hand, below.\n")
    # No published figure is set out where there is nothing of ours beside it.
    assert "95.22" not in written
    assert "75.2" not in written
    assert '<img alt="' in written
    assert 'src="assets/accuracy-cost-light.svg"' in written
    assert 'srcset="assets/accuracy-cost-dark.svg"' in written


def section(markdown: str, heading: str) -> str:
    """The text under ``heading``, up to the next heading of its level or above."""
    level = len(heading) - len(heading.lstrip("#"))
    found = re.search(
        rf"^{re.escape(heading)}\n(.*?)(?=^#{{1,{level}}} |^<!-- /gen|\Z)",
        markdown,
        re.MULTILINE | re.DOTALL,
    )
    assert found, f"no section {heading!r} in:\n{markdown}"
    return found[1]


def row(markdown: str, *holding: str) -> str:
    """The one table row whose words hold every one of ``holding``; where its
    links go is not among them."""
    [line] = [
        line
        for line in markdown.splitlines()
        if line.startswith("|")
        and all(part in re.sub(r"\]\([^)]*\)", "]", line) for part in holding)
    ]
    return line


def test_each_system_with_both_runs_is_a_point(root: Path) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    for which in CHARTS:
        drawn = words(chart(root, which))
        assert "No figures yet" not in drawn
        # Ours at concurrency 32, not 64.
        assert "50.00 \u00b7 $2 engine cost" in drawn
        assert "$1 " not in drawn
        assert "40.00 \u00b7 $4 engine cost" in drawn
        assert "slm-ocr 0.0.0-fixture" in drawn
        assert "glmocr 0.0.0-fixture (baseline)" in drawn
    points = section(page(root), "### The chart's points")
    ours = row(points, "slm-ocr")
    assert "| 50.00 |" in ours
    assert "| $2 |" in ours
    assert f"]({RESULTS_ON_GITHUB}/{OURS_ACCURACY})" in ours
    assert f"]({RESULTS_ON_GITHUB}/{OURS_32})" in ours
    theirs = row(points, "glmocr")
    assert "| 40.00 |" in theirs
    assert "| $4 |" in theirs
    assert f"]({RESULTS_ON_GITHUB}/{THEIRS_ACCURACY})" in theirs
    assert f"]({RESULTS_ON_GITHUB}/{THEIRS_THROUGHPUT})" in theirs
    assert OURS_64 not in points
    for command in (
        "slm-ocr-bench omnidocbench --made-up fixture-accuracy",
        "slm-ocr-bench throughput --made-up fixture-throughput-32",
        "slm-ocr-bench throughput --made-up fixture-throughput",
    ):
        assert f"\n{command}\n" in points
    assert "fixture-throughput-64" not in points


# A y-axis label's baseline sits this far under the tick it names.
BASELINE = 4.5


@dataclass(frozen=True)
class Drawing:
    """What a chart draws, read back against its own tick labels."""

    svg: ET.Element
    # The tick labels of each axis: the value each names, and where it stands.
    costs: dict[float, float]
    scores: dict[float, float]

    @classmethod
    def read(cls, svg: str) -> "Drawing":
        root = ET.fromstring(svg)  # noqa: S314 - our own output
        costs: dict[float, float] = {}
        scores: dict[float, float] = {}
        for element in root.iter(f"{SVG}text"):
            label = "".join(element.itertext())
            anchor = element.get("text-anchor")
            if anchor == "middle" and label.startswith("$"):
                costs[float(label[1:])] = float(element.attrib["x"])
            elif anchor == "end" and label.replace(".", "").isdigit():
                scores[float(label)] = float(element.attrib["y"]) - BASELINE
        return cls(root, costs, scores)

    def cost_at(self, x: float) -> float:
        low, high = min(self.costs), max(self.costs)
        return low + (high - low) * (x - self.costs[low]) / (
            self.costs[high] - self.costs[low]
        )

    def score_at(self, y: float) -> float:
        low, high = min(self.scores), max(self.scores)
        return low + (high - low) * (y - self.scores[low]) / (
            self.scores[high] - self.scores[low]
        )

    def circles(self) -> tuple[list[ET.Element], list[ET.Element]]:
        """The markers on the plot, and those of the legend to its right."""
        circles = list(self.svg.iter(f"{SVG}circle"))
        edge = self.costs[max(self.costs)]
        return (
            [c for c in circles if float(c.attrib["cx"]) <= edge],
            [c for c in circles if float(c.attrib["cx"]) > edge],
        )

    def filled(self, circle: ET.Element) -> bool:
        """Whether a marker is filled with its own colour, or hollow: the card's."""
        card = self.svg.findall(f"{SVG}rect")[0].attrib["fill"]
        fill, stroke = circle.attrib["fill"], circle.attrib["stroke"]
        assert fill in (stroke, card)
        return fill == stroke

    def number_beside(self, circle: ET.Element) -> str:
        x, y = float(circle.attrib["cx"]), float(circle.attrib["cy"])
        [label] = [
            "".join(element.itertext())
            for element in self.svg.iter(f"{SVG}text")
            if element.get("font-weight") == "700"
            and abs(float(element.attrib["x"]) - x) < 24
            and abs(float(element.attrib["y"]) - y) < 24
        ]
        return label


@pytest.mark.parametrize("which", CHARTS)
def test_the_markers_stand_at_their_figures_on_the_axes(which: str, root: Path) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    drawing = Drawing.read(chart(root, which))
    # Cost grows to the right and the score upwards.
    across = [drawing.costs[value] for value in sorted(drawing.costs)]
    up = [drawing.scores[value] for value in sorted(drawing.scores)]
    assert across == sorted(set(across))
    assert up == sorted(set(up), reverse=True)

    plotted, legend = drawing.circles()
    assert sorted(
        (
            round(drawing.cost_at(float(c.attrib["cx"])), 2),
            round(drawing.score_at(float(c.attrib["cy"])), 2),
            drawing.filled(c),
            drawing.number_beside(c),
        )
        for c in plotted
    ) == [
        # Ours, not saturated: hollow. The baseline, saturated: filled.
        (2.0, 50.0, False, "2"),
        (4.0, 40.0, True, "1"),
    ]
    # The legend's numbers are the plot's, and its markers are drawn alike.
    said = words(chart(root, which))
    assert "1  glmocr 0.0.0-fixture (baseline)" in said
    assert "2  slm-ocr 0.0.0-fixture" in said
    by_height = sorted(legend, key=lambda c: float(c.attrib["cy"]))
    assert [drawing.filled(c) for c in by_height] == [True, False]


@pytest.mark.parametrize("which", CHARTS)
def test_the_reference_line_stands_at_the_published_figure(
    which: str, root: Path
) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    drawing = Drawing.read(chart(root, which))
    assert min(drawing.scores) <= 95.22 <= max(drawing.scores)
    # The one level line across the plot in the labels' colour; the grid's
    # lines are fainter.
    muted = next(
        e.attrib["fill"]
        for e in drawing.svg.iter(f"{SVG}text")
        if e.get("text-anchor") == "middle"
    )
    width = max(drawing.costs.values()) - min(drawing.costs.values())
    [line] = [
        e
        for e in drawing.svg.iter(f"{SVG}line")
        if e.attrib["stroke"] == muted
        and e.attrib["y1"] == e.attrib["y2"]
        and float(e.attrib["x2"]) - float(e.attrib["x1"]) >= width - 0.01
    ]
    assert drawing.score_at(float(line.attrib["y1"])) == pytest.approx(95.22, abs=0.01)


def test_a_saturated_share_is_never_rounded_up_to_the_share_it_takes(
    root: Path,
) -> None:
    add(root, *EVERY_FILE)
    change(
        root, OURS_32, put("throughput", "saturation", "share_saturated", value=0.896)
    )

    assert draw(root) == 0

    for said in (words(chart(root)), chart(root), page(root)):
        assert "not saturated" in said
        assert "(89% of samples)" in said
        assert "90%" not in said


def test_a_point_whose_engine_was_not_saturated_says_so(root: Path) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    drawn = words(chart(root))
    assert drawn.count("engine not saturated (25% of samples)") == 1
    points = section(page(root), "### The chart's points")
    assert "**not saturated** (25% of samples)" in row(points, "slm-ocr")
    assert "saturated (100% of samples)" in row(points, "glmocr")
    assert "not saturated" not in row(points, "glmocr")


def test_a_point_its_concurrency_kept_from_filling_the_engine_says_so(
    root: Path,
) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    # 32 in flight, and the engine takes 64.
    short = "stated concurrency 32 is below max_num_seqs 64"
    said = (
        "the stated concurrency, 32, is below the engine's max_num_seqs, 64, so it "
        "could not be full; that many requests were at the engine in 40% of samples"
    )
    drawn = chart(root)
    assert words(drawn).count(short) == 1
    # The chart's description, for those who cannot see it, says it in full.
    assert "it could not be full; that many requests" in drawn
    points = section(page(root), "### The chart's points")
    assert said in row(points, "slm-ocr")
    assert "concurrency" not in row(points, "glmocr")
    throughput = section(page(root), "### Throughput and engine cost")
    assert said in row(throughput, "concurrency 32")
    assert "below the engine's" not in row(throughput, "concurrency 64")


def test_an_engine_that_takes_no_more_than_the_concurrency_is_not_put_down_to_it(
    root: Path,
) -> None:
    add(root, *EVERY_FILE)
    change(root, OURS_32, put("throughput", "saturation", "max_num_seqs", value=32))

    assert draw(root) == 0

    for said in (words(chart(root)), page(root)):
        assert "below max_num_seqs" not in said
        assert "below the engine's max_num_seqs" not in said


def test_a_points_two_runs_may_differ_in_concurrency(root: Path) -> None:
    add(root, *EVERY_FILE)
    change(root, OURS_ACCURACY, put("system", "configuration", "concurrency", value=64))

    assert draw(root) == 0

    assert "50.00 \u00b7 $2 engine cost" in words(chart(root))
    assert row(section(page(root), "### The chart's points"), "slm-ocr", "50.00")


def test_cost_is_labelled_engine_cost(root: Path) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    assert "engine cost per 1,000 pages" in words(chart(root))
    written = page(root)
    assert "Engine cost per 1,000 pages" in written
    assert "Cost per 1,000" not in written


def test_the_price_at_the_limits_stands_beside_the_engine_cost(root: Path) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    for which in CHARTS:
        drawn = words(chart(root, which))
        assert "$2 engine cost, $4 at limits" in drawn
        assert "$4 engine cost, $8 at limits" in drawn
        assert "$2 engine cost per 1,000 pages ($4 at limits" in chart(root, which)
    points = section(page(root), "### The chart's points")
    assert "| Upper bound, at limits |" in points
    assert "| $2 | $4 |" in row(points, "slm-ocr")
    assert "| $4 | $8 |" in row(points, "glmocr")


def test_the_concurrency_64_run_is_in_the_throughput_table(root: Path) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    table = section(page(root), "### Throughput and engine cost")
    # The pipeline's concurrency counts requests, not pages.
    assert "| Recognition requests in flight, at most |" in table
    assert f"]({RESULTS_ON_GITHUB}/{OURS_32})" in row(table, "concurrency 32")
    at_64 = row(table, "concurrency 64")
    assert f"]({RESULTS_ON_GITHUB}/{OURS_64})" in at_64
    # Pages per second, engine cost at the requests and at the limits, latency
    # percentiles, layout seconds, and the hardware.
    for figure in (
        "| 2 |",
        "| $1 |",
        "| $2 |",
        "1 / 2 / 3",
        "100",
        "L4",
        "fixture-arch",
    ):
        assert figure in at_64
    # The SDK exposes no page's submission: its latency is absent, not estimated.
    assert "1 / 2 / 3" not in row(table, "max_workers 32")


def test_olmocr_bench_is_in_a_table_and_never_on_the_chart(root: Path) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    for which in CHARTS:
        assert "olmOCR" not in chart(root, which)
    table = section(page(root), "### olmOCR-bench")
    ours = row(table, "slm-ocr", "30.00")
    assert f"]({RESULTS_ON_GITHUB}/{OLMOCR})" in ours
    assert "95% interval 29.00 to 31.00" in ours
    assert "25" in row(table, "overall_without_headers_footers")
    assert "20" in row(table, "table_tests")


def test_the_omnidocbench_tables_list_sub_metrics_and_attributes(root: Path) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    table = section(page(root), "### OmniDocBench")
    assert row(table, "table_teds", "40") == "| table_teds | 30 | 40 |"
    assert row(table, "language", "en") == "| language | en | table_teds | 33 | 45 |"
    # A figure one system does not have is left out, not made up.
    assert (
        row(table, "language", "zh") == "| language | zh | table_teds | \u2014 | 35 |"
    )


def test_published_figures_are_only_labelled_reference_marks(root: Path) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    drawn = words(chart(root))
    assert "Published, not measured here" in drawn
    assert "95.22" in drawn
    assert "75.2" not in drawn
    written = page(root)
    for figure, source in (
        (
            "95.22",
            "https://github.com/opendatalab/OmniDocBench/blob/"
            "66489b1cba746369d3312e8238248143e086d130/README.md",
        ),
        (
            "75.2",
            "https://huggingface.co/zai-org/GLM-OCR/blob/"
            "2e85a62840ccac27daa451df36c736c4636b8628/.eval_results/olmocrbench.yaml",
        ),
    ):
        for line in written.splitlines():
            if figure in line and not line.lstrip().startswith("<"):
                assert "published" in line.lower(), line
                assert source in line, line
    # The scorer bug that goes with every OmniDocBench figure while it is open.
    assert "issues/238" in section(written, "### OmniDocBench")
    assert "Excluding Headers & Footers" in section(written, "### olmOCR-bench")


def test_an_accuracy_run_with_no_throughput_run_gives_rows_and_no_point(
    root: Path,
) -> None:
    add(root, OURS_ACCURACY, OURS_64)

    assert draw(root) == 0

    assert "No figures yet" in words(chart(root))
    assert "95.22" not in words(chart(root))
    written = page(root)
    assert "No point yet" in section(written, "### The chart's points")
    assert row(section(written, "### OmniDocBench"), "slm-ocr", "50.00")


@pytest.mark.parametrize(
    "edit",
    [
        put("run", "diagnostic", value="formula numbers not merged"),
        without("scores", "overall"),
    ],
    ids=["a diagnostic", "no overall score"],
)
def test_a_run_that_cannot_give_a_point_is_only_a_row(edit: Edit, root: Path) -> None:
    add(root, OURS_ACCURACY, OURS_32)
    change(root, OURS_ACCURACY, edit)

    assert draw(root) == 0

    assert "No figures yet" in words(chart(root))
    assert "slm-ocr" in section(page(root), "### OmniDocBench")


def test_a_diagnostic_is_labelled_in_its_row(root: Path) -> None:
    add(root, OURS_ACCURACY)
    merged = put("run", "diagnostic", value="formula numbers not merged")
    change(root, OURS_ACCURACY, merged)

    assert draw(root) == 0

    assert "diagnostic: formula numbers not merged" in row(
        section(page(root), "### OmniDocBench"), "slm-ocr", "50.00"
    )


def test_the_chart_and_the_page_are_the_same_byte_for_byte_each_time(
    root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    add(root, *EVERY_FILE)
    assert draw(root) == 0
    first = [(root / name).read_bytes() for name in (PAGE, *CHARTS)]

    assert draw(root) == 0
    assert [(root / name).read_bytes() for name in (PAGE, *CHARTS)] == first

    # And from files that were put there in another order, somewhere else.
    other = tmp_path_factory.mktemp("other")
    (other / "docs").mkdir()
    (other / PAGE).write_text(EMPTY_PAGE, encoding="utf-8")
    add(other, *reversed(EVERY_FILE))
    assert draw(other) == 0
    assert [(other / name).read_bytes() for name in (PAGE, *CHARTS)] == first


def test_every_chart_is_titled_described_and_loads_nothing(root: Path) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    light, dark = (chart(root, which) for which in CHARTS)
    assert light != dark
    for drawn in (light, dark):
        parsed = ET.fromstring(drawn)  # noqa: S314 - our own output
        assert parsed.get("role") == "img"
        description = parsed.findtext(f"{SVG}desc")
        assert description
        for figure in ("50.00", "$2", "40.00", "$4", "not saturated", "95.22"):
            assert figure in description
        assert "href=" not in drawn
        assert "@import" not in drawn
        assert "url(" not in drawn
    # The page's alt text says what the chart shows.
    alt = re.search(r'<img alt="([^"]*)"', page(root))
    assert alt
    assert "50.00" in alt[1]


def test_text_from_a_result_file_cannot_break_the_page_or_the_chart(
    root: Path,
) -> None:
    add(root, OURS_ACCURACY, OURS_32)
    odd = 'x|y <!-- /gen:results --> "<b>" ```'
    for name in (OURS_ACCURACY, OURS_32):
        change(root, name, put("system", "version", value=odd))
        change(root, name, put("run", "commands", value=[f"run `{odd}`"]))

    assert draw(root) == 0
    first = page(root)
    assert draw(root) == 0

    assert page(root) == first
    assert first.count("<!-- /gen:results -->\n") == 1
    ET.fromstring(chart(root))  # noqa: S314 - our own output
    assert row(section(first, "### The chart's points"), "slm-ocr").count(" | ") == 6


def schema_validator() -> Validator:
    schema = REPOSITORY / "results" / "schema" / "result.v1.schema.json"
    return Draft202012Validator(json.loads(schema.read_text(encoding="utf-8")))


def refused(root: Path, capsys: pytest.CaptureFixture[str]) -> str:
    """What the generator says as it refuses, having written nothing."""
    before = page(root)

    assert draw(root) == 1

    assert page(root) == before
    assert not (root / CHARTS[0]).exists()
    said = capsys.readouterr()
    assert said.out == ""
    assert said.err.startswith("slm-ocr-bench charts: error: ")
    return said.err


@pytest.mark.parametrize(
    "edit",
    [without("client"), put("extra", value=1)],
    ids=["a part is missing", "a field the schema does not have"],
)
def test_a_file_that_fails_the_schema_is_refused(
    edit: Edit,
    root: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    add(root, *EVERY_FILE)
    change(root, OURS_64, edit)
    document = json.loads((root / "results" / OURS_64).read_text("utf-8"))
    assert list(schema_validator().iter_errors(document))

    assert f"results/{OURS_64}: not a valid result file: " in refused(root, capsys)


@pytest.mark.parametrize("content", [b"{", b"\xff\xfe", b"[]"])
def test_a_file_that_is_not_a_result_file_at_all_is_refused(
    content: bytes, root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add(root, OURS_ACCURACY)
    (root / "results" / OURS_ACCURACY).write_bytes(content)

    assert f"results/{OURS_ACCURACY}: not a valid result file" in refused(root, capsys)


@pytest.mark.parametrize("kind", ["simulator", "mac-local"])
def test_a_file_from_another_engine_than_modal_is_refused(
    kind: str, root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add(root, *EVERY_FILE)
    change(root, OLMOCR, put("engine", "kind", value=kind))

    said = refused(root, capsys)

    assert f"results/{OLMOCR}: its engine is '{kind}'" in said


@pytest.mark.parametrize("name", [OURS_ACCURACY, OLMOCR])
def test_an_accuracy_run_on_a_subset_beside_a_published_figure_is_refused(
    name: str, root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add(root, *EVERY_FILE)
    change(root, name, put("benchmark", "page_set", "subset", value=True))

    said = refused(root, capsys)

    assert f"results/{name}: an accuracy run on a subset of " in said


def test_a_benchmark_the_generator_does_not_know_is_refused(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add(root, OURS_ACCURACY)
    change(root, OURS_ACCURACY, put("benchmark", "name", value="other"))

    assert f"results/{OURS_ACCURACY}: unknown benchmark 'other'" in refused(
        root, capsys
    )


@pytest.mark.parametrize(
    ("edit", "differ"),
    [
        (put("system", "commit", value="9" * 40), "system commit"),
        (
            put("system", "configuration", "page_images", value=3),
            "system configuration",
        ),
        (
            put("engine", "image_digest", value="sha256:" + "9" * 64),
            "engine image_digest",
        ),
        (
            put("engine", "recogniser", "revision", value="9" * 40),
            "recogniser revision",
        ),
        (put("engine", "engine", value="sglang"), "engine engine"),
        (put("benchmark", "version", value="v1.5"), "benchmark version"),
        (
            put("benchmark", "dataset", "revision", value="9" * 40),
            "dataset revision",
        ),
    ],
    ids=[
        "system",
        "configuration",
        "engine",
        "recogniser revision",
        "engine name",
        "benchmark version",
        "dataset revision",
    ],
)
def test_a_point_whose_two_runs_differ_is_refused(
    edit: Edit,
    differ: str,
    root: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    add(root, *EVERY_FILE)
    change(root, OURS_32, edit)

    said = refused(root, capsys)

    assert f"results/{OURS_ACCURACY} and results/{OURS_32}: " in said
    assert f"differ in {differ}" in said


SCORER = "66489b1cba746369d3312e8238248143e086d130"


@pytest.mark.parametrize(
    ("edit", "differ"),
    [
        (
            put("benchmark", "dataset", "revision", value="9" * 40),
            "dataset revision",
        ),
        (put("benchmark", "page_set", "sha256", value="9" * 64), "page set"),
    ],
    ids=["dataset revision", "page set"],
)
def test_two_points_scored_on_different_things_are_refused(
    edit: Edit,
    differ: str,
    root: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    add(root, *EVERY_FILE)
    change(root, THEIRS_ACCURACY, edit)
    if differ == "dataset revision":
        # So that the baseline's own two runs agree: a throughput run has a
        # page set of its own.
        change(root, THEIRS_THROUGHPUT, edit)

    said = refused(root, capsys)

    assert f"results/{THEIRS_ACCURACY} and results/{OURS_ACCURACY}: " in said
    assert f"differ in {differ}" in said


@pytest.mark.parametrize(
    ("where", "value", "differ"),
    [
        (("version",), "v1.5", "benchmark version"),
        (("scorer", "commit"), "9" * 40, "scorer commit"),
    ],
    ids=["version", "scorer commit"],
)
def test_runs_of_two_systems_must_agree_even_with_no_published_figure(
    where: tuple[str, ...],
    value: str,
    differ: str,
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(charts, "PUBLISHED", ())
    add(root, *EVERY_FILE)
    for name in (THEIRS_ACCURACY, THEIRS_THROUGHPUT):
        if name == THEIRS_ACCURACY or where == ("version",):
            change(root, name, put("benchmark", *where, value=value))

    assert f"differ in {differ}" in refused(root, capsys)


@pytest.mark.parametrize(
    ("edit", "differ"),
    [
        (put("benchmark", "version", value="v1.5"), "benchmark version"),
        (without("benchmark", "version"), "benchmark version"),
        (put("benchmark", "scorer", "commit", value="9" * 40), "scorer commit"),
    ],
    ids=["another version", "no version", "another scorer"],
)
def test_a_published_figure_is_not_drawn_beside_a_run_scored_otherwise(
    edit: Edit,
    differ: str,
    root: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # One run, and so only a row: the figure would stand in its table.
    add(root, OURS_ACCURACY)
    change(root, OURS_ACCURACY, edit)

    said = refused(root, capsys)

    assert f"results/{OURS_ACCURACY}: " in said
    assert f"{differ} of the published 95.22" in said


def test_the_page_says_what_each_score_was_scored_on(root: Path) -> None:
    add(root, *EVERY_FILE)

    assert draw(root) == 0

    table = section(page(root), "### OmniDocBench")
    ours = row(table, "slm-ocr", "50.00")
    assert f"| v1.6, dataset 000000000000, scorer {SCORER[:12]} |" in ours
    assert f"| v1.6, scorer {SCORER[:12]} |" in row(table, "95.22")
    theirs = row(section(page(root), "### olmOCR-bench"), "75.2")
    assert "| not stated |" in theirs


@pytest.mark.parametrize(
    ("name", "what"),
    [(OURS_ACCURACY, "accuracy run"), (OURS_32, "throughput run")],
)
def test_two_runs_where_a_point_takes_one_are_refused(
    name: str, what: str, root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add(root, *EVERY_FILE)
    again = name.replace("2000-01-01", "2000-01-02")
    shutil.copyfile(root / "results" / name, root / "results" / again)

    said = refused(root, capsys)

    assert f"results/{name} and results/{again}: more than one {what}" in said
    assert "superseded/" in said


def again(root: Path, name: str, edit: Edit) -> str:
    """A second run of ``name``, a day later, with ``edit`` made to it."""
    later = name.replace("2000-01-01", "2000-01-02")
    shutil.copyfile(root / "results" / name, root / "results" / later)
    change(root, later, edit)
    return later


@pytest.mark.parametrize(
    ("edit", "named"),
    [
        (
            put("engine", "engine", value="sglang"),
            ("vllm, recogniser 0000000", "sglang, recogniser 0000000"),
        ),
        (
            put("engine", "recogniser", "revision", value="9" * 40),
            ("vllm, recogniser 0000000", "vllm, recogniser 9999999"),
        ),
    ],
    ids=["two engines", "two recogniser revisions"],
)
def test_a_point_is_a_system_on_one_engine_and_recogniser_revision(
    edit: Edit, named: tuple[str, str], root: Path
) -> None:
    add(root, *EVERY_FILE)
    later = [again(root, name, edit) for name in (OURS_ACCURACY, OURS_32)]

    assert draw(root) == 0

    plotted, _ = Drawing.read(chart(root)).circles()
    assert len(plotted) == 3
    points = section(page(root), "### The chart's points")
    for on, files in zip(named, ((OURS_ACCURACY, OURS_32), later), strict=True):
        line = row(points, "slm-ocr", on)
        for name in files:
            assert f"]({RESULTS_ON_GITHUB}/{name})" in line
        assert f"**slm-ocr 0.0.0-fixture on {on}**" in points
        assert f"slm-ocr 0.0.0-fixture on {on}" in words(chart(root))
        assert f"slm-ocr 0.0.0-fixture on {on}: overall" in chart(root)
    # The baseline has one point, and its name needs nothing added.
    assert "glmocr 0.0.0-fixture (baseline) on" not in chart(root)


def test_a_newer_run_without_its_partner_leaves_the_older_point(root: Path) -> None:
    add(root, *EVERY_FILE)
    newer = put("engine", "recogniser", "revision", value="9" * 40)
    later = again(root, OURS_ACCURACY, newer)

    assert draw(root) == 0

    points = section(page(root), "### The chart's points")
    assert f"]({RESULTS_ON_GITHUB}/{OURS_ACCURACY})" in row(points, "slm-ocr")
    assert later not in points
    assert later in section(page(root), "### OmniDocBench")


def test_a_run_moved_under_superseded_is_retired(root: Path) -> None:
    add(root, *EVERY_FILE)
    later = again(root, OURS_ACCURACY, put("system", "version", value="0.0.1-fixture"))
    assert draw(root) == 1
    retired = root / "results" / Path(OURS_ACCURACY).parent / "superseded"
    retired.mkdir()
    (root / "results" / OURS_ACCURACY).rename(retired / Path(OURS_ACCURACY).name)
    # Its partner is of the older release too.
    change(root, OURS_32, put("system", "version", value="0.0.1-fixture"))

    assert draw(root) == 0

    written = page(root)
    assert "superseded" not in written
    assert f"]({RESULTS_ON_GITHUB}/{later})" in row(
        section(written, "### The chart's points"), "slm-ocr 0.0.1-fixture"
    )


def test_files_of_other_formats_under_results_are_left_alone(root: Path) -> None:
    for name in ("cold-start/vllm/1.json", "smoke/vllm/two-stage.json"):
        (root / "results" / name).parent.mkdir(parents=True)
        (root / "results" / name).write_text("not a result file", encoding="utf-8")

    assert draw(root) == 0


@pytest.mark.parametrize(
    "markers",
    ["", "<!-- gen:results -->\n<!-- /gen:results -->\n" * 2],
    ids=["no block", "two blocks"],
)
def test_a_page_without_one_block_for_the_results_is_refused(
    markers: str, root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (root / PAGE).write_text(f"# Benchmarks\n\n{markers}", encoding="utf-8")

    assert "docs/benchmarks.md: expected one gen:results block" in refused(root, capsys)


def test_the_made_up_files_are_valid_and_say_they_are_made_up() -> None:
    found = sorted(MADE_UP.glob("*/*/*.json"))
    assert [path.relative_to(MADE_UP).as_posix() for path in found] == sorted(
        EVERY_FILE
    )
    for path in found:
        result = ResultFile.model_validate_json(path.read_bytes())
        assert "fixture" in result.system.version
        assert result.engine.recogniser
        assert "made-up" in result.engine.recogniser.repository
        assert result.run.started_at.year == 2000


def test_a_published_figure_that_counts_otherwise_says_so_beside_itself(
    root: Path,
) -> None:
    add(root, OLMOCR)

    assert draw(root) == 0

    published = row(section(page(root), "### olmOCR-bench"), "75.2")
    assert "75.2, excluding `headers_footers` (" in published


def test_a_root_with_no_benchmark_page_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert draw(tmp_path) == 1

    assert "docs/benchmarks.md: not found" in capsys.readouterr().err
