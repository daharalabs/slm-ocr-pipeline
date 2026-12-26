"""A run of the GLM-OCR SDK baseline on olmOCR-bench, with a stand-in for the
SDK's commands and for the scorer (5.5b).

The runner is the real one. What a run of the baseline does whatever the
benchmark, such as its chunks and its configuration, is tested through
OmniDocBench's in ``test_baseline_glmocr.py``; the SDK itself runs on
olmOCR-bench's fixture in ``test_baseline_glmocr_sdk.py``.
"""

import json
import os
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator

from conftest import SCHEMA_PATH
from engine_server_support import Answer, Asked, EngineServer, engine_server, reads
from glmocr_support import (
    SHIPPED,
    FakeSdk,
    Page,
    dataset_of,
    named,
    pdf_dataset_of,
)
from hub_support import REVISION
from runner_support import MODAL_ENGINE, MODEL, SIMULATOR_ENGINE, engine_file
from slm_ocr_bench import baseline_glmocr, cli, olmocrbench, omnidocbench
from slm_ocr_bench.omnidocbench_scorer import Scorer as OmniDocBenchScorer
from slm_ocr_bench.pages import RunDirectory
from slm_ocr_bench.results import BaselineSystem, ResultFile
from test_olmocrbench import StandInScorer, pinned
from test_omnidocbench import StandInScorer as StandInOmniDocBench

_SCHEMA: Validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text("utf-8")))
PROXY_VALUE = "a-made-up-token-of-the-proxy"
PDFS = ("math/a.pdf", "math/b.pdf", "tables/c.pdf")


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
    dataset: Path
    sdk: FakeSdk = field(default_factory=FakeSdk)
    scorer: StandInScorer = field(default_factory=StandInScorer)
    answers: Callable[[], int] = lambda: 200
    """The status the engine answers when asked whether it is ready."""

    def environ(self, **more: str) -> dict[str, str]:
        return {
            "PATH": os.environ["PATH"],
            "HOME": str(self.tmp_path / "home"),
            "SLM_OCR_ENGINE_URL": self.engine.base_url,
            "SLM_OCR_MODEL": MODEL,
            "SLM_OCR_ENGINE_HEADERS": f"Modal-Secret: {PROXY_VALUE}",
            **more,
        }

    def make(
        self,
        engine: dict[str, Any] = SIMULATOR_ENGINE,
        environ: dict[str, str] | None = None,
        scorer: Callable[[RunDirectory], OmniDocBenchScorer] | None = None,
        **arguments: Any,
    ) -> Made:
        arguments = {
            "run_id": "one",
            "benchmark": "olmocrbench",
            "dataset": self.dataset,
            "gone_timeout": 10,
            "wait_ready": 10,
        } | arguments
        said: list[str] = []
        code = baseline_glmocr.run(
            baseline_glmocr.Arguments(
                engine=engine_file(self.tmp_path, engine),
                command="slm-ocr-bench baseline-glmocr --benchmark olmocrbench",
                runs=self.tmp_path / "runs",
                **arguments,
            ),
            environ=environ or self.environ(),
            repository=self.repository,
            say=said.append,
            execute=self.sdk,
            scorer=scorer,
            olmocr_scorer=lambda run: self.scorer,
            weights=lambda: self.tmp_path / "weights",
        )
        run = RunDirectory(self.tmp_path / "runs" / str(arguments["run_id"]))
        results = sorted(self.tmp_path.rglob("results/olmocr-bench/*/*.json"))
        return Made(code, "\n".join(said), results, run)


@pytest.fixture
def harness(tmp_path: Path, repository: Path) -> Generator[Harness]:
    def posted(number: int, asked: Asked) -> Answer:
        return reads("unused: the SDK is a stand-in")

    made: list[Harness] = []

    def answered(asked: Asked) -> Answer:
        return (made[0].answers(), {}, "")

    with engine_server(posted, get=answered) as engine:
        dataset = pdf_dataset_of(tmp_path / "dataset", PDFS)
        made.append(Harness(tmp_path, repository, engine, dataset))
        yield made[0]


def predictions(made: Made) -> dict[str, str]:
    root = made.run.predictions
    return {
        path.relative_to(root).as_posix(): path.read_text("utf-8")
        for path in sorted(root.rglob("*.md"))
    }


