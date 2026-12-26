"""olmOCR-bench's official scorer, run in an environment of its own (C113, C116).

It runs in the uv project under ``benchmarks/envs/olmocrbench``, where only the
driver imports it, and its answer comes back as a file. Its math tests render
equations in the Chromium that Playwright's version there fixes, which is
installed once (``just bench-chromium``).
"""

import shutil
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from slm_ocr_bench.scorer_environment import (
    Execute,
    ScoringError,
    driver_command,
    execute,
    passed_on,
    uv_directories,
)

# The scorer of C116. Its environment locks this commit.
REPOSITORY = "https://github.com/allenai/olmocr"
COMMIT = "f7cfe4c22098b154c76b6ec950d1c0a464eecf8d"

ENVIRONMENT = Path("benchmarks/envs/olmocrbench")

# The seed of the bootstrap, so that a run's interval can be reproduced.
SEED = 0


class Interval(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    low: float
    high: float


class Category(BaseModel):
    """The tests of one of the benchmark's files, or the baseline tests."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    passed: int
    tests: int


class Kind(BaseModel):
    """The tests of one type, as the scorer's command also prints them."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    pass_rate: float
    tests: int


class JudgedTest(BaseModel):
    """One test, and whether the prediction passed it."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: str
    pdf: str
    page: int
    category: str
    type: str
    passed: bool


class Answer(BaseModel):
    """What the driver writes: the scorer's figures, as fractions."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    commit: str | None
    """The commit the driver's scorer was installed from, if it can tell."""
    overall: float
    interval: Interval
    categories: dict[str, Category]
    types: dict[str, Kind]
    tests: list[JudgedTest]
    configuration: dict[str, JsonValue]
    pins: dict[str, str]


class Scorer(Protocol):
    """A scorer of a folder in the benchmark's layout: its tests' JSONL files,
    ``pdfs/`` and a candidate's folder of predictions."""

    def check(self, bench: Path, work: Path) -> None:
        """Raise ``ScoringError`` if ``bench`` cannot be scored here, before
        anything is parsed."""
        ...

    def score(self, bench: Path, candidate: str, work: Path) -> Answer:
        """Score the predictions of ``candidate``, in ``work``."""
        ...


def _browsers_path(environ: Mapping[str, str]) -> str:
    """Where Playwright installed its browsers, which it would otherwise look for
    in the home directory it is given."""
    if named := environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return named
    home = Path(environ.get("HOME") or Path.home())
    if sys.platform == "darwin":
        return str(home / "Library" / "Caches" / "ms-playwright")
    if sys.platform == "win32":
        local = environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        return str(Path(local) / "ms-playwright")
    cache = environ.get("XDG_CACHE_HOME") or str(home / ".cache")
    return str(Path(cache) / "ms-playwright")


class EnvironmentScorer:
    """The scorer in its uv project."""

    def __init__(
        self,
        repository: Path,
        environ: Mapping[str, str],
        run: Execute = execute,
    ) -> None:
        self._project = repository / ENVIRONMENT
        self._environ = (
            passed_on(environ)
            | uv_directories(environ)
            | {
                "PLAYWRIGHT_BROWSERS_PATH": _browsers_path(environ),
                "PYTHONUTF8": "1",
            }
        )
        self._run = run

    def _driver(self, arguments: Sequence[str], work: Path) -> str:
        """Run the driver, which imports the scorer, with an empty home directory
        in ``work``: the scorer caches its rendered equations there."""
        home = work / "home"
        home.mkdir(parents=True, exist_ok=True)
        return self._run(
            driver_command(self._project, arguments),
            self._environ | {"HOME": str(home)},
            work / "scorer.log",
        )

    def check(self, bench: Path, work: Path) -> None:
        if shutil.which("uv", path=self._environ.get("PATH")) is None:
            raise ScoringError("uv is not on PATH")
        # A file, not the driver's output: the scorer prints as its process exits
        # once a math test has started its browser.
        output = work / "commit.txt"
        output.unlink(missing_ok=True)
        try:
            self._driver(["check", "--dir", str(bench), "--output", str(output)], work)
        except ScoringError as error:
            raise ScoringError(
                f"the scorer cannot score this here, and its log says why; its "
                f"math tests need the browser that `just bench-chromium` installs "
                f"({error})"
            ) from error
        try:
            commit = output.read_text("utf-8").strip()
        except OSError as error:
            raise ScoringError(f"the scorer wrote no commit: {error}") from error
        if commit != COMMIT:
            raise ScoringError(
                f"the installed scorer is of commit {commit}, not {COMMIT}, which "
                "is pinned"
            )

    def score(
        self, bench: Path, candidate: str, work: Path, *, seed: int = SEED
    ) -> Answer:
        work.mkdir(parents=True, exist_ok=True)
        output = work / "answer.json"
        self._driver(
            [
                "score",
                "--dir",
                str(bench),
                "--candidate",
                candidate,
                "--output",
                str(output),
                "--seed",
                str(seed),
            ],
            work,
        )
        try:
            answer = Answer.model_validate_json(output.read_bytes())
        except (OSError, ValidationError) as error:
            raise ScoringError(
                f"the scorer's answer cannot be read: {error}"
            ) from error
        if answer.commit != COMMIT:
            raise ScoringError(
                f"the installed scorer is of commit {answer.commit}, not {COMMIT}, "
                "which is pinned"
            )
        return answer
