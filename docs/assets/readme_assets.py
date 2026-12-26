"""Build the README's figures and the benchmark page from the sources they show,
and check them.

    uv run --locked python docs/assets/readme_assets.py          # write every SVG
    uv run --locked python docs/assets/readme_assets.py --check  # change nothing; fail on drift

Every figure is drawn twice, for GitHub's light and dark themes, and the README
picks one with ``<picture>``. The text the README repeats from the figures, each
figure's alt text and the blocks between ``<!-- gen:NAME -->`` markers, is
written here too. The output is a pure function of the sources, so ``--check``
rebuilds in memory and compares byte for byte. It also checks that the vendored
logos are unaltered, that every ``vhs`` tape has its GIF, and that every
relative link and image in the README and the other showcase documents
resolves, anchors included.

It writes and checks the accuracy-versus-cost chart and the benchmark page's
generated block too, which ``slm_ocr_bench.charts`` draws from the result files
under ``results/``; that module draws figure 7 as well, once ``showcase.toml``
switches it to the results.

The sources: ``showcase.toml``, ``logos/``, ``plans/02-milestones.md``,
the defect register in ``plans/00-reference-analysis.md`` (section 5),
``docs/deviations.md`` and ``contracts/examples/valid/two-stage-pdf.json``,
whose Markdown is rendered by the pipeline's own ``to_markdown``.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import tomllib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from slm_ocr.pipeline.markdown import to_markdown
from slm_ocr.result import Result
from slm_ocr_bench import charts

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "docs" / "assets"
LOGOS = ASSETS / "logos"
TAPES = ASSETS / "tapes"
EXAMPLE = ROOT / "contracts" / "examples" / "valid" / "two-stage-pdf.json"

# Documents whose links and images --check resolves, beside every page of the
# docs site (docs/, without docs/assets/).
LINKED_DOCUMENTS = (
    "README.md",
    "CONTRIBUTING.md",
    "docs/assets/README.md",
    "results/README.md",
)

# A file or folder of this repository on GitHub. A page of the docs site links
# out of docs/ this way, because the built site does not hold the target, so
# --check resolves such a link in the checkout, as it does a relative one.
_ON_GITHUB = re.compile(
    r"https://github\.com/daharalabs/slm-ocr-pipeline/(?:blob|tree)/main/"
)

SERIF = "'Iowan Old Style','Palatino Linotype',Palatino,'Book Antiqua',Georgia,serif"
SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI','Helvetica Neue',Arial,sans-serif"
MONO = (
    "ui-monospace,SFMono-Regular,'SF Mono',Menlo,Consolas,'Liberation Mono',monospace"
)

WIDTH = 1200

# The reference's code at the commit the analysis read; "ref:" in a comparison's
# links stands for it.
REFERENCE = "https://github.com/neural-maze/production-ocr-course/blob/3271469/"


class BuildError(Exception):
    """A source is missing something a figure needs."""


# --------------------------------------------------------------------------
# Palettes


@dataclass(frozen=True)
class Palette:
    name: str
    card: str
    page: str
    rule: str
    faint: str
    ink: str
    muted: str
    accent: str
    accent_soft: str
    done: str
    done_soft: str
    planned: str
    code_bg: str
    code_ink: str
    code_muted: str
    code_key: str
    code_string: str
    categories: tuple[str, ...]


LIGHT = Palette(
    name="light",
    card="#FBF9F5",
    page="#FFFFFF",
    rule="#E3DDD2",
    faint="#D9D3C7",
    ink="#1C1B18",
    muted="#625D54",
    accent="#C2410C",
    accent_soft="#FBE5D6",
    done="#0F766E",
    done_soft="#D5EFEA",
    planned="#8A8478",
    code_bg="#1E2228",
    code_ink="#E6E2DA",
    code_muted="#9BA3AE",
    code_key="#7DD3C8",
    code_string="#F5B38A",
    # title, text, table, figure, caption: each checked against both
    # backgrounds for 3:1 graphic contrast.
    categories=("#C2410C", "#0F766E", "#1D4ED8", "#7E3AAE", "#A16207"),
)

DARK = Palette(
    name="dark",
    card="#11161D",
    page="#18202A",
    rule="#2B333E",
    faint="#38414D",
    ink="#ECE8E1",
    muted="#A0A8B3",
    accent="#FB8A4C",
    accent_soft="#3A2418",
    done="#2DD4BF",
    done_soft="#12332F",
    planned="#7D8794",
    code_bg="#0A0D12",
    code_ink="#E6E2DA",
    code_muted="#8B949E",
    code_key="#7DD3C8",
    code_string="#F5B38A",
    categories=("#FB8A4C", "#2DD4BF", "#7AA2FF", "#C49BF0", "#E9B949"),
)

PALETTES = (LIGHT, DARK)


def _luminance(colour: str) -> float:
    def channel(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (int(colour[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(first: str, second: str) -> float:
    """The WCAG contrast ratio of two ``#RRGGBB`` colours."""
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


# --------------------------------------------------------------------------
# SVG helpers


def esc(text: str) -> str:
    return html.escape(text, quote=True)


def num(value: float) -> str:
    """A coordinate with at most two decimals and no trailing zeros."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def width_of(
    text: str, size: float, face: str = "sans", *, bold: bool = False
) -> float:
    """A generous estimate of a text's width, for layout without font metrics."""
    factor = {"sans": 0.56, "serif": 0.52, "mono": 0.61}[face]
    if bold:
        factor += 0.04
    return len(text) * size * factor


def text(
    x: float,
    y: float,
    content: str,
    cls: str,
    *,
    anchor: str | None = None,
    extra: str = "",
) -> str:
    anchor_attr = f' text-anchor="{anchor}"' if anchor else ""
    extra_attr = f" {extra}" if extra else ""
    return (
        f'<text x="{num(x)}" y="{num(y)}" class="{cls}"{anchor_attr}{extra_attr}>'
        f"{esc(content)}</text>"
    )


def rect(
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    rx: float = 0,
    fill: str = "none",
    stroke: str | None = None,
    extra: str = "",
) -> str:
    stroke_attr = f' stroke="{stroke}"' if stroke else ""
    rx_attr = f' rx="{num(rx)}"' if rx else ""
    extra_attr = f" {extra}" if extra else ""
    return (
        f'<rect x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(h)}"'
        f'{rx_attr} fill="{fill}"{stroke_attr}{extra_attr}/>'
    )


@dataclass
class Figure:
    """One SVG being written: its style rules and its body."""

    palette: Palette
    width: int
    height: int
    title: str
    description: str
    # The README's alt text; empty, the description serves.
    alt: str = ""
    css: list[str] = field(default_factory=list[str])
    body: list[str] = field(default_factory=list[str])
    defs: list[str] = field(default_factory=list[str])
    _keyframes: int = 0

    def add(self, *parts: str) -> None:
        self.body.extend(parts)

    def keyframes(self, frames: str) -> str:
        """Register a ``@keyframes`` block; return its name."""
        self._keyframes += 1
        name = f"k{self._keyframes}"
        self.css.append(f"@keyframes {name}{{{frames}}}")
        return name

    def phase(
        self, start: float, end: float = 90, *, cycle: float, dim: float = 0
    ) -> str:
        """A class that lights an element up at ``start``% of a looping cycle,
        from and back to the opacity ``dim``."""
        low = num(dim)
        name = self.keyframes(
            f"0%,{num(start)}%{{opacity:{low}}}{num(start + 4)}%,{num(end)}%{{opacity:1}}"
            f"{num(min(end + 5, 100))}%,100%{{opacity:{low}}}"
        )
        cls = f"a{name}"
        self.css.append(
            f".{cls}{{animation:{name} {num(cycle)}s ease-in-out infinite}}"
        )
        return cls

    def once(self, delay: float, *, duration: float = 0.6, rise: float = 8) -> str:
        """A class that fades and lifts an element in once, after ``delay`` s."""
        name = "rise" if rise else "fade"
        if not any(rule.startswith(f"@keyframes {name}{{") for rule in self.css):
            if rise:
                frames = f"from{{opacity:0;transform:translateY({num(rise)}px)}}to{{opacity:1}}"
            else:
                frames = "from{opacity:0}to{opacity:1}"
            self.css.append(f"@keyframes {name}{{{frames}}}")
        cls = f"o{name}{round(delay * 100)}"
        rule = (
            f".{cls}{{animation:{name} {num(duration)}s cubic-bezier(.2,.7,.2,1) "
            f"{num(delay)}s both}}"
        )
        if rule not in self.css:
            self.css.append(rule)
        return cls

    def render(self) -> str:
        p = self.palette
        style = "".join(
            [
                f".serif{{font-family:{SERIF}}}.sans{{font-family:{SANS}}}",
                f".mono{{font-family:{MONO}}}",
                f".ink{{fill:{p.ink}}}.muted{{fill:{p.muted}}}.accent{{fill:{p.accent}}}",
                f".kicker{{font:700 14px {SANS};letter-spacing:2.4px;fill:{p.accent}}}",
                *self.css,
                # Respect a reader who asks for less motion: every element is
                # visible in its final state when no animation runs, and the
                # purely decorative moving parts (class "motion") disappear.
                "@media (prefers-reduced-motion:reduce){*{animation:none!important}",
                ".motion{display:none}}",
            ]
        )
        defs = f"<defs>{''.join(self.defs)}</defs>" if self.defs else ""
        return "\n".join(
            [
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" '
                f'height="{self.height}" viewBox="0 0 {self.width} {self.height}" '
                'role="img" aria-labelledby="title desc">',
                f'<title id="title">{esc(self.title)}</title>',
                f'<desc id="desc">{esc(self.description)}</desc>',
                f"<style>{style}</style>",
                *([defs] if defs else []),
                rect(
                    0.5,
                    0.5,
                    self.width - 1,
                    self.height - 1,
                    rx=18,
                    fill=p.card,
                    stroke=p.rule,
                ),
                *self.body,
                "</svg>",
                "",
            ]
        )


def kicker(figure: Figure, label: str, *, y: float = 52) -> None:
    p = figure.palette
    figure.add(
        rect(40, y - 9, 26, 3, fill=p.accent), text(78, y, label.upper(), "kicker")
    )


# --------------------------------------------------------------------------
# Icons


@dataclass(frozen=True)
class Icon:
    slug: str
    title: str
    colour: str
    path: str


def load_icons() -> dict[str, Icon]:
    meta = tomllib.loads((LOGOS / "icons.toml").read_text(encoding="utf-8"))
    icons: dict[str, Icon] = {}
    for slug, entry in sorted(meta.items()):
        svg = (LOGOS / f"{slug}.svg").read_text(encoding="utf-8")
        match = re.search(r'<path d="([^"]+)"', svg)
        if not match or 'viewBox="0 0 24 24"' not in svg:
            raise BuildError(f"logos/{slug}.svg is not a 24 x 24 Simple Icon")
        icons[slug] = Icon(slug, entry["title"], f"#{entry['hex']}", match.group(1))
    return icons


ICON_MIN_CONTRAST = 1.6


def icon_colour(icon: Icon, p: Palette) -> str:
    """The brand colour, or the text colour where the brand colour would all
    but vanish into the card: black on the dark theme, pale yellow or green on
    the light one. Every logo sits beside its name, so it is never the only
    way to tell what it is."""
    return icon.colour if contrast(icon.colour, p.card) >= ICON_MIN_CONTRAST else p.ink


def draw_icon(icon: Icon, p: Palette, x: float, y: float, size: float) -> str:
    scale = size / 24
    return (
        f'<path transform="translate({num(x)} {num(y)}) scale({num(scale)})" '
        f'fill="{icon_colour(icon, p)}" d="{icon.path}"><title>{esc(icon.title)}</title></path>'
    )


def draw_monogram(p: Palette, x: float, y: float, size: float, letters: str) -> str:
    return "".join(
        [
            rect(
                x + 1,
                y + 1,
                size - 2,
                size - 2,
                rx=size * 0.22,
                stroke=p.muted,
                extra='stroke-width="1.6"',
            ),
            text(
                x + size / 2,
                y + size / 2 + size * 0.15,
                letters,
                "mono ink",
                anchor="middle",
                extra=f'font-size="{num(size * 0.42)}" font-weight="700"',
            ),
        ]
    )


# --------------------------------------------------------------------------
# Sources


@dataclass(frozen=True)
class Milestone:
    number: int
    name: str
    real_gpu: bool
    fixes: tuple[str, ...]
    status: str
    release: str | None


@dataclass(frozen=True)
class Track:
    name: str
    note: str
    milestones: tuple[int, ...]


@dataclass(frozen=True)
class Defect:
    id: str
    category: str
    title: str
    milestones: tuple[int, ...]
    inferred: bool
    # Where its fix is recorded, when the plan's "Fixes." lines do not list it.
    recorded_in: str | None


@dataclass(frozen=True)
class Deviation:
    """The milestones a row of docs/deviations.md names in its Status cell."""

    in_place: tuple[int, ...]
    planned: tuple[int, ...]