def test_a_run_writes_the_sdks_markdown_where_the_scorer_looks_and_a_result(
    harness: Harness,
) -> None:
    made = harness.make()

    assert made.code == 0, made.said
    assert predictions(made) == {
        "math/a_pg1_repeat1.md": "math/a.pdf\n",
        "math/b_pg1_repeat1.md": "math/b.pdf\n",
        "tables/c_pg1_repeat1.md": "tables/c.pdf\n",
    }
    (scored,) = harness.scorer.scored
    assert scored.pdfs == sorted(PDFS)
    assert scored.predictions == sorted(predictions(made))
    result = made.result()
    assert result.benchmark.name == "olmocr-bench"
    assert result.benchmark.scorer is not None
    assert result.benchmark.scorer.environment == "benchmarks/envs/olmocrbench"
    assert result.scores is not None
    assert result.scores.overall is not None
    system = result.system
    assert isinstance(system, BaselineSystem)
    assert (system.name, system.version) == ("glmocr", "0.1.5")
    assert system.configuration["effective"] != {}
    assert [path.parent.name for path in made.results] == ["glmocr"]
    text = made.results[0].read_text("utf-8")
    assert PROXY_VALUE not in text
    assert harness.engine.base_url not in text


@pytest.mark.parametrize("unread", [Page(rendered=False), Page(loaded=False)])
def test_a_failed_request_is_of_its_pdf_though_one_before_it_was_not_read(
    harness: Harness, unread: Page
) -> None:
    # The SDK numbers the pages it loaded, so the second PDF's page is its
    # first.
    def made_of(name: str, attempt: int) -> Page:
        if name == "math/a.pdf":
            return unread
        return Page(failed_requests=1 if name == "math/b.pdf" and attempt == 1 else 0)

    harness.sdk.pages = made_of

    made = harness.make()

    assert made.code == 0, made.said
    result = made.result()
    assert result.failures.retried == {"failed_request": 1, "no_output": 3}
    assert [(page.name, page.outcome) for page in result.pages] == [
        ("math/a.pdf", "failed"),
        ("math/b.pdf", "succeeded"),
        ("tables/c.pdf", "succeeded"),
    ]


def test_a_pdf_the_sdk_could_not_save_is_not_done(harness: Harness) -> None:
    harness.sdk.pages = lambda name, attempt: Page(
        saved=name != "math/b.pdf" or attempt > 1
    )

    made = harness.make()

    assert made.code == 0, made.said
    assert made.result().failures.retried == {"no_output": 1}
    assert harness.sdk.chunks == [list(PDFS), ["math/b.pdf"]]


def test_a_run_of_one_category_takes_only_its_pdfs_and_is_a_subset(
    harness: Harness,
) -> None:
    made = harness.make(categories=("tables",))

    assert made.code == 0, made.said
    assert harness.sdk.chunks == [["tables/c.pdf"]]
    (scored,) = harness.scorer.scored
    assert list(scored.tests) == ["tables.jsonl"]
    result = made.result()
    assert result.benchmark.page_set.subset
    assert result.benchmark.scorer is not None
    assert result.benchmark.scorer.configuration["categories"] == ["tables"]


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        ({"cdm": False}, "--no-cdm and --workers are OmniDocBench's"),
        ({"workers": 2}, "--no-cdm and --workers are OmniDocBench's"),
        (
            {"benchmark": "omnidocbench", "categories": ("tables",)},
            "--category is olmOCR-bench's",
        ),
    ],
)
def test_an_option_of_the_other_benchmark_is_refused(
    harness: Harness, arguments: dict[str, Any], said: str
) -> None:
    made = harness.make(**arguments)

    assert made.code == 1
    assert said in made.said
    assert harness.sdk.runs == []


@pytest.mark.parametrize(
    ("variable", "value"),
    # A smaller long side renders a page below 200 DPI: A4 needs 2,339 pixels.
    [("SLM_OCR_DPI", "300"), ("SLM_OCR_MAX_LONG_SIDE", "300")],
)
def test_a_setting_that_asks_for_another_resolution_is_refused(
    harness: Harness, variable: str, value: str
) -> None:
    made = harness.make(environ=harness.environ(**{variable: value}))

    assert made.code == 1
    assert "200 DPI" in made.said
    assert variable in made.said
    assert harness.sdk.runs == []


