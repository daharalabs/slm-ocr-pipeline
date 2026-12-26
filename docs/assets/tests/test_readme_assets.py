"""Tests of the README figure generator, ``docs/assets/readme_assets.py``."""

import dataclasses
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import readme_assets

from slm_ocr_bench import charts

SVG = "{http://www.w3.org/2000/svg}"


@pytest.fixture(scope="module")
def sources() -> readme_assets.Sources:
    return readme_assets.load_sources()


@pytest.fixture(scope="module")
def files(sources: readme_assets.Sources) -> dict[str, str]:
    built = readme_assets.build(sources)
    return {
        path.name: content for path, content in built.items() if path.suffix == ".svg"
    }


def test_the_committed_assets_match_their_sources() -> None:
    # The same check as the readme-check hook, so `just check` fails on a
    # stale figure, a changed logo, a tape without its GIF or a broken link.
    assert readme_assets.main(["--check"]) == 0


def test_a_build_is_a_pure_function_of_the_sources(
    sources: readme_assets.Sources,
) -> None:
    assert readme_assets.build(sources) == readme_assets.build(sources)


def test_every_figure_comes_in_both_themes(files: dict[str, str]) -> None:
    for name in readme_assets.THEMED:
        assert f"{name}-light.svg" in files
        assert f"{name}-dark.svg" in files


def test_every_figure_is_titled_described_and_still_for_reduced_motion(
    files: dict[str, str],
) -> None:
    for name, content in files.items():
        root = ET.fromstring(content)  # noqa: S314 - our own output
        assert root.get("role") == "img", name
        title = root.find(f"{SVG}title")
        desc = root.find(f"{SVG}desc")
        assert title is not None, name
        assert title.text, name
        assert desc is not None, name
        assert desc.text, name
        assert "prefers-reduced-motion:reduce" in content, name


def test_no_figure_loads_anything_from_outside() -> None:
    for path in readme_assets.ASSETS.glob("*.svg"):
        content = path.read_text(encoding="utf-8")
        assert "href=" not in content, path
        assert "@import" not in content, path
        assert "url(http" not in content, path


@pytest.mark.parametrize(
    ("fixes", "expected"),
    [
        ("Q1, Q2 (the reference has no tests, CI or lint).", ["Q1", "Q2"]),
        (
            "A1\u2013A5, R4, S2 (in part), S6.",
            ["A1", "A2", "A3", "A4", "A5", "R4", "S2", "S6"],
        ),
        ("R3, R4 (in part), R5", ["R3", "R4", "R5"]),
    ],
)
def test_a_fixes_line_names_its_defects(fixes: str, expected: list[str]) -> None:
    assert readme_assets._expand(fixes) == expected  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("milestones", "expected"),
    [
        ((), "unscheduled"),
        ((3,), "done"),
        ((3, 7), "partly"),
        ((7, 9), "current"),
        ((5,), "planned"),
    ],
)
def test_a_defect_is_fixed_only_when_every_milestone_that_fixes_it_is_done(
    sources: readme_assets.Sources, milestones: tuple[int, ...], expected: str
) -> None:
    status = {3: "done", 5: "planned", 7: "current", 9: "planned"}
    given = dataclasses.replace(
        sources,
        milestones=tuple(
            dataclasses.replace(m, status=status.get(m.number, m.status))
            for m in sources.milestones
        ),
    )
    defect = dataclasses.replace(sources.defects[0], milestones=milestones)
    assert readme_assets.defect_status(defect, given) == expected


def with_releases(
    sources: readme_assets.Sources, releases: dict[int, str]
) -> readme_assets.Sources:
    """The sources with just these milestones done, each with its release."""
    return dataclasses.replace(
        sources,
        milestones=tuple(
            dataclasses.replace(
                m,
                status="done" if m.number in releases else "planned",
                release=releases.get(m.number),
            )
            for m in sources.milestones
        ),
    )


