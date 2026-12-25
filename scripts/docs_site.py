"""Build the docs site and check what it loads (D31, C124):

    uv run --locked python scripts/docs_site.py

It runs ``mkdocs build --strict``, so a broken link or a page outside the
navigation fails it; takes out of the built site what the project does not
publish; and fails if a built page loads anything from another host, or a file
the site does not hold, which the strict build does not look for in raw HTML.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]

# Theme files the site does not ship. Material copies its search libraries for
# other languages into every site, `lunr-languages` under MPL-1.1 and `wordcut`
# under the LGPL (ADR 0005). Search in English, the site's one language, loads
# none of them.
UNSHIPPED = ("assets/javascripts/lunr",)

# The `rel` values of a <link> that only name a page, and load nothing.
_NAMES_A_PAGE = {"alternate", "author", "canonical", "help", "license", "next", "prev"}

# The attribute by which each element loads a file.
_LOADS = {
    "audio": ("src",),
    "embed": ("src",),
    "iframe": ("src",),
    "img": ("src", "srcset"),
    "input": ("src",),
    "link": ("href",),
    "object": ("data",),
    "script": ("src",),
    "source": ("src", "srcset"),
    "track": ("src",),
    "video": ("src", "poster"),
}

# What a stylesheet, or a style written in a page, loads.
_IN_CSS = re.compile(r"""url\(\s*['"]?([^'")]+)|@import\s+['"]([^'"]+)""")


class _Page(HTMLParser):
    """What one built page loads."""

    def __init__(self) -> None:
        super().__init__()
        self.loads: list[str] = []
        self.fetches_repository_facts = False
        self.draws_mermaid = False
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        self._in_style = tag == "style"
        self.loads += _in_css(values.get("style", ""))
        if values.get("data-md-component") == "source":
            self.fetches_repository_facts = True
        # The theme's script draws these with Mermaid, which it fetches from
        # unpkg.com when the page is read.
        if "mermaid" in values.get("class", "").split():
            self.draws_mermaid = True
        if tag == "link" and set(values.get("rel", "").split()) <= _NAMES_A_PAGE:
            return
        for name in _LOADS.get(tag, ()):
            value = values.get(name, "")
            if name == "srcset":
                self.loads += [part.split()[0] for part in value.split(",") if part]
            elif value:
                self.loads.append(value)

    def handle_endtag(self, tag: str) -> None:
        self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self.loads += _in_css(data)


def _in_css(text: str) -> list[str]:
    return [url or imported for url, imported in _IN_CSS.findall(text)]


def _problem(site: Path, page: Path, loaded: str, base_path: str) -> str | None:
    name = page.relative_to(site).as_posix()
    url = urlsplit(loaded)
    if url.scheme == "data":
        return None
    if url.scheme or url.netloc:
        return f"{name} loads {loaded} from another host"
    path = unquote(url.path)
    if not path:
        return None
    if path.startswith(base_path):
        target = site / path.removeprefix(base_path)
    else:
        target = page.parent / path
    # The site is built inside the checkout: a path with a `..` too many reaches
    # a file on disk that is not published.
    if target.is_file() and target.resolve().is_relative_to(site.resolve()):
        return None
    return f"{name} loads {loaded}, which the site does not hold"


def check_site(site: Path, base_path: str) -> list[str]:
    """What is wrong with the loads of the site built at ``site``, which is
    published under ``base_path``."""
    problems: list[str] = []
    for page in sorted(site.rglob("*")):
        if page.suffix == ".html":
            parsed = _Page()
            parsed.feed(page.read_text(encoding="utf-8"))
            loads = parsed.loads
            if parsed.fetches_repository_facts:
                problems.append(
                    f"{page.relative_to(site).as_posix()} fetches repository facts "
                    'from GitHub at run time (data-md-component="source"; remove '
                    "repo_url)"
                )
            if parsed.draws_mermaid:
                problems.append(
                    f"{page.relative_to(site).as_posix()} has a Mermaid diagram, "
                    "which the theme draws with a script from unpkg.com "
                    '(class="mermaid")'
                )
        elif page.suffix == ".css":
            loads = _in_css(page.read_text(encoding="utf-8"))
        else:
            continue
        found = (_problem(site, page, loaded, base_path) for loaded in loads)
        problems += dict.fromkeys(problem for problem in found if problem)
    return problems


def _base_path(config: Path) -> str:
    """The path of ``site_url``, under which the site is published."""
    found = re.search(r"^site_url: *(\S+)", config.read_text(encoding="utf-8"), re.M)
    return urlsplit(found[1]).path if found else "/"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the docs site strictly and check what it loads."
    )
    parser.add_argument(
        "--root", type=Path, default=ROOT, help="the folder that holds mkdocs.yml"
    )
    parser.add_argument(
        "--site-dir", type=Path, help="where to build (default: <root>/site)"
    )
    options = parser.parse_args(argv)
    config = options.root.resolve() / "mkdocs.yml"
    site = (options.site_dir or options.root / "site").resolve()
    mkdocs = [sys.executable, "-m", "mkdocs", "build", "--strict"]
    build = subprocess.run(  # noqa: S603 - our own interpreter and arguments
        [*mkdocs, "--config-file", str(config), "--site-dir", str(site)],
        capture_output=True,
        text=True,
        check=False,
    )
    sys.stderr.write(build.stdout + build.stderr)
    if build.returncode:
        return build.returncode
    for unshipped in UNSHIPPED:
        shutil.rmtree(site / unshipped, ignore_errors=True)
    problems = check_site(site, _base_path(config))
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"ok: the site is built at {site}, and loads nothing from another host")
    return 0


if __name__ == "__main__":
    sys.exit(main())