def test_a_setting_that_asks_for_200_dpi_is_taken(harness: Harness) -> None:
    environ = harness.environ(SLM_OCR_DPI="200", SLM_OCR_MAX_LONG_SIDE="3500")

    made = harness.make(environ=environ)

    assert made.code == 0, made.said


def test_an_sdk_that_would_render_pdfs_at_another_dpi_is_not_run(
    harness: Harness,
) -> None:
    pipeline = SHIPPED["pipeline"]
    harness.sdk.shipped = SHIPPED | {
        "pipeline": pipeline | {"page_loader": {"pdf_dpi": 150}}
    }

    made = harness.make()

    assert made.code == 1
    assert "the SDK renders PDFs at 150 DPI, not at 200 (C117)" in made.said
    assert harness.sdk.chunks == []


def test_a_pdf_given_up_on_is_scored_on_what_the_sdk_last_wrote_of_it(
    harness: Harness,
) -> None:
    harness.sdk.pages = lambda name, attempt: (
        Page(markdown=f"try {attempt}\n", failed_requests=1)
        if name == "math/b.pdf"
        else Page()
    )

    made = harness.make()

    assert made.code == 0, made.said
    assert predictions(made)["math/b_pg1_repeat1.md"] == "try 3\n"
    result = made.result()
    assert result.failures.retried == {"failed_request": 3}
    assert result.failures.terminal == {"retries_exhausted": 1}
    assert result.failures.failed_requests == 3
    assert result.failures.unfinished_pages == 1
    assert [page.outcome for page in result.pages] == [
        "succeeded",
        "failed",
        "succeeded",
    ]


def test_an_interrupted_run_resumes_without_parsing_finished_pdfs_again(
    harness: Harness,
) -> None:
    # The engine goes after the first chunk, while the second is parsed.
    ready = [True]

    def parsing(number: int) -> None:
        ready[0] = number == 0

    harness.sdk.before_parse = parsing
    harness.sdk.pages = lambda name, attempt: Page(failed_requests=0 if ready[0] else 1)
    harness.answers = lambda: 200 if ready[0] else 503

    stopped = harness.make(chunk_size=1, gone_timeout=0.2)
    ready[0] = True
    harness.sdk.before_parse = lambda number: None
    made = harness.make(chunk_size=1)

    assert stopped.code == 1
    assert "2 pages remain" in stopped.said
    assert made.code == 0, made.said
    assert harness.sdk.chunks == [
        ["math/a.pdf"],
        ["math/b.pdf"],
        ["math/b.pdf"],
        ["tables/c.pdf"],
    ]
    result = made.result()
    assert result.failures.retried == {}
    assert result.failures.unfinished_pages == 0


def test_a_run_directory_of_omnidocbench_is_refused(harness: Harness) -> None:
    images = dataset_of(harness.tmp_path / "images", named(1))
    other = StandInOmniDocBench()
    first = harness.make(
        benchmark="omnidocbench", dataset=images, scorer=lambda run: other
    )

    made = harness.make()

    assert first.code == 0, first.said
    assert made.code == 1
    assert "one run directory holds one dataset" in made.said
    assert harness.sdk.chunks == [named(1)]


def test_a_modal_run_of_the_fixture_is_not_written_under_the_repository(
    harness: Harness,
) -> None:
    made = harness.make(engine=MODAL_ENGINE)

    assert made.code == 0, made.said
    assert not (harness.repository / "results").exists()
    assert len(made.results) == 1