@dataclass(frozen=True)
class Sources:
    as_of: str
    milestones: tuple[Milestone, ...]
    before_tracks: tuple[int, ...]
    tracks: tuple[Track, ...]
    after_tracks: tuple[int, ...]
    defects: tuple[Defect, ...]
    deviations: dict[str, Deviation]
    figures: tuple[dict[str, Any], ...]
    comparisons: tuple[dict[str, Any], ...]
    stack: tuple[dict[str, Any], ...]
    icons: dict[str, Icon]
    example: Result
    example_markdown: str
    # The result files, once showcase.toml switches figure 7 to them.
    results: charts.Report | None

    def milestone(self, number: int) -> Milestone:
        return next(m for m in self.milestones if m.number == number)

    @property
    def done(self) -> tuple[Milestone, ...]:
        return tuple(m for m in self.milestones if m.status == "done")

    @property
    def current(self) -> tuple[Milestone, ...]:
        return tuple(m for m in self.milestones if m.status == "current")

    @property
    def releases(self) -> tuple[str, ...]:
        """The release tags, oldest first: the tracks close their milestones
        out of numerical order."""
        tags = (m.release for m in self.milestones if m.release)
        return tuple(sorted(tags, key=lambda tag: tuple(map(int, tag[1:].split(".")))))


_DEFECT_ID = r"[RAPSQ]\d+"


def _expand(ids: str) -> list[str]:
    """A range such as ``A1``, en dash, ``A5`` and ``R4 (in part)`` become their IDs."""
    found: list[str] = []
    for match in re.finditer(rf"({_DEFECT_ID})(?:\s*[\u2013-]\s*({_DEFECT_ID}))?", ids):
        first, last = match.group(1), match.group(2)
        if last is None:
            found.append(first)
            continue
        letter = first[0]
        found.extend(f"{letter}{n}" for n in range(int(first[1:]), int(last[1:]) + 1))
    return found


def read_milestone_plan() -> list[tuple[int, str, bool, tuple[str, ...]]]:
    plan = (ROOT / "plans" / "02-milestones.md").read_text(encoding="utf-8")
    rows = re.findall(
        r"^\| (\d+) \| ([^|]+?) \| [^|]+ \| ([^|]+?) \|$", plan, re.MULTILINE
    )
    sections = re.split(r"^## (\d+)\. .*$", plan, flags=re.MULTILINE)
    fixes: dict[int, tuple[str, ...]] = {}
    for number, body in zip(sections[1::2], sections[2::2], strict=True):
        line = re.search(r"^\*\*Fixes\.\*\* (.+)$", body, re.MULTILINE)
        fixes[int(number)] = tuple(_expand(line.group(1))) if line else ()
    if not rows:
        raise BuildError("plans/02-milestones.md: no milestone table found")
    return [
        (int(n), name.strip(), not gpu.strip().startswith("No"), fixes.get(int(n), ()))
        for n, name, gpu in rows
    ]


def read_defect_register() -> list[tuple[str, str, bool]]:
    """Each defect's ID, category and whether its row says it is inferred."""
    analysis = (ROOT / "plans" / "00-reference-analysis.md").read_text(encoding="utf-8")
    section = analysis.split("## 5. Defect and gap register", 1)[1].split("\n## 6.", 1)[
        0
    ]
    found: list[tuple[str, str, bool]] = []
    category = ""
    for line in section.splitlines():
        heading = re.match(r"^### (.+)$", line)
        if heading:
            category = heading.group(1).strip()
        row = re.match(rf"^\| ({_DEFECT_ID}) \|", line)
        if row:
            found.append((row.group(1), category, "[inferred]" in line))
    if not found:
        raise BuildError("plans/00-reference-analysis.md: no defect register found")
    return found


def read_deviations() -> dict[str, Deviation]:
    register = (ROOT / "docs" / "deviations.md").read_text(encoding="utf-8")
    found: dict[str, Deviation] = {}
    for line in register.splitlines():
        row = re.match(r"^\| (V\d+) \|", line)
        if not row:
            continue
        status = line.rstrip().removesuffix("|").rsplit("|", 1)[1]
        named: dict[str, set[int]] = {"In place": set(), "Planned": set()}
        for part in re.split(r"(?=In place|Planned)", status):
            state = next((s for s in named if part.startswith(s)), None)
            if state:
                for numbers_ in re.findall(r"milestones? (\d+(?:, \d+)*)", part):
                    named[state].update(int(n) for n in numbers_.split(","))
        found[row.group(1)] = Deviation(
            tuple(sorted(named["In place"])), tuple(sorted(named["Planned"]))
        )
    return found


def load_sources() -> Sources:
    data = tomllib.loads((ASSETS / "showcase.toml").read_text(encoding="utf-8"))
    status = {int(m["number"]): m for m in data["milestone"]}
    milestones: list[Milestone] = []
    for number, name, real_gpu, fixes in read_milestone_plan():
        entry = status.get(number)
        if entry is None:
            raise BuildError(f"showcase.toml: no status for milestone {number}")
        if entry["status"] not in ("done", "current", "planned"):
            raise BuildError(f"showcase.toml: milestone {number}: unknown status")
        milestones.append(
            Milestone(
                number,
                name,
                real_gpu,
                fixes,
                entry["status"],
                entry.get("release"),
            )
        )
    milestone_numbers = [m.number for m in milestones]
    if sorted(status) != milestone_numbers:
        raise BuildError("showcase.toml: milestones differ from plans/02-milestones.md")

    layout = data["tracks"]
    tracks = tuple(
        Track(t["name"], t["note"], tuple(t["milestones"])) for t in layout["parallel"]
    )
    placed = [*layout["before"], *layout["after"]]
    placed += [n for track in tracks for n in track.milestones]
    if sorted(placed) != milestone_numbers:
        raise BuildError("showcase.toml [tracks]: each milestone must appear once")
    titles: dict[str, str] = data["defects"]
    fixed_by: dict[str, list[int]] = {}
    for m in milestones:
        for defect in m.fixes:
            fixed_by.setdefault(defect, []).append(m.number)
    recorded_in: dict[str, str] = {}
    for extra in data.get("extra_fix", []):
        if extra["defect"] not in fixed_by:
            recorded_in[extra["defect"]] = extra["recorded_in"]
        fixed_by.setdefault(extra["defect"], []).append(int(extra["milestone"]))
    register = read_defect_register()
    ids = [defect for defect, _, _ in register]
    if sorted(ids) != sorted(titles):
        missing = sorted(set(ids) - set(titles))
        unknown = sorted(set(titles) - set(ids))
        raise BuildError(
            f"showcase.toml [defects]: missing {missing}, unknown {unknown}"
        )
    unknown_fixes = sorted(set(fixed_by) - set(ids))
    if unknown_fixes:
        raise BuildError(f"fixes name defects not in the register: {unknown_fixes}")
    defects = tuple(
        Defect(
            defect,
            category,
            titles[defect],
            tuple(sorted(set(fixed_by.get(defect, [])))),
            inferred,
            recorded_in.get(defect),
        )
        for defect, category, inferred in register
    )

    deviations = read_deviations()
    for row in data["comparison"]:
        for deviation in row["deviations"]:
            found = deviations.get(deviation)
            if found is None or not (found.in_place or found.planned):
                raise BuildError(
                    f"docs/deviations.md: {deviation} has no status with a milestone"
                )
        unknown = sorted(set(row.get("defects", [])) - set(ids))
        if unknown:
            raise BuildError(f"showcase.toml [[comparison]]: unknown defects {unknown}")

    icons = load_icons()
    for entry in data["stack"]:
        if "icon" in entry and entry["icon"] not in icons:
            raise BuildError(f"showcase.toml: no logo {entry['icon']!r} in logos/")

    from_results = data["benchmarks_figure"]["from_results"]
    if not isinstance(from_results, bool):
        raise BuildError(
            "showcase.toml [benchmarks_figure]: from_results must be true or false"
        )

    example = Result.model_validate_json(EXAMPLE.read_text(encoding="utf-8"))
    return Sources(
        as_of=data["as_of"],
        milestones=tuple(milestones),
        before_tracks=tuple(layout["before"]),
        tracks=tracks,
        after_tracks=tuple(layout["after"]),
        defects=defects,
        deviations=deviations,
        figures=tuple(data["figure"]),
        comparisons=tuple(data["comparison"]),
        stack=tuple(data["stack"]),
        icons=icons,
        example=example,
        example_markdown=to_markdown(example.elements),
        results=charts.load(ROOT) if from_results else None,
    )


def defect_status(defect: Defect, sources: Sources) -> str:
    """Fixed, partly fixed, in a current milestone, planned or not scheduled.
    Nothing counts as fixed until a milestone that fixes it is done."""
    if not defect.milestones:
        return "unscheduled"
    states = [sources.milestone(n).status for n in defect.milestones]
    if all(s == "done" for s in states):
        return "done"
    if "done" in states:
        return "partly"
    if "current" in states:
        return "current"
    return "planned"


def combined_status(sources: Sources, numbers_: Iterable[int]) -> str:
    """The status of something that needs all of these milestones."""
    states = {sources.milestone(n).status for n in numbers_}
    if states == {"done"}:
        return "done"
    return "current" if "current" in states else "planned"


def listed(items: Sequence[str]) -> str:
    """Items as English lists them: "a", "a and b", "a, b and c"."""
    if len(items) < 2:
        return "".join(items)
    return f"{', '.join(items[:-1])} and {items[-1]}"


def numbered(numbers_: Sequence[int]) -> str:
    """Ascending numbers as English, runs of three or more as ranges: "1 to 3
    and 7"."""
    runs: list[list[int]] = []
    for number in numbers_:
        if runs and number == runs[-1][-1] + 1:
            runs[-1].append(number)
        else:
            runs.append([number])
    items: list[str] = []
    for run in runs:
        if len(run) > 2:
            items.append(f"{run[0]} to {run[-1]}")
        else:
            items.extend(map(str, run))
    return listed(items)


# What the words for a milestone's status are.
MILESTONE_WORDS = {"done": "done", "current": "current", "planned": "planned"}


# --------------------------------------------------------------------------
# Status glyphs, shared by several figures


def glyph(p: Palette, status: str, cx: float, cy: float, r: float = 7) -> str:
    """A status mark that does not rely on colour alone: a tick (done), a half
    disc (partly), a ring with a dot (current), a ring (planned) or a dash."""
    if status == "done":
        return (
            f'<circle cx="{num(cx)}" cy="{num(cy)}" r="{num(r)}" fill="{p.done}"/>'
            f'<path d="M{num(cx - r * 0.45)} {num(cy + r * 0.02)}l{num(r * 0.32)} '
            f'{num(r * 0.32)} {num(r * 0.6)}-{num(r * 0.62)}" fill="none" '
            f'stroke="{p.card}" stroke-width="{num(r * 0.3)}" stroke-linecap="round" '
            'stroke-linejoin="round"/>'
        )
    if status == "current":
        return (
            f'<circle cx="{num(cx)}" cy="{num(cy)}" r="{num(r - 0.9)}" fill="none" '
            f'stroke="{p.accent}" stroke-width="1.8"/>'
            f'<circle cx="{num(cx)}" cy="{num(cy)}" r="{num(r * 0.36)}" fill="{p.accent}"/>'
        )
    if status == "partly":
        return (
            f'<circle cx="{num(cx)}" cy="{num(cy)}" r="{num(r - 0.9)}" fill="none" '
            f'stroke="{p.accent}" stroke-width="1.8"/>'
            f'<path d="M{num(cx)} {num(cy - r + 0.9)}a{num(r - 0.9)} {num(r - 0.9)} 0 0 1 0 '
            f'{num(2 * r - 1.8)}z" fill="{p.accent}"/>'
        )
    if status == "planned":
        return (
            f'<circle cx="{num(cx)}" cy="{num(cy)}" r="{num(r - 0.9)}" fill="none" '
            f'stroke="{p.planned}" stroke-width="1.8"/>'
        )
    return (
        f'<line x1="{num(cx - r * 0.7)}" y1="{num(cy)}" x2="{num(cx + r * 0.7)}" '
        f'y2="{num(cy)}" stroke="{p.planned}" stroke-width="2.2" stroke-linecap="round"/>'
    )


def milestone_tag(numbers: Iterable[int]) -> str:
    return " · ".join(f"M{n}" for n in numbers)


# --------------------------------------------------------------------------
# The figures


