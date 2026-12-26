"""The chart and the benchmark page, drawn from result files alone (C123).

A pure function of the files under ``results/``: the chart of OmniDocBench's
overall score against engine cost per 1,000 pages, as a light and a dark SVG,
and the block of ``docs/benchmarks.md`` between its ``gen:results`` markers.
The README's figure 7 is drawn by ``plot``, once ``showcase.toml`` switches it
to the results.

A **point** is one system on one engine and recogniser revision: its accuracy
from its OmniDocBench accuracy run, its engine cost from its throughput run
with 32 recognition requests in flight at most, our pipeline's concurrency and
the SDK's ``max_workers``. A diagnostic run, or one without the figure, gives
no point. A run is retired by moving its file into a ``superseded/`` folder
beside it, where it is not read.

The generator refuses, naming the file, a file that is not a valid result file,
one whose engine is not ``modal``, one of a benchmark it does not know, and an
accuracy run of a benchmark with a published figure that ran on a subset, or
with another benchmark version or scorer commit than the figure's. It refuses a
point whose runs differ in system, engine, recogniser revision, benchmark
version or dataset revision, or are not alone, and two points whose accuracy
runs differ in benchmark version, dataset revision, page set or scorer commit.
"""

import html
import math
import re
import textwrap
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Protocol, cast
from urllib.parse import quote

from pydantic import JsonValue, ValidationError

from slm_ocr_bench import measures
from slm_ocr_bench.results import (
    Recogniser,
    ResultFile,
    Saturation,
    Scorer,
    Scores,
    Throughput,
)

PAGE = "docs/benchmarks.md"
_ON_GITHUB = "https://github.com/daharalabs/slm-ocr-pipeline/blob/main"

# Folders of results/ that hold files of other formats, not result files.
_OTHER_FORMATS = frozenset({"cold-start", "schema", "smoke"})

# The one benchmark both systems run in full, and the chart's accuracy.
_CHARTED = "omnidocbench"
_BENCHMARKS = {_CHARTED: "OmniDocBench", "olmocr-bench": "olmOCR-bench"}

# Recognition requests in flight, at most, of the runs the chart's costs come from
# (C122).
_CHARTED_IN_FLIGHT = 32


@dataclass(frozen=True)
class Published:
    """Someone else's figure, drawn only as a labelled reference mark."""

    benchmark: str
    value: str
    # What the figure leaves out, said beside it, where it counts otherwise than
    # the overall it stands under.
    leaves_out: str
    # The benchmark version and the scorer's commit the figure belongs to, where
    # its source states them. A run with others may not stand beside it.
    version: str | None
    scorer_commit: str | None
    whose: str
    source: str
    conditions: str


PUBLISHED = (
    Published(
        _CHARTED,
        "95.22",
        "",
        "v1.6",
        # The commit of the scorer's repository whose leaderboard holds the row.
        "66489b1cba746369d3312e8238248143e086d130",
        "GLM-OCR, its row on OmniDocBench v1.6's leaderboard",
        "https://github.com/opendatalab/OmniDocBench/blob/"
        "66489b1cba746369d3312e8238248143e086d130/README.md#end-to-end-evaluation",
        "Which pipeline produced it is not stated, and it may be the vendor's "
        "cloud API. The scorer's [bug #238]"
        "(https://github.com/opendatalab/OmniDocBench/issues/238), open on "
        "2026-12-25, drops a predicted table where the ground truth has only text.",
    ),
    Published(
        "olmocr-bench",
        "75.2",
        ", excluding `headers_footers`",
        None,
        None,
        "GLM-OCR, from its model card",
        "https://huggingface.co/zai-org/GLM-OCR/blob/"
        "2e85a62840ccac27daa451df36c736c4636b8628/.eval_results/olmocrbench.yaml",
        "In the card's words: \"Excluding Headers & Footers category. Using ZAI "
        'API." It compares with a mean without `headers_footers`, not with the '
        "overall. The card states no benchmark version and no scorer commit.",
    ),
)


# The published figures on the chart's axis, shown only beside a point of ours.
_MARKS = tuple(figure for figure in PUBLISHED if figure.benchmark == _CHARTED)


class Colours(Protocol):
    """What a drawing takes of a theme. The README generator's palettes are
    one."""

    @property
    def card(self) -> str: ...
    @property
    def rule(self) -> str: ...
    @property
    def ink(self) -> str: ...
    @property
    def muted(self) -> str: ...
    @property
    def accent(self) -> str: ...
    @property
    def done(self) -> str: ...


