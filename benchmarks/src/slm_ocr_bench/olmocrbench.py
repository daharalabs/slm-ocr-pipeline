"""A run of this project's **pipeline** on olmOCR-bench (C116-C118).

``run`` parses the benchmark's PDFs with the pipeline at 200 DPI and has the
official scorer score them (``olmocrbench_scorer``); ``score`` scores the
predictions of a run again, parsing nothing. ``runs`` does what every
benchmark's run does.

The dataset holds one JSONL file of tests for each category, and single-page
PDFs that the tests name. A run of some categories or pages gives the scorer
only their tests and PDFs, so that it scores nothing else.
"""

import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, cast

from slm_ocr.pipeline.config import PipelineConfig
from slm_ocr.pipeline.documents import DocumentConfig
from slm_ocr_bench import datasets, olmocrbench_scorer, pages, runs
from slm_ocr_bench.olmocrbench_scorer import Answer, Scorer
from slm_ocr_bench.results import Interval, Score, Scores
from slm_ocr_bench.results import Scorer as ScorerInfo

# The benchmark as a result file names it, and as the command and `fetch` do.
NAME = "olmocr-bench"
COMMAND = "olmocrbench"
SYSTEM = runs.SYSTEM

# The resolution its PDFs are parsed at (C117).
DPI = 200

_DATA = "bench_data"
_PDFS = "pdfs"
# The category GLM-OCR's published figure leaves out (C116).
_HEADERS_FOOTERS = "headers_footers"
_BASELINE = "baseline"
WITHOUT_HEADERS_FOOTERS = "overall_without_headers_footers"


@dataclass(frozen=True, kw_only=True)
class Arguments(runs.Arguments):
    """What the command line says of a run."""

    categories: tuple[str, ...] = ()
    """The categories to run; empty for all."""


@dataclass(frozen=True, kw_only=True)
class ScoreArguments(runs.ScoreArguments):
    """What the command line says of scoring a run again."""


@dataclass(frozen=True)
class _Test:
    pdf: str
    line: bytes
    """As its file holds it, for the scorer to read."""


def _pdf_name(value: object) -> str:
    """``value`` as the path of a PDF under ``pdfs/``."""
    if isinstance(value, str):
        path = PurePosixPath(value)
        if not (
            path.is_absolute()
            or "\\" in value
            or ".." in path.parts
            or path.as_posix() != value
            or path.suffix != ".pdf"
        ):
            return value
    raise runs.RunError(f"{value!r} is not the path of a PDF of the dataset")


def _tests(name: str, data: bytes) -> list[_Test]:
    found: list[_Test] = []
    for number, line in enumerate(data.split(b"\n"), start=1):
        if not line.strip():
            continue
        try:
            test = cast("dict[str, Any]", json.loads(line))
            pdf = test["pdf"]
        except (ValueError, KeyError, TypeError) as error:
            raise runs.RunError(f"line {number} of {name} is not a test") from error
        found.append(_Test(_pdf_name(pdf), line))
    return found