def hero(sources: Sources, p: Palette) -> Figure:
    # The targets are the Modal target (milestone 6) and the Kubernetes target
    # (milestones 7 to 9): each planned until its milestones are done.
    kubernetes_built = combined_status(sources, (7, 8, 9)) == "done"
    modal_built = sources.milestone(6).status == "done"
    targets_words = "two targets" if kubernetes_built else "two planned targets"
    targets_alt = targets_words
    if kubernetes_built and modal_built:
        targets_chip = "Kubernetes or Modal"
    elif kubernetes_built:
        targets_chip = "Modal target planned"
        targets_alt += ", Kubernetes proven on kind and Modal planned"
    else:
        targets_chip = "two targets planned"
    f = Figure(
        p,
        WIDTH,
        440,
        "slm-ocr-pipeline",
        "A document page is scanned; its regions are found and outlined, and "
        "Markdown and JSON elements come out. Documents in, Markdown and typed "
        "elements out, with small open-weight models.",
        alt="slm-ocr-pipeline. Documents in, Markdown and typed elements out, with "
        f"small open-weight models; one contract, {targets_alt}. An animated page "
        "is scanned, its regions are outlined, and Markdown and JSON come out.",
    )
    kicker(f, "Open-weight document parsing · self-hosted")
    f.add(
        text(
            38,
            160,
            "slm-ocr-pipeline",
            "serif ink",
            extra='font-size="74" font-weight="600" letter-spacing="-1"',
        ),
        rect(40, 184, 120, 4, fill=p.accent, extra=f'class="{f.once(0.2, rise=0)}"'),
        text(
            40,
            236,
            "Documents in. Markdown and typed elements out.",
            "serif muted",
            extra='font-size="27" font-style="italic"',
        ),
        text(
            40,
            272,
            f"Small open-weight models; one contract, {targets_words}.",
            "serif muted",
            extra='font-size="27" font-style="italic"',
        ),
    )
    x = 40.0
    for chip in (
        "PDF · PNG · JPEG",
        "two-stage or single-stage",
        targets_chip,
    ):
        w = width_of(chip, 15) + 30
        f.add(
            rect(x, 318, w, 34, rx=17, stroke=p.rule, extra='stroke-width="1.5"'),
            text(
                x + w / 2,
                340,
                chip,
                "sans ink",
                anchor="middle",
                extra='font-size="15"',
            ),
        )
        x += w + 10
    pulse = f.keyframes("0%,100%{opacity:1}50%{opacity:.25}")
    f.css.append(f".pulse{{animation:{pulse} 2.4s ease-in-out infinite}}")
    released = f"{sources.releases[-1]} released"
    status = released
    if sources.current:
        status += " · current: "
        status += " · ".join(f"{m.number}, {m.name}" for m in sources.current)
    # The line ends before the drawing of the page: too many names become numbers.
    if 60 + width_of(status, 16) > 712:
        numbers_ = listed([str(m.number) for m in sources.current])
        status = f"{released} · current: milestones {numbers_}"
    f.add(
        f'<circle cx="46" cy="393" r="5" fill="{p.accent}" class="pulse"/>',
        text(60, 398, status, "sans muted", extra='font-size="16"'),
    )

    # The page, its regions, the scan and the output.
    cycle = 7.0
    px, py, pw, ph = 712.0, 52.0, 232.0, 330.0
    f.defs.append(
        f'<linearGradient id="beam" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{p.accent}" stop-opacity="0"/>'
        f'<stop offset=".5" stop-color="{p.accent}" stop-opacity=".32"/>'
        f'<stop offset="1" stop-color="{p.accent}" stop-opacity="0"/></linearGradient>'
        f'<clipPath id="pageclip"><rect x="{num(px)}" y="{num(py)}" width="{num(pw)}" '
        f'height="{num(ph)}" rx="6"/></clipPath>'
    )
    f.add(
        rect(px + 6, py + 8, pw, ph, rx=6, fill=p.rule, extra='opacity=".6"'),
        rect(px, py, pw, ph, rx=6, fill=p.page, stroke=p.rule),
    )
    bars = [
        (24, 24, 150, 14, 0.8),
        (24, 52, 92, 9, 0.6),
        *[(24, 72 + 14 * i, w, 6, 0.4) for i, w in enumerate((190, 184, 190, 122))],
        (24, 252 + 0, 0, 0, 0),
    ]
    for bx, by, bw, bh, op in bars:
        if bw:
            f.add(
                rect(
                    px + bx,
                    py + by,
                    bw,
                    bh,
                    rx=2,
                    fill=p.muted,
                    extra=f'opacity="{num(op)}"',
                )
            )
    # A table and a figure with its caption.
    tx, ty = px + 24, py + 134
    f.add(rect(tx, ty, 190, 66, rx=3, stroke=p.faint, extra='stroke-width="1.5"'))
    for i in (1, 2):
        f.add(
            f'<line x1="{num(tx)}" y1="{num(ty + 22 * i)}" x2="{num(tx + 190)}" '
            f'y2="{num(ty + 22 * i)}" stroke="{p.faint}" stroke-width="1.2"/>'
        )
    for i in (1, 2):
        f.add(
            f'<line x1="{num(tx + 63 * i)}" y1="{num(ty)}" x2="{num(tx + 63 * i)}" '
            f'y2="{num(ty + 66)}" stroke="{p.faint}" stroke-width="1.2"/>'
        )
    fx, fy = px + 24, py + 216
    f.add(
        rect(fx, fy, 110, 72, rx=3, fill=p.faint, extra='opacity=".7"'),
        f'<path d="M{num(fx + 8)} {num(fy + 64)}l28-30 20 18 16-12 30 24z" '
        f'fill="{p.muted}" opacity=".55"/>',
        f'<circle cx="{num(fx + 84)}" cy="{num(fy + 18)}" r="8" fill="{p.muted}" opacity=".5"/>',
    )
    for i, w in enumerate((70, 62, 48)):
        f.add(
            rect(
                px + 146,
                fy + 10 + 14 * i,
                w,
                6,
                rx=2,
                fill=p.muted,
                extra='opacity=".4"',
            )
        )
    f.add(rect(px + 24, py + 306, 60, 5, rx=2, fill=p.muted, extra='opacity=".35"'))

    cat = p.categories
    regions = [
        (19, 19, 160, 24, cat[0], False),
        (19, 47, 102, 19, cat[0], False),
        (19, 67, 200, 54, cat[1], False),
        (19, 129, 200, 76, cat[2], False),
        (19, 211, 120, 82, cat[3], False),
        (141, 219, 82, 46, cat[4], False),
        (19, 301, 70, 15, p.planned, True),
    ]
    for rx_, ry, rw, rh, colour, dashed in regions:
        start = 3 + (ry + rh / 2) / ph * 42
        dash = ' stroke-dasharray="4 3"' if dashed else ""
        f.add(
            rect(
                px + rx_,
                py + ry,
                rw,
                rh,
                rx=4,
                fill=colour,
                stroke=colour,
                extra=f'fill-opacity=".1" stroke-width="2"{dash} '
                f'class="{f.phase(start, 88, cycle=cycle, dim=0.3)}"',
            )
        )
    scan = f.keyframes(
        f"0%{{transform:translateY(-40px);opacity:0}}3%{{opacity:1}}"
        f"45%{{transform:translateY({num(ph)}px);opacity:1}}"
        f"48%,100%{{transform:translateY({num(ph)}px);opacity:0}}"
    )
    f.css.append(f".scan{{animation:{scan} {num(cycle)}s linear infinite}}")
    f.add(
        f'<g clip-path="url(#pageclip)"><g class="scan motion">'
        f"{rect(px, py - 20, pw, 40, fill='url(#beam)')}"
        f'<line x1="{num(px)}" y1="{num(py)}" x2="{num(px + pw)}" y2="{num(py)}" '
        f'stroke="{p.accent}" stroke-width="1.5" opacity=".8"/></g></g>'
    )
    # The arrow and the output card.
    flow = f.keyframes("to{stroke-dashoffset:-20}")
    f.css.append(f".flow{{animation:{flow} 1s linear infinite}}")
    f.add(
        f'<path d="M956 217h26" stroke="{p.muted}" stroke-width="2" '
        f'stroke-dasharray="5 5" class="flow"/>',
        f'<path d="M980 211l7 6-7 6" fill="none" stroke="{p.muted}" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round"/>',
    )
    ox, oy = 994.0, 88.0
    f.add(rect(ox, oy, 172, 258, rx=10, fill=p.code_bg, stroke=p.rule))
    for i, colour in enumerate(("#FF5F57", "#FEBC2E", "#28C840")):
        f.add(
            f'<circle cx="{num(ox + 16 + 13 * i)}" cy="{num(oy + 16)}" r="4" '
            f'fill="{colour}" opacity=".85"/>'
        )
    lines = [
        ("# Quarterly report", p.code_string),
        ("## Results", p.code_string),
        ("Output rose in", p.code_ink),
        ("every region.", p.code_ink),
        ("", p.code_ink),
        ("| Region |", p.code_ink),
        ("|--------|", p.code_muted),
        ("| North  |", p.code_ink),
        ("", p.code_ink),
        ('{"type": "table",', p.code_key),
        (' "page": 1,', p.code_key),
        (' "status": "succeeded"}', p.code_key),
    ]
    for i, (line, colour) in enumerate(lines):
        if not line:
            continue
        cls = f.phase(50 + i * 2.6, 88, cycle=cycle, dim=0.3)
        f.add(
            text(
                ox + 14,
                oy + 46 + i * 17.5,
                line,
                f"mono {cls}",
                extra=f'font-size="11" fill="{colour}" xml:space="preserve"',
            )
        )
    return f


def numbers(sources: Sources, p: Palette) -> Figure:
    tiles: list[tuple[str, str, str, str]] = [
        (str(t["value"]), str(t["label"]), str(t["detail"]), str(t["source"]))
        for t in sources.figures
    ]
    tiles.append(
        (
            str(len(sources.deviations)),
            "deviations from the reference",
            "each with what it does instead, and why",
            "Counted from the rows of docs/deviations.md",
        )
    )
    f = Figure(
        p,
        WIDTH,
        250,
        "By the numbers",
        "; ".join(
            f"{v} {label} ({detail}; source: {src})" for v, label, detail, src in tiles
        ),
        alt="By the numbers, each measured or counted: "
        + "; ".join(f"{v} {label} ({detail})" for v, label, detail, _ in tiles)
        + ".",
    )
    kicker(f, f"By the numbers · measured, with sources · as of {sources.as_of}")
    w = (WIDTH - 80 - 3 * 20) / 4
    for i, (value, label, detail, _source) in enumerate(tiles):
        x = 40 + i * (w + 20)
        cls = f.once(0.1 + i * 0.12)
        size = 50 if len(value) <= 7 else 40
        f.add(
            f'<g class="{cls}">',
            f'<line x1="{num(x)}" y1="82" x2="{num(x)}" y2="214" stroke="{p.rule}" '
            'stroke-width="2"/>',
            text(
                x + 18,
                136,
                value,
                "serif ink",
                extra=f'font-size="{size}" font-weight="600"',
            ),
            text(
                x + 18, 168, label, "sans ink", extra='font-size="16" font-weight="600"'
            ),
        )
        for j, line in enumerate(wrap(detail, int((w - 24) / 7.2))):
            f.add(
                text(x + 18, 192 + j * 19, line, "sans muted", extra='font-size="14"')
            )
        f.add("</g>")
    return f


def wrap(content: str, width: int) -> list[str]:
    words = content.split()
    lines: list[str] = []
    line = ""
    for word in words:
        if line and len(line) + 1 + len(word) > width:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    if line:
        lines.append(line)
    return lines


PIPELINE_STEPS = (
    ("Document", "PDF, PNG or JPEG", "checked by signature"),
    ("Page triage", "signals per page", "every page goes on"),
    ("Layout", "PP-DocLayoutV3", "ONNX Runtime, CPU"),
    ("Recognition", "a request per region", "through the engine"),
    ("Assembly", "typed elements", "in reading order"),
    ("Output", "Markdown, plus", "result.v1 JSON"),
)