@dataclass(frozen=True)
class Theme:
    """A theme of the chart, one of the two GitHub and the docs site have."""

    name: str
    card: str
    rule: str
    ink: str
    muted: str
    accent: str
    done: str


# The values of the README figures' palettes, which a test holds them to.
THEMES = (
    Theme("light", "#FBF9F5", "#E3DDD2", "#1C1B18", "#625D54", "#C2410C", "#0F766E"),
    Theme("dark", "#11161D", "#2B333E", "#ECE8E1", "#A0A8B3", "#FB8A4C", "#2DD4BF"),
)


class ChartError(Exception):
    """The result files, or the page, do not allow a chart to be drawn."""


@dataclass(frozen=True)
class Run:
    """A result file, and where it is from the repository's root."""

    path: str
    result: ResultFile


@dataclass(frozen=True)
class Point:
    """A system on the chart: its two runs and the figures taken from each."""

    accuracy: Run
    throughput: Run
    overall: float
    usd_per_1000_pages: float
    # The price at the container's limits, the figure's upper bound (C122).
    usd_at_limits: float
    saturation: Saturation


@dataclass(frozen=True)
class Report:
    """What the result files say."""

    runs: tuple[Run, ...]
    points: tuple[Point, ...]


# --------------------------------------------------------------------------
# Reading


def _read(path: Path, name: str) -> Run:
    try:
        result = ResultFile.model_validate_json(path.read_bytes())
    except ValidationError as refused:
        problems = "; ".join(
            f"{'.'.join(map(str, error['loc'])) or 'file'}: {error['msg']}"
            for error in refused.errors()
        )
        raise ChartError(f"{name}: not a valid result file: {problems}") from None
    if result.engine.kind != "modal":
        raise ChartError(
            f"{name}: its engine is {result.engine.kind!r}; only a run on 'modal' "
            "is drawn"
        )
    benchmark = result.benchmark.name
    if benchmark not in _BENCHMARKS:
        raise ChartError(
            f"{name}: unknown benchmark {benchmark!r}; the generator knows "
            f"{', '.join(_BENCHMARKS)}"
        )
    run = Run(name, result)
    if result.run.kind == "accuracy":
        for figure in PUBLISHED:
            if figure.benchmark == benchmark:
                _may_stand_beside(run, figure)
    return run


def _scored_on(result: ResultFile) -> dict[str, str | None]:
    """What an accuracy run's scores depend on besides the system."""
    benchmark = result.benchmark
    return {
        "benchmark version": benchmark.version,
        "dataset revision": benchmark.dataset.revision,
        "page set": benchmark.page_set.sha256,
        # An accuracy run, the only kind asked, has a scorer.
        "scorer commit": cast(Scorer, benchmark.scorer).commit,
    }


def _may_stand_beside(run: Run, figure: Published) -> None:
    """Refuses an accuracy run that ``figure`` may not be set beside."""
    if run.result.benchmark.page_set.subset:
        raise ChartError(
            f"{run.path}: an accuracy run on a subset of "
            f"{_BENCHMARKS[figure.benchmark]} cannot be set beside a published figure"
        )
    ran = _scored_on(run.result)
    theirs = {
        "benchmark version": figure.version,
        "scorer commit": figure.scorer_commit,
    }
    differ = [
        key for key, value in theirs.items() if value is not None and value != ran[key]
    ]
    if differ:
        raise ChartError(
            f"{run.path}: it does not have the {' and '.join(differ)} of the "
            f"published {figure.value}, which would stand beside it"
        )


def _in_flight(result: ResultFile, measured: Throughput) -> int | None:
    """The most recognition requests a throughput run's system kept in flight, by
    the bound its kind of system has."""
    if result.system.kind == "pipeline":
        return measured.concurrency
    return measured.max_workers


def _compared(result: ResultFile) -> dict[str, JsonValue]:
    """What the two runs of a point must agree on."""
    system = result.system.model_dump(mode="json", exclude={"configuration_sha256"})
    configuration = cast(dict[str, JsonValue], system.pop("configuration"))
    if result.system.kind == "pipeline":
        # How many requests are in flight changes the rate, which is the
        # throughput run's own condition, and nothing that is computed.
        configuration.pop("concurrency", None)
    engine = result.engine.model_dump(mode="json")
    recogniser = cast(dict[str, JsonValue], engine.pop("recogniser"))
    return {
        # Not the page set: a throughput run has one of its own.
        "benchmark version": result.benchmark.version,
        "dataset revision": result.benchmark.dataset.revision,
        "system configuration": configuration,
        **{f"system {key}": value for key, value in system.items()},
        **{f"engine {key}": value for key, value in engine.items()},
        **{f"recogniser {key}": value for key, value in recogniser.items()},
    }


