"""The table of known advisories in ``docs/benchmarks.md`` against the locks of
the measuring tools' environments and the committed snapshot of Dependabot's
alerts on them (``benchmarks/scripts/snapshot_advisories.py``), so that every
advisory a lock is affected by has a row and no row is left behind (#164)."""

import re
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any, cast

from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

_ROOT = Path(__file__).resolve().parents[2]
_ENVIRONMENTS = _ROOT / "benchmarks" / "envs"
_HEADING = "## Known advisories in benchmark environments"

# An environment, a package and a version it locks.
_Locked = tuple[str, str, str]


def _locked(environment: str) -> dict[str, set[str]]:
    """Every version the lock holds of each package, without its local label:
    PyTorch's build without CUDA (``+cpu``), which Linux installs, is the same
    release."""
    lock = _ENVIRONMENTS / environment / "uv.lock"
    packages = cast(
        "list[dict[str, Any]]", tomllib.loads(lock.read_text("utf-8"))["package"]
    )
    versions: dict[str, set[str]] = {}
    for package in packages:
        name = str(canonicalize_name(package["name"]))
        versions.setdefault(name, set()).add(Version(package["version"]).public)
    return versions


def _section() -> str:
    page = (_ROOT / "docs" / "benchmarks.md").read_text("utf-8")
    return page.partition(f"\n{_HEADING}\n")[2].partition("\n## ")[0]


def _rows() -> dict[_Locked, tuple[Counter[str], set[str]]]:
    """For each environment, package and version a row names: how many
    advisories of each severity it counts, and the ones it names."""
    rows: dict[_Locked, tuple[Counter[str], set[str]]] = {}
    for line in _section().splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.startswith("| `") or len(cells) < 4:
            continue
        package, version = (cell.strip("`") for cell in cells[:2])
        environments = re.findall(r"`([a-z]+)`", cells[2])
        assert environments, f"the row of {package} names no environment"
        counts: Counter[str] = Counter()
        for number, severity in re.findall(
            r"(\d+) (critical|high|medium|low)\b", cells[3]
        ):
            counts[severity] += int(number)
        named = set(re.findall(r"GHSA(?:-[0-9a-z]{4}){3}", cells[3]))
        for environment in environments:
            key = (environment, str(canonicalize_name(package)), version)
            assert key not in rows, f"two rows for {key}"
            rows[key] = (counts, named)
    assert rows, f"docs/benchmarks.md has no table under '{_HEADING}'"
    return rows


def _snapshot() -> list[str]:
    return (_ENVIRONMENTS / "advisories.tsv").read_text("utf-8").splitlines()


def _affected() -> dict[_Locked, dict[str, str]]:
    """For each locked version that a range of the snapshot covers: its
    advisories, with their severities."""
    locks: dict[str, dict[str, set[str]]] = {}
    affected: dict[_Locked, dict[str, str]] = {}
    for line in _snapshot():
        if line.startswith("#"):
            continue
        environment, name, advisory, severity, covered = line.split("\t")
        if environment not in locks:
            locks[environment] = _locked(environment)
        # GitHub writes "= 1.0" where a specifier writes "==1.0".
        clauses = (clause.split() for clause in covered.split(","))
        specifiers = SpecifierSet(
            ",".join(
                ("==" if operator == "=" else operator) + bound
                for operator, bound in clauses
            )
        )
        package = str(canonicalize_name(name))
        for version in locks[environment].get(package, set()):
            if specifiers.contains(version, prereleases=True):
                key = (environment, package, version)
                affected.setdefault(key, {})[advisory] = severity
    assert affected, "the snapshot covers nothing the locks hold"
    return affected


def test_a_listed_package_is_locked_at_its_rows_versions_only() -> None:
    listed: dict[tuple[str, str], set[str]] = {}
    for environment, package, version in _rows():
        listed.setdefault((environment, package), set()).add(version)

    differing = [
        f"{environment}: {package} is locked at {sorted(locked)}, "
        f"listed at {sorted(versions)}"
        for (environment, package), versions in listed.items()
        if (locked := _locked(environment).get(package, set())) != versions
    ]

    assert differing == []


def test_every_advisory_a_lock_is_affected_by_has_a_row() -> None:
    assert sorted(_affected().keys() - _rows().keys()) == []


def test_every_row_is_of_a_version_the_snapshot_covers() -> None:
    assert sorted(_rows().keys() - _affected().keys()) == []


def test_each_row_counts_and_names_the_advisories_of_its_version() -> None:
    affected = _affected()

    wrong = [
        f"{key}: the row has {dict(counts)}, the snapshot "
        f"{dict(Counter(affected[key].values()))}; "
        f"not in the snapshot: {sorted(named - affected[key].keys())}"
        for key, (counts, named) in _rows().items()
        if key in affected
        and (
            counts != Counter(affected[key].values())
            or not named <= affected[key].keys()
        )
    ]

    assert wrong == []


def test_the_table_is_dated_as_the_snapshot() -> None:
    dated = re.search(r"\d{4}-\d{2}-\d{2}", _snapshot()[0])

    assert dated, "the snapshot's first line has no date"
    assert f"as of {dated.group()}" in _section()