def pipeline(sources: Sources, p: Palette) -> Figure:
    # Milestone 3 builds the pipeline, whichever milestone is current.
    built = sources.milestone(3).status
    built_words = "built in" if built == "done" else "planned for"
    fixes: dict[str, str] = {}
    for name in ("R8", "R9", "S3", "P1"):
        defect = next(d for d in sources.defects if d.id == name)
        fixes[name] = defect_status(defect, sources)

    def fixing(*names: str) -> str:
        done = all(fixes[name] == "done" for name in names)
        return f"{'fixes' if done else 'will fix'} {listed(names)}"

    f = Figure(
        p,
        WIDTH,
        500,
        "The pipeline",
        "Six steps from left to right: document, page triage, layout detection, "
        "recognition, assembly, output. Single-stage recognisers skip layout "
        "detection and read the whole page. A failed region becomes a failed "
        "element; the pipeline writes no file and contacts no host but the engine; "
        "one limit holds the recognition requests in flight.",
        alt=f"Figure 1, the pipeline, {built_words} milestone 3. Six steps, left to "
        "right: document (PDF, PNG or JPEG, checked by signature), page triage "
        "(signals per page; every page goes on), layout (PP-DocLayoutV3 on ONNX "
        "Runtime, CPU), recognition (a request per region, through the engine), "
        "assembly (typed elements in reading order) and output (Markdown plus "
        "result.v1 JSON). A single-stage recogniser skips layout and reads the whole "
        "page. Below, three guarantees: a failed region is a failed element "
        f"({fixing('R8')}); no file written and no host contacted but the engine "
        f"({fixing('R9', 'S3')}); one limit on requests in flight ({fixing('P1')}).",
    )
    kicker(f, f"Fig. 1 · The pipeline · {built_words} milestone 3")
    cycle = 8.0
    node_w, gap, top, node_h = 170.0, 12.0, 150.0, 132.0
    centres = [60 + i * (node_w + gap) + node_w / 2 for i in range(len(PIPELINE_STEPS))]
    conveyor = 338.0
    travel = 0.85
    for i, (name, first, second) in enumerate(PIPELINE_STEPS):
        x = 60 + i * (node_w + gap)
        lit_at = travel * 100 * i / (len(PIPELINE_STEPS) - 1)
        lit = f.keyframes(
            f"0%,{num(lit_at)}%{{opacity:0}}{num(lit_at + 2)}%{{opacity:1}}"
            f"{num(lit_at + 13)}%,100%{{opacity:0}}"
        )
        f.css.append(
            f".lit{i}{{opacity:0;animation:{lit} {num(cycle)}s linear infinite}}"
        )
        f.add(
            rect(
                x,
                top,
                node_w,
                node_h,
                rx=12,
                fill=p.page,
                stroke=p.rule,
                extra='stroke-width="1.5"',
            ),
            rect(
                x,
                top,
                node_w,
                node_h,
                rx=12,
                fill=p.accent_soft,
                stroke=p.accent,
                extra=f'stroke-width="2" class="lit{i}"',
            ),
            text(
                x + 16,
                top + 28,
                f"0{i + 1}",
                "mono accent",
                extra='font-size="14" font-weight="700"',
            ),
            text(
                x + 16,
                top + 60,
                name,
                "serif ink",
                extra='font-size="23" font-weight="600"',
            ),
            text(x + 16, top + 86, first, "sans muted", extra='font-size="14"'),
            text(x + 16, top + 105, second, "sans muted", extra='font-size="14"'),
            f'<line x1="{num(centres[i])}" y1="{num(top + node_h)}" x2="{num(centres[i])}" '
            f'y2="{num(conveyor - 8)}" stroke="{p.faint}" stroke-width="1.5" '
            'stroke-dasharray="2 4"/>',
            f'<circle cx="{num(centres[i])}" cy="{num(conveyor)}" r="5" fill="{p.card}" '
            f'stroke="{p.muted}" stroke-width="1.5"/>',
        )
    # Single-stage: from triage straight to recognition.
    a, b = centres[1], centres[3]
    f.add(
        f'<path d="M{num(a)} {num(top - 4)}C{num(a)} 96 {num(b)} 96 {num(b)} {num(top - 8)}" '
        f'fill="none" stroke="{p.muted}" stroke-width="1.6" stroke-dasharray="6 5"/>',
        f'<path d="M{num(b - 6)} {num(top - 15)}l6 8 6-8" fill="none" stroke="{p.muted}" '
        'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>',
        text(
            (a + b) / 2,
            94,
            "single-stage: the whole page, no layout step",
            "sans muted",
            anchor="middle",
            extra='font-size="14.5" font-style="italic"',
        ),
    )
    f.add(
        f'<line x1="{num(centres[0])}" y1="{num(conveyor)}" x2="{num(centres[-1])}" '
        f'y2="{num(conveyor)}" stroke="{p.rule}" stroke-width="3" stroke-linecap="round"/>'
    )
    # Three packets: a page, then its regions, then the output.
    step = node_w + gap
    legs = [(0, 2, 0, 34), (2, 4, 34, 68), (4, 5, 68, 85)]
    shapes = [
        rect(-9, -12, 18, 24, rx=3, fill=p.accent)
        + f'<path d="M-4-5h8M-4 0h8M-4 5h5" stroke="{p.card}" stroke-width="1.6"/>',
        "".join(
            rect(-12 + 9 * k, -4 - 5 * (k % 2), 7, 7, rx=1.5, fill=p.categories[k])
            for k in range(3)
        ),
        rect(-10, -12, 20, 24, rx=3, fill=p.done)
        + f'<path d="M-5-5h10M-5 0h10M-5 5h6" stroke="{p.card}" stroke-width="1.6"/>',
    ]
    for (first, last, start, end), shape in zip(legs, shapes, strict=True):
        x0, x1 = first * step, last * step
        name = f.keyframes(
            f"0%,{num(max(start - 1, 0))}%{{opacity:0;transform:translateX({num(x0)}px)}}"
            f"{num(start + 1)}%{{opacity:1;transform:translateX({num(x0)}px)}}"
            f"{num(end)}%{{opacity:1;transform:translateX({num(x1)}px)}}"
            f"{num(end + 2)}%,100%{{opacity:0;transform:translateX({num(x1)}px)}}"
        )
        f.css.append(f".leg{start}{{animation:{name} {num(cycle)}s linear infinite}}")
        f.add(
            f'<g transform="translate({num(centres[0])} {num(conveyor)})">'
            f'<g class="leg{start} motion">{shape}</g></g>'
        )
    guarantees = [
        (
            "A failed region is a failed element",
            f"never an empty success · {fixing('R8')}",
        ),
        (
            "No file written, no host but the engine",
            f"nothing left behind · {fixing('R9', 'S3')}",
        ),
        ("One limit on requests in flight", f"shared by every parse · {fixing('P1')}"),
    ]
    col = (WIDTH - 80) / 3
    for i, (claim, note) in enumerate(guarantees):
        x = 40 + i * col
        f.add(
            rect(x, 392, 4, 52, rx=2, fill=p.accent),
            text(
                x + 18,
                414,
                claim,
                "sans ink",
                extra='font-size="16.5" font-weight="600"',
            ),
            text(x + 18, 437, note, "sans muted", extra='font-size="14.5"'),
        )
    f.add(
        text(
            40,
            478,
            "Two-stage shown. The same interface runs single-stage recognisers "
            "(milestone 3, task 3.6).",
            "sans muted",
            extra='font-size="13.5"',
        )
    )
    return f


def output(sources: Sources, p: Palette) -> Figure:
    result = sources.example
    f = Figure(
        p,
        WIDTH,
        640,
        "One result",
        "Page 1 of the contract's example result, drawn from the bounding boxes "
        "of its elements and labelled with their types, beside the Markdown the "
        "pipeline renders from those elements and one element as JSON. The example "
        "is written by hand to show the contract; it is not pipeline output.",
        alt="Figure 2, one result, from the contract's hand-written example, not "
        "pipeline output. Page 1 is drawn from its elements' bounding boxes: a page "
        "header, the title Quarterly report, a section heading, a paragraph, a list "
        "item, a table, a caption, a footnote and a page number, each labelled with "
        "its type. Beside it, the Markdown the pipeline renders from those elements, "
        "and the title element as JSON with its id, type, page, bounding box, reading "
        "order, status, text, layout label and confidence.",
    )
    kicker(f, "Fig. 2 · One result: the elements on the page, and the Markdown")
    page = result.pages[0]
    ph = 500.0
    pw = ph * page.width / page.height
    px, py = 40.0, 84.0
    f.add(
        rect(
            px, py, pw, ph, rx=4, fill=p.page, stroke=p.rule, extra='stroke-width="1.5"'
        )
    )
    colours = {
        "title": p.categories[0],
        "section_heading": p.categories[0],
        "paragraph": p.categories[1],
        "list_item": p.categories[1],
        "table": p.categories[2],
        "figure": p.categories[3],
        "caption": p.categories[4],
        "footnote": p.categories[4],
    }
    furniture = {"page_header", "page_footer", "page_number"}
    elements = [e for e in result.elements if e.page == page.number]
    label_x = px + pw + 40
    last_label_y = -100.0
    for order, element in enumerate(sorted(elements, key=lambda e: e.reading_order)):
        x0, y0, x1, y1 = element.bounding_box
        bx, by = px + x0 * pw, py + y0 * ph
        bw, bh = (x1 - x0) * pw, (y1 - y0) * ph
        kind = element.type.value
        colour = colours.get(kind, p.planned)
        dashed = ' stroke-dasharray="4 3"' if kind in furniture else ""
        cls = f.once(0.3 + order * 0.18, rise=0)
        f.add(f'<g class="{cls}">')
        f.add(
            rect(
                bx,
                by,
                bw,
                bh,
                rx=3,
                fill=colour,
                stroke=colour,
                extra=f'fill-opacity=".09" stroke-width="1.6"{dashed}',
            )
        )
        content = element.text or ""
        if kind == "table":
            cells = re.findall(r"<t[hd]>([^<]*)</t[hd]>", content)
            for k, cell in enumerate(cells):
                cy = by + 8 + (k + 0.6) * min(18, (bh - 12) / max(len(cells), 1))
                if k:
                    f.add(
                        f'<line x1="{num(bx + 6)}" y1="{num(cy - 13)}" '
                        f'x2="{num(bx + bw - 6)}" y2="{num(cy - 13)}" stroke="{p.faint}"/>'
                    )
                weight = ' font-weight="700"' if k == 0 else ""
                f.add(
                    text(bx + 10, cy, cell, "sans ink", extra=f'font-size="11"{weight}')
                )
        elif content:
            style = {
                "title": ("serif ink", 'font-size="19" font-weight="700"'),
                "section_heading": ("serif ink", 'font-size="14" font-weight="700"'),
                "list_item": ("sans ink", 'font-size="11"'),
                "caption": ("sans muted", 'font-size="10.5" font-style="italic"'),
            }.get(
                kind,
                ("sans muted" if kind in furniture else "sans ink", 'font-size="10.5"'),
            )
            shown = f"• {content}" if kind == "list_item" else content
            anchor = "middle" if kind == "page_number" else None
            tx = bx + bw / 2 if anchor else bx + 6
            f.add(
                text(
                    tx, by + bh / 2 + 4, shown, style[0], anchor=anchor, extra=style[1]
                )
            )
        # A leader line to the label on the right.
        ly = max(by + bh / 2, last_label_y + 24)
        last_label_y = ly
        f.add(
            f'<path d="M{num(bx + bw)} {num(by + bh / 2)}H{num(px + pw + 14)}'
            f'L{num(label_x - 8)} {num(ly)}" fill="none" stroke="{colour}" '
            f'stroke-width="1.2" opacity=".8"/>',
            f'<circle cx="{num(bx + bw)}" cy="{num(by + bh / 2)}" r="2.5" fill="{colour}"/>',
            text(label_x, ly + 5, kind, "mono ink", extra='font-size="14"'),
            text(
                label_x + width_of(kind, 14, "mono") + 8,
                ly + 5,
                f"{element.id} · furniture" if kind in furniture else element.id,
                "sans muted",
                extra='font-size="13"',
            ),
        )
        f.add("</g>")

    # The Markdown and one element.
    cx, cw = 690.0, 470.0
    md_lines = sources.example_markdown.rstrip("\n").split("\n")
    shown = md_lines[:16]
    # Blank lines take half a line, so more of the Markdown fits.
    offsets: list[float] = []
    offset = 0.0
    for line in shown:
        offsets.append(offset)
        offset += 18 if line else 8
    panel_h = 46 + offset
    f.add(
        rect(cx, py, cw, panel_h, rx=12, fill=p.code_bg, stroke=p.rule),
        text(
            cx + 20,
            py + 30,
            "MARKDOWN · to_markdown(elements)",
            "sans",
            extra=f'font-size="12.5" font-weight="700" letter-spacing="1.6" '
            f'fill="{p.code_muted}"',
        ),
    )
    limit = int((cw - 40) / 8.1)
    for i, line in enumerate(shown):
        clipped = line if len(line) <= limit else line[: limit - 1] + "…"
        colour = p.code_string if line.startswith("#") else p.code_ink
        if line.startswith(("<!--", "$$", "```")):
            colour = p.code_muted
        cls = f.once(1.0 + i * 0.08, rise=0)
        if not line:
            continue
        f.add(
            text(
                cx + 20,
                py + 58 + offsets[i],
                clipped,
                f"mono {cls}",
                extra=f'font-size="13.5" fill="{colour}" xml:space="preserve"',
            )
        )
    title = next(e for e in elements if e.type.value == "title")
    record = json.loads(title.model_dump_json(exclude_none=True))
    jy = py + panel_h + 20
    json_lines = ["{"]
    keys = list(record)
    for k, key in enumerate(keys):
        value = json.dumps(record[key], separators=(", ", ": "))
        comma = "," if k < len(keys) - 1 else ""
        json_lines.append(f'  "{key}": {value}{comma}')
    json_lines.append("}")
    f.add(
        rect(
            cx, jy, cw, 46 + 17 * len(json_lines), rx=12, fill=p.code_bg, stroke=p.rule
        ),
        text(
            cx + 20,
            jy + 30,
            f"ONE ELEMENT · {title.id}",
            "sans",
            extra=f'font-size="12.5" font-weight="700" letter-spacing="1.6" '
            f'fill="{p.code_muted}"',
        ),
    )
    for i, line in enumerate(json_lines):
        match = re.match(r'^(\s*)("[^"]+")(: )(.*)$', line)
        y = jy + 56 + i * 17
        if match:
            f.add(
                f'<text x="{num(cx + 20)}" y="{num(y)}" class="mono" font-size="13" '
                f'xml:space="preserve"><tspan fill="{p.code_ink}">{esc(match.group(1))}</tspan>'
                f'<tspan fill="{p.code_key}">{esc(match.group(2))}</tspan>'
                f'<tspan fill="{p.code_muted}">{esc(match.group(3))}</tspan>'
                f'<tspan fill="{p.code_string}">{esc(match.group(4))}</tspan></text>'
            )
        else:
            f.add(
                text(
                    cx + 20,
                    y,
                    line,
                    "mono",
                    extra=f'font-size="13" fill="{p.code_ink}"',
                )
            )
    f.add(
        text(
            40,
            616,
            "Drawn from contracts/examples/valid/two-stage-pdf.json, a hand-written "
            "example of the contract, not pipeline output: page 1 of 2; the Markdown "
            "covers both.",
            "sans muted",
            extra='font-size="13.5"',
        )
    )
    return f