def _on(run: Run) -> tuple[str, str]:
    """The engine and recogniser revision a run was made on."""
    engine = run.result.engine
    # A modal engine, the only kind read, says its recogniser.
    return engine.engine, cast(Recogniser, engine.recogniser).revision


def _only(runs: Sequence[Run], what: str) -> None:
    if len(runs) > 1:
        raise ChartError(
            f"{' and '.join(run.path for run in runs)}: more than one {what} of one "
            "system on one engine and recogniser revision, and a point takes one; "
            "keep one, and move the others into a superseded/ folder beside them"
        )


def _points(runs: Sequence[Run]) -> tuple[Point, ...]:
    charted = [
        run
        for run in runs
        if run.result.benchmark.name == _CHARTED and run.result.run.diagnostic is None
    ]
    points: list[Point] = []
    for system in sorted({run.result.system.name for run in charted}):
        own = [run for run in charted if run.result.system.name == system]
        accuracy = [
            (run, overall.value)
            for run in own
            if run.result.run.kind == "accuracy"
            and run.result.scores
            and (overall := run.result.scores.overall)
        ]
        throughput = [
            (run, cost, measured.saturation)
            for run in own
            if run.result.run.kind == "throughput"
            and (cost := run.result.engine_cost)
            and (measured := run.result.throughput)
            and _in_flight(run.result, measured) == _CHARTED_IN_FLIGHT
        ]
        if not accuracy or not throughput:
            continue
        shared = sorted(
            {_on(run) for run, _ in accuracy} & {_on(run) for run, _, _ in throughput}
        )
        if not shared:
            # Both halves, and no two of them on one engine and recogniser
            # revision: this refuses them, naming what differs.
            _same_system(accuracy[0][0], throughput[0][0])
        for on in shared:
            scores = [(run, value) for run, value in accuracy if _on(run) == on]
            costs = [found for found in throughput if _on(found[0]) == on]
            _only([run for run, _ in scores], "accuracy run")
            _only([run for run, _, _ in costs], "throughput run")
            scored, overall_score = scores[0]
            timed, cost, saturation = costs[0]
            _same_system(scored, timed)
            points.append(
                Point(
                    scored,
                    timed,
                    overall_score,
                    cost.usd_per_1000_pages_at_requests,
                    cost.usd_per_1000_pages_at_limits,
                    saturation,
                )
            )
    _same_footing(points)
    return tuple(points)


def _differences(
    first: Mapping[str, object], second: Mapping[str, object]
) -> list[str]:
    return sorted(
        key for key in first.keys() | second.keys() if first.get(key) != second.get(key)
    )


def _same_footing(points: Sequence[Point]) -> None:
    """Refuses points whose scores were not scored on the same things."""
    for point in points[1:]:
        first, other = points[0].accuracy, point.accuracy
        differ = _differences(_scored_on(first.result), _scored_on(other.result))
        if differ:
            raise ChartError(
                f"{first.path} and {other.path}: the chart would set their scores "
                f"side by side, and the two runs differ in {', '.join(differ)}"
            )


def _same_system(accuracy: Run, throughput: Run) -> None:
    differ = _differences(_compared(accuracy.result), _compared(throughput.result))
    if differ:
        raise ChartError(
            f"{accuracy.path} and {throughput.path}: the two runs of a point differ "
            f"in {', '.join(differ)}"
        )


def load(root: Path) -> Report:
    """What the result files of the repository at ``root`` say: every
    ``results/<benchmark>/<system>/*.json``."""
    results = root / "results"
    runs = tuple(
        _read(path, path.relative_to(root).as_posix())
        for path in sorted(results.glob("*/*/*.json"))
        if path.relative_to(results).parts[0] not in _OTHER_FORMATS
    )
    return Report(runs, _points(runs))


# --------------------------------------------------------------------------
# Words and figures


def _one_line(text: str) -> str:
    """Text from a result file, without what would break a line or the XML."""
    return "".join(c for c in " ".join(text.split()) if c.isprintable())


def _figure(value: float) -> str:
    """Four significant digits, written out."""
    return format(Decimal(f"{value:.4g}"), "f")


def _usd(value: float) -> str:
    return f"${_figure(value)}"


def _score(value: float) -> str:
    return f"{value:.2f}"


def _system(result: ResultFile) -> str:
    name = f"{result.system.name} {_one_line(result.system.version)}"
    return f"{name} (baseline)" if result.system.kind == "baseline" else name