class OlmOcrBench:
    """The benchmark's dataset, open, and its official scorer."""

    name = NAME
    command = COMMAND

    def __init__(
        self,
        directory: Path | None,
        scorer: Callable[[pages.RunDirectory], Scorer],
    ) -> None:
        pinned_directory = datasets.dataset_dir(COMMAND)
        self.directory = directory or pinned_directory
        self._data = self.directory / _DATA
        self.pinned = self.directory.resolve() == pinned_directory.resolve()
        self._manifest = None
        if self.pinned:
            self._manifest = datasets.load_manifest(COMMAND)
            pin = datasets.DATASETS[COMMAND]
            self.described = runs.DescribedDataset(
                name=NAME, repository=pin.repository, revision=pin.revision
            )
            listed = [PurePosixPath(file.path) for file in self._manifest.files]
            files = [p for p in listed if p.parts[0] == _DATA]
            jsonl = [
                p.name for p in files if len(p.parts) == 2 and p.suffix == ".jsonl"
            ]
            pdfs = [
                PurePosixPath(*p.parts[2:]).as_posix()
                for p in files
                if p.parts[1] == _PDFS and p.suffix == ".pdf"
            ]
        else:
            self.described = runs.described_by(self.directory, NAME)
            jsonl = [path.name for path in self._data.glob("*.jsonl")]
            folder = self._data / _PDFS
            pdfs = [p.relative_to(folder).as_posix() for p in folder.rglob("*.pdf")]
        self._pdfs = sorted(pdfs)
        # Each category's file, its bytes and its tests.
        self._files: dict[str, tuple[bytes, list[_Test]]] = {}
        for name in sorted(jsonl):
            data = self._read(f"{_DATA}/{name}")
            tests = _tests(name, data)
            self._files[name.removesuffix(".jsonl")] = (data, tests)
        if not self._files or not self._pdfs:
            raise runs.RunError(
                f"{self.directory} holds no tests and PDFs: fetch the dataset with "
                f"`just bench-fetch {COMMAND}`"
            )
        held = set(self._pdfs)
        for _, tests in self._files.values():
            if missing := sorted({test.pdf for test in tests} - held):
                raise runs.RunError(f"a test names {missing[0]}, which is not there")
        self._scorer = scorer
        self._scoring: Scorer | None = None

    def _read(self, path: str) -> bytes:
        """The dataset's file at ``path``, checked if the dataset is pinned."""
        file = self.directory / path
        if not file.is_file():
            raise runs.RunError(
                f"{file} is not there: fetch the dataset with "
                f"`just bench-fetch {COMMAND}`"
            )
        data = file.read_bytes()
        if self._manifest is not None:
            runs.check_pinned(self._manifest, path, data, COMMAND)
        return data

    def select(
        self,
        page_names: Sequence[str],
        limit: int | None,
        categories: Sequence[str],
    ) -> runs.Selected:
        if unknown := sorted(set(categories) - self._files.keys()):
            raise runs.RunError(
                f"the dataset has no category {', '.join(unknown)}: it has "
                f"{', '.join(self._files)}"
            )
        if unknown := sorted(set(page_names) - set(self._pdfs)):
            raise runs.RunError(f"the dataset has no page {', '.join(unknown)}")
        names = self._pdfs
        if categories:
            wanted = {t.pdf for name in categories for t in self._files[name][1]}
            names = [name for name in names if name in wanted]
        if page_names:
            names = [name for name in names if name in set(page_names)]
        names = names[:limit]
        if not names:
            raise runs.RunError("no page is selected")
        selected: list[pages.Page] = []
        for name in names:
            path = self._data / _PDFS / name
            self._read(f"{_DATA}/{_PDFS}/{name}")
            stem = name.removesuffix(".pdf")
            # Where the scorer looks: a page's prediction, in its only repeat.
            selected.append(pages.Page(name, path, f"{stem}_pg1_repeat1.md"))
        return runs.Selected(
            selected,
            len(selected) < len(self._pdfs),
            tuple(sorted(set(categories))),
        )

    def _folder(self, directory: Path, selected: runs.Selected) -> Path:
        """What ``python -m olmocr.bench.benchmark --dir`` takes: the selected
        tests and PDFs."""
        shutil.rmtree(directory, ignore_errors=True)
        names = {page.name for page in selected.pages}
        for category, (data, tests) in self._files.items():
            if selected.categories and category not in selected.categories:
                continue
            kept = [test for test in tests if test.pdf in names]
            if not kept:
                continue
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"{category}.jsonl").write_bytes(
                data
                if len(kept) == len(tests)
                else b"".join(test.line + b"\n" for test in kept)
            )
        for page in selected.pages:
            copy = directory / _PDFS / page.name
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(page.path, copy)
        return directory

    def check_scorer(self, run: pages.RunDirectory, selected: runs.Selected) -> None:
        self._scoring = self._scorer(run)
        work = run.path / "check"
        try:
            self._scoring.check(self._folder(work / "bench", selected), work)
        finally:
            shutil.rmtree(work / "bench", ignore_errors=True)

    def score(
        self, run: pages.RunDirectory, selected: runs.Selected, work: Path
    ) -> runs.Figures:
        bench = self._folder(work / "bench", selected)
        for page in selected.pages:
            copy = bench / SYSTEM / page.prediction
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(run.predictions / page.prediction, copy)
        answer = cast(Scorer, self._scoring).score(bench, SYSTEM, work)
        return _figures(answer, selected)


