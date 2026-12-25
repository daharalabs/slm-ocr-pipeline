"""Tests of the docs site's build, ``scripts/docs_site.py`` (D31, C124)."""

import shutil
from pathlib import Path

import pytest

import docs_site

REPOSITORY = Path(__file__).resolve().parents[2]
BASE_PATH = "/slm-ocr-pipeline/"


def copy_of_the_sources(tmp_path: Path) -> Path:
    """What the site is built from, in a folder a test may break."""
    root = tmp_path / "sources"
    shutil.copytree(REPOSITORY / "docs", root / "docs")
    shutil.copyfile(REPOSITORY / "mkdocs.yml", root / "mkdocs.yml")
    return root


def build(root: Path, site: Path) -> int:
    return docs_site.main(["--root", str(root), "--site-dir", str(site)])


def test_the_site_builds_strictly_with_every_page_and_its_chart(
    tmp_path: Path,
) -> None:
    site = tmp_path / "site"

    assert build(REPOSITORY, site) == 0

    for page in (REPOSITORY / "docs").rglob("*.md"):
        relative = page.relative_to(REPOSITORY / "docs")
        if relative.parts[0] != "assets":
            assert (site / relative.with_suffix(".html")).is_file(), relative
    benchmarks = (site / "benchmarks.html").read_text(encoding="utf-8")
    for theme in ("light", "dark"):
        assert f"assets/accuracy-cost-{theme}.svg" in benchmarks
        assert (site / "assets" / f"accuracy-cost-{theme}.svg").is_file()
    assert (site / "search" / "search_index.json").is_file()
    # The README's own files are not pages or assets of the site.
    assert not (site / "assets" / "readme_assets.py").exists()
    assert not (site / "assets" / "README.html").exists()
    # Material's search libraries for other languages, some under MPL-1.1 and
    # the LGPL, are not part of the site (ADR 0005).
    assert not (site / "assets" / "javascripts" / "lunr").exists()


@pytest.mark.parametrize(
    ("page", "text", "named"),
    [
        ("modal.md", "[gone](no-such-page.md)", "no-such-page.md"),
        ("modal.md", "[gone](worker.md#no-such-heading)", "#no-such-heading"),
        # A relative link out of docs/ works on GitHub and not on the site.
        ("modal.md", "[terms](../GLOSSARY.md)", "../GLOSSARY.md"),
        # A page that the navigation does not reach.
        ("stray.md", "# Stray", "stray.md"),
    ],
)
def test_a_broken_copy_of_the_docs_fails_the_build(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    page: str,
    text: str,
    named: str,
) -> None:
    root = copy_of_the_sources(tmp_path)
    with (root / "docs" / page).open("a", encoding="utf-8") as document:
        document.write(f"\n{text}\n")

    assert build(root, tmp_path / "site") != 0

    errors = capsys.readouterr().err
    assert "Aborted with" in errors
    assert named in errors