def _point_names(points: Sequence[Point]) -> list[str]:
    """A name for each point: its system's and, where two would read the same,
    the engine and recogniser revision it was measured on."""
    names = [_system(point.accuracy.result) for point in points]
    return [
        f"{name} on {_one_line(engine)}, recogniser {revision[:7]}"
        if names.count(name) > 1
        else name
        for name, (engine, revision) in zip(
            names, (_on(point.accuracy) for point in points), strict=True
        )
    ]


def _saturated(saturation: Saturation) -> str:
    state = "saturated" if saturation.saturated else "not saturated"
    return f"{state} ({measures.percent(saturation.share_saturated)}% of samples)"


def _saturation_in_full(saturation: Saturation, in_flight: int) -> str:
    """With why the engine could not have been full, where it could not."""
    held = measures.below_capacity(saturation, in_flight=in_flight)
    words = _saturated(saturation)
    return f"{words}: {held}" if held else words


def _saturation_cell(saturation: Saturation, in_flight: int) -> str:
    words = _saturation_in_full(saturation, in_flight)
    return words.replace("not saturated", "**not saturated**", 1)


_TITLE = "OmniDocBench overall score against engine cost per 1,000 pages"
_COST_IS = (
    "Engine cost: the engine container alone, warm, at its requests; layout "
    "detection on the client is not priced."
)


def description(report: Report) -> str:
    """What the chart shows, in words, for readers who cannot see it."""
    if not report.points:
        return (
            "An empty accuracy-versus-cost chart: no figures yet, because no system "
            "has both an OmniDocBench overall score and an engine cost in the "
            "result files."
        )
    said = [f"{_TITLE}."]
    for name, point in zip(_point_names(report.points), report.points, strict=True):
        said.append(
            f"{name}: overall {_score(point.overall)}, "
            f"{_usd(point.usd_per_1000_pages)} engine cost per 1,000 pages "
            f"({_usd(point.usd_at_limits)} at limits, the upper bound), engine "
            f"{_saturation_in_full(point.saturation, _CHARTED_IN_FLIGHT)}."
        )
    for figure in _MARKS:
        said.append(
            f"A reference mark, published and not measured here: {figure.value}, "
            f"{figure.whose}."
        )
    return " ".join([*said, _COST_IS])


# --------------------------------------------------------------------------
# The chart

_SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI','Helvetica Neue',Arial,sans-serif"


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _num(value: float) -> str:
    """A coordinate with at most two decimals and no trailing zeros."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _text(
    x: float,
    y: float,
    content: str,
    fill: str,
    *,
    size: float = 14,
    extra: str = "",
) -> str:
    extra = f" {extra}" if extra else ""
    return (
        f'<text x="{_num(x)}" y="{_num(y)}" class="sans" font-size="{_num(size)}" '
        f'fill="{fill}"{extra}>{_esc(content)}</text>'
    )


def _line(
    x1: float, y1: float, x2: float, y2: float, stroke: str, *, dash: str, width: float
) -> str:
    return (
        f'<line x1="{_num(x1)}" y1="{_num(y1)}" x2="{_num(x2)}" y2="{_num(y2)}" '
        f'stroke="{stroke}" stroke-width="{_num(width)}" stroke-dasharray="{dash}"/>'
    )


def _cost_axis(highest: float) -> tuple[float, float]:
    """The end of the cost axis, a round number above ``highest``, and the step
    between its ticks."""
    wanted = highest * 1.15 or 1.0
    magnitude = 10.0 ** math.floor(math.log10(wanted))
    end = next(
        m * magnitude
        for m in (1, 2, 2.5, 5, 10)
        if m * magnitude >= wanted * (1 - 1e-9)
    )
    return end, end / 5


def _score_axis(values: Sequence[float]) -> tuple[float, float, float]:
    """The two ends of the score axis, round numbers around ``values``, and the
    step between its ticks. It does not start at zero, so every tick is named."""
    low, high = max(min(values) - 2, 0), min(max(values) + 2, 100)
    step = next(
        s for s in (1, 2, 5, 10, 20) if math.ceil(high / s) - math.floor(low / s) <= 6
    )
    return math.floor(low / step) * step, math.ceil(high / step) * step, step


def _marker(x: float, y: float, colour: str, card: str, *, saturated: bool) -> str:
    fill = colour if saturated else card
    return (
        f'<circle cx="{_num(x)}" cy="{_num(y)}" r="8" fill="{fill}" '
        f'stroke="{colour}" stroke-width="3"/>'
    )


def _colour(point: Point, colours: Colours) -> str:
    return (
        colours.done
        if point.accuracy.result.system.kind == "baseline"
        else (colours.accent)
    )


def _plotted(
    report: Report,
    colours: Colours,
    left: float,
    top: float,
    right: float,
    bottom: float,
) -> list[str]:
    """The grid, the reference marks and the points."""
    end, step = _cost_axis(max(p.usd_per_1000_pages for p in report.points))
    low, high, rung = _score_axis(
        [*(p.overall for p in report.points), *(float(m.value) for m in _MARKS)]
    )

    def across(cost: float) -> float:
        return left + (right - left) * cost / end

    def up(score: float) -> float:
        return bottom - (bottom - top) * (score - low) / (high - low)

    parts: list[str] = []
    for tick in range(6):
        x = across(tick * step)
        if tick:
            parts.append(_line(x, top, x, bottom, colours.rule, dash="3 5", width=1))
        parts.append(
            _text(
                x,
                bottom + 20,
                _usd(tick * step),
                colours.muted,
                size=13,
                extra='text-anchor="middle"',
            )
        )
    for tick in range(round((high - low) / rung) + 1):
        value = low + tick * rung
        y = up(value)
        if tick:
            parts.append(_line(left, y, right, y, colours.rule, dash="3 5", width=1))
        parts.append(
            _text(
                left - 10,
                y + 4.5,
                _figure(value),
                colours.muted,
                size=13,
                extra='text-anchor="end"',
            )
        )
    for figure in _MARKS:
        y = up(float(figure.value))
        parts.append(_line(left, y, right, y, colours.muted, dash="10 6", width=1.6))
    taken: list[tuple[float, float]] = []
    for number, point in enumerate(report.points, 1):
        x, y = across(point.usd_per_1000_pages), up(point.overall)
        parts.append(
            _marker(
                x,
                y,
                _colour(point, colours),
                colours.card,
                saturated=point.saturation.saturated,
            )
        )
        # The number goes above its marker, or below where another already is.
        above = not any(abs(x - a) < 24 and abs(y - b) < 24 for a, b in taken)
        parts.append(
            _text(
                x + 11,
                y - 8 if above else y + 18,
                str(number),
                colours.ink,
                extra='font-weight="700"',
            )
        )
        taken.append((x, y))
    return parts


def _wrapped(
    x: float, y: float, words: str, fill: str, *, size: float = 13
) -> tuple[list[str], float]:
    """``words`` as lines of the legend from ``y`` down, and where they end."""
    parts: list[str] = []
    for line in textwrap.wrap(words, 54):
        parts.append(_text(x, y, line, fill, size=size))
        y += size + 5
    return parts, y


def _legend(report: Report, colours: Colours, x: float, y: float) -> list[str]:
    parts: list[str] = []
    names = _point_names(report.points)
    for number, (name, point) in enumerate(zip(names, report.points, strict=True), 1):
        parts.append(
            _marker(
                x + 8,
                y - 5,
                _colour(point, colours),
                colours.card,
                saturated=point.saturation.saturated,
            )
        )
        parts.append(
            _text(
                x + 26,
                y,
                f"{number}  {name}",
                colours.ink,
                size=15,
                extra='font-weight="600"',
            )
        )
        parts.append(
            _text(
                x + 26,
                y + 20,
                f"{_score(point.overall)} \u00b7 "
                f"{_usd(point.usd_per_1000_pages)} engine cost, "
                f"{_usd(point.usd_at_limits)} at limits",
                colours.ink,
            )
        )
        parts.append(
            _text(
                x + 26,
                y + 39,
                f"engine {_saturated(point.saturation)}",
                colours.muted,
                size=13,
            )
        )
        if measures.below_capacity(point.saturation, in_flight=_CHARTED_IN_FLIGHT):
            parts.append(
                _text(
                    x + 26,
                    y + 56,
                    f"stated concurrency {_CHARTED_IN_FLIGHT} is below max_num_seqs "
                    f"{point.saturation.max_num_seqs}",
                    colours.muted,
                    size=13,
                )
            )
            y += 17
        y += 68
    for figure in _MARKS:
        parts.append(
            _line(x, y - 4, x + 18, y - 4, colours.muted, dash="7 4", width=1.6)
        )
        lines, y = _wrapped(
            x + 26,
            y,
            f"Published, not measured here: {figure.value}, {figure.whose}.",
            colours.muted,
        )
        parts += lines
    return parts


def plot(
    report: Report,
    colours: Colours,
    *,
    left: float,
    top: float,
    right: float,
    bottom: float,
) -> list[str]:
    """The chart: its axes span the box, its legend stands to the right of it
    and two lines of words below it."""
    parts = [
        f'<path d="M{_num(left)} {_num(top - 10)}V{_num(bottom)}H{_num(right + 10)}" '
        f'fill="none" stroke="{colours.muted}" stroke-width="1.6"/>',
        _text(
            right,
            bottom + 42,
            "engine cost per 1,000 pages, USD \u2192",
            colours.muted,
            extra='text-anchor="end"',
        ),
        _text(
            0,
            0,
            "OmniDocBench overall \u2192",
            colours.muted,
            extra=f'text-anchor="end" transform="translate({_num(left - 52)} '
            f'{_num(top)}) rotate(-90)"',
        ),
        _text(left - 52, bottom + 64, _COST_IS, colours.muted, size=13),
    ]
    if report.points:
        parts += _plotted(report, colours, left, top, right, bottom)
        return parts + _legend(report, colours, right + 40, top + 8)
    middle = (left + right) / 2
    centred = 'text-anchor="middle"'
    parts.append(
        _text(
            middle,
            (top + bottom) / 2,
            "No figures yet",
            colours.muted,
            size=30,
            extra=f'{centred} font-style="italic"',
        )
    )
    parts.append(
        _text(
            middle,
            (top + bottom) / 2 + 30,
            "a point needs an accuracy run and a throughput run",
            colours.muted,
            extra=centred,
        )
    )
    return parts


def chart_svg(report: Report, theme: Theme) -> str:
    """The benchmark page's chart in one theme."""
    # With no point there is no legend, and the axes take its room.
    right = 700 if report.points else 1150
    return "\n".join(
        [
            '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="500" '
            'viewBox="0 0 1200 500" role="img" aria-labelledby="title desc">',
            f'<title id="title">{_esc(_TITLE)}</title>',
            f'<desc id="desc">{_esc(description(report))}</desc>',
            f"<style>.sans{{font-family:{_SANS}}}"
            "@media (prefers-reduced-motion:reduce){*{animation:none!important}}"
            "</style>",
            f'<rect x="0.5" y="0.5" width="1199" height="499" rx="18" '
            f'fill="{theme.card}" stroke="{theme.rule}"/>',
            _text(40, 46, _TITLE, theme.ink, size=20, extra='font-weight="600"'),
            *plot(report, theme, left=110, top=88, right=right, bottom=408),
            "</svg>",
            "",
        ]
    )