@pytest.mark.parametrize(
    ("releases", "expected"),
    [
        ({1: "v0.1.0"}, "Milestone 1 is released (`v0.1.0`)."),
        (
            {1: "v0.1.0", 2: "v0.2.0"},
            "Milestones 1 and 2 are released (`v0.1.0`, `v0.2.0`).",
        ),
        (
            {1: "v0.1.0", 2: "v0.2.0", 3: "v0.3.0", 7: "v0.4.0"},
            "Milestones 1 to 3 and 7 are released "
            "(`v0.1.0`, `v0.2.0`, `v0.3.0`, `v0.4.0`).",
        ),
    ],
)
def test_the_status_line_names_only_the_released_milestones(
    sources: readme_assets.Sources, releases: dict[int, str], expected: str
) -> None:
    # The tracks close their milestones out of numerical order.
    block = readme_assets.status_block(with_releases(sources, releases))
    assert block.endswith(expected), block


def test_releases_are_in_version_order_not_milestone_order(
    sources: readme_assets.Sources,
) -> None:
    given = with_releases(sources, {3: "v0.9.0", 4: "v0.11.0", 7: "v0.10.0"})
    assert given.releases == ("v0.9.0", "v0.10.0", "v0.11.0")


def test_a_deviation_row_says_what_is_in_place_and_what_is_planned(
    repository: Path,
) -> None:
    register = repository / "docs" / "deviations.md"
    register.write_text(
        "| V1 | a | b | c | D5 | In place (milestone 2): x. "
        "Planned (milestones 6, 9): y. |\n"
        "| V2 | a | b | c | D5 | Planned (from milestone 6): z |\n",
        encoding="utf-8",
    )
    assert readme_assets.read_deviations() == {
        "V1": readme_assets.Deviation((2,), (6, 9)),
        "V2": readme_assets.Deviation((), (6,)),
    }


