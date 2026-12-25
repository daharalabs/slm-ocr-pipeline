"""The commands that run the official scorer, in its uv project and in the image
of C115, with a stand-in for running them."""

import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from slm_ocr_bench.omnidocbench_scorer import (
    COMMIT,
    IMAGE,
    IMAGE_DIGEST,
    IMAGE_TAG,
    EnvironmentScorer,
    ImageScorer,
    ScoringError,
    execute,
)

REPOSITORY = Path("/a/repository")
ENVIRON = {
    "PATH": "/usr/bin",
    "HOME": "/home/someone",
    "SLM_OCR_ENGINE_HEADERS": "X-Token: secret",
    "OMNIDOCBENCH_MATCH_WORKERS": "99",
    "CDM_PDFLATEX": "/elsewhere",
    "PYTHONPATH": "/elsewhere",
    "VIRTUAL_ENV": "/elsewhere",
}


def answer(*, cdm: bool, commit: str | None = COMMIT) -> dict[str, Any]:
    return {
        "overall": 90.0 if cdm else None,
        "metrics": {},
        "attributes": {},
        "pages": {},
        "fallbacks": {},
        "commit": commit,
        "cdm": cdm,
        "configuration": {},
        "pins": {},
        "formula_renders": None,
    }


@dataclass
class Commands:
    """A stand-in for running commands: it keeps each, and the driver's score
    writes ``written`` where it was told to."""

    written: dict[str, Any] | str | None
    staged_commit: str = COMMIT
    failing: str | None = None
    ran: list[list[str]] = field(default_factory=list[list[str]])
    environments: list[dict[str, str]] = field(default_factory=list[dict[str, str]])

    def __call__(
        self, command: Sequence[str], environment: Mapping[str, str], log: Path
    ) -> str:
        command = list(command)
        self.ran.append(command)
        self.environments.append(dict(environment))
        if self.failing is not None and self.failing in command:
            raise ScoringError(f"{command[0]} exited 1")
        if "stage" in command:
            return f"a line before\n{self.staged_commit}\n"
        if "score" in command and self.written is not None:
            text = (
                self.written
                if isinstance(self.written, str)
                else json.dumps(self.written)
            )
            if command[0] == "docker":
                mount = next(a for a in command if a.endswith("target=/output"))
                output = Path(mount.split("source=")[1].split(",")[0]) / "answer.json"
            else:
                output = Path(command[command.index("--output") + 1])
            output.write_text(text)
        return ""


def test_without_cdm_the_driver_runs_in_the_scorers_uv_project(
    tmp_path: Path,
) -> None:
    commands = Commands(answer(cdm=False))
    scorer = EnvironmentScorer(REPOSITORY, ENVIRON, commands)

    scored = scorer.score(
        tmp_path / "gt.json", tmp_path / "predictions", tmp_path / "work", 3
    )

    (command,) = commands.ran
    project = REPOSITORY / "benchmarks" / "envs" / "omnidocbench"
    assert command[:7] == [
        "uv",
        "run",
        "--project",
        str(project),
        "--locked",
        "python",
        str(project / "driver.py"),
    ]
    assert command[7] == "score"
    assert command[command.index("--workers") + 1] == "3"
    assert "--cdm" not in command
    assert commands.environments == [{"PATH": "/usr/bin", "HOME": "/home/someone"}]
    assert scored.environment == "benchmarks/envs/omnidocbench"
    assert scored.image_digest is None


def test_with_cdm_the_pinned_image_runs_with_no_network_and_only_its_mounts(
    tmp_path: Path,
) -> None:
    commands = Commands(answer(cdm=True))
    scorer = ImageScorer(REPOSITORY, ENVIRON, commands, log=tmp_path / "docker.log")
    ground_truth = tmp_path / "ground-truth.json"
    predictions = tmp_path / "predictions"
    work = tmp_path / "work"

    scorer.check()
    scored = scorer.score(ground_truth, predictions, work, 2)

    inspect, stage, run = commands.ran
    assert inspect == ["docker", "image", "inspect", "--format", "{{.Id}}", IMAGE]
    pinned = f"ghcr.io/zeng-weijun/omnidocbench-eval@{IMAGE_DIGEST}"
    assert pinned == IMAGE
    assert stage[-2:] == ["stage", str(work / "code")]
    assert run[:4] == ["docker", "run", "--rm", "--pull"]
    assert run[run.index("--pull") + 1] == "never"
    assert run[run.index("--network") + 1] == "none"
    assert run[run.index("--platform") + 1] == "linux/amd64"
    mounts = [run[i + 1] for i, part in enumerate(run) if part == "--mount"]
    real = tmp_path.resolve()
    assert mounts == [
        f"type=bind,source={real / 'work' / 'code'},target=/code,readonly",
        f"type=bind,source={real / 'ground-truth.json'},"
        "target=/input/ground-truth.json,readonly",
        f"type=bind,source={real / 'predictions'},target=/input/predictions,readonly",
        f"type=bind,source={real / 'work' / 'output'},target=/output",
    ]
    assert run[run.index(IMAGE) + 1 : run.index(IMAGE) + 3] == [
        "/code/driver.py",
        "score",
    ]
    assert "--cdm" in run
    assert run[run.index("--scorer") + 1] == "/code"
    assert (scored.environment, scored.image_digest) == (IMAGE_TAG, IMAGE_DIGEST)


