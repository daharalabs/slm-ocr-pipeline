"""A run of this project's **pipeline** on OmniDocBench (C114, C117, C118).

``run`` parses the benchmark's page images with the pipeline and has the official
scorer score them (``omnidocbench_scorer``); ``score`` scores the predictions of
a run again, parsing nothing. ``runs`` does what every benchmark's run does.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, cast

from slm_ocr_bench import datasets, omnidocbench_scorer, pages, runs
from slm_ocr_bench.omnidocbench_scorer import Scorer
from slm_ocr_bench.results import Score, Scores
from slm_ocr_bench.results import Scorer as ScorerInfo

NAME = "omnidocbench"
VERSION = "v1.6"
SYSTEM = runs.SYSTEM

_GROUND_TRUTH = "OmniDocBench.json"
_IMAGES = "images"
_SUFFIXES = (".jpg", ".png")


@dataclass(frozen=True, kw_only=True)
class Arguments(runs.Arguments):
    """What the command line says of a run."""

    cdm: bool = True
    workers: int | None = None


@dataclass(frozen=True, kw_only=True)
class ScoreArguments(runs.ScoreArguments):
    """What the command line says of scoring a run again."""

    cdm: bool = True
    workers: int | None = None


def _page_name(entry: Mapping[str, Any]) -> str:
    return PurePosixPath(str(entry["page_info"]["image_path"])).name


class OmniDocBenchDataset:
    """The benchmark's dataset, open."""

    name = NAME

    def __init__(self, directory: Path | None) -> None:
        pinned_directory = datasets.dataset_dir(NAME)
        self.directory = directory or pinned_directory
        ground_truth = self.directory / _GROUND_TRUTH
        if not ground_truth.is_file():
            raise runs.RunError(
                f"{ground_truth} is not there: fetch the dataset with "
                f"`just bench-fetch {NAME}`"
            )
        data = ground_truth.read_bytes()
        self.pinned = self.directory.resolve() == pinned_directory.resolve()
        self._manifest = None
        if self.pinned:
            self._manifest = datasets.load_manifest(NAME)
            runs.check_pinned(self._manifest, _GROUND_TRUTH, data, NAME)
            pin = datasets.DATASETS[NAME]
            self.described = runs.DescribedDataset(
                name=NAME,
                version=VERSION,
                repository=pin.repository,
                revision=pin.revision,
            )
        else:
            self.described = runs.described_by(self.directory, NAME)
            if self.described.version is None:
                raise runs.RunError(
                    f"{self.directory / 'dataset.json'} does not say the dataset's "
                    "version"
                )
        self._ground_truth = cast("list[dict[str, Any]]", json.loads(data))
        self._ground_truth_bytes = data

    def select(
        self,
        page_names: Sequence[str],
        limit: int | None,
        categories: Sequence[str],
    ) -> runs.Selected:
        names = [_page_name(entry) for entry in self._ground_truth]
        if len(set(names)) != len(names):
            raise runs.RunError("the ground truth lists a page twice")
        if unknown := sorted(set(page_names) - set(names)):
            raise runs.RunError(f"the ground truth has no page {', '.join(unknown)}")
        if page_names:
            wanted = set(page_names)
            names = [name for name in names if name in wanted]
        names = names[:limit]
        if not names:
            raise runs.RunError("no page is selected")
        selected: list[pages.Page] = []
        for name in names:
            if PurePosixPath(name).suffix not in _SUFFIXES:
                raise runs.RunError(f"{name} is not a .jpg or .png page image")
            path = self.directory / _IMAGES / name
            if not path.is_file():
                raise runs.RunError(f"the page image {path} is not there")
            if self._manifest is not None:
                runs.check_pinned(
                    self._manifest, f"{_IMAGES}/{name}", path.read_bytes(), NAME
                )
            # The scorer takes the name without its four last characters.
            selected.append(pages.Page(name, path, f"{name[:-4]}.md"))
        return runs.Selected(selected, len(selected) < len(self._ground_truth))


