"""Tests of the README figure generator, ``docs/assets/readme_assets.py``."""

import dataclasses
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import readme_assets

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


@pytest.mark.parametrize("current", [(4,), (4, 5), (4, 5, 9)])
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


def test_milestones_on_both_tracks_can_be_current_and_two_on_one(
    repository: Path,
) -> None:
    showcase = repository / "docs" / "assets" / "showcase.toml"
    for number in (4, 5, 9):
        edit(showcase, rf'(number = {number}\nstatus = )"\w+"', r'\g<1>"current"')

    assert readme_assets.main([]) == 0
    assert readme_assets.main(["--check"]) == 0
    readme = (repository / "README.md").read_text(encoding="utf-8")
    assert "milestone 9, Kubernetes target and autoscaling (track A)" in readme