# The parts of each target: logo (or none), label, the milestone that builds it.
KUBERNETES_ROWS: tuple[tuple[str | None, str, int], ...] = (
    ("envoyproxy", "Envoy Gateway: keys, rate limits", 12),
    ("rust", "Rust API on Axum", 7),
    ("redis", "Redis Streams, on Valkey", 7),
    ("python", "Worker running the pipeline", 8),
    ("vllm", "Engine; the simulator on kind", 9),
)
MODAL_ROWS: tuple[tuple[str | None, str, int], ...] = (
    (None, "Proxy authentication", 6),
    ("modal", "Modal app: spawn, then poll", 6),
    ("python", "The pipeline in a function", 6),
    ("vllm", "Engine on a GPU: vLLM, SGLang", 4),
    (None, "Scales to zero; no warm GPU", 4),
)


def milestones_by_status(sources: Sources, numbers_: Iterable[int]) -> str:
    """Such as "current: M7 · planned: M8, M9"."""
    named = sorted(set(numbers_))
    parts: list[str] = []
    for status, word in (
        ("done", "in place"),
        ("current", "current"),
        ("planned", "planned"),
    ):
        found = [f"M{n}" for n in named if sources.milestone(n).status == status]
        if found:
            parts.append(f"{word}: {', '.join(found)}")
    return " · ".join(parts)


def targets(sources: Sources, p: Palette) -> Figure:
    icons = sources.icons
    contract = sources.milestone(2).status
    contract_words = "in place" if contract == "done" else MILESTONE_WORDS[contract]
    kubernetes = [m for _, _, m in KUBERNETES_ROWS]
    modal = [m for _, _, m in MODAL_ROWS]
    pipeline_status = sources.milestone(3).status
    shared = combined_status(sources, (2, 3))
    f = Figure(
        p,
        WIDTH,
        580,
        "Two targets, one contract",
        "A client talks to the contract: POST /v1/jobs, GET /v1/jobs/{id} and its "
        f"result ({contract_words}, milestone 2). The Kubernetes target (Envoy "
        "Gateway, a Rust API on Axum, Redis Streams, a worker running the pipeline, "
        f"an engine, KEDA; {milestones_by_status(sources, kubernetes)}) and the Modal "
        "target (proxy authentication, a Modal app, the pipeline in a function, an "
        "engine on a GPU that scales to zero; "
        f"{milestones_by_status(sources, modal)}) are both to satisfy it. The contract "
        "and the pipeline are shared; one contract suite can check any target.",
        alt="Figure 3, two targets behind one contract. In the middle, the contract: "
        "POST /v1/jobs, GET /v1/jobs/{id}, GET /v1/jobs/{id}/result, result.v1, "
        f"JSON Schema and Problem Details, {contract_words} since milestone 2, with "
        "one contract suite for both targets. On the left, the Kubernetes target "
        f"({milestones_by_status(sources, kubernetes)}): Envoy Gateway, a Rust API "
        "on Axum, Redis Streams, a worker running the pipeline and an engine, with "
        "the simulator on kind. On the right, the Modal target "
        f"({milestones_by_status(sources, modal)}): proxy authentication, a Modal "
        "app that spawns and polls, the pipeline in a function, and an engine on a "
        "GPU that scales to zero. Both share the contract and the pipeline.",
    )
    kicker(f, "Fig. 3 · Two targets, one contract")
    flow = f.keyframes("to{stroke-dashoffset:-24}")
    f.css.append(f".flow{{animation:{flow} 1.1s linear infinite}}")
    glow = f.keyframes("0%,100%{opacity:.25}50%{opacity:.9}")
    f.css.append(f".glow{{animation:{glow} 3s ease-in-out infinite}}")

    # The client.
    f.add(
        rect(
            520,
            76,
            160,
            46,
            rx=23,
            fill=p.page,
            stroke=p.rule,
            extra='stroke-width="1.5"',
        ),
        text(
            600,
            105,
            "a client",
            "sans ink",
            anchor="middle",
            extra='font-size="16" font-weight="600"',
        ),
        f'<path d="M600 122V158" stroke="{p.muted}" stroke-width="2" stroke-dasharray="6 6" '
        'class="flow"/>',
    )
    # The contract.
    cx, cy, cw, ch = 440.0, 162.0, 320.0, 260.0
    f.add(
        rect(
            cx - 4,
            cy - 4,
            cw + 8,
            ch + 8,
            rx=18,
            fill="none",
            stroke=p.accent,
            extra='stroke-width="2" class="glow"',
        ),
        rect(
            cx,
            cy,
            cw,
            ch,
            rx=14,
            fill=p.page,
            stroke=p.accent,
            extra='stroke-width="1.5"',
        ),
        text(cx + 24, cy + 36, "THE CONTRACT", "kicker"),
        glyph(p, contract, cx + cw - 30, cy + 31, 9),
        text(
            cx + cw - 46,
            cy + 36,
            f"{contract_words} · M2",
            "sans muted",
            anchor="end",
            extra='font-size="13.5"',
        ),
    )
    for i, (verb, path) in enumerate(
        (
            ("POST", "/v1/jobs"),
            ("GET", "/v1/jobs/{id}"),
            ("GET", "/v1/jobs/{id}/result"),
        )
    ):
        y = cy + 76 + i * 30
        f.add(
            text(
                cx + 24,
                y,
                verb,
                "mono accent",
                extra='font-size="15" font-weight="700"',
            ),
            text(cx + 80, y, path, "mono ink", extra='font-size="15"'),
        )
    f.add(
        text(
            cx + 24,
            cy + 180,
            "result.v1 · JSON Schema · Problem Details",
            "sans muted",
            extra='font-size="14"',
        ),
        f'<line x1="{num(cx + 24)}" y1="{num(cy + 200)}" x2="{num(cx + cw - 24)}" '
        f'y2="{num(cy + 200)}" stroke="{p.rule}"/>',
        text(
            cx + 24,
            cy + 230,
            "One contract suite checks both",
            "sans ink",
            extra='font-size="15" font-weight="600"',
        ),
    )

    def target_card(
        x: float,
        icon: str,
        name: str,
        rows: Sequence[tuple[str | None, str, int]],
    ) -> None:
        y, w, h = 130.0, 370.0, 330.0
        numbers_ = [m for _, _, m in rows]
        states = {sources.milestone(m).status for m in numbers_}
        overall = (
            "partly"
            if "done" in states and len(states) > 1
            else (combined_status(sources, numbers_))
        )
        f.add(
            rect(
                x,
                y,
                w,
                h,
                rx=14,
                fill=p.page,
                stroke=p.rule,
                extra='stroke-width="1.5"',
            ),
            draw_icon(icons[icon], p, x + 22, y + 22, 30),
            text(
                x + 64,
                y + 46,
                name,
                "serif ink",
                extra='font-size="23" font-weight="600"',
            ),
            glyph(p, overall, x + 30, y + 78, 7),
            text(
                x + 44,
                y + 83,
                milestones_by_status(sources, numbers_),
                "sans muted",
                extra='font-size="13.5"',
            ),
        )
        for i, (row_icon, label, milestone) in enumerate(rows):
            ry = y + 104 + i * 42
            f.add(rect(x + 18, ry, w - 36, 34, rx=8, fill=p.card, stroke=p.rule))
            if row_icon:
                f.add(draw_icon(icons[row_icon], p, x + 29, ry + 8, 18))
            else:
                f.add(
                    f'<circle cx="{num(x + 38)}" cy="{num(ry + 17)}" r="4" fill="{p.muted}"/>'
                )
            f.add(
                text(x + 58, ry + 22, label, "sans ink", extra='font-size="15"'),
                text(
                    x + w - 48,
                    ry + 22,
                    f"M{milestone}",
                    "mono muted",
                    anchor="end",
                    extra='font-size="12.5"',
                ),
                glyph(
                    p, sources.milestone(milestone).status, x + w - 33, ry + 17.5, 6.5
                ),
            )

    target_card(40, "kubernetes", "Kubernetes target", KUBERNETES_ROWS)
    target_card(790, "modal", "Modal target", MODAL_ROWS)
    for d in (f"M{num(cx)} 292H410", f"M{num(cx + cw)} 292H790"):
        f.add(
            f'<path d="{d}" stroke="{p.muted}" stroke-width="2" stroke-dasharray="6 6" '
            'class="flow"/>'
        )
    f.add(
        rect(
            40,
            488,
            1120,
            56,
            rx=12,
            fill=p.done_soft,
            stroke=p.done,
            extra='stroke-width="1.2"',
        ),
        glyph(p, shared, 70, 516, 9),
        text(
            92,
            522,
            (
                "Shared by both, and in place: the contract (milestone 2) and the "
                "pipeline, slm_ocr (milestone 3). Queueing and scaling differ (ADR 0001)."
            )
            if shared == "done"
            else (
                f"Shared by both: the contract ({contract_words}, M2) and slm_ocr "
                f"({MILESTONE_WORDS[pipeline_status]}, M3). Queueing and scaling differ."
            ),
            "sans ink",
            extra='font-size="15"',
        ),
        f'<path d="M225 460V488M975 460V488" stroke="{p.done}" stroke-width="1.5" '
        'stroke-dasharray="3 4"/>',
    )
    if combined_status(sources, (6, 9)) == "done":
        scaling = (
            "KEDA scales the Kubernetes worker and engine from zero (M9). "
            "The Modal target uses Modal's own autoscaler."
        )
    else:
        keda = "scales" if sources.milestone(9).status == "done" else "is to scale"
        scaling = (
            f"KEDA {keda} the Kubernetes worker and engine from zero (M9); "
            "the Modal target is to use Modal's own autoscaler (M6)."
        )
    f.add(
        text(
            40,
            566,
            scaling,
            "sans muted",
            extra='font-size="13.5"',
        )
    )
    return f


CATEGORY_LABELS = {
    "Reliability and correctness": "Reliability",
    "Autoscaling": "Autoscaling",
    "Performance and configuration": "Performance",
    "Security": "Security",
    "Engineering process": "Process",
}

STATUS_WORDS = {
    "done": "fixed",
    "partly": "partly fixed",
    "current": "in a current milestone",
    "planned": "planned",
    "unscheduled": "not scheduled",
}


def assignment(sources: Sources) -> tuple[int, list[Defect], list[Defect]]:
    """How many defects the plan's "Fixes." lines assign, those recorded
    elsewhere, and those with no milestone."""
    elsewhere = [d for d in sources.defects if d.recorded_in]
    unscheduled = [d for d in sources.defects if not d.milestones]
    by_plan = len(sources.defects) - len(elsewhere) - len(unscheduled)
    return by_plan, elsewhere, unscheduled