# --------------------------------------------------------------------------
# The page


def _cell(text: str) -> str:
    """Text from a result file, as a table cell of Markdown that says it."""
    text = html.escape(_one_line(text), quote=False)
    return re.sub(r"([\\`|*\[\]])", r"\\\1", text)


def _table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    """A Markdown table of cells that are already Markdown."""
    return [
        f"| {' | '.join(header)} |",
        f"|{'---|' * len(header)}",
        *(f"| {' | '.join(row)} |" for row in rows),
        "",
    ]


def _file(run: Run) -> str:
    # The page is also a page of the docs site, which does not hold results/.
    return f"[result file]({_ON_GITHUB}/{quote(run.path)})"


def _served(result: ResultFile) -> str:
    engine = result.engine
    # A modal engine, the only kind read, says all of these.
    recogniser = cast(Recogniser, engine.recogniser)
    return _cell(
        f"{engine.engine} {engine.version} on {engine.gpu}, "
        f"{recogniser.repository}@{recogniser.revision[:12]}"
    )


def _picture(report: Report) -> list[str]:
    return [
        "<picture>",
        '  <source media="(prefers-color-scheme: dark)" '
        'srcset="assets/accuracy-cost-dark.svg">',
        f'  <img alt="{_esc(description(report))}" '
        'src="assets/accuracy-cost-light.svg" width="100%">',
        "</picture>",
        "",
    ]


def _fenced(commands: Sequence[str]) -> list[str]:
    lines = [" ".join(command.splitlines()) for command in commands]
    ticks = max((len(t) for line in lines for t in re.findall("`+", line)), default=0)
    fence = "`" * max(3, ticks + 1)
    return [f"{fence}sh", *lines, fence, ""]