def a_site(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(content, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    ("markup", "loaded"),
    [
        (
            '<script src="https://cdn.example/a.js"></script>',
            "https://cdn.example/a.js",
        ),
        ('<script src="//cdn.example/a.js"></script>', "//cdn.example/a.js"),
        (
            '<link rel="stylesheet" href="https://fonts.example/css?family=Inter">',
            "https://fonts.example/css?family=Inter",
        ),
        (
            '<link rel="preconnect" href="https://fonts.example">',
            "https://fonts.example",
        ),
        ('<img src="https://img.example/badge.svg">', "https://img.example/badge.svg"),
        (
            '<picture><source srcset="https://img.example/d.svg 2x"></picture>',
            "https://img.example/d.svg",
        ),
        (
            "<style>@font-face { src: url('https://fonts.example/a.woff2') }</style>",
            "https://fonts.example/a.woff2",
        ),
        (
            '<div style="background: url(https://img.example/b.png)"></div>',
            "https://img.example/b.png",
        ),
    ],
)
def test_a_load_from_another_host_is_found(
    tmp_path: Path, markup: str, loaded: str
) -> None:
    site = a_site(tmp_path, {"page.html": f"<!doctype html>{markup}"})

    assert docs_site.check_site(site, BASE_PATH) == [
        f"page.html loads {loaded} from another host"
    ]


@pytest.mark.parametrize(
    "stylesheet",
    [
        '@import "https://fonts.example/inter.css";',
        "a { background: url(//img.example/b.png) }",
    ],
)
def test_a_stylesheet_that_loads_from_another_host_is_found(
    tmp_path: Path, stylesheet: str
) -> None:
    site = a_site(tmp_path, {"assets/main.css": stylesheet})

    [problem] = docs_site.check_site(site, BASE_PATH)

    assert problem.startswith("assets/main.css loads ")


def test_links_a_reader_follows_are_not_loads(tmp_path: Path) -> None:
    site = a_site(
        tmp_path,
        {
            "page.html": '<link rel="canonical" href="https://site.example/page.html">'
            '<a href="https://github.com/daharalabs/slm-ocr-pipeline">source</a>'
            '<img src="data:image/svg+xml,%3Csvg/%3E">',
            "assets/main.css": "a { background: url(data:image/png;base64,AA==) }",
        },
    )

    assert docs_site.check_site(site, BASE_PATH) == []


def test_a_local_load_that_is_not_in_the_site_is_found(tmp_path: Path) -> None:
    # A path written in raw HTML, which `mkdocs build --strict` does not read.
    site = a_site(
        tmp_path,
        {
            "adr/page.html": '<img src="../assets/here.svg">'
            '<img src="assets/here.svg">'
            f'<img src="{BASE_PATH}assets/here.svg">'
            '<script src="../assets/gone.js"></script>',
            "assets/here.svg": "<svg/>",
        },
    )

    assert docs_site.check_site(site, BASE_PATH) == [
        "adr/page.html loads assets/here.svg, which the site does not hold",
        "adr/page.html loads ../assets/gone.js, which the site does not hold",
    ]


def test_a_local_load_that_climbs_out_of_the_site_is_found(tmp_path: Path) -> None:
    # The site is built inside the checkout, so one `..` too many reaches the
    # source file, which is on disk and will not be published.
    a_site(tmp_path, {"GLOSSARY.md": "# Glossary", "assets/here.svg": "<svg/>"})
    site = a_site(
        tmp_path / "site",
        {
            "page.html": '<img src="../assets/here.svg">',
            "adr/page.html": '<img src="../../GLOSSARY.md">'
            f'<img src="{BASE_PATH}../GLOSSARY.md">',
        },
    )

    assert docs_site.check_site(site, BASE_PATH) == [
        "adr/page.html loads ../../GLOSSARY.md, which the site does not hold",
        f"adr/page.html loads {BASE_PATH}../GLOSSARY.md, which the site does not hold",
        "page.html loads ../assets/here.svg, which the site does not hold",
    ]


def test_the_theme_fetching_repository_facts_is_found(tmp_path: Path) -> None:
    # Material fetches stars and forks from api.github.com for this element,
    # which `repo_url` in mkdocs.yml adds.
    site = a_site(
        tmp_path,
        {
            "page.html": '<a href="https://github.com/a/b" '
            'data-md-component="source">a/b</a>'
        },
    )

    assert docs_site.check_site(site, BASE_PATH) == [
        "page.html fetches repository facts from GitHub at run time "
        '(data-md-component="source"; remove repo_url)'
    ]


def test_a_mermaid_diagram_is_found(tmp_path: Path) -> None:
    # The theme's script draws it with a script it fetches from unpkg.com, which
    # no `src` in the built page names.
    site = a_site(
        tmp_path,
        {"page.html": '<pre class="mermaid"><code>graph LR; a-->b</code></pre>'},
    )

    assert docs_site.check_site(site, BASE_PATH) == [
        "page.html has a Mermaid diagram, which the theme draws with a script "
        'from unpkg.com (class="mermaid")'
    ]