def defects(sources: Sources, p: Palette) -> Figure:
    by_category: dict[str, list[Defect]] = {}
    for defect in sources.defects:
        by_category.setdefault(defect.category, []).append(defect)
    rows = max(len(v) for v in by_category.values())
    tile_h, gap, grid_top = 54.0, 8.0, 268.0
    height = int(grid_top + rows * (tile_h + gap) + 80)
    statuses = {d.id: defect_status(d, sources) for d in sources.defects}
    counts = {s: sum(v == s for v in statuses.values()) for s in STATUS_WORDS}
    _, _, unscheduled = assignment(sources)
    total = len(sources.defects)
    assigned = f"{total - len(unscheduled)} of {total} are assigned to a milestone"
    if unscheduled:
        assigned += f"; {listed([d.id for d in unscheduled])} " + (
            "has none yet" if len(unscheduled) == 1 else "have none yet"
        )
    counted = ", ".join(
        f"{counts[s]} {STATUS_WORDS[s]}" for s in STATUS_WORDS if counts[s]
    )
    inferred = [d.id for d in sources.defects if d.inferred]
    f = Figure(
        p,
        WIDTH,
        height,
        "The reference's defect register, and where each defect stands",
        f"{total} defects in the reference's register, by category: {counted}. "
        f"{assigned}. "
        + "; ".join(
            f"{d.id} {d.title}: {STATUS_WORDS[statuses[d.id]]}"
            + (f" ({milestone_tag(d.milestones)})" if d.milestones else "")
            + (", inferred" if d.inferred else "")
            for d in sources.defects
        ),
        alt=f"Figure 4, the reference's defect register: {total} defects in "
        + str(len(by_category))
        + " categories, "
        + listed(
            [
                f"{CATEGORY_LABELS.get(c, c).lower()} ({items[0].id} to {items[-1].id})"
                for c, items in by_category.items()
            ]
        )
        + f", each tile showing the milestones that fix it. As of {sources.as_of}: "
        f"{counted}. {assigned}. Marked inferred in the register: {listed(inferred)}.",
    )
    kicker(f, f"Fig. 4 · The reference's defects · as of {sources.as_of}")
    f.add(
        text(
            38,
            156,
            str(total),
            "serif ink",
            extra='font-size="88" font-weight="600" letter-spacing="-2"',
        ),
        text(
            150,
            122,
            "defects in the reference's register",
            "serif ink",
            extra='font-size="28" font-weight="600"',
        ),
        text(
            150,
            152,
            f"From the code of the reference at commit 3271469 and of its SDK. {assigned}.",
            "sans muted",
            extra='font-size="16"',
        ),
    )
    x = 40.0
    for status, word in STATUS_WORDS.items():  # the legend, with counts
        label = f"{counts[status]} {word}"
        f.add(
            glyph(p, status, x + 8, 196, 8),
            text(
                x + 24,
                201,
                label,
                "sans ink",
                extra='font-size="15.5" font-weight="600"',
            ),
        )
        x += 24 + width_of(label, 15.5, bold=True) + 30
    col_w = (WIDTH - 80 - 4 * 12) / 5
    for c, (category, items) in enumerate(by_category.items()):
        x = 40 + c * (col_w + 12)
        letter = items[0].id[0]
        f.add(
            text(
                x,
                grid_top - 14,
                f"{CATEGORY_LABELS.get(category, category).upper()} · {letter}",
                "sans muted",
                extra='font-size="12.5" font-weight="700" letter-spacing="1.8"',
            )
        )
        for r, defect in enumerate(items):
            y = grid_top + r * (tile_h + gap)
            status = statuses[defect.id]
            fill, bar = {
                "done": (p.done_soft, p.done),
                "partly": (p.done_soft, p.accent),
                "current": (p.accent_soft, p.accent),
                "planned": (p.page, p.planned),
                "unscheduled": (p.card, p.faint),
            }[status]
            dash = ' stroke-dasharray="4 3"' if status == "unscheduled" else ""
            cls = f.once(0.05 + (r * 5 + c) * 0.02, duration=0.5, rise=6)
            f.add(
                f'<g class="{cls}">',
                rect(
                    x,
                    y,
                    col_w,
                    tile_h,
                    rx=8,
                    fill=fill,
                    stroke=p.rule,
                    extra=dash.strip(),
                ),
                rect(x, y + 8, 3.5, tile_h - 16, rx=1.75, fill=bar),
                text(
                    x + 14,
                    y + 22,
                    defect.id,
                    "mono ink",
                    extra='font-size="14.5" font-weight="700"',
                ),
                text(
                    x + 14 + width_of(defect.id, 14.5, "mono") + 8,
                    y + 22,
                    "inferred" if defect.inferred else "",
                    "sans accent",
                    extra='font-size="11.5" font-style="italic" font-weight="700"',
                ),
                text(
                    x + col_w - 28,
                    y + 22,
                    milestone_tag(defect.milestones),
                    "mono muted",
                    anchor="end",
                    extra='font-size="12"',
                ),
                glyph(p, status, x + col_w - 15, y + 17.5, 6.5),
                text(
                    x + 14, y + 42, defect.title, "sans ink", extra='font-size="13.5"'
                ),
                "</g>",
            )
    f.add(
        text(
            40,
            height - 42,
            "inferred: the register marks the defect, or its effect, as inferred "
            "rather than observed; nothing was run against a GPU.",
            "sans muted",
            extra='font-size="13.5"',
        ),
        text(
            40,
            height - 22,
            "Sources: plans/00-reference-analysis.md, section 5; the Fixes lines of "
            "plans/02-milestones.md; docs/deviations.md (V17, for Q3).",
            "sans muted",
            extra='font-size="13.5"',
        ),
    )
    return f


def current_words(sources: Sources) -> str:
    """Which milestones are current, and on which tracks."""
    names = [f"{m.number}, {m.name}" for m in sources.current]
    if not names:
        return "No milestone is current."
    if len(names) == 1:
        return f"Milestone {names[0]}, is current."
    return f"Current: {each_listed([f'milestone {name}' for name in names])}."


def track_map(f: Figure, sources: Sources) -> None:
    """The milestones as a line that splits into the parallel tracks and joins."""
    p = f.palette
    before, after = sources.before_tracks, sources.after_tracks
    upper, lower, middle = 212.0, 288.0, 250.0
    lead = [64.0 + 64 * i for i in range(len(before))]
    fork, join = lead[-1] + 70, WIDTH - 64.0 - 64 * len(after) - 16
    tail = [WIDTH - 64.0 - 64 * (len(after) - 1 - i) for i in range(len(after))]
    f.add(
        f'<path d="M{num(lead[0])} {num(middle)}H{num(lead[-1])}" stroke="{p.faint}" '
        'stroke-width="3" fill="none"/>',
        f'<path d="M{num(tail[0])} {num(middle)}H{num(tail[-1])}" stroke="{p.faint}" '
        'stroke-width="3" fill="none"/>',
    )
    longest = max(len(track.milestones) for track in sources.tracks)
    step = (join - fork - 150) / max(longest - 1, 1)
    nodes: list[tuple[float, float, int]] = [
        (x, middle, n) for x, n in zip(lead, before, strict=True)
    ]
    nodes += [(x, middle, n) for x, n in zip(tail, after, strict=True)]
    for track, y in zip(sources.tracks, (upper, lower), strict=True):
        xs = [fork + 60 + step * i for i in range(len(track.milestones))]
        f.add(
            f'<path d="M{num(lead[-1])} {num(middle)}C{num(fork)} {num(middle)} '
            f"{num(fork)} {num(y)} {num(xs[0])} {num(y)}H{num(xs[-1])}"
            f"C{num(join)} {num(y)} {num(join)} {num(middle)} {num(tail[0])} "
            f'{num(middle)}" stroke="{p.faint}" stroke-width="3" fill="none"/>',
            text(
                xs[0] - 6,
                y - 26 if y == upper else y + 36,
                f"{track.name.upper()} · {track.note}",
                "sans muted",
                extra='font-size="12.5" font-weight="700" letter-spacing="1.4"',
            ),
        )
        nodes += [(x, y, n) for x, n in zip(xs, track.milestones, strict=True)]
    ring = f.keyframes(
        "0%{opacity:.9;transform:scale(1)}100%{opacity:0;transform:scale(1.7)}"
    )
    f.css.append(
        f".ring{{transform-box:fill-box;transform-origin:center;"
        f"animation:{ring} 2.2s ease-out infinite}}"
    )
    for x, y, n in sorted(nodes, key=lambda node: node[2]):
        status = sources.milestone(n).status
        fill, stroke, ink = {
            "done": (p.done, p.done, p.card),
            "current": (p.accent_soft, p.accent, p.ink),
            "planned": (p.page, p.planned, p.muted),
        }[status]
        if status == "current":
            f.add(
                f'<circle cx="{num(x)}" cy="{num(y)}" r="17" fill="none" '
                f'stroke="{p.accent}" stroke-width="2" class="ring motion"/>'
            )
        f.add(
            f'<g class="{f.once(0.1 + n * 0.07, rise=0)}">',
            f'<circle cx="{num(x)}" cy="{num(y)}" r="17" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="2.4"/>',
            text(
                x,
                y + 5,
                str(n),
                "mono",
                anchor="middle",
                extra=f'font-size="14" font-weight="700" fill="{ink}"',
            ),
            "</g>",
        )
        if status == "done":
            f.add(glyph(p, "done", x + 14, y - 14, 7))


def milestones(sources: Sources, p: Palette) -> Figure:
    ms = sources.milestones
    done = sources.done
    half = (len(ms) + 1) // 2
    row_h, list_top = 42.0, 384.0
    height = int(list_top + half * row_h + 44)
    tracks = "; ".join(
        f"{t.name} ({t.note}): {' then '.join(map(str, t.milestones))}"
        for t in sources.tracks
    )
    listing = "; ".join(
        f"{m.number} {m.name}: {MILESTONE_WORDS[m.status]}"
        + (f" ({m.release})" if m.release else "")
        for m in ms
    )
    real_gpu = listed([str(m.number) for m in ms if m.real_gpu])
    shipped = f"{len(done)} of {len(ms)} milestones shipped"
    closing = " Each milestone ends with a tagged release."
    status_line = current_words(sources) + closing
    if 40 + width_of(status_line, 16.5) > WIDTH - 40:
        numbers_ = listed([str(m.number) for m in sources.current])
        status_line = f"Current: milestones {numbers_}.{closing}"
    f = Figure(
        p,
        WIDTH,
        height,
        "Status by milestone",
        f"{shipped}. {current_words(sources)} {tracks}. {listing}.",
        alt=f"Figure 5, status by milestone as of {sources.as_of}: {shipped}. After "
        f"milestone {sources.before_tracks[-1]} the plan splits into two tracks, "
        f"{tracks}, and both lead to milestone {sources.after_tracks[0]}. {listing}. "
        f"Milestones {real_gpu} run real GPUs.",
    )
    kicker(f, f"Fig. 5 · Status by milestone · as of {sources.as_of}")
    f.add(
        text(38, 126, shipped, "serif ink", extra='font-size="44" font-weight="600"'),
        text(40, 160, status_line, "sans muted", extra='font-size="16.5"'),
    )
    track_map(f, sources)
    col_w = (WIDTH - 80 - 40) / 2
    for i, m in enumerate(ms):
        col, row = divmod(i, half)
        x = 40 + col * (col_w + 40)
        y = list_top + row * row_h
        status_text = m.release or MILESTONE_WORDS[m.status]
        # A fixed status column: the glyph, then its words, left-aligned.
        status_x = x + col_w - 104
        name_end = x + 46 + width_of(m.name, 20, "serif")
        leader_end = status_x - (68 if m.real_gpu else 16)
        f.add(
            text(
                x,
                y,
                f"{m.number:02d}",
                "mono accent",
                extra='font-size="15" font-weight="700"',
            ),
            text(
                x + 40,
                y,
                m.name,
                "serif ink",
                extra='font-size="20"'
                + (' font-weight="700"' if m.status != "planned" else ""),
            ),
        )
        if leader_end > name_end + 8:
            f.add(
                f'<line x1="{num(name_end)}" y1="{num(y - 5)}" x2="{num(leader_end)}" '
                f'y2="{num(y - 5)}" stroke="{p.faint}" stroke-width="1.5" '
                'stroke-dasharray="1.5 5" stroke-linecap="round"/>'
            )
        if m.real_gpu:
            gx = status_x - 58
            f.add(
                rect(
                    gx,
                    y - 17,
                    42,
                    22,
                    rx=11,
                    stroke=p.muted,
                    extra='stroke-width="1.2"',
                ),
                text(
                    gx + 21,
                    y - 1.5,
                    "GPU",
                    "mono muted",
                    anchor="middle",
                    extra='font-size="11.5" font-weight="700"',
                ),
            )
        f.add(
            glyph(p, m.status, status_x + 8, y - 5, 7.5),
            text(
                status_x + 24,
                y,
                status_text,
                "sans " + ("muted" if m.status == "planned" else "ink"),
                extra='font-size="15"',
            ),
        )
    f.add(
        text(
            40,
            height - 22,
            "Names, order and GPU use from plans/02-milestones.md; status "
            "from docs/assets/showcase.toml. GPU marks a milestone that runs real GPUs.",
            "sans muted",
            extra='font-size="13.5"',
        )
    )
    return f


# The steps of "Run it yourself": the command, two lines about it, its typeface.
REPLICATE_STEPS = (
    ("git clone", "this repository", "", "mono"),
    ("install the tools", "uv · rustup · just", "Docker", "sans"),
    ("uv sync", "Python 3.12 and", "locked packages", "mono"),
    ("just fetch-models", "layout weights,", "SHA-256 checked", "mono"),
    ("just check", "lint, types, tests,", "Python and Rust", "mono"),
    ("just sim", "the engine simulator,", "in Docker", "mono"),
    ("slm-ocr parse", "a document to", "Markdown and JSON", "mono"),
    ("just contract", "the suite against", "any target's URL", "mono"),
)


