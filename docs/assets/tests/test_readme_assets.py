"""Tests of the README figure generator, ``docs/assets/readme_assets.py``."""

import xml.etree.ElementTree as ET

import pytest
import readme_assets

SVG = "{http://www.w3.org/2000/svg}"


@pytest.fixture(scope="module")
def sources() -> readme_assets.Sources:
    return readme_assets.load_sources()


@pytest.fixture(scope="module")
def files(sources: readme_assets.Sources) -> dict[str, str]:
    built = readme_assets.build(sources)
    return {path.name: content for path, content in built.items()}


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


def test_every_defect_has_a_status_from_its_milestones(
    sources: readme_assets.Sources,
) -> None:
    for defect in sources.defects:
        states = {sources.milestone(n).status for n in defect.milestones}
        status = readme_assets.defect_status(defect, sources)
        if not defect.milestones:
            assert status == "unscheduled"
        elif states == {"done"}:
            assert status == "done"
        elif states & {"done", "in-progress"}:
            assert status == "in-progress"
        else:
            assert status == "planned"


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
