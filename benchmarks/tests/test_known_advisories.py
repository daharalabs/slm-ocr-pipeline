"""The table of known advisories in ``docs/benchmarks.md`` against the locks of
the measuring tools' environments, so that a package that is bumped or dropped
does not leave its row behind (#164)."""

import re
import tomllib
from pathlib import Path
from typing import Any, cast

_ROOT = Path(__file__).resolve().parents[2]
_HEADING = "## Known advisories in benchmark environments"


def _locked(environment: str) -> set[tuple[str, str]]:
    lock = _ROOT / "benchmarks" / "envs" / environment / "uv.lock"
    packages = cast(
        "list[dict[str, Any]]", tomllib.loads(lock.read_text("utf-8"))["package"]
    )
    return {(package["name"], package["version"]) for package in packages}


def _rows() -> list[tuple[str, str, str]]:
    """Each row's environments, package and version."""
    page = (_ROOT / "docs" / "benchmarks.md").read_text("utf-8")
    section = page.partition(f"\n{_HEADING}\n")[2].partition("\n## ")[0]
    rows: list[tuple[str, str, str]] = []
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.startswith("| `") or len(cells) < 3:
            continue
        package, version = (cell.strip("`") for cell in cells[:2])
        environments = re.findall(r"`([a-z]+)`", cells[2])
        assert environments, f"the row of {package} names no environment"
        rows.extend((environment, package, version) for environment in environments)
    return rows


def test_every_row_names_a_package_the_environment_locks() -> None:
    rows = _rows()

    assert rows, f"docs/benchmarks.md has no table under '{_HEADING}'"
    stale = [
        f"{environment}: {package} {version}"
        for environment, package, version in rows
        # PyTorch's build without CUDA, which Linux installs, is the same
        # release with a local label.
        if (package, version) not in _locked(environment)
    ]
    assert stale == []
