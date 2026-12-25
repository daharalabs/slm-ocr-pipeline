"""A run of the pipeline on olmOCR-bench, with a stand-in scorer (5.4).

The pipeline is the real one, in a single stage, against a stand-in engine on
this machine; the dataset is the fixture, or a copy of it that a test changes.
The official scorer is run by ``test_olmocrbench_scorer.py``. What every
benchmark's run does, such as resuming after an interruption, is tested through
OmniDocBench's runner.
"""

import json
import shutil
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator

from conftest import SCHEMA_PATH
from engine_server_support import EngineServer, engine_server
from hub_support import REPOSITORY, REVISION, manifest_of
from make_olmocrbench_fixture import COLUMNS, RUNNING_HEAD, STEPS, fixture
from olmocrbench_support import CATEGORIES, FIXTURE, PDFS, prediction_of
from omnidocbench_support import FIXTURE as OMNIDOCBENCH_FIXTURE
from runner_support import (
    MODAL_ENGINE,
    SIMULATOR_ENGINE,
    engine_file,
    every_page_reads,
    variables,
)
from slm_ocr_bench import cli, datasets, olmocrbench, omnidocbench
from slm_ocr_bench.olmocrbench_scorer import (
    Answer,
    Category,
    Interval,
    JudgedTest,
    Kind,
)
from slm_ocr_bench.pages import RunDirectory
from slm_ocr_bench.results import ResultFile
from slm_ocr_bench.scorer_environment import ScoringError
from test_omnidocbench import StandInScorer as OmniDocBenchStandIn

_SCHEMA: Validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text("utf-8")))


@dataclass(frozen=True)
class Scoring:
    """What a stand-in scorer was given to score."""

    tests: dict[str, list[str]]
    """The identifiers of the tests of each JSONL file."""
    pdfs: list[str]
    predictions: list[str]


def _folder(bench: Path) -> Scoring:
    tests = {
        path.name: [
            json.loads(line)["id"] for line in path.read_text("utf-8").splitlines()
        ]
        for path in bench.glob("*.jsonl")
    }

    def under(folder: str, suffix: str) -> list[str]:
        root = bench / folder
        return sorted(p.relative_to(root).as_posix() for p in root.rglob(suffix))

    return Scoring(tests, under("pdfs", "*.pdf"), under("slm-ocr", "*.md"))


@dataclass
class StandInScorer:
    """A scorer that records what it was given and answers with made-up
    figures: a test passes if its identifier ends in 1."""

    failure: str | None = None
    blank: str | None = None
    """A PDF whose baseline test fails."""
    checked: list[Scoring] = field(default_factory=list[Scoring])
    scored: list[Scoring] = field(default_factory=list[Scoring])

    def check(self, bench: Path, work: Path) -> None:
        if self.failure is not None:
            raise ScoringError(self.failure)
        self.checked.append(_folder(bench))

    def score(self, bench: Path, candidate: str, work: Path) -> Answer:
        assert candidate == "slm-ocr"
        given = _folder(bench)
        self.scored.append(given)
        tests = [
            JudgedTest(
                id=identifier,
                pdf=next(
                    json.loads(line)["pdf"]
                    for line in (bench / name).read_text("utf-8").splitlines()
                    if json.loads(line)["id"] == identifier
                ),
                page=1,
                category=name.removesuffix(".jsonl"),
                type="present",
                passed=identifier.endswith("1"),
            )
            for name, identifiers in sorted(given.tests.items())
            for identifier in identifiers
        ]
        tests += [
            JudgedTest(
                id=f"{pdf}_baseline",
                pdf=pdf,
                page=1,
                category="baseline",
                type="baseline",
                passed=pdf != self.blank,
            )
            for pdf in given.pdfs
        ]
        categories: dict[str, Category] = {}
        for test in tests:
            before = categories.get(test.category, Category(passed=0, tests=0))
            categories[test.category] = Category(
                passed=before.passed + test.passed, tests=before.tests + 1
            )
        rates = [c.passed / c.tests for c in categories.values()]
        return Answer(
            commit=None,
            overall=sum(rates) / len(rates),
            interval=Interval(low=0.25, high=0.75),
            categories=categories,
            types={"present": Kind(pass_rate=0.5, tests=4)},
            tests=tests,
            configuration={
                "seed": 0,
                "bootstrap_samples": 1000,
                "confidence_level": 0.95,
                "math_tests": 0,
            },
            pins={"chromium-headless-shell": "1 (revision 2)"},
        )


