"""How olmOCR-bench's scorer is run, with its commands recorded instead of
run."""

import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from slm_ocr_bench.olmocrbench_scorer import COMMIT, EnvironmentScorer
from slm_ocr_bench.scorer_environment import ScoringError

REPOSITORY = Path("/a/repository")
PROJECT = REPOSITORY / "benchmarks" / "envs" / "olmocrbench"
ENVIRON = {
    "PATH": "/usr/bin",
    "HOME": "/home/someone",
    "SLM_OCR_ENGINE_HEADERS": "X-Token: secret",
    "VIRTUAL_ENV": "/elsewhere",
    "HF_TOKEN": "secret",
    "ANTHROPIC_API_KEY": "secret",
    "LC_ALL": "C.UTF-8",
}


def answer(**changed: Any) -> dict[str, Any]:
    held: dict[str, Any] = {
        "commit": COMMIT,
        "overall": 0.5,
        "interval": {"low": 0.25, "high": 0.75},
        "categories": {},
        "types": {},
        "tests": [],
        "configuration": {},
        "pins": {},
    }
    return held | changed


@dataclass
class Commands:
    """A stand-in for running commands: it keeps each, and the driver's check and
    score write ``checked_commit`` and ``written`` where they were told to."""

    written: dict[str, Any] | None = None
    checked_commit: str = COMMIT
    failing: bool = False
    ran: list[list[str]] = field(default_factory=list[list[str]])
    environments: list[dict[str, str]] = field(default_factory=list[dict[str, str]])

    def __call__(
        self, command: Sequence[str], environment: Mapping[str, str], log: Path
    ) -> str:
        command = list(command)
        self.ran.append(command)
        self.environments.append(dict(environment))
        if self.failing:
            raise ScoringError("uv exited 1; its output is in a log")
        output = Path(command[command.index("--output") + 1])
        if "check" in command:
            output.write_text(f"{self.checked_commit}\n")
            # The scorer prints as its process exits, once a math test has
            # started its browser.
            return "Cleaning up <playwright object>\n"
        if self.written is not None:
            output.write_text(json.dumps(self.written))
        return ""


def test_the_driver_runs_in_the_scorers_uv_project_with_a_home_of_its_own(
    tmp_path: Path,
) -> None:
    commands = Commands(answer())

    scored = EnvironmentScorer(REPOSITORY, ENVIRON, commands).score(
        tmp_path / "bench", "slm-ocr", tmp_path / "work"
    )

    (command,) = commands.ran
    assert command[:8] == [
        "uv",
        "run",
        "--project",
        str(PROJECT),
        "--locked",
        "python",
        str(PROJECT / "driver.py"),
        "score",
    ]
    assert command[command.index("--dir") + 1] == str(tmp_path / "bench")
    assert command[command.index("--candidate") + 1] == "slm-ocr"
    assert command[command.index("--seed") + 1] == "0"
    (environment,) = commands.environments
    # No variable of the harness's but these, so no credential reaches the
    # scorer's code.
    assert set(environment) == {
        "PATH",
        "LC_ALL",
        "HOME",
        "PYTHONUTF8",
        "PLAYWRIGHT_BROWSERS_PATH",
        "UV_CACHE_DIR",
        "UV_PYTHON_INSTALL_DIR",
    }
    assert environment["HOME"] == str(tmp_path / "work" / "home")
    assert (tmp_path / "work" / "home").is_dir()
    assert scored.overall == 0.5


@pytest.mark.parametrize(
    ("platform", "more", "browsers"),
    [
        ("darwin", {}, "/home/someone/Library/Caches/ms-playwright"),
        ("linux", {}, "/home/someone/.cache/ms-playwright"),
        ("linux", {"XDG_CACHE_HOME": "/a/cache"}, "/a/cache/ms-playwright"),
        ("win32", {"LOCALAPPDATA": "/a/local"}, "/a/local/ms-playwright"),
        ("win32", {}, "/home/someone/AppData/Local/ms-playwright"),
        ("linux", {"PLAYWRIGHT_BROWSERS_PATH": "/browsers"}, "/browsers"),
    ],
)
def test_the_browser_is_looked_for_where_it_was_installed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    more: dict[str, str],
    browsers: str,
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    commands = Commands(answer())

    EnvironmentScorer(REPOSITORY, ENVIRON | more, commands).score(
        tmp_path / "bench", "slm-ocr", tmp_path / "work"
    )

    (environment,) = commands.environments
    assert Path(environment["PLAYWRIGHT_BROWSERS_PATH"]) == Path(browsers)


def _on_path(tmp_path: Path) -> dict[str, str]:
    """An environment whose PATH holds a ``uv``."""
    uv = tmp_path / "bin" / "uv"
    uv.parent.mkdir()
    uv.write_text("#!/bin/sh\n")
    uv.chmod(0o755)
    return {**ENVIRON, "PATH": str(uv.parent)}


def test_the_check_runs_the_driver_on_the_tests_and_pdfs(tmp_path: Path) -> None:
    commands = Commands()
    scorer = EnvironmentScorer(REPOSITORY, _on_path(tmp_path), commands)

    scorer.check(tmp_path / "bench", tmp_path / "check")

    (command,) = commands.ran
    assert command[7:] == [
        "check",
        "--dir",
        str(tmp_path / "bench"),
        "--output",
        str(tmp_path / "check" / "commit.txt"),
    ]


@pytest.mark.parametrize(
    ("commands", "said"),
    [
        (Commands(failing=True), "just bench-chromium"),
        (Commands(checked_commit="0" * 40), "not f7cfe4c"),
    ],
)
def test_a_scorer_that_cannot_score_here_is_said_so_before_anything_is_parsed(
    tmp_path: Path, commands: Commands, said: str
) -> None:
    scorer = EnvironmentScorer(REPOSITORY, _on_path(tmp_path), commands)

    with pytest.raises(ScoringError, match=said):
        scorer.check(tmp_path / "bench", tmp_path / "check")


def test_a_check_that_wrote_no_commit_is_refused(tmp_path: Path) -> None:
    def silent(
        command: Sequence[str], environment: Mapping[str, str], log: Path
    ) -> str:
        return f"{COMMIT}\n"

    # What an earlier check left is not taken for this one's answer.
    (tmp_path / "check").mkdir()
    (tmp_path / "check" / "commit.txt").write_text(f"{COMMIT}\n")
    scorer = EnvironmentScorer(REPOSITORY, _on_path(tmp_path), silent)

    with pytest.raises(ScoringError, match="scorer wrote no commit"):
        scorer.check(tmp_path / "bench", tmp_path / "check")


def test_without_uv_the_scorer_cannot_run(tmp_path: Path) -> None:
    scorer = EnvironmentScorer(REPOSITORY, {"PATH": str(tmp_path)}, Commands())

    with pytest.raises(ScoringError, match="uv is not on PATH"):
        scorer.check(tmp_path / "bench", tmp_path / "check")


@pytest.mark.parametrize(
    ("written", "said"),
    [
        (None, "cannot be read"),
        ({"overall": 0.5}, "cannot be read"),
        (answer(commit="0" * 40), "not f7cfe4c"),
    ],
)
def test_an_answer_that_is_not_the_pinned_scorers_is_refused(
    tmp_path: Path, written: dict[str, Any] | None, said: str
) -> None:
    scorer = EnvironmentScorer(REPOSITORY, ENVIRON, Commands(written))

    with pytest.raises(ScoringError, match=said):
        scorer.score(tmp_path / "bench", "slm-ocr", tmp_path / "work")
