"""OmniDocBench's official scorer, run in an environment of its own (C113-C115).

Without CDM it runs in the uv project under ``benchmarks/envs/omnidocbench``.
With CDM, the formula metric, it runs in the image the scorer's README names,
pinned by digest, with no network and only what it needs mounted: the scorer's
code and our driver, the ground truth and the predictions, all read-only, and one
output directory. Either way only the driver imports the scorer, and its answer
comes back as a file.
"""

import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from slm_ocr_bench.results import FormulaRenders
from slm_ocr_bench.scorer_environment import (
    Execute,
    ScoringError,
    driver_command,
    execute,
    passed_on,
    uv_directories,
)

# The scorer of C114. Its environment locks this commit.
REPOSITORY = "https://github.com/opendatalab/OmniDocBench"
COMMIT = "66489b1cba746369d3312e8238248143e086d130"

ENVIRONMENT = Path("benchmarks/envs/omnidocbench")

# The image of C115: built 2026-04-08, linux/amd64, 13.65 GB compressed.
IMAGE_NAME = "ghcr.io/zeng-weijun/omnidocbench-eval"
IMAGE_TAG = f"{IMAGE_NAME}:repro-ubuntu2204"
IMAGE_DIGEST = "sha256:6116ad72172e763b5c43e963d5efebf2093f2362b975f58156ce4f6c9142e617"
IMAGE = f"{IMAGE_NAME}@{IMAGE_DIGEST}"