@dataclass
class Made:
    code: int
    said: str
    results: list[Path]
    run: RunDirectory

    def result(self) -> ResultFile:
        (path,) = self.results
        text = path.read_text("utf-8")
        _SCHEMA.validate(json.loads(text))
        return ResultFile.model_validate_json(text)


@dataclass
class Harness:
    tmp_path: Path
    repository: Path
    engine: EngineServer
    scorer: StandInScorer = field(default_factory=StandInScorer)

    def make(
        self,
        engine: dict[str, Any] = SIMULATOR_ENGINE,
        environ: dict[str, str] | None = None,
        **arguments: Any,
    ) -> Made:
        arguments = {"run_id": "one", "dataset": FIXTURE} | arguments
        said: list[str] = []
        code = olmocrbench.run(
            olmocrbench.Arguments(
                engine=engine_file(self.tmp_path, engine),
                command=f"slm-ocr-bench olmocrbench --run-id {arguments['run_id']}",
                runs=self.tmp_path / "runs",
                **arguments,
            ),
            environ=environ or variables(self.engine.base_url),
            repository=self.repository,
            say=said.append,
            scorer=lambda run: self.scorer,
        )
        return self._made(code, said, str(arguments["run_id"]))

    def score(self, **arguments: Any) -> Made:
        arguments = {"run_id": "one", "dataset": FIXTURE} | arguments
        said: list[str] = []
        code = olmocrbench.score(
            olmocrbench.ScoreArguments(
                command=f"slm-ocr-bench score --run-id {arguments['run_id']}",
                runs=self.tmp_path / "runs",
                **arguments,
            ),
            environ={},
            repository=self.repository,
            say=said.append,
            scorer=lambda run: self.scorer,
        )
        return self._made(code, said, str(arguments["run_id"]))

    def _made(self, code: int, said: list[str], run_id: str) -> Made:
        run = RunDirectory(self.tmp_path / "runs" / run_id)
        results = sorted(self.tmp_path.rglob("results/olmocr-bench/*/*.json"))
        return Made(code, "\n".join(said), results, run)


@pytest.fixture
def harness(tmp_path: Path, repository: Path) -> Iterator[Harness]:
    with engine_server(every_page_reads) as engine:
        yield Harness(tmp_path, repository, engine)


def test_the_committed_fixture_is_the_one_the_script_writes() -> None:
    written = {
        path.relative_to(FIXTURE).as_posix(): path.read_bytes()
        for path in FIXTURE.rglob("*")
        if path.is_file()
    }

    assert written == fixture()


def test_a_run_writes_a_prediction_for_each_pdf_where_the_scorer_looks(
    harness: Harness,
) -> None:
    made = harness.make()

    assert made.code == 0, made.said
    for pdf in PDFS:
        prediction = made.run.predictions / prediction_of(pdf)
        assert prediction.read_text("utf-8") == "What the page says.\n"
    (scored,) = harness.scorer.scored
    assert scored.pdfs == sorted(PDFS)
    assert scored.predictions == sorted(map(prediction_of, PDFS))
    assert sorted(scored.tests) == [f"{name}.jsonl" for name in CATEGORIES]
    # Before anything was parsed, the scorer was asked whether it could score.
    (checked,) = harness.scorer.checked
    assert (checked.pdfs, checked.predictions) == (sorted(PDFS), [])