def replicate(sources: Sources, p: Palette) -> Figure:
    steps = REPLICATE_STEPS
    f = Figure(
        p,
        WIDTH,
        300,
        "Run it yourself",
        "Eight steps: clone the repository; install uv, rustup, just and Docker; "
        "uv sync; just fetch-models; just check; just sim; slm-ocr parse; just "
        "contract against any target.",
        alt="Figure 6, run it yourself in eight steps with no GPU: "
        + "; ".join(
            f"{i + 1} {command}"
            + (" (uv, rustup, just and Docker)" if face == "sans" else "")
            for i, (command, _, _, face) in enumerate(steps)
        )
        + ".",
    )
    kicker(f, "Fig. 6 · Run it yourself · eight steps, no GPU")
    line_y = 150.0
    first, step_w = 96.0, (WIDTH - 192) / (len(steps) - 1)
    xs = [first + i * step_w for i in range(len(steps))]
    cycle = 9.0
    f.add(
        f'<line x1="{num(xs[0])}" y1="{num(line_y)}" x2="{num(xs[-1])}" y2="{num(line_y)}" '
        f'stroke="{p.rule}" stroke-width="4" stroke-linecap="round"/>'
    )
    travel = f.keyframes(
        f"0%{{transform:translateX(0);opacity:0}}3%{{opacity:1}}"
        f"88%{{transform:translateX({num(xs[-1] - xs[0])}px);opacity:1}}"
        f"94%,100%{{transform:translateX({num(xs[-1] - xs[0])}px);opacity:0}}"
    )
    f.css.append(
        f".travel{{animation:{travel} {num(cycle)}s cubic-bezier(.5,0,.5,1) infinite}}"
    )
    for i, (command, first_line, second_line, face) in enumerate(steps):
        x = xs[i]
        lit_at = 3 + 85 * i / (len(steps) - 1)
        lit = f.keyframes(
            f"0%,{num(lit_at)}%{{opacity:0}}{num(lit_at + 2)}%{{opacity:1}}"
            f"{num(lit_at + 14)}%,100%{{opacity:0}}"
        )
        f.css.append(
            f".stop{i}{{opacity:0;animation:{lit} {num(cycle)}s linear infinite}}"
        )
        f.add(
            f'<circle cx="{num(x)}" cy="{num(line_y)}" r="20" fill="{p.page}" '
            f'stroke="{p.ink}" stroke-width="2"/>',
            f'<circle cx="{num(x)}" cy="{num(line_y)}" r="20" fill="{p.accent}" '
            f'class="stop{i}"/>',
            text(
                x,
                line_y + 5.5,
                str(i + 1),
                "mono ink",
                anchor="middle",
                extra='font-size="15" font-weight="700"',
            ),
            text(
                x,
                206,
                command,
                f"{face} ink",
                anchor="middle",
                extra='font-size="14" font-weight="700"',
            ),
            text(
                x,
                230,
                first_line,
                "sans muted",
                anchor="middle",
                extra='font-size="13.5"',
            ),
            text(
                x,
                249,
                second_line,
                "sans muted",
                anchor="middle",
                extra='font-size="13.5"',
            ),
        )
    tools = ("uv", "rust", "just", "docker")
    for k, name in enumerate(tools):
        f.add(
            draw_icon(
                sources.icons[name],
                p,
                xs[1] - (len(tools) * 30 - 8) / 2 + k * 30,
                96,
                22,
            )
        )
    f.add(
        f'<g transform="translate({num(xs[0])} {num(line_y)})"><g class="travel motion">'
        f'<circle r="7" fill="{p.accent}"/><circle r="12" fill="none" stroke="{p.accent}" '
        'stroke-width="1.5" opacity=".5"/></g></g>'
    )
    return f


def measured_benchmarks(results: charts.Report, p: Palette) -> Figure:
    """Figure 7 drawn from the result files, by the code that draws the
    benchmark page's chart."""
    description = charts.description(results)
    f = Figure(
        p,
        WIDTH,
        440,
        "Benchmarks: accuracy against engine cost",
        description,
        alt=f"Figure 7, benchmarks. {description}",
    )
    kicker(f, "Fig. 7 · Benchmarks · accuracy against engine cost")
    right = 690 if results.points else 1150
    f.add(*charts.plot(results, p, left=110, top=92, right=right, bottom=360))
    return f


def benchmarks(sources: Sources, p: Palette) -> Figure:
    if sources.results is not None:
        return measured_benchmarks(sources.results, p)
    f = Figure(
        p,
        WIDTH,
        440,
        "Benchmarks: what will be measured",
        "An empty accuracy-versus-cost chart: no figures yet. First scores come in "
        "milestone 5 and the full chart in milestone 10. To be measured: accuracy on "
        "OmniDocBench v1.6 and olmOCR-bench with their official scorers; throughput; "
        "cost per 1,000 pages; cold start.",
        alt="Figure 7, benchmarks: an empty accuracy-versus-cost chart marked no "
        "figures yet, with first scores in milestone 5 and the full chart in "
        "milestone 10. To be measured: accuracy on OmniDocBench v1.6 and olmOCR-bench "
        "with their official scorers (milestones 5 and 10); throughput (milestone 5); "
        "cost per 1,000 pages (milestones 5 and 10); cold start (milestones 4 and 6). "
        "The harness is trusted only after it reproduces one published score.",
    )
    kicker(f, "Fig. 7 · Benchmarks · what will be measured, and when")
    x0, y0, x1, y1 = 96.0, 92.0, 620.0, 360.0
    for k in range(1, 4):
        gx = x0 + (x1 - x0) * k / 4
        gy = y0 + (y1 - y0) * k / 4
        f.add(
            f'<line x1="{num(gx)}" y1="{num(y0)}" x2="{num(gx)}" y2="{num(y1)}" '
            f'stroke="{p.rule}" stroke-dasharray="3 5"/>',
            f'<line x1="{num(x0)}" y1="{num(gy)}" x2="{num(x1)}" y2="{num(gy)}" '
            f'stroke="{p.rule}" stroke-dasharray="3 5"/>',
        )
    f.add(
        f'<path d="M{num(x0)} {num(y0 - 10)}V{num(y1)}H{num(x1 + 10)}" fill="none" '
        f'stroke="{p.muted}" stroke-width="1.6"/>',
        text(
            x1,
            y1 + 32,
            "cost per 1,000 pages →",
            "sans muted",
            anchor="end",
            extra='font-size="14.5"',
        ),
        text(
            0,
            0,
            "accuracy →",
            "sans muted",
            anchor="end",
            extra=f'font-size="14.5" transform="translate({num(x0 - 18)} {num(y0)}) '
            'rotate(-90)"',
        ),
        f'<path d="M{num(x0 + 70)} {num(y0 + 60)}l-34-34m0 0v16m0-16h16" fill="none" '
        f'stroke="{p.done}" stroke-width="1.8" stroke-linecap="round"/>',
        text(
            x0 + 76, y0 + 74, "better", "sans", extra=f'font-size="14" fill="{p.done}"'
        ),
    )
    breathe = f.keyframes("0%,100%{opacity:1}50%{opacity:.45}")
    f.css.append(f".breathe{{animation:{breathe} 3.5s ease-in-out infinite}}")
    mid_x, mid_y = (x0 + x1) / 2 + 20, (y0 + y1) / 2
    f.add(
        text(
            mid_x,
            mid_y,
            "No figures yet",
            "serif muted breathe",
            anchor="middle",
            extra='font-size="34" font-style="italic"',
        ),
        text(
            mid_x,
            mid_y + 32,
            "first scores in milestone 5 · the full chart in milestone 10",
            "sans muted",
            anchor="middle",
            extra='font-size="14.5"',
        ),
    )
    items = [
        (
            "Accuracy",
            "M5 · M10",
            "OmniDocBench v1.6 and olmOCR-bench,",
            "with their official scorers",
        ),
        ("Throughput", "M5", "pages per second, and latency", "percentiles"),
        (
            "Cost per 1,000 pages",
            "M5 · M10",
            "at a stated GPU, concurrency",
            "and warm state",
        ),
        ("Cold start", "M4 · M6", "container start, weights load,", "first token"),
    ]
    for i, (name, tag, first, second) in enumerate(items):
        x, y = 680.0, 110 + i * 72
        # The tag follows the name in the same line of text, so the renderer
        # places it after the name's real width.
        f.add(
            f'<text x="{num(x)}" y="{num(y)}" class="serif ink" font-size="22" '
            f'font-weight="600">{esc(name)}<tspan dx="12" dy="-1" class="mono accent" '
            f'font-size="13" font-weight="400">{esc(tag)}</tspan></text>',
            text(
                x, y + 22, f"{first} {second}", "sans muted", extra='font-size="14.5"'
            ),
        )
    f.add(
        text(
            680,
            404,
            "The harness is trusted only after it reproduces",
            "sans ink",
            extra='font-size="14.5" font-weight="600"',
        ),
        text(
            680,
            424,
            "one published score (D18).",
            "sans ink",
            extra='font-size="14.5" font-weight="600"',
        ),
    )
    return f