def test_a_modal_run_of_the_pinned_dataset_goes_under_the_baselines_results(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    pinned(harness.tmp_path, monkeypatch)

    made = harness.make(engine=MODAL_ENGINE, dataset=None)

    assert made.code == 0, made.said
    results = harness.repository / "results" / "olmocr-bench" / "glmocr"
    (path,) = results.iterdir()
    result = ResultFile.model_validate_json(path.read_text("utf-8"))
    assert result.benchmark.dataset.revision == REVISION


def test_a_run_of_the_baseline_is_scored_again_by_olmocrbenchs_scorer(
    harness: Harness,
) -> None:
    assert harness.make(categories=("tables",)).code == 0
    parsed = len(harness.sdk.runs)
    said: list[str] = []

    code = olmocrbench.score(
        olmocrbench.ScoreArguments(
            run_id="one",
            command="slm-ocr-bench score --run-id one",
            dataset=harness.dataset,
            runs=harness.tmp_path / "runs",
        ),
        environ={},
        repository=harness.repository,
        say=said.append,
        scorer=lambda run: harness.scorer,
    )

    assert code == 0, said
    assert len(harness.sdk.runs) == parsed
    assert harness.scorer.scored[-1].pdfs == ["tables/c.pdf"]
    (path,) = harness.tmp_path.rglob("results/olmocr-bench/*/*.json")
    assert path.parent.name == "glmocr"
    scored = ResultFile.model_validate_json(path.read_text("utf-8"))
    assert scored.benchmark.scorer is not None
    assert scored.benchmark.scorer.configuration["categories"] == ["tables"]


def test_an_unfinished_run_says_the_command_that_finishes_it(
    harness: Harness,
) -> None:
    # Two PDFs are retried, and the engine is not ready for their next chunk.
    asked: list[None] = []

    def answered() -> int:
        asked.append(None)
        return 200 if len(asked) <= 2 else 503

    harness.answers = answered
    harness.sdk.pages = lambda name, attempt: Page(
        failed_requests=int(name != "math/a.pdf")
    )
    assert harness.make(wait_ready=0.2).code == 1
    said: list[str] = []

    code = olmocrbench.score(
        olmocrbench.ScoreArguments(
            run_id="one",
            command="slm-ocr-bench score --run-id one",
            dataset=harness.dataset,
            runs=harness.tmp_path / "runs",
        ),
        environ={},
        repository=harness.repository,
        say=said.append,
        scorer=lambda run: harness.scorer,
    )

    assert code == 1
    assert "2 pages have no final record" in said[0]
    assert "`slm-ocr-bench baseline-glmocr --benchmark olmocrbench`" in said[0]


def test_the_formula_number_diagnostic_is_not_made_of_an_olmocrbench_run(
    harness: Harness,
) -> None:
    assert harness.make().code == 0
    parsed = len(harness.sdk.runs)
    said: list[str] = []

    code = baseline_glmocr.diagnose(
        omnidocbench.ScoreArguments(
            run_id="one",
            command="slm-ocr-bench score --run-id one --unmerged-formula-numbers",
            runs=harness.tmp_path / "runs",
        ),
        environ=harness.environ(),
        repository=harness.repository,
        say=said.append,
        execute=harness.sdk,
    )

    assert code == 1
    assert "the diagnostic is of an OmniDocBench run" in "\n".join(said)
    assert len(harness.sdk.runs) == parsed


@pytest.mark.parametrize(
    ("options", "benchmark", "categories"),
    [
        ([], "omnidocbench", ()),
        (
            [
                "--benchmark",
                "olmocrbench",
                "--category",
                "tables",
                "--category",
                "math",
            ],
            "olmocrbench",
            ("tables", "math"),
        ),
    ],
)
def test_the_command_takes_the_benchmark_and_its_categories(
    monkeypatch: pytest.MonkeyPatch,
    options: list[str],
    benchmark: str,
    categories: tuple[str, ...],
) -> None:
    given: list[baseline_glmocr.Arguments] = []

    def run(arguments: baseline_glmocr.Arguments, **more: Any) -> int:
        given.append(arguments)
        return 0

    monkeypatch.setattr(baseline_glmocr, "run", run)

    assert cli.main(["baseline-glmocr", "--engine", "engine.json", *options]) == 0
    (arguments,) = given
    assert (arguments.benchmark, arguments.categories) == (benchmark, categories)


def test_a_rendering_setting_that_cannot_be_read_is_said(harness: Harness) -> None:
    made = harness.make(environ=harness.environ(SLM_OCR_DPI="sharp"))

    assert made.code == 1
    assert "SLM_OCR_DPI" in made.said
    assert harness.sdk.runs == []