def test_a_run_writes_the_scores_as_percentages_with_the_interval_and_its_seed(
    harness: Harness,
) -> None:
    result = harness.make().result()

    assert result.benchmark.name == "olmocr-bench"
    assert result.benchmark.page_set.pages == 3
    assert not result.benchmark.page_set.subset
    assert result.scores is not None
    assert result.scores.overall is not None
    # The mean of the four categories: baseline 1, headers_footers 1/3,
    # multi_column 1/4 and table_tests 1/2.
    assert result.scores.overall.value == pytest.approx(100 * (1 + 1 / 3 + 0.75) / 4)
    interval = result.scores.overall.interval
    assert interval is not None
    assert (interval.low, interval.high, interval.level) == (25, 75, 0.95)
    assert (interval.resamples, interval.seed) == (1000, 0)
    assert {name: s.value for name, s in result.scores.categories.items()} == {
        "baseline": 100,
        "headers_footers": pytest.approx(100 / 3),
        "multi_column": 25,
        "table_tests": 50,
    }
    assert result.scores.attributes == {
        "test_type": {"present": {"pass_rate": 50, "tests": 4}}
    }
    # What GLM-OCR's published figure leaves out, left out beside the overall.
    without = result.scores.metrics["overall_without_headers_footers"]
    assert without.value == pytest.approx(100 * (1 + 0.25 + 0.5) / 3)
    scorer = result.benchmark.scorer
    assert scorer is not None
    assert scorer.commit == "f7cfe4c22098b154c76b6ec950d1c0a464eecf8d"
    assert scorer.environment == "benchmarks/envs/olmocrbench"
    assert scorer.pins == {"chromium-headless-shell": "1 (revision 2)"}
    assert scorer.configuration["seed"] == 0
    assert result.system.kind == "pipeline"
    documents = cast("dict[str, Any]", result.system.configuration["documents"])
    assert documents["dpi"] == 200


def test_each_page_of_the_result_counts_its_tests_and_the_baseline(
    harness: Harness,
) -> None:
    result = harness.make().result()

    assert {page.name: page.metrics for page in result.pages} == {
        COLUMNS: {"tests": 5, "passed": 2, "baseline": 1},
        STEPS: {"tests": 3, "passed": 2, "baseline": 1},
        RUNNING_HEAD: {"tests": 4, "passed": 2, "baseline": 1},
    }
    assert {page.outcome for page in result.pages} == {"succeeded"}


def test_a_page_that_fails_the_baseline_test_is_marked(harness: Harness) -> None:
    harness.scorer.blank = STEPS

    result = harness.make().result()

    assert {page.name: page.metrics["baseline"] for page in result.pages} == {
        COLUMNS: 1,
        STEPS: 0,
        RUNNING_HEAD: 1,
    }


def test_a_second_run_parses_nothing_again(harness: Harness) -> None:
    assert harness.make().code == 0
    asked = len(harness.engine.asked)

    made = harness.make()

    assert made.code == 0, made.said
    assert len(harness.engine.asked) == asked
    assert "3 kept" in made.said


def test_a_run_of_one_category_takes_only_its_pdfs_and_is_a_subset(
    harness: Harness,
) -> None:
    made = harness.make(categories=("table_tests",))

    assert made.code == 0, made.said
    (scored,) = harness.scorer.scored
    assert scored.pdfs == [STEPS]
    assert list(scored.tests) == ["table_tests.jsonl"]
    assert scored.predictions == [prediction_of(STEPS)]
    result = made.result()
    assert [page.name for page in result.pages] == [STEPS]
    assert result.benchmark.page_set.subset
    assert result.benchmark.scorer is not None
    assert result.benchmark.scorer.configuration["categories"] == ["table_tests"]
    assert result.scores is not None
    assert "overall_without_headers_footers" not in result.scores.metrics


def test_the_headers_and_footers_category_alone_has_no_mean_without_it(
    harness: Harness,
) -> None:
    result = harness.make(categories=("headers_footers",)).result()

    assert result.scores is not None
    assert result.scores.metrics == {}


def test_a_run_of_named_pages_scores_only_their_tests(harness: Harness) -> None:
    made = harness.make(page_names=(COLUMNS,))

    assert made.code == 0, made.said
    (scored,) = harness.scorer.scored
    assert scored.pdfs == [COLUMNS]
    assert list(scored.tests) == ["multi_column.jsonl"]
    assert made.result().benchmark.page_set.subset