class OmniDocBench(OmniDocBenchDataset):
    """The benchmark's dataset, open, and its official scorer."""

    command = NAME

    def __init__(
        self,
        directory: Path | None,
        scorer: Callable[[pages.RunDirectory], Scorer],
        workers: int | None,
    ) -> None:
        super().__init__(directory)
        self._scorer = scorer
        self._workers = workers
        self._scoring: Scorer | None = None

    def check_scorer(self, run: pages.RunDirectory, selected: runs.Selected) -> None:
        self._scoring = self._scorer(run)
        self._scoring.check()

    def score(
        self, run: pages.RunDirectory, selected: runs.Selected, work: Path
    ) -> runs.Figures:
        ground_truth = work / "ground-truth.json"
        if selected.subset:
            # A subset is scored against a ground truth of exactly its pages.
            names = {page.name for page in selected.pages}
            kept = [e for e in self._ground_truth if _page_name(e) in names]
            ground_truth.write_text(json.dumps(kept, ensure_ascii=False), "utf-8")
        else:
            ground_truth.write_bytes(self._ground_truth_bytes)
        scorer = cast(Scorer, self._scoring)
        workers = runs.scorer_workers(self._workers)
        scored = scorer.score(ground_truth, run.predictions, work, workers)
        answer = scored.answer
        renders = answer.formula_renders
        broken = renders is not None and (
            renders.ground_truth.failed + renders.ground_truth.timed_out > 0
        )
        return runs.Figures(
            scorer=ScorerInfo(
                repository=omnidocbench_scorer.REPOSITORY,
                commit=omnidocbench_scorer.COMMIT,
                environment=scored.environment,
                image_digest=scored.image_digest,
                pins=answer.pins,
                configuration=answer.configuration,
            ),
            scores=Scores(
                overall=None if answer.overall is None else Score(value=answer.overall),
                metrics={n: Score(value=v) for n, v in answer.metrics.items()},
                categories={},
                attributes=answer.attributes,
            ),
            page_metrics=answer.pages,
            formula_renders=renders,
            scorer_fallbacks=answer.fallbacks,
            # Not to be committed as a reproduction or a comparison (C115).
            not_a_result="formulas of the ground truth could not be rendered, so "
            "this run is not to be committed as a reproduction or a comparison "
            "(C115)"
            if broken
            else None,
            notes=()
            if answer.overall is not None
            else ("CDM did not run, so the result has no overall score",),
        )


def default_scorer(
    cdm: bool, repository: Path, environ: Mapping[str, str]
) -> Callable[[pages.RunDirectory], Scorer]:
    def made(directory: pages.RunDirectory) -> Scorer:
        if cdm:
            return omnidocbench_scorer.ImageScorer(
                repository, environ, log=directory.path / "docker.log"
            )
        return omnidocbench_scorer.EnvironmentScorer(repository, environ)

    return made


def run(
    arguments: Arguments,
    *,
    environ: Mapping[str, str],
    repository: Path,
    say: Callable[[str], None],
    scorer: Callable[[pages.RunDirectory], Scorer] | None = None,
) -> int:
    """Make or resume the run ``arguments`` describe, and return its exit code:
    0 once its result file is written, 1 otherwise."""
    made = scorer or default_scorer(arguments.cdm, repository, environ)
    return runs.reported(
        lambda: runs.make(
            arguments,
            open_benchmark=lambda: OmniDocBench(
                arguments.dataset, made, arguments.workers
            ),
            environ=environ,
            repository=repository,
            say=say,
        ),
        say,
    )


def score(
    arguments: ScoreArguments,
    *,
    environ: Mapping[str, str],
    repository: Path,
    say: Callable[[str], None],
    scorer: Callable[[pages.RunDirectory], Scorer] | None = None,
) -> int:
    """Score the predictions of a run again and write its result file, parsing
    nothing, and return the exit code: 0 once the file is written."""
    made = scorer or default_scorer(arguments.cdm, repository, environ)
    return runs.reported(
        lambda: runs.score_again(
            arguments,
            open_benchmark=lambda: OmniDocBench(
                arguments.dataset, made, arguments.workers
            ),
            repository=repository,
            say=say,
        ),
        say,
    )