# What Docker's client, and not the container, also needs to find its daemon.
_DOCKER = ("HOME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "XDG_RUNTIME_DIR")


class Answer(BaseModel):
    """What the driver writes: the scorer's figures."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    overall: float | None
    """The leaderboard's score, ``overall_notebook``: only with CDM."""
    metrics: dict[str, float]
    attributes: dict[str, dict[str, dict[str, float]]]
    pages: dict[str, dict[str, float]]
    fallbacks: dict[str, int]
    commit: str | None
    """The commit the driver's scorer was installed from, if it can tell."""
    cdm: bool
    configuration: dict[str, JsonValue]
    pins: dict[str, str]
    formula_renders: FormulaRenders | None


@dataclass(frozen=True)
class Scored:
    answer: Answer
    environment: str
    image_digest: str | None


class Scorer(Protocol):
    def check(self) -> None:
        """Raise ``ScoringError`` if it cannot run here, before anything is
        parsed."""
        ...

    def score(
        self, ground_truth: Path, predictions: Path, work: Path, workers: int
    ) -> Scored:
        """Score ``predictions`` against ``ground_truth``, in ``work``."""
        ...


def _read_answer(path: Path, *, cdm: bool) -> Answer:
    try:
        answer = Answer.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as error:
        raise ScoringError(f"the scorer's answer cannot be read: {error}") from error
    if answer.cdm is not cdm:
        raise ScoringError(f"the scorer was run with cdm={cdm} and answered otherwise")
    return answer


def _checked_commit(commit: str | None) -> None:
    if commit != COMMIT:
        raise ScoringError(
            f"the installed scorer is of commit {commit}, not {COMMIT}, which is pinned"
        )


class _InEnvironment:
    """The commands of the scorer's uv project, and of Docker."""

    def __init__(
        self, repository: Path, environ: Mapping[str, str], run: Execute
    ) -> None:
        self.project = repository / ENVIRONMENT
        self.environ = passed_on(environ) | uv_directories(environ)
        self.docker_environ = passed_on(environ, *_DOCKER)
        self.run = run

    def driver(self, arguments: Sequence[str], log: Path) -> str:
        """Run the driver, which imports the scorer, with an empty home
        directory beside ``log``."""
        home = log.parent / "home"
        home.mkdir(parents=True, exist_ok=True)
        return self.run(
            driver_command(self.project, arguments),
            self.environ | {"HOME": str(home)},
            log,
        )

    def docker(self, arguments: Sequence[str], log: Path) -> str:
        return self.run(["docker", *arguments], self.docker_environ, log)


class EnvironmentScorer:
    """The scorer in its uv project: everything but CDM."""

    def __init__(
        self,
        repository: Path,
        environ: Mapping[str, str],
        run: Execute = execute,
    ) -> None:
        self._environment = _InEnvironment(repository, environ, run)

    def check(self) -> None:
        if shutil.which("uv", path=self._environment.environ.get("PATH")) is None:
            raise ScoringError("uv is not on PATH")

    def score(
        self, ground_truth: Path, predictions: Path, work: Path, workers: int
    ) -> Scored:
        work.mkdir(parents=True, exist_ok=True)
        output = work / "answer.json"
        self._environment.driver(
            [
                "score",
                "--ground-truth",
                str(ground_truth),
                "--predictions",
                str(predictions),
                "--work",
                str(work / "work"),
                "--output",
                str(output),
                "--workers",
                str(workers),
            ],
            work / "scorer.log",
        )
        answer = _read_answer(output, cdm=False)
        _checked_commit(answer.commit)
        return Scored(answer, ENVIRONMENT.as_posix(), None)


def _mount(source: Path, target: str, *, read_only: bool = True) -> list[str]:
    if "," in str(source):
        raise ScoringError(f"Docker cannot mount a path with a comma: {source}")
    value = f"type=bind,source={source.resolve()},target={target}"
    return ["--mount", f"{value},readonly" if read_only else value]


class ImageScorer:
    """The scorer in the image of C115, with CDM.

    The image is never pulled here: it is 13.65 GB, and pulling it is the
    operator's choice.
    """

    def __init__(
        self,
        repository: Path,
        environ: Mapping[str, str],
        run: Execute = execute,
        *,
        log: Path,
    ) -> None:
        self._environment = _InEnvironment(repository, environ, run)
        self._log = log

    def check(self) -> None:
        try:
            self._environment.docker(
                ["image", "inspect", "--format", "{{.Id}}", IMAGE], self._log
            )
        except ScoringError as error:
            raise ScoringError(
                f"the image of the formula metric is not on this machine: pull it "
                f"with `docker pull {IMAGE}` (13.65 GB compressed), or pass "
                f"--no-cdm for a run without an overall score ({error})"
            ) from error

    def score(
        self, ground_truth: Path, predictions: Path, work: Path, workers: int
    ) -> Scored:
        code, output = work / "code", work / "output"
        code.mkdir(parents=True, exist_ok=True)
        output.mkdir(parents=True, exist_ok=True)
        log = work / "scorer.log"
        # The pinned scorer's code, from its environment, and our driver.
        staged = work / "commit.txt"
        staged.unlink(missing_ok=True)
        self._environment.driver(["stage", str(code), "--output", str(staged)], log)
        try:
            commit = staged.read_text("utf-8").strip()
        except OSError as error:
            raise ScoringError(f"the scorer wrote no commit: {error}") from error
        _checked_commit(commit)
        self._environment.docker(
            [
                "run",
                "--rm",
                "--pull",
                "never",
                "--platform",
                "linux/amd64",
                "--network",
                "none",
                *_mount(code, "/code"),
                *_mount(ground_truth, "/input/ground-truth.json"),
                *_mount(predictions, "/input/predictions"),
                *_mount(output, "/output", read_only=False),
                "--workdir",
                "/output",
                "--entrypoint",
                "python",
                IMAGE,
                "/code/driver.py",
                "score",
                "--scorer",
                "/code",
                "--ground-truth",
                "/input/ground-truth.json",
                "--predictions",
                "/input/predictions",
                "--work",
                "/output/work",
                "--output",
                "/output/answer.json",
                "--cdm",
                "--workers",
                str(workers),
            ],
            log,
        )
        answer = _read_answer(output / "answer.json", cdm=True)
        return Scored(answer, IMAGE_TAG, IMAGE_DIGEST)