def test_a_run_of_the_first_pages_is_a_subset(harness: Harness) -> None:
    result = harness.make(limit=2).result()

    assert [page.name for page in result.pages] == [RUNNING_HEAD, COLUMNS]
    assert result.benchmark.page_set.subset


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        ({"categories": ("tables",)}, "no category tables"),
        ({"page_names": ("tables/other.pdf",)}, "no page tables/other.pdf"),
        (
            {"categories": ("table_tests",), "page_names": (COLUMNS,)},
            "no page is selected",
        ),
    ],
)
def test_a_selection_the_dataset_does_not_hold_is_refused(
    harness: Harness, arguments: dict[str, Any], said: str
) -> None:
    made = harness.make(**arguments)

    assert made.code == 1
    assert said in made.said
    assert harness.engine.asked == []


def test_scoring_again_parses_nothing_and_keeps_to_the_category(
    harness: Harness,
) -> None:
    assert harness.make(categories=("table_tests",)).code == 0
    asked = len(harness.engine.asked)

    made = harness.score()

    assert made.code == 0, made.said
    assert len(harness.engine.asked) == asked
    assert [scoring.pdfs for scoring in harness.scorer.scored] == [[STEPS], [STEPS]]
    assert made.result().benchmark.page_set.subset


def test_scoring_again_takes_every_category_the_run_was_asked_to_parse(
    harness: Harness,
) -> None:
    assert harness.make(categories=("table_tests",)).code == 0
    assert harness.make(categories=("multi_column",)).code == 0

    assert harness.score().code == 0
    assert harness.scorer.scored[-1].pdfs == [COLUMNS, STEPS]

    assert harness.make().code == 0
    made = harness.score()
    assert harness.scorer.scored[-1].pdfs == sorted(PDFS)
    assert not made.result().benchmark.page_set.subset


def test_nothing_is_parsed_if_the_scorer_cannot_score(harness: Harness) -> None:
    harness.scorer.failure = "there is no browser"

    made = harness.make()

    assert made.code == 1
    assert "there is no browser" in made.said
    assert harness.engine.asked == []


@pytest.mark.parametrize(
    ("variable", "value"),
    # A smaller long side renders a page below 200 DPI: A4 needs 2,339 pixels.
    [("SLM_OCR_DPI", "300"), ("SLM_OCR_MAX_LONG_SIDE", "300")],
)
def test_pdfs_are_parsed_at_200_dpi_and_no_other(
    harness: Harness, variable: str, value: str
) -> None:
    environ = variables(harness.engine.base_url) | {variable: value}

    made = harness.make(environ=environ)

    assert made.code == 1
    assert "200 DPI" in made.said
    assert variable in made.said
    assert harness.engine.asked == []


def _copy(tmp_path: Path) -> Path:
    directory = tmp_path / "dataset"
    shutil.copytree(FIXTURE, directory)
    return directory


def _omnidocbench(harness: Harness) -> int:
    """A run of OmniDocBench under the run identifier the tests here use."""
    return omnidocbench.run(
        omnidocbench.Arguments(
            engine=engine_file(harness.tmp_path, SIMULATOR_ENGINE),
            command="slm-ocr-bench omnidocbench --run-id one",
            dataset=OMNIDOCBENCH_FIXTURE,
            run_id="one",
            runs=harness.tmp_path / "runs",
        ),
        environ=variables(harness.engine.base_url),
        repository=harness.repository,
        say=lambda line: None,
        scorer=lambda run: OmniDocBenchStandIn(),
    )


def test_a_run_directory_of_another_benchmark_is_refused(harness: Harness) -> None:
    assert _omnidocbench(harness) == 0
    asked = len(harness.engine.asked)

    made = harness.make()

    assert made.code == 1
    assert "omnidocbench" in made.said
    assert "--run-id" in made.said
    assert len(harness.engine.asked) == asked
    assert made.results == []
    # The other benchmark's run is as it was: it can still be scored.
    assert (
        omnidocbench.score(
            omnidocbench.ScoreArguments(
                run_id="one",
                command="slm-ocr-bench score --run-id one",
                dataset=OMNIDOCBENCH_FIXTURE,
                runs=harness.tmp_path / "runs",
            ),
            environ={},
            repository=harness.repository,
            say=lambda line: None,
            scorer=lambda run: OmniDocBenchStandIn(),
        )
        == 0
    )