def _points_section(report: Report) -> list[str]:
    out = ["### The chart's points", ""]
    if not report.points:
        return [
            *out,
            "No point yet: a point needs a system's OmniDocBench accuracy run, with "
            f"an overall score, and its throughput run with {_CHARTED_IN_FLIGHT} "
            "recognition requests in flight at most.",
            "",
        ]
    names = _point_names(report.points)
    out += _table(
        (
            "System",
            "OmniDocBench overall",
            "Engine cost per 1,000 pages",
            "Upper bound, at limits",
            "Engine over the window",
            "Accuracy run",
            "Throughput run",
        ),
        (
            (
                _cell(name),
                _score(point.overall),
                _usd(point.usd_per_1000_pages),
                _usd(point.usd_at_limits),
                _saturation_cell(point.saturation, _CHARTED_IN_FLIGHT),
                _file(point.accuracy),
                _file(point.throughput),
            )
            for name, point in zip(names, report.points, strict=True)
        ),
    )
    out += ["The commands of each point's two runs:", ""]
    for name, point in zip(names, report.points, strict=True):
        out += [f"**{_cell(name)}**", ""]
        out += _fenced(
            [
                *point.accuracy.result.run.commands,
                *point.throughput.result.run.commands,
            ]
        )
    return out


def _labels(runs: Sequence[Run]) -> list[str]:
    """A name for each run of a table: its system's, with what was changed for a
    diagnostic, and the run's identifier where two would read the same."""
    labels = [
        _system(run.result)
        + (
            f" (diagnostic: {run.result.run.diagnostic})"
            if run.result.run.diagnostic
            else ""
        )
        for run in runs
    ]
    return [
        _cell(f"{label} [{run.result.run.id}]" if labels.count(label) > 1 else label)
        for label, run in zip(labels, runs, strict=True)
    ]


def _overall(result: ResultFile) -> str:
    overall = result.scores.overall if result.scores else None
    if overall is None:
        return "\u2014"
    interval = overall.interval
    if interval is None:
        return _score(overall.value)
    return (
        f"{_score(overall.value)} ({_figure(interval.level * 100)}% interval "
        f"{_score(interval.low)} to {_score(interval.high)})"
    )


def _side_by_side(
    heading: Sequence[str],
    labels: Sequence[str],
    figures: Sequence[dict[tuple[str, ...], float]],
) -> list[str]:
    """One row for each figure any run has, one column for each run."""
    keys = sorted(set[tuple[str, ...]]().union(*figures))
    if not keys:
        return []
    return _table(
        (*heading, *labels),
        (
            (
                *map(_cell, key),
                *(_figure(run[key]) if key in run else "\u2014" for run in figures),
            )
            for key in keys
        ),
    )


def _scored(
    runs: Sequence[Run], of: Callable[[ResultFile], dict[tuple[str, ...], float]]
) -> list[dict[tuple[str, ...], float]]:
    return [of(run.result) for run in runs]


def _scores(result: ResultFile) -> Scores:
    # An accuracy run, the only kind asked, has them.
    return cast(Scores, result.scores)


def _metrics(result: ResultFile) -> dict[tuple[str, ...], float]:
    return {(name,): score.value for name, score in _scores(result).metrics.items()}


def _categories(result: ResultFile) -> dict[tuple[str, ...], float]:
    return {(name,): score.value for name, score in _scores(result).categories.items()}


def _attributes(result: ResultFile) -> dict[tuple[str, ...], float]:
    return {
        (attribute, value, metric): figure
        for attribute, values in _scores(result).attributes.items()
        for value, metrics in values.items()
        for metric, figure in metrics.items()
    }


def _ran_on(result: ResultFile) -> str:
    """The benchmark version, dataset revision and scorer commit of a run."""
    version = result.benchmark.version
    scorer = cast(Scorer, result.benchmark.scorer)
    return _cell(
        ", ".join(
            [
                *([version] if version else []),
                f"dataset {result.benchmark.dataset.revision[:12]}",
                f"scorer {scorer.commit[:12]}",
            ]
        )
    )


def _published_on(figure: Published) -> str:
    commit = figure.scorer_commit
    stated = (figure.version, f"scorer {commit[:12]}" if commit else None)
    return ", ".join(part for part in stated if part) or "not stated"