def stack(sources: Sources, p: Palette) -> Figure:
    groups: dict[str, list[dict[str, Any]]] = {}
    for entry in sources.stack:
        groups.setdefault(entry["group"], []).append(entry)
    per_row, card_h, gap, head_h = 5, 78.0, 12.0, 44.0
    rows = sum((len(v) + per_row - 1) // per_row for v in groups.values())
    height = int(100 + len(groups) * head_h + rows * (card_h + gap) + 40)
    f = Figure(
        p,
        WIDTH,
        height,
        "The tech stack",
        "; ".join(
            f"{group}: "
            + ", ".join(
                f"{e['name']} ({e['role']}, "
                + (
                    "in use"
                    if e["status"] == "in use"
                    else f"planned, milestone {', '.join(map(str, e['milestones']))}"
                )
                + ")"
                for e in items
            )
            for group, items in groups.items()
        ),
    )
    f.alt = f"Figure 8, the stack. {f.description}."
    kicker(f, "Fig. 8 · The stack")
    f.add(
        glyph(p, "done", 846, 47, 7),
        text(860, 52, "in use", "sans muted", extra='font-size="14"'),
        glyph(p, "planned", 940, 47, 7),
        text(
            954, 52, "planned, with its milestone", "sans muted", extra='font-size="14"'
        ),
    )
    card_w = (WIDTH - 80 - (per_row - 1) * gap) / per_row
    y = 92.0
    index = 0
    for group, items in groups.items():
        f.add(
            text(
                40,
                y + 22,
                group.upper(),
                "sans muted",
                extra='font-size="12.5" font-weight="700" letter-spacing="1.8"',
            ),
            f'<line x1="{num(40 + width_of(group.upper(), 12.5, bold=True) + 30)}" '
            f'y1="{num(y + 17)}" x2="{WIDTH - 40}" y2="{num(y + 17)}" stroke="{p.rule}"/>',
        )
        y += head_h
        for k, entry in enumerate(items):
            col, row = k % per_row, k // per_row
            x = 40 + col * (card_w + gap)
            cy = y + row * (card_h + gap)
            planned = entry["status"] != "in use"
            cls = f.once(0.05 + index * 0.03, duration=0.5, rise=6)
            index += 1
            f.add(
                f'<g class="{cls}">',
                rect(
                    x,
                    cy,
                    card_w,
                    card_h,
                    rx=10,
                    fill=p.page,
                    stroke=p.rule,
                    extra='stroke-dasharray="5 4"' if planned else "",
                ),
            )
            if "icon" in entry:
                f.add(draw_icon(sources.icons[entry["icon"]], p, x + 16, cy + 21, 32))
            else:
                f.add(draw_monogram(p, x + 16, cy + 21, 32, entry["monogram"]))
            f.add(
                text(
                    x + 62,
                    cy + 31,
                    entry["name"],
                    "sans ink",
                    extra='font-size="16" font-weight="600"',
                ),
                text(
                    x + 62,
                    cy + 51,
                    entry["role"],
                    "sans muted",
                    extra='font-size="13.5"',
                ),
                glyph(p, "planned" if planned else "done", x + card_w - 18, cy + 18, 6),
            )
            if planned:
                f.add(
                    text(
                        x + 62,
                        cy + 68,
                        "planned · " + milestone_tag(entry["milestones"]),
                        "mono muted",
                        extra='font-size="11.5"',
                    )
                )
            f.add("</g>")
        y += ((len(items) + per_row - 1) // per_row) * (card_h + gap)
    f.add(
        text(
            40,
            height - 22,
            "Logos from Simple Icons, used only to name each technology; "
            "lettered marks are the project's own. Sources: docs/assets/README.md.",
            "sans muted",
            extra='font-size="13.5"',
        )
    )
    return f


# The seven steps of CONTRIBUTING.md, "The path of a change".
CHANGE_PATH = (
    ("Issue", "acceptance criteria", "the author"),
    ("Branch", "type/N-slug from main", "the author"),
    ("Change", "test first; just check", "the author"),
    ("Pull request", "ci-ok and pr-title green", "the author"),
    ("Review", "inline, cold", "another session"),
    ("Answers", "every comment", "the author"),
    ("Merge", "by squash", "the owner"),
)


def contributing(sources: Sources, p: Palette) -> Figure:
    """The path of a change, as CONTRIBUTING.md gives it."""
    del sources  # drawn from CHANGE_PATH, which mirrors CONTRIBUTING.md
    steps = [
        f"{i + 1} {name}, {note}, by {who}"
        for i, (name, note, who) in enumerate(CHANGE_PATH)
    ]
    f = Figure(
        p,
        WIDTH,
        362,
        "The path of a change",
        f"Seven steps: {'; '.join(steps)}.",
        alt=f"Figure 9, the path of a change, in seven steps: {'; '.join(steps)}.",
    )
    kicker(f, "Fig. 9 · The path of a change")
    per_row, gap, card_h = 4, 40.0, 92.0
    card_w = (WIDTH - 80 - (per_row - 1) * gap) / per_row
    cycle = 9.0
    for i, (name, note, who) in enumerate(CHANGE_PATH):
        row, col = divmod(i, per_row)
        x = 40 + col * (card_w + gap)
        y = 84 + row * (card_h + 44)
        lit_at = 2 + 86 * i / (len(CHANGE_PATH) - 1)
        lit = f.keyframes(
            f"0%,{num(lit_at)}%{{opacity:0}}{num(lit_at + 2)}%{{opacity:1}}"
            f"{num(lit_at + 12)}%,100%{{opacity:0}}"
        )
        f.css.append(
            f".step{i}{{opacity:0;animation:{lit} {num(cycle)}s linear infinite}}"
        )
        f.add(
            rect(
                x,
                y,
                card_w,
                card_h,
                rx=12,
                fill=p.page,
                stroke=p.rule,
                extra='stroke-width="1.5"',
            ),
            rect(
                x,
                y,
                card_w,
                card_h,
                rx=12,
                fill=p.accent_soft,
                stroke=p.accent,
                extra=f'stroke-width="2" class="step{i}"',
            ),
            text(
                x + 18,
                y + 30,
                f"{i + 1:02d}",
                "mono accent",
                extra='font-size="14" font-weight="700"',
            ),
            text(
                x + 54,
                y + 31,
                name,
                "serif ink",
                extra='font-size="22" font-weight="600"',
            ),
            text(x + 18, y + 58, note, "sans ink", extra='font-size="15"'),
            text(
                x + 18,
                y + 79,
                who,
                "sans muted",
                extra='font-size="13.5" font-style="italic"',
            ),
        )
        if col < per_row - 1 and i < len(CHANGE_PATH) - 1:
            ax = x + card_w + 8
            f.add(
                f'<path d="M{num(ax)} {num(y + card_h / 2)}h{num(gap - 16)}" '
                f'stroke="{p.muted}" stroke-width="1.8"/>',
                f'<path d="M{num(ax + gap - 22)} {num(y + card_h / 2 - 5)}l6 5-6 5" '
                f'fill="none" stroke="{p.muted}" stroke-width="1.8" '
                'stroke-linecap="round" stroke-linejoin="round"/>',
            )
    # From the end of the first row back to the start of the second.
    top = 84 + card_h
    right = 40 + (per_row - 1) * (card_w + gap) + card_w / 2
    left = 40 + card_w / 2
    mid = top + 22
    f.add(
        f'<path d="M{num(right)} {num(top + 4)}V{num(mid)}H{num(left)}V{num(top + 36)}" '
        f'fill="none" stroke="{p.muted}" stroke-width="1.8" stroke-dasharray="5 5"/>',
        f'<path d="M{num(left - 5)} {num(top + 31)}l5 6 5-6" fill="none" '
        f'stroke="{p.muted}" stroke-width="1.8" stroke-linecap="round" '
        'stroke-linejoin="round"/>',
    )
    f.add(
        text(
            40,
            344,
            "CONTRIBUTING.md gives each step in full; main's ruleset "
            "enforces the checks, the review conversations and the squash merge.",
            "sans muted",
            extra='font-size="13.5"',
        )
    )
    return f


THEMED: dict[str, Callable[[Sources, Palette], Figure]] = {
    "hero": hero,
    "numbers": numbers,
    "pipeline": pipeline,
    "output": output,
    "targets": targets,
    "defects": defects,
    "milestones": milestones,
    "replicate": replicate,
    "benchmarks": benchmarks,
    "stack": stack,
    "contributing": contributing,
}


# --------------------------------------------------------------------------
# The text the README repeats from the figures and their sources


def each_listed(items: Sequence[str]) -> str:
    """Items that hold commas of their own, as English lists them."""
    if len(items) < 2:
        return "".join(items)
    return f"{', '.join(items[:-1])}, and {items[-1]}"


def on_track(sources: Sources, number: int) -> str:
    """Such as " (track B)"; nothing for a milestone on neither track."""
    for track in sources.tracks:
        if number in track.milestones:
            return f" ({track.name[0].lower()}{track.name[1:]})"
    return ""


def status_block(sources: Sources) -> str:
    done = sources.done
    noun, verb = ("Milestone", "is") if len(done) == 1 else ("Milestones", "are")
    released = (
        f"{noun} {numbered([m.number for m in done])} {verb} released "
        f"({', '.join(f'`{release}`' for release in sources.releases)})"
    )
    current = sources.current
    now = ""
    if len(current) == 1:
        now = f"; milestone {current[0].number}, {current[0].name}, is current"
    elif current:
        named = [
            f"milestone {m.number}, {m.name}{on_track(sources, m.number)}"
            for m in current
        ]
        now = f"; {each_listed(named)}, are current"
    return f"> **Where it stands, {sources.as_of}.** {released}{now}."


def sources_block(sources: Sources) -> str:
    cites = [str(figure["cite"]) for figure in sources.figures if figure.get("cite")]
    cites.append(
        f"Deviations: the {len(sources.deviations)} rows of "
        "[`docs/deviations.md`](docs/deviations.md)."
    )
    return f"<sub>**Sources.** {' '.join(cites)}</sub>"


def defects_block(sources: Sources) -> str:
    by_plan, elsewhere, unscheduled = assignment(sources)
    total = len(sources.defects)
    parts = [f"give {by_plan} of them a milestone"]
    for defect in elsewhere:
        parts.append(f"{defect.recorded_in} covers {defect.id}")
    if unscheduled:
        verb = "has" if len(unscheduled) == 1 else "have"
        parts.append(f"{listed([d.id for d in unscheduled])} {verb} none yet")
    inferred = [d.id for d in sources.defects if d.inferred]
    return (
        "The reference is a well-made course, and its architecture is the one "
        "followed here. Reading its code at commit "
        "[`3271469`](https://github.com/neural-maze/production-ocr-course/tree/3271469) "
        f"and the code of the SDK it uses turned up {total} defects "
        "([the register](plans/00-reference-analysis.md#5-defect-and-gap-register)). "
        "The **Fixes** lines of the [plan](plans/02-milestones.md) "
        f"{'; '.join(parts)}. "
        "Nothing was run against a GPU, so effects at run time are inferences until "
        f"measured; the register marks {listed(inferred)} as inferred outright."
    )


def milestone_list(numbers_: Sequence[int]) -> str:
    return ", ".join(f"M{n}" for n in numbers_)


def deviation_words(sources: Sources, ids: Sequence[str]) -> str:
    """What these rows of the deviations register say is in place and planned."""
    rows = [sources.deviations[i] for i in ids]
    in_place = sorted({n for row in rows for n in row.in_place})
    planned = sorted({n for row in rows for n in row.planned})
    words: list[str] = []
    if in_place:
        words.append(f"**In place** ({milestone_list(in_place)})")
    if planned:
        words.append(f"Planned ({milestone_list(planned)})")
    return "<br>".join(words)


def comparison_block(sources: Sources) -> str:
    inferred = {d.id for d in sources.defects if d.inferred}
    lines = [
        "| | The reference at `3271469` | This project | Where it stands |",
        "|---|---|---|---|",
    ]
    for row in sources.comparisons:
        ids = [
            f"{i} (inferred)" if i in inferred else i for i in row.get("defects", [])
        ]
        evidence = str(row["evidence"]).replace("](ref:", f"]({REFERENCE}")
        if ids:
            evidence += f"; defects {', '.join(ids)}"
        cites = ", ".join(row["deviations"])
        lines.append(
            f"| **{row['aspect']}** | {row['reference']}<br><sub>{evidence}</sub> "
            f"| {row['ours']} ({cites}) "
            f"| {deviation_words(sources, row['deviations'])} |"
        )
    return "\n".join(lines)


BLOCKS: dict[str, Callable[[Sources], str]] = {
    "status": status_block,
    "sources": sources_block,
    "defects": defects_block,
    "comparison": comparison_block,
}


def alt_attribute(text_: str) -> str:
    return (
        text_.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def render_readme(sources: Sources, markdown: str) -> str:
    """The README with its generated blocks and figure alt texts written anew."""
    for name, block in BLOCKS.items():
        # A block inside a quotation keeps the "> " on its marker lines.
        pattern = re.compile(
            rf"(^(?:> )?<!-- gen:{name} -->\n).*?(?=^(?:> )?<!-- /gen:{name} -->$)",
            re.MULTILINE | re.DOTALL,
        )
        content = block(sources)
        markdown, count = pattern.subn(
            lambda match, content=content: f"{match[1]}{content}\n", markdown
        )
        if count != 1:
            raise BuildError(f"README.md: expected one gen:{name} block, found {count}")
    for name, draw in THEMED.items():
        figure = draw(sources, LIGHT)
        alt = alt_attribute(figure.alt or figure.description)
        pattern = re.compile(rf'<img alt="[^"]*" src="docs/assets/{name}-light\.svg"')
        image = f'<img alt="{alt}" src="docs/assets/{name}-light.svg"'
        markdown, count = pattern.subn(lambda _, image=image: image, markdown)
        if count != 1:
            raise BuildError(f"README.md: expected one image of {name}, found {count}")
    return markdown


def build(sources: Sources) -> dict[Path, str]:
    """Every generated file and its content."""
    files: dict[Path, str] = charts.build(ROOT)
    for name, draw in THEMED.items():
        for palette in PALETTES:
            files[ASSETS / f"{name}-{palette.name}.svg"] = draw(
                sources, palette
            ).render()
    readme = ROOT / "README.md"
    files[readme] = render_readme(sources, readme.read_text(encoding="utf-8"))
    return files


# --------------------------------------------------------------------------
# Checks


def check_logos() -> list[str]:
    problems: list[str] = []
    meta = tomllib.loads((LOGOS / "icons.toml").read_text(encoding="utf-8"))
    on_disk = {path.stem for path in LOGOS.glob("*.svg")}
    for slug in sorted(on_disk - set(meta)):
        problems.append(f"logos/{slug}.svg is not recorded in logos/icons.toml")
    for slug, entry in sorted(meta.items()):
        path = LOGOS / f"{slug}.svg"
        if not path.exists():
            problems.append(
                f"logos/icons.toml records {slug}, but logos/{slug}.svg is missing"
            )
        elif hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            problems.append(
                f"logos/{slug}.svg differs from the Simple Icons file recorded"
            )
    return problems


def check_tapes() -> list[str]:
    problems: list[str] = []
    for tape in sorted(TAPES.glob("*.tape")):
        outputs = re.findall(
            r"^Output\s+(\S+)$", tape.read_text(encoding="utf-8"), re.MULTILINE
        )
        if not outputs:
            problems.append(f"tapes/{tape.name} has no Output line")
        for output_path in outputs:
            if not (ROOT / output_path).exists():
                problems.append(f"tapes/{tape.name}: {output_path} is not committed")
    return problems


def slug(heading: str) -> str:
    """GitHub's anchor for a heading."""
    plain = re.sub(r"<[^>]+>", "", heading)
    plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", plain).replace("`", "")
    plain = re.sub(r"[^\w\- ]", "", plain.strip().lower())
    return plain.replace(" ", "-")


def anchors(markdown: str) -> set[str]:
    found: set[str] = set()
    seen: dict[str, int] = {}
    in_code = False
    for line in markdown.splitlines():
        if line.startswith("```"):
            in_code = not in_code
        heading = None if in_code else re.match(r"^#{1,6} (.+)$", line)
        if heading:
            base = slug(heading.group(1))
            count = seen.get(base, 0)
            seen[base] = count + 1
            found.add(base if count == 0 else f"{base}-{count}")
    found.update(re.findall(r'<a (?:name|id)="([^"]+)"', markdown))
    return found


def check_links() -> list[str]:
    problems: list[str] = []
    pages = sorted(
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "docs").rglob("*.md")
        if not path.is_relative_to(ROOT / "docs" / "assets")
    )
    for name in (*LINKED_DOCUMENTS, *pages):
        document = ROOT / name
        markdown = document.read_text(encoding="utf-8")
        prose = re.sub(r"^```.*?^```", "", markdown, flags=re.MULTILINE | re.DOTALL)
        prose = re.sub(r"`[^`\n]*`", "", prose)
        targets_found = re.findall(r"\]\(([^)\s]+)\)", prose)
        targets_found += re.findall(r'(?:src|srcset|href)="([^"]+)"', prose)
        for target in targets_found:
            here = document.parent
            local = _ON_GITHUB.sub("", target)
            if local != target:
                here, local = ROOT, unquote(local)
            elif re.match(r"^[a-z][a-z0-9+.-]*:", target):
                continue
            path_part, _, anchor = local.partition("#")
            resolved = (here / path_part).resolve() if path_part else document
            if not resolved.exists():
                problems.append(f"{name}: {target} does not exist")
                continue
            if anchor and resolved.suffix == ".md":
                wanted = anchors(resolved.read_text(encoding="utf-8"))
                if anchor not in wanted:
                    problems.append(f"{name}: {target}: no heading with that anchor")
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the README's figures and the benchmark page from their "
        "sources, or check them."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="change nothing; fail if a figure, logo, tape or link is wrong",
    )
    options = parser.parse_args(argv)
    try:
        sources = load_sources()
        files = build(sources)
    except (BuildError, charts.ChartError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    figures = sum(path.suffix == ".svg" for path in files)
    generated = sorted(ASSETS.glob("*-light.svg")) + sorted(ASSETS.glob("*-dark.svg"))
    stale = [path for path in generated if path not in files]
    if not options.check:
        for path, content in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
        for path in stale:
            path.unlink()
        print(f"wrote {figures} figures and the generated text")
        return 0
    problems: list[str] = []
    for path, content in sorted(files.items()):
        rel = path.relative_to(ROOT)
        if not path.exists():
            problems.append(f"{rel} is missing; run `just readme-figures`")
        elif path.read_text(encoding="utf-8") != content:
            what = "'s generated text" if path.suffix == ".md" else ""
            problems.append(
                f"{rel}{what} differs from its source; run `just readme-figures`"
            )
    problems += [
        f"{path.relative_to(ROOT)} is no longer generated; delete it" for path in stale
    ]
    problems += check_logos() + check_tapes() + check_links()
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(
        f"ok: {figures} figures and the generated text match their sources; logos, "
        "tapes and links check out"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