def test_a_run_directory_of_another_revision_of_the_dataset_is_refused(
    harness: Harness,
) -> None:
    dataset = _copy(harness.tmp_path)
    assert harness.make(dataset=dataset).code == 0
    held = json.loads((dataset / "dataset.json").read_text())
    (dataset / "dataset.json").write_text(json.dumps(held | {"revision": "1" * 40}))
    asked = len(harness.engine.asked)

    made = harness.make(dataset=dataset, reparse=True)

    assert made.code == 1
    assert "one run directory holds one dataset" in made.said
    assert len(harness.engine.asked) == asked


def test_a_dataset_json_needs_no_version(harness: Harness) -> None:
    # olmOCR-bench has none: the pinned dataset's result names only its revision.
    dataset = _copy(harness.tmp_path)
    held = json.loads((dataset / "dataset.json").read_text())
    del held["version"]
    (dataset / "dataset.json").write_text(json.dumps(held))

    made = harness.make(dataset=dataset)

    assert made.result().benchmark.version is None


def _without_description(dataset: Path) -> None:
    (dataset / "dataset.json").unlink()


def _of_another_benchmark(dataset: Path) -> None:
    held = json.loads((dataset / "dataset.json").read_text())
    (dataset / "dataset.json").write_text(json.dumps(held | {"name": "another"}))


def _without_tests(dataset: Path) -> None:
    for path in (dataset / "bench_data").glob("*.jsonl"):
        path.unlink()


def _without_a_pdf(dataset: Path) -> None:
    (dataset / "bench_data" / "pdfs" / STEPS).unlink()


def _add_test(dataset: Path, line: str) -> None:
    with (dataset / "bench_data" / "table_tests.jsonl").open("a") as tests:
        tests.write(line + "\n")


def _with_a_test_of_a_pdf_outside(dataset: Path) -> None:
    _add_test(dataset, '{"pdf": "../../outside.pdf", "id": "x", "type": "present"}')


def _with_a_test_of_a_pdf_that_is_not_a_name(dataset: Path) -> None:
    _add_test(dataset, '{"pdf": 3, "id": "x", "type": "present"}')


def _with_a_line_that_is_not_a_test(dataset: Path) -> None:
    _add_test(dataset, "not JSON")


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (_without_description, "dataset.json does not say what it is"),
        (_of_another_benchmark, "holds another, not olmocr-bench"),
        (_without_tests, "just bench-fetch olmocrbench"),
        (_without_a_pdf, "tables/fixture_steps.pdf"),
        (_with_a_test_of_a_pdf_outside, "../../outside.pdf"),
        (_with_a_test_of_a_pdf_that_is_not_a_name, "3 is not the path of a PDF"),
        (_with_a_line_that_is_not_a_test, "table_tests.jsonl"),
    ],
)
def test_a_dataset_that_is_not_whole_is_refused(
    harness: Harness, change: Any, said: str
) -> None:
    dataset = _copy(harness.tmp_path)
    change(dataset)

    made = harness.make(dataset=dataset)

    assert made.code == 1
    assert said in made.said
    assert harness.engine.asked == []


def _pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The fixture, as if it were the pinned dataset, fetched."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    files = {path: data for path, data in fixture().items() if path != "dataset.json"}
    pin = datasets.PinnedDataset(REPOSITORY, REVISION)
    manifests = tmp_path / "manifests"
    manifests.mkdir()
    manifest = manifest_of(files)
    (manifests / "olmocrbench.json").write_text(manifest.to_json())
    monkeypatch.setattr(datasets, "MANIFESTS", manifests)
    monkeypatch.setitem(datasets.DATASETS, "olmocrbench", pin)
    directory = datasets.dataset_dir("olmocrbench")
    for path, data in files.items():
        (directory / path).parent.mkdir(parents=True, exist_ok=True)
        (directory / path).write_bytes(data)
    return directory