def _percent(fraction: float) -> float:
    return 100 * fraction


def _page_metrics(answer: Answer) -> dict[str, dict[str, float]]:
    """For each PDF, its tests, those that passed, and whether it passed the
    baseline tests."""
    metrics: dict[str, dict[str, float]] = {}
    for test in answer.tests:
        page = metrics.setdefault(test.pdf, {"tests": 0, "passed": 0, "baseline": 1})
        page["tests"] += 1
        page["passed"] += test.passed
        if test.type == _BASELINE and not test.passed:
            page["baseline"] = 0
    return metrics


def _scores(answer: Answer) -> Scores:
    rates = {
        name: category.passed / category.tests
        for name, category in answer.categories.items()
    }
    metrics: dict[str, Score] = {}
    # The mean over the categories without headers and footers, where there is
    # another category of the benchmark's to take it over.
    if _HEADERS_FOOTERS in rates and rates.keys() - {_HEADERS_FOOTERS, _BASELINE}:
        others = [rate for name, rate in rates.items() if name != _HEADERS_FOOTERS]
        metrics[WITHOUT_HEADERS_FOOTERS] = Score(
            value=_percent(sum(others) / len(others))
        )
    configuration = answer.configuration
    return Scores(
        overall=Score(
            value=_percent(answer.overall),
            interval=Interval(
                low=_percent(answer.interval.low),
                high=_percent(answer.interval.high),
                level=cast(float, configuration["confidence_level"]),
                resamples=cast(int, configuration["bootstrap_samples"]),
                seed=cast(int, configuration["seed"]),
            ),
        ),
        metrics=metrics,
        categories={n: Score(value=_percent(rate)) for n, rate in rates.items()},
        attributes={
            "test_type": {
                name: {"pass_rate": _percent(kind.pass_rate), "tests": kind.tests}
                for name, kind in answer.types.items()
            }
        },
    )


def _figures(answer: Answer, selected: runs.Selected) -> runs.Figures:
    configuration = dict(answer.configuration)
    if selected.categories:
        configuration["categories"] = list(selected.categories)
    return runs.Figures(
        scorer=ScorerInfo(
            repository=olmocrbench_scorer.REPOSITORY,
            commit=olmocrbench_scorer.COMMIT,
            environment=olmocrbench_scorer.ENVIRONMENT.as_posix(),
            pins=answer.pins,
            configuration=configuration,
        ),
        scores=_scores(answer),
        page_metrics=_page_metrics(answer),
    )


def check_200_dpi(config: PipelineConfig) -> None:
    """Refuse a configuration that renders the PDFs at anything but 200 DPI."""
    if config.documents.dpi != DPI:
        raise runs.RunError(
            f"olmOCR-bench's PDFs are parsed at {DPI} DPI (C117), not at "
            f"{config.documents.dpi:g}: unset SLM_OCR_DPI"
        )
    # A page is rendered at less than the DPI if its long side would be longer.
    if config.documents.max_long_side != DocumentConfig().max_long_side:
        raise runs.RunError(
            f"olmOCR-bench's PDFs are parsed at {DPI} DPI (C117), which another "
            "longest side than the default can lower: unset SLM_OCR_MAX_LONG_SIDE"
        )


def default_scorer(
    repository: Path, environ: Mapping[str, str]
) -> Callable[[pages.RunDirectory], Scorer]:
    return lambda run: olmocrbench_scorer.EnvironmentScorer(repository, environ)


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
    made = scorer or default_scorer(repository, environ)
    return runs.reported(
        lambda: runs.make(
            arguments,
            open_benchmark=lambda: OlmOcrBench(arguments.dataset, made),
            categories=arguments.categories,
            check_config=check_200_dpi,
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
    made = scorer or default_scorer(repository, environ)
    return runs.reported(
        lambda: runs.score_again(
            arguments,
            open_benchmark=lambda: OlmOcrBench(arguments.dataset, made),
            repository=repository,
            say=say,
        ),
        say,
    )