def _benchmark_section(report: Report, benchmark: str) -> list[str]:
    runs = [
        run
        for run in report.runs
        if run.result.benchmark.name == benchmark and run.result.run.kind == "accuracy"
    ]
    out = [f"### {_BENCHMARKS[benchmark]}", ""]
    if not runs:
        return [*out, "No accuracy run yet.", ""]
    labels = _labels(runs)
    published = [figure for figure in PUBLISHED if figure.benchmark == benchmark]
    out += _table(
        (
            "System",
            "Overall",
            "Pages",
            "Final failures",
            "Scored on",
            "Served by",
            "Run",
        ),
        [
            *(
                (
                    label,
                    _overall(run.result),
                    str(run.result.benchmark.page_set.pages),
                    str(sum(run.result.failures.terminal.values())),
                    _ran_on(run.result),
                    _served(run.result),
                    _file(run),
                )
                for label, run in zip(labels, runs, strict=True)
            ),
            *(
                (
                    f"*Published, not measured here:* {figure.whose}",
                    f"{figure.value}{figure.leaves_out} "
                    f"([published source]({figure.source}))",
                    "",
                    "",
                    _published_on(figure),
                    "",
                    "",
                )
                for figure in published
            ),
        ],
    )
    for figure in published:
        out += [f"About the published figure: {figure.conditions}", ""]
    out += _side_by_side(("Metric",), labels, _scored(runs, _metrics))
    out += _side_by_side(("Category",), labels, _scored(runs, _categories))
    out += _side_by_side(
        ("Attribute", "Value", "Metric"), labels, _scored(runs, _attributes)
    )
    return out


def _throughput_row(run: Run, label: str) -> tuple[str, ...]:
    result = run.result
    # A throughput run has its figures.
    measured, cost = cast(Throughput, result.throughput), result.engine_cost
    latency = measured.latency_seconds
    bound = "concurrency" if measured.concurrency else "max_workers"
    return (
        label,
        f"{bound} {measured.concurrency or measured.max_workers}",
        _figure(measured.pages_per_second),
        f"{measured.window.pages} pages in {_figure(measured.window.seconds)} s, "
        f"after {measured.warm_up_pages}",
        _usd(cost.usd_per_1000_pages_at_requests) if cost else "\u2014",
        _usd(cost.usd_per_1000_pages_at_limits) if cost else "\u2014",
        _saturation_cell(measured.saturation, cast(int, _in_flight(result, measured))),
        " / ".join(map(_figure, (latency.p50, latency.p90, latency.p99)))
        if latency
        else "\u2014",
        _figure(measured.layout_seconds)
        if measured.layout_seconds is not None
        else "\u2014",
        _served(result),
        _cell(
            ", ".join(
                part
                for part in (
                    result.client.processor,
                    result.client.architecture,
                    result.client.operating_system,
                )
                if part
            )
        ),
        _file(run),
    )


def _throughput_section(report: Report) -> list[str]:
    runs = [run for run in report.runs if run.result.run.kind == "throughput"]
    out = ["### Throughput and engine cost", ""]
    if not runs:
        return [*out, "No throughput run yet.", ""]
    return out + _table(
        (
            "System",
            "Recognition requests in flight, at most",
            "Pages per second",
            "Window",
            "Engine cost per 1,000 pages, at requests",
            "At limits",
            "Engine over the window",
            "Latency p50 / p90 / p99, s",
            "Layout detector busy in the window, s (not priced)",
            "Served by",
            "Client",
            "Run",
        ),
        (
            _throughput_row(run, label)
            for run, label in zip(runs, _labels(runs), strict=True)
        ),
    )


def _results_block(report: Report) -> str:
    if not report.runs:
        out = [
            "No result file is committed yet, so there is no score, cost or chart "
            "to show.",
            "",
            *_picture(report),
        ]
    else:
        out = [*_picture(report), *_points_section(report)]
        for benchmark in _BENCHMARKS:
            out += _benchmark_section(report, benchmark)
        out += _throughput_section(report)
    return "\n".join(out).rstrip("\n")


_MARKED = re.compile(
    r"(^<!-- gen:results -->\n).*?(?=^<!-- /gen:results -->$)",
    re.MULTILINE | re.DOTALL,
)


def render_page(report: Report, markdown: str) -> str:
    """The benchmark page with its generated block written anew."""
    block = _results_block(report)
    markdown, count = _MARKED.subn(lambda match: f"{match[1]}{block}\n", markdown)
    if count != 1:
        raise ChartError(f"{PAGE}: expected one gen:results block, found {count}")
    return markdown


def build(root: Path) -> dict[Path, str]:
    """Every file drawn from the result files of the repository at ``root``, and
    its content."""
    report = load(root)
    files = {
        root / "docs" / "assets" / f"accuracy-cost-{theme.name}.svg": chart_svg(
            report, theme
        )
        for theme in THEMES
    }
    page = root / PAGE
    if not page.is_file():
        raise ChartError(f"{PAGE}: not found; give the repository's root")
    files[page] = render_page(report, page.read_text(encoding="utf-8"))
    return files


def write(root: Path) -> Sequence[Path]:
    """Write every file drawn from the result files of the repository at
    ``root``."""
    files = build(root)
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    return tuple(files)