def test_a_modal_run_of_the_pinned_dataset_goes_under_the_repositorys_results(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pinned(harness.tmp_path, monkeypatch)

    made = harness.make(engine=MODAL_ENGINE, dataset=None)

    assert made.code == 0, made.said
    (path,) = (harness.repository / "results" / "olmocr-bench" / "slm-ocr").iterdir()
    result = ResultFile.model_validate_json(path.read_text("utf-8"))
    assert result.benchmark.version is None
    assert result.benchmark.dataset.revision == REVISION


@pytest.mark.parametrize(
    "path",
    ["bench_data/table_tests.jsonl", f"bench_data/pdfs/{STEPS}"],
)
def test_a_file_that_is_not_the_pinned_datasets_is_refused(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    directory = _pinned(harness.tmp_path, monkeypatch)
    with (directory / path).open("ab") as altered:
        altered.write(b"\n")

    made = harness.make(dataset=None)

    assert made.code == 1
    assert "not the file of the pinned dataset" in made.said
    assert harness.engine.asked == []


@pytest.mark.parametrize(
    "path",
    ["bench_data/table_tests.jsonl", f"bench_data/pdfs/{STEPS}"],
)
def test_a_file_missing_from_the_pinned_dataset_is_refused(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    directory = _pinned(harness.tmp_path, monkeypatch)
    (directory / path).unlink()

    made = harness.make(dataset=None)

    assert made.code == 1
    assert "just bench-fetch olmocrbench" in made.said
    assert harness.engine.asked == []


def test_the_scorer_is_the_official_one_in_its_environment_by_default(
    harness: Harness,
) -> None:
    said: list[str] = []
    environ = variables(harness.engine.base_url, PATH=str(harness.tmp_path))

    code = olmocrbench.run(
        olmocrbench.Arguments(
            engine=engine_file(harness.tmp_path, SIMULATOR_ENGINE),
            command="slm-ocr-bench olmocrbench",
            dataset=FIXTURE,
            run_id="one",
            runs=harness.tmp_path / "runs",
        ),
        environ=environ,
        repository=harness.repository,
        say=said.append,
    )

    assert code == 1
    assert "uv is not on PATH" in "\n".join(said)
    assert harness.engine.asked == []


def test_the_command_runs_the_benchmark_with_the_categories_it_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: list[olmocrbench.Arguments] = []

    def run(arguments: olmocrbench.Arguments, **kwargs: Any) -> int:
        given.append(arguments)
        return 0

    monkeypatch.setattr(olmocrbench, "run", run)

    assert (
        cli.main(
            [
                "olmocrbench",
                "--engine",
                "engine.json",
                "--category",
                "table_tests",
                "--category",
                "multi_column",
                "--page",
                STEPS,
                "--reparse",
            ]
        )
        == 0
    )
    (arguments,) = given
    assert arguments.categories == ("table_tests", "multi_column")
    assert arguments.page_names == (STEPS,)
    assert arguments.reparse
    assert arguments.command.startswith("slm-ocr-bench olmocrbench --engine")


def test_score_scores_a_run_of_this_benchmark_with_its_own_scorer(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert harness.make().code == 0
    given: list[olmocrbench.ScoreArguments] = []

    def score(arguments: olmocrbench.ScoreArguments, **kwargs: Any) -> int:
        given.append(arguments)
        return 0

    monkeypatch.setattr(olmocrbench, "score", score)
    runs = str(harness.tmp_path / "runs")

    assert cli.main(["score", "--run-id", "one", "--runs", runs]) == 0
    (arguments,) = given
    assert arguments.run_id == "one"
    assert arguments.runs == harness.tmp_path / "runs"


@pytest.mark.parametrize("option", [["--no-cdm"], ["--workers", "2"]])
def test_score_refuses_omnidocbenchs_options_for_a_run_of_this_benchmark(
    harness: Harness, option: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness.make().code == 0
    runs = str(harness.tmp_path / "runs")

    assert cli.main(["score", "--run-id", "one", "--runs", runs, *option]) == 1
    assert "are OmniDocBench's" in capsys.readouterr().err