def test_an_image_that_is_not_there_is_not_pulled(tmp_path: Path) -> None:
    commands = Commands(None, failing="inspect")
    scorer = ImageScorer(REPOSITORY, ENVIRON, commands, log=tmp_path / "docker.log")

    with pytest.raises(ScoringError, match="pull it with `docker pull"):
        scorer.check()

    assert [command[:2] for command in commands.ran] == [["docker", "image"]]


def test_without_uv_the_scorers_project_cannot_run(tmp_path: Path) -> None:
    scorer = EnvironmentScorer(REPOSITORY, {"PATH": str(tmp_path)})

    with pytest.raises(ScoringError, match="uv is not on PATH"):
        scorer.check()


def test_with_uv_the_scorers_project_can_run(tmp_path: Path) -> None:
    uv = tmp_path / "uv"
    uv.write_text("#!/bin/sh\n")
    uv.chmod(0o755)

    EnvironmentScorer(REPOSITORY, {"PATH": str(tmp_path)}).check()


@pytest.mark.parametrize(
    ("written", "said"),
    [
        (None, "cannot be read"),
        ("not JSON", "cannot be read"),
        (answer(cdm=True), "answered otherwise"),
        (answer(cdm=False, commit="0" * 40), "not 66489b1c"),
        (answer(cdm=False, commit=None), "commit None"),
    ],
    ids=["no answer", "not JSON", "CDM it was not asked", "another commit", "none"],
)
def test_an_answer_that_is_not_the_pinned_scorers_is_refused(
    tmp_path: Path, written: dict[str, Any] | str | None, said: str
) -> None:
    scorer = EnvironmentScorer(REPOSITORY, ENVIRON, Commands(written))

    with pytest.raises(ScoringError, match=said):
        scorer.score(tmp_path / "gt", tmp_path / "p", tmp_path / "work", 1)


def test_the_image_is_given_only_the_pinned_scorers_code(tmp_path: Path) -> None:
    commands = Commands(answer(cdm=True), staged_commit="0" * 40)
    scorer = ImageScorer(REPOSITORY, ENVIRON, commands, log=tmp_path / "docker.log")

    with pytest.raises(ScoringError, match="not 66489b1c"):
        scorer.score(tmp_path / "gt", tmp_path / "p", tmp_path / "work", 1)

    assert not any(command[:2] == ["docker", "run"] for command in commands.ran)


def test_a_path_docker_cannot_mount_is_refused(tmp_path: Path) -> None:
    commands = Commands(answer(cdm=True))
    scorer = ImageScorer(REPOSITORY, ENVIRON, commands, log=tmp_path / "docker.log")

    with pytest.raises(ScoringError, match="comma"):
        scorer.score(tmp_path / "g,t", tmp_path / "p", tmp_path / "work", 1)


def test_a_command_that_succeeds_gives_its_output_and_is_logged(
    tmp_path: Path,
) -> None:
    log = tmp_path / "logs" / "scorer.log"

    out = execute(
        [sys.executable, "-c", "import os; print(os.environ['A'])"],
        {"A": "said"},
        log,
    )

    assert out == "said\n"
    assert "said" in log.read_text()


def test_a_command_that_fails_is_refused_naming_its_log(tmp_path: Path) -> None:
    log = tmp_path / "scorer.log"

    with pytest.raises(ScoringError, match="exited 3; its output is in"):
        execute(
            [sys.executable, "-c", "raise SystemExit(3)"],
            {},
            log,
        )


def test_a_command_that_cannot_start_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ScoringError, match="cannot run"):
        execute([str(tmp_path / "absent")], {}, tmp_path / "log")