def test_the_register_marks_which_defects_are_inferred(
    sources: readme_assets.Sources,
) -> None:
    inferred = {defect.id for defect in sources.defects if defect.inferred}
    assert {"A4", "P5"} <= inferred
    assert "R1" not in inferred


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the repository that the generator reads in place of this one."""
    root = readme_assets.ROOT
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        cwd=root,
        capture_output=True,
        check=True,
        text=True,
    ).stdout.split("\0")
    for name in filter(None, tracked):
        source = root / name
        # A file deleted but not yet committed is listed and is not there.
        if source.exists():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, tmp_path / name, follow_symlinks=False)
    for constant in ("ASSETS", "LOGOS", "TAPES", "EXAMPLE"):
        inside = getattr(readme_assets, constant).relative_to(root)
        monkeypatch.setattr(readme_assets, constant, tmp_path / inside)
    monkeypatch.setattr(readme_assets, "ROOT", tmp_path)
    return tmp_path


def edit(path: Path, pattern: str, replacement: str) -> None:
    content, count = re.subn(
        pattern, replacement, path.read_text(encoding="utf-8"), count=1, flags=re.M
    )
    assert count == 1, pattern
    path.write_text(content, encoding="utf-8")


def check_errors(capsys: pytest.CaptureFixture[str]) -> str:
    assert readme_assets.main(["--check"]) == 1
    return capsys.readouterr().err


def test_check_passes_on_an_untouched_copy(repository: Path) -> None:
    assert readme_assets.main(["--check"]) == 0


def test_check_fails_on_a_stale_figure(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit(repository / "docs" / "assets" / "hero-light.svg", "Documents in", "Pages in")
    assert "hero-light.svg differs from its source" in check_errors(capsys)


def test_check_fails_on_a_broken_link(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit(repository / "README.md", r"\]\(GLOSSARY\.md\)", "](GLOSSARIES.md)")
    assert "README.md: GLOSSARIES.md does not exist" in check_errors(capsys)


@pytest.mark.parametrize(
    ("document", "path", "problem"),
    [
        # A page of the docs site links out of docs/ by the file's URL on GitHub.
        ("docs/pipeline.md", "blob/main/no-such-file.py", "does not exist"),
        (
            "docs/adr/0001-two-targets-one-contract.md",
            "tree/main/no-such-dir/",
            "does not exist",
        ),
        (
            "docs/pipeline.md",
            "blob/main/GLOSSARY.md#no-such-heading",
            "no heading with that anchor",
        ),
    ],
)
def test_check_fails_on_a_broken_link_into_the_repository(
    repository: Path,
    capsys: pytest.CaptureFixture[str],
    document: str,
    path: str,
    problem: str,
) -> None:
    link = f"https://github.com/daharalabs/slm-ocr-pipeline/{path}"
    with (repository / document).open("a", encoding="utf-8") as page:
        page.write(f"\n[a link]({link})\n")
    errors = check_errors(capsys)
    assert f"{document}: {link}" in errors
    assert problem in errors


def test_check_fails_on_a_broken_link_in_the_results_readme(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit(
        repository / "results" / "README.md",
        r"\]\(schema/result\.v1\.schema\.json\)",
        "](schema/result.v2.schema.json)",
    )
    assert (
        "results/README.md: schema/result.v2.schema.json does not exist"
        in check_errors(capsys)
    )


@pytest.mark.parametrize(
    ("pattern", "replacement"),
    [
        (r"Deviations: the \d+ rows", "Deviations: the 3 rows"),
        (r"(<img alt=\"Figure 4[^\"]*?)\d+ fixed", r"\g<1>30 fixed"),
        (r"\| Planned \(M5, M10, M13\) \|", "| **In place** (M5) |"),
    ],
)
def test_check_fails_when_the_readmes_counts_or_status_are_edited(
    repository: Path,
    capsys: pytest.CaptureFixture[str],
    pattern: str,
    replacement: str,
) -> None:
    edit(repository / "README.md", pattern, replacement)
    assert "README.md's generated text differs" in check_errors(capsys)


def test_check_fails_when_the_deviations_register_gains_a_row(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    register = repository / "docs" / "deviations.md"
    with register.open("a", encoding="utf-8") as rows:
        rows.write("| V99 | a | b | c | D2 | Planned (milestone 9) |\n")
    errors = check_errors(capsys)
    assert "README.md's generated text differs" in errors
    assert "numbers-light.svg differs from its source" in errors

    assert readme_assets.main([]) == 0
    assert readme_assets.main(["--check"]) == 0


@pytest.mark.parametrize(
    ("heading", "anchor"),
    [
        ("01 · In one minute", "01--in-one-minute"),
        ("Credits and licence", "credits-and-licence"),
        ("The `parse` command, end to end", "the-parse-command-end-to-end"),
        ("[Schemathesis](https://example.test)", "schemathesis"),
    ],
)
def test_anchors_follow_githubs_rule(heading: str, anchor: str) -> None:
    assert readme_assets.slug(heading) == anchor


def test_a_repeated_heading_gets_a_numbered_anchor() -> None:
    assert readme_assets.anchors("# Notes\n\n## Notes\n") == {"notes", "notes-1"}


def test_contrast_is_wcags_ratio() -> None:
    assert readme_assets.contrast("#000000", "#FFFFFF") == pytest.approx(21)
    assert readme_assets.contrast("#777777", "#777777") == pytest.approx(1)


def with_current(
    sources: readme_assets.Sources, current: tuple[int, ...]
) -> readme_assets.Sources:
    """The sources with just these milestones current, and those not done planned."""
    return dataclasses.replace(
        sources,
        milestones=tuple(
            dataclasses.replace(m, status="current")
            if m.number in current
            else dataclasses.replace(
                m, status="done" if m.status == "done" else "planned"
            )
            for m in sources.milestones
        ),
    )


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ((4,), "; milestone 4, Inference on Modal, is current."),
        (
            (4, 5),
            "; milestone 4, Inference on Modal (track B), and milestone 5, "
            "Evaluation harness (track B), are current.",
        ),
        (
            (4, 5, 9),
            "; milestone 4, Inference on Modal (track B), milestone 5, Evaluation "
            "harness (track B), and milestone 9, Kubernetes target and autoscaling "
            "(track A), are current.",
        ),
        (
            (4, 5, 6, 9),
            "; milestone 4, Inference on Modal (track B), milestone 5, Evaluation "
            "harness (track B), milestone 6, Modal target (track B), and milestone "
            "9, Kubernetes target and autoscaling (track A), are current.",
        ),
    ],
)
def test_the_status_line_names_each_current_milestones_track(
    sources: readme_assets.Sources, current: tuple[int, ...], expected: str
) -> None:
    block = readme_assets.status_block(with_current(sources, current))
    assert block.endswith(expected), block


def status_texts(content: str) -> list[tuple[float, float, str]]:
    """Where each line of a figure that says what is current starts, its font
    size and its words."""
    return [
        (float(element.get("x", "0")), float(element.get("font-size", "0")), words)
        for element in ET.fromstring(content).iter(f"{SVG}text")  # noqa: S314
        if "urrent:" in (words := "".join(element.itertext())) or "current." in words
    ]


@pytest.mark.parametrize("current", [(4,), (4, 5), (4, 5, 9), (4, 5, 6, 9)])
@pytest.mark.parametrize(
    ("name", "right_edge"),
    # The hero's line ends before the drawing of a page, at 712.
    [("hero", 712), ("milestones", readme_assets.WIDTH - 40)],
)
def test_a_figures_line_of_current_milestones_fits(
    sources: readme_assets.Sources,
    current: tuple[int, ...],
    name: str,
    right_edge: int,
) -> None:
    draw = readme_assets.THEMED[name]
    figure = draw(with_current(sources, current), readme_assets.PALETTES[0])

    [(x, size, words)] = status_texts(figure.render())

    assert x + readme_assets.width_of(words, size) <= right_edge, words
    for number in current:
        assert str(number) in words


def with_done(
    sources: readme_assets.Sources, done: tuple[int, ...]
) -> readme_assets.Sources:
    """The sources with just these milestones done, and the others current."""
    return dataclasses.replace(
        sources,
        milestones=tuple(
            dataclasses.replace(m, status="done" if m.number in done else "current")
            for m in sources.milestones
        ),
    )


def words_of(sources: readme_assets.Sources, name: str) -> str:
    """Every line of text a figure draws, one a line."""
    figure = readme_assets.THEMED[name](sources, readme_assets.PALETTES[0])
    drawn = ET.fromstring(figure.render()).iter(f"{SVG}text")  # noqa: S314
    return "\n".join("".join(element.itertext()) for element in drawn)


@pytest.mark.parametrize(
    ("done", "chip", "footnote"),
    [
        (
            (1, 2, 3, 7, 8),
            "two targets planned",
            "KEDA is to scale the Kubernetes worker and engine from zero (M9); "
            "the Modal target is to use Modal's own autoscaler (M6).",
        ),
        (
            (1, 2, 3, 7, 8, 9),
            "Modal target planned",
            "KEDA scales the Kubernetes worker and engine from zero (M9); "
            "the Modal target is to use Modal's own autoscaler (M6).",
        ),
        (
            (1, 2, 3, 6, 7, 8, 9),
            "Kubernetes or Modal",
            "KEDA scales the Kubernetes worker and engine from zero (M9). "
            "The Modal target uses Modal's own autoscaler.",
        ),
    ],
)
def test_the_figures_say_which_target_is_built(
    sources: readme_assets.Sources,
    done: tuple[int, ...],
    chip: str,
    footnote: str,
) -> None:
    given = with_done(sources, done)

    assert chip in words_of(given, "hero").splitlines()
    # The chip ends before the drawing of a page, at 712.
    hero = readme_assets.THEMED["hero"](given, readme_assets.PALETTES[0]).render()
    [middle] = [
        float(element.get("x", "0"))
        for element in ET.fromstring(hero).iter(f"{SVG}text")  # noqa: S314
        if element.text == chip
    ]
    assert middle + readme_assets.width_of(chip, 15) / 2 + 15 <= 712
    assert footnote in words_of(given, "targets").splitlines()


def test_milestones_on_both_tracks_can_be_current_and_three_on_one(
    repository: Path,
) -> None:
    showcase = repository / "docs" / "assets" / "showcase.toml"
    for number in (4, 5, 6, 9):
        edit(showcase, rf'(number = {number}\nstatus = )"\w+"', r'\g<1>"current"')

    assert readme_assets.main([]) == 0
    assert readme_assets.main(["--check"]) == 0
    readme = (repository / "README.md").read_text(encoding="utf-8")
    assert "milestone 6, Modal target (track B)" in readme
    assert "milestone 9, Kubernetes target and autoscaling (track A)" in readme


# --------------------------------------------------------------------------
# The chart and the benchmark page, and README figure 7 (C123)

FIGURE_7 = ("docs/assets/benchmarks-light.svg", "docs/assets/benchmarks-dark.svg")
CHART_AND_PAGE = (
    "docs/assets/accuracy-cost-light.svg",
    "docs/assets/accuracy-cost-dark.svg",
    "docs/benchmarks.md",
)


def add_made_up_results(repository: Path) -> None:
    """The harness's made-up result files, in the copy's own results/."""
    made_up = repository / "benchmarks" / "tests" / "fixtures" / "made-up-results"
    for path in made_up.glob("*/*/*.json"):
        target = repository / "results" / path.relative_to(made_up)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


def switch_figure_7(repository: Path, to: str) -> None:
    showcase = repository / "docs" / "assets" / "showcase.toml"
    edit(showcase, r"^from_results = \w+$", f"from_results = {to}")


def contents(repository: Path, names: tuple[str, ...]) -> list[bytes]:
    return [(repository / name).read_bytes() for name in names]


def figure_7_alt(repository: Path) -> str:
    readme = (repository / "README.md").read_text(encoding="utf-8")
    [alt] = re.findall(r'<img alt="(Figure 7[^"]*)"', readme)
    return alt


def test_figure_7_is_as_it_was_with_result_files_until_the_setting_changes(
    repository: Path,
) -> None:
    switch_figure_7(repository, "false")
    before = contents(repository, FIGURE_7)
    alt = figure_7_alt(repository)
    add_made_up_results(repository)

    assert readme_assets.main([]) == 0

    assert contents(repository, FIGURE_7) == before
    assert figure_7_alt(repository) == alt
    assert b"No figures yet" in before[0]
    assert readme_assets.main(["--check"]) == 0


def test_figure_7_is_drawn_from_the_results_once_the_setting_says_so(
    repository: Path,
) -> None:
    add_made_up_results(repository)
    switch_figure_7(repository, "true")

    assert readme_assets.main([]) == 0

    for content in contents(repository, FIGURE_7):
        root = ET.fromstring(content)  # noqa: S314 - our own output
        said = "\n".join(
            "".join(element.itertext()) for element in root.iter(f"{SVG}text")
        )
        assert "50.00 \u00b7 $2 engine cost" in said
        assert "40.00 \u00b7 $4 engine cost" in said
        assert "engine not saturated (25% of samples)" in said
        assert "Published, not measured here" in said
        assert "No figures yet" not in said
    assert "50.00" in figure_7_alt(repository)
    assert readme_assets.main(["--check"]) == 0


def test_figure_7_switched_over_with_no_result_file_says_there_is_none(
    repository: Path,
) -> None:
    switch_figure_7(repository, "true")

    assert readme_assets.main([]) == 0

    for content in contents(repository, FIGURE_7):
        assert b"No figures yet" in content


def test_the_setting_is_true_or_false(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    switch_figure_7(repository, '"no"')

    assert "from_results must be true or false" in check_errors(capsys)


def test_check_fails_when_a_result_file_is_added_and_nothing_redrawn(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_made_up_results(repository)

    said = check_errors(capsys)

    for name in CHART_AND_PAGE:
        assert name in said


@pytest.mark.parametrize(
    ("name", "pattern", "replacement"),
    [
        ("docs/assets/accuracy-cost-light.svg", "No figures yet", "Some figures"),
        ("docs/assets/accuracy-cost-dark.svg", "No figures yet", "Some figures"),
        ("docs/benchmarks.md", "No result file is committed yet", "A result"),
    ],
)
def test_check_fails_when_the_chart_or_the_page_is_edited_by_hand(
    repository: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    pattern: str,
    replacement: str,
) -> None:
    edit(repository / name, pattern, replacement)

    assert f"{name}" in check_errors(capsys)


def test_check_names_a_result_file_the_generator_refuses(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_made_up_results(repository)
    path = "results/olmocr-bench/slm-ocr/2000-01-01-fixture-accuracy.json"
    edit(repository / path, '"kind": "modal"', '"kind": "simulator"')

    assert f"{path}: its engine is 'simulator'" in check_errors(capsys)


def test_the_charts_themes_are_the_figures_palettes() -> None:
    for theme, palette in zip(charts.THEMES, readme_assets.PALETTES, strict=True):
        for name, value in dataclasses.asdict(theme).items():
            assert getattr(palette, name) == value, (theme.name, name)
