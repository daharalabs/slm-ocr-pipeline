"""A run of the pipeline on OmniDocBench, with a stand-in scorer (5.3).

The pipeline is the real one, in a single stage, against a stand-in engine on
this machine; the dataset is the fixture, or a copy of it that a test changes.
The official scorer is run by ``test_omnidocbench_scorer.py``.
"""

import json
import shutil
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from PIL import Image

from conftest import SCHEMA_PATH
from engine_server_support import Answer, Asked, engine_server, reads
from hub_support import REVISION, manifest_of
from large_documents import png_chunk
from omnidocbench_support import FIXTURE, page_names
from slm_ocr.pipeline import cli as slm_ocr_cli
from slm_ocr.pipeline.documents import (
    DocumentConfig,
    DocumentTooLargeError,
    open_document,
)
from slm_ocr.pipeline.parsing import ParseOutcome, Pipeline
from slm_ocr_bench import cli, datasets, omnidocbench
from slm_ocr_bench.omnidocbench_scorer import Answer as ScorerAnswer
from slm_ocr_bench.omnidocbench_scorer import Scored
from slm_ocr_bench.pages import Page, RunDirectory
from slm_ocr_bench.results import FormulaRenders, RenderCounts, ResultFile
from slm_ocr_bench.scorer_environment import ScoringError

MODEL = "test/recogniser"
PROXY_VALUE = "Bearer a-made-up-value-of-the-proxy"

SIMULATOR_ENGINE: dict[str, Any] = {
    "kind": "simulator",
    "engine": "llm-d-inference-sim",
    "version": "v1.1.0",
    "served_name": MODEL,
}

MODAL_ENGINE: dict[str, Any] = {
    "kind": "modal",
    "engine": "vllm",
    "version": "0.0.0",
    "image_digest": "sha256:" + "1" * 64,
    "recogniser": {"repository": "example/recogniser", "revision": "2" * 40},
    "served_name": MODEL,
    "app": "example-app",
    "function": "serve",
    "gpu": "L4",
    "max_containers": 1,
}

_SCHEMA: Validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text("utf-8")))


def _git(repository: Path, *arguments: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    subprocess.run(  # noqa: S603 - fixed arguments, no shell
        ["git", "-C", str(repository), *identity, *arguments],  # noqa: S607
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A committed tree standing in for this repository's."""
    directory = tmp_path / "repository"
    directory.mkdir()
    _git(directory, "init", "--initial-branch=main")
    (directory / "code.py").write_text("1\n")
    _git(directory, "add", "code.py")
    _git(directory, "commit", "-m", "one")
    return directory


def commit_more(repository: Path) -> None:
    (repository / "code.py").write_text("2\n")
    _git(repository, "commit", "-am", "two")


def head(repository: Path) -> str:
    return subprocess.run(  # noqa: S603 - fixed arguments, no shell
        ["git", "-C", str(repository), "rev-parse", "HEAD"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@dataclass
class StandInScorer:
    """A scorer that records what it was given and answers with made-up
    figures."""

    renders: FormulaRenders | None = None
    overall: float | None = None
    scored: list[list[str]] = field(default_factory=list[list[str]])
    failure: str | None = None

    def check(self) -> None:
        if self.failure is not None:
            raise ScoringError(self.failure)

    def score(
        self, ground_truth: Path, predictions: Path, work: Path, workers: int
    ) -> Scored:
        names = [
            page["page_info"]["image_path"]
            for page in json.loads(ground_truth.read_bytes())
        ]
        self.scored.append(names)
        assert all((predictions / f"{name[:-4]}.md").is_file() for name in names)
        answer = ScorerAnswer(
            overall=self.overall,
            metrics={"text_edit_distance": 0.25},
            attributes={"language": {"english": {"text_edit_distance": 0.25}}},
            pages={name: {"text_edit_distance": 0.25} for name in names},
            fallbacks={"teds_timeout": 0},
            commit=None,
            cdm=self.renders is not None,
            configuration={"match_workers": workers},
            pins={"python": "3.11.0"},
            formula_renders=self.renders,
        )
        return Scored(answer, "a stand-in", None)


def every_page_reads(number: int, asked: Asked) -> Answer:
    return reads("What the page says.")


def variables(url: str, **more: str) -> dict[str, str]:
    return {
        "SLM_OCR_ENGINE_URL": url,
        "SLM_OCR_MODEL": MODEL,
        "SLM_OCR_PROFILE": "glm-ocr",
        "SLM_OCR_SHAPE": "single-stage",
        **more,
    }


def engine_file(tmp_path: Path, engine: dict[str, Any]) -> Path:
    path = tmp_path / "engine.json"
    path.write_text(json.dumps(engine))
    return path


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
    url: str
    scorer: StandInScorer

    def make(
        self,
        engine: dict[str, Any] = SIMULATOR_ENGINE,
        environ: dict[str, str] | None = None,
        **arguments: Any,
    ) -> Made:
        arguments = {"run_id": "one", "dataset": FIXTURE} | arguments
        said: list[str] = []
        runs = self.tmp_path / "runs"
        code = omnidocbench.run(
            omnidocbench.Arguments(
                engine=engine_file(self.tmp_path, engine),
                command=f"slm-ocr-bench omnidocbench --run-id {arguments['run_id']}",
                runs=runs,
                **arguments,
            ),
            environ=environ or variables(self.url),
            repository=self.repository,
            say=said.append,
            scorer=lambda run: self.scorer,
        )
        return self._made(code, said, str(arguments["run_id"] or "none"))

    def score(self, **arguments: Any) -> Made:
        arguments = {"run_id": "one", "dataset": FIXTURE} | arguments
        said: list[str] = []
        code = omnidocbench.score(
            omnidocbench.ScoreArguments(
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
        results = sorted(self.tmp_path.rglob("results/omnidocbench/*/*.json"))
        return Made(code, "\n".join(said), results, run)


@pytest.fixture
def harness(tmp_path: Path, repository: Path) -> Any:
    with engine_server(every_page_reads) as engine:
        made = Harness(tmp_path, repository, engine.base_url, StandInScorer())
        made.engine = engine  # type: ignore[attr-defined]
        yield made


def test_a_run_writes_a_result_file_with_every_pages_record(
    harness: Harness,
) -> None:
    made = harness.make()

    assert made.code == 0, made.said
    result = made.result()
    assert result.run.kind == "accuracy"
    assert result.run.id == "one"
    assert result.benchmark.name == "omnidocbench"
    assert result.benchmark.version == "fixture"
    assert result.benchmark.page_set.pages == 2
    assert not result.benchmark.page_set.subset
    assert result.benchmark.scorer is not None
    assert result.benchmark.scorer.commit == (
        "66489b1cba746369d3312e8238248143e086d130"
    )
    assert [(page.name, page.outcome, page.metrics) for page in result.pages] == [
        (name, "succeeded", {"text_edit_distance": 0.25}) for name in page_names()
    ]
    assert result.scores is not None
    assert result.scores.overall is None
    assert result.scores.metrics["text_edit_distance"].value == 0.25
    assert result.system.kind == "pipeline"
    assert result.system.name == "slm-ocr"
    assert result.system.max_document_bytes == 32 * 1024 * 1024
    assert result.system.configuration["documents"]["max_document_bytes"] == (  # type: ignore[index]
        32 * 1024 * 1024
    )
    assert result.run.harness_commit == result.system.commit
    assert result.predictions_sha256 is not None
    assert result.pages_over_10_mib == ()
    assert result.failures.terminal == {}
    assert result.elapsed is not None


def test_a_second_run_parses_nothing_again(harness: Harness) -> None:
    first = harness.make()
    asked = len(harness.engine.asked)  # type: ignore[attr-defined]

    second = harness.make()

    assert second.code == 0, second.said
    assert len(harness.engine.asked) == asked  # type: ignore[attr-defined]
    assert "0 of 0 pages recorded, 2 kept" in second.said
    assert second.result().predictions_sha256 == first.result().predictions_sha256


def test_a_run_of_some_pages_is_scored_as_a_subset(harness: Harness) -> None:
    made = harness.make(limit=1)

    assert made.code == 0, made.said
    assert harness.scorer.scored == [[page_names()[0]]]
    result = made.result()
    assert result.benchmark.page_set.subset
    assert result.benchmark.page_set.pages == 1
    assert [page.name for page in result.pages] == [page_names()[0]]


def test_a_run_of_named_pages_runs_them_alone(harness: Harness) -> None:
    made = harness.make(page_names=(page_names()[1],))

    assert made.code == 0, made.said
    assert harness.scorer.scored == [[page_names()[1]]]


def test_a_page_the_ground_truth_does_not_list_is_refused(harness: Harness) -> None:
    made = harness.make(page_names=("absent.png",))

    assert made.code == 1
    assert "absent.png" in made.said


def test_a_page_missing_its_prediction_is_reported_before_scoring(
    harness: Harness,
) -> None:
    first = harness.make()
    (first.run.predictions / f"{page_names()[1][:-4]}.md").unlink()

    made = harness.make()

    assert made.code == 1
    assert "1 pages are missing their prediction" in made.said
    assert page_names()[1] in made.said
    assert len(harness.scorer.scored) == 1


def test_a_run_directory_of_two_configurations_is_refused(
    harness: Harness,
) -> None:
    harness.make()
    parsed_at = head(harness.repository)
    commit_more(harness.repository)
    asked = len(harness.engine.asked)  # type: ignore[attr-defined]

    made = harness.make(limit=1)

    assert made.code == 1
    assert "of pages that are not run now" in made.said
    assert parsed_at in made.said
    assert len(harness.scorer.scored) == 1
    assert len(harness.engine.asked) == asked  # type: ignore[attr-defined]


def test_pages_parsed_at_another_commit_are_not_parsed_again_unasked(
    harness: Harness,
) -> None:
    harness.make()
    parsed_at = head(harness.repository)
    commit_more(harness.repository)
    asked = len(harness.engine.asked)  # type: ignore[attr-defined]

    made = harness.make()

    assert made.code == 1
    assert "2 pages" in made.said
    assert parsed_at in made.said
    assert "--reparse" in made.said
    assert len(harness.engine.asked) == asked  # type: ignore[attr-defined]
    assert len(harness.scorer.scored) == 1


def test_reparse_parses_the_pages_of_another_commit_again(harness: Harness) -> None:
    harness.make()
    commit_more(harness.repository)
    harness.engine.asked.clear()  # type: ignore[attr-defined]

    made = harness.make(reparse=True)

    assert made.code == 0, made.said
    assert len(harness.engine.completions) == 2  # type: ignore[attr-defined]
    assert made.result().system.commit == head(harness.repository)  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "change",
    [
        {"image_digest": "sha256:" + "3" * 64},
        {"recogniser": {"repository": "example/recogniser", "revision": "4" * 40}},
    ],
    ids=["engine image", "recogniser revision"],
)
def test_another_engine_image_or_recogniser_parses_every_page_again_if_asked(
    harness: Harness, change: dict[str, Any]
) -> None:
    harness.make(engine=MODAL_ENGINE)
    harness.engine.asked.clear()  # type: ignore[attr-defined]

    refused = harness.make(engine=MODAL_ENGINE | change)
    asked_unasked = len(harness.engine.completions)  # type: ignore[attr-defined]
    made = harness.make(engine=MODAL_ENGINE | change, reparse=True)

    assert refused.code == 1
    assert "at this same commit" in refused.said
    assert asked_unasked == 0
    assert made.code == 0, made.said
    assert len(harness.engine.completions) == 2  # type: ignore[attr-defined]


def test_predictions_are_scored_again_without_parsing(harness: Harness) -> None:
    first = harness.make().result()
    parsed_at = head(harness.repository)
    commit_more(harness.repository)
    asked = len(harness.engine.asked)  # type: ignore[attr-defined]
    harness.scorer.overall = 50.0
    harness.scorer.renders = FormulaRenders(
        ground_truth=RenderCounts(failed=0, timed_out=0),
        predictions=RenderCounts(failed=0, timed_out=0),
    )

    made = harness.score()

    assert made.code == 0, made.said
    assert len(harness.engine.asked) == asked  # type: ignore[attr-defined]
    result = made.result()
    assert result.scores is not None
    assert result.scores.overall is not None
    # Parsed at the one commit, scored and written at the other.
    assert result.system.commit == parsed_at  # type: ignore[union-attr]
    assert result.run.harness_commit == head(harness.repository)
    assert result.system == first.system
    assert (result.engine, result.client) == (first.engine, first.client)
    assert result.predictions_sha256 == first.predictions_sha256
    assert result.elapsed == first.elapsed
    assert result.run.commands == (
        *first.run.commands,
        "slm-ocr-bench score --run-id one",
    )


def test_scoring_again_leaves_the_runs_record_of_its_parsing_alone(
    harness: Harness,
) -> None:
    harness.make()
    before = (harness.tmp_path / "runs" / "one" / "run.json").read_bytes()

    harness.score()

    assert (harness.tmp_path / "runs" / "one" / "run.json").read_bytes() == before


def test_scoring_a_run_that_was_never_made_is_refused(harness: Harness) -> None:
    made = harness.score(run_id="absent")

    assert made.code == 1
    assert "no run to score" in made.said
    assert harness.scorer.scored == []


def test_scoring_a_run_with_a_page_still_to_retry_is_refused(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init", "--initial-branch=main")
    (repository / "code.py").write_text("1\n")
    _git(repository, "add", "code.py")
    _git(repository, "commit", "-m", "one")

    def second_fails(number: int, asked: Asked) -> Answer:
        return (400, {}, "no") if number == 1 else reads("Read.")

    with engine_server(second_fails) as engine:
        harness = Harness(tmp_path, repository, engine.base_url, StandInScorer())
        harness.make(documents_at_once=1)
        made = harness.score()

    assert made.code == 1
    assert "1 pages have no final record" in made.said
    assert harness.scorer.scored == []


def test_scoring_a_run_of_two_configurations_is_refused(
    tmp_path: Path, repository: Path
) -> None:
    with engine_server(every_page_reads) as engine:
        harness = Harness(tmp_path, repository, engine.base_url, StandInScorer())
        run = harness.make().run
    # As a --reparse that stopped partway leaves it.
    record = run.records()[0].model_copy(update={"configuration_sha256": "6" * 64})
    run.write(Page(record.name, tmp_path, "unused.md"), record, b"")

    made = harness.score()

    assert made.code == 1
    assert "holds records under the configurations" in made.said
    assert len(harness.scorer.scored) == 1


def test_scoring_a_run_that_does_not_say_what_parsed_it_is_refused(
    harness: Harness,
) -> None:
    run = harness.make().run
    (path,) = (run.path / "parsed").glob("*.json")
    path.unlink()

    made = harness.score()

    assert made.code == 1
    assert "does not say what parsed the run" in made.said
    assert len(harness.scorer.scored) == 1


def test_a_changed_prediction_is_reported_before_scoring(harness: Harness) -> None:
    first = harness.make()
    path = first.run.predictions / f"{page_names()[1][:-4]}.md"
    path.write_text("Not what was parsed.\n")

    made = harness.score()

    assert made.code == 1
    assert "1 pages are missing their prediction" in made.said
    assert page_names()[1] in made.said
    assert len(harness.scorer.scored) == 1


def _of_another_revision(dataset: Path) -> None:
    path = dataset / "dataset.json"
    described = json.loads(path.read_text("utf-8")) | {"revision": "5" * 40}
    path.write_text(json.dumps(described))


def _with_other_bytes(dataset: Path) -> None:
    image = dataset / "images" / page_names()[0]
    image.write_bytes(image.read_bytes() + b"\x00")


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (_of_another_revision, "was parsed from"),
        (_with_other_bytes, "not the page that was parsed"),
    ],
    ids=["another revision", "another image"],
)
def test_predictions_are_not_scored_against_another_dataset(
    harness: Harness, change: Callable[[Path], None], said: str
) -> None:
    dataset = copy_of_fixture(harness.tmp_path)
    harness.make(dataset=dataset)
    change(dataset)

    made = harness.score(dataset=dataset)

    assert made.code == 1
    assert said in made.said
    assert len(harness.scorer.scored) == 1


def test_scoring_again_takes_every_page_the_run_was_asked_to_parse(
    harness: Harness,
) -> None:
    harness.make()
    harness.make(limit=1)

    made = harness.score()

    assert made.code == 0, made.said
    assert harness.scorer.scored[-1] == list(page_names())


def test_the_elapsed_time_is_of_the_parsing_whose_records_survive(
    harness: Harness,
) -> None:
    run = harness.make().run
    written = json.loads((run.path / "run.json").read_text("utf-8"))
    written["invocations"][0]["parse_seconds"] = 1000.0
    (run.path / "run.json").write_text(json.dumps(written))
    commit_more(harness.repository)

    made = harness.make(reparse=True)

    assert made.code == 0, made.said
    result = made.result()
    assert result.elapsed is not None
    assert result.elapsed.seconds < 1000
    assert len(result.run.commands) == 2


def test_an_invocation_stopped_with_nothing_recorded_counts_its_time(
    tmp_path: Path, repository: Path
) -> None:
    gone = threading.Event()

    def dies(number: int, asked: Asked) -> Answer:
        gone.set()
        return (500, {}, "")

    def health(asked: Asked) -> Answer:
        return (503 if gone.is_set() else 200, {}, "")

    with engine_server(dies, get=health) as engine:
        harness = Harness(tmp_path, repository, engine.base_url, StandInScorer())
        made = harness.make(gone_timeout=0.2)

    assert made.code == 1
    assert made.run.records() == []
    (invocation,) = json.loads((made.run.path / "run.json").read_text("utf-8"))[
        "invocations"
    ]
    assert invocation["parse_seconds"] > 0
    assert invocation["commit"] == head(repository)


def test_a_faults_printed_traceback_shows_no_secret(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fault(pipeline: Pipeline, data: bytes) -> ParseOutcome:
        raise RuntimeError(f"cannot send {PROXY_VALUE} to {harness.url}")

    monkeypatch.setattr(Pipeline, "parse", fault)

    made = harness.make(
        environ=variables(
            harness.url, SLM_OCR_ENGINE_HEADERS=f"X-Proxy-Token: {PROXY_VALUE}"
        )
    )

    assert "RuntimeError: cannot send <redacted>" in made.said
    assert PROXY_VALUE not in made.said
    assert "127.0.0.1" not in made.said


def test_a_secret_in_the_engine_file_is_refused_before_anything_is_parsed(
    harness: Harness,
) -> None:
    made = harness.make(
        engine=MODAL_ENGINE | {"app": PROXY_VALUE},
        environ=variables(
            harness.url, SLM_OCR_ENGINE_HEADERS=f"X-Proxy-Token: {PROXY_VALUE}"
        ),
    )

    assert made.code == 1
    assert "a secret of the run" in made.said
    assert harness.engine.asked == []  # type: ignore[attr-defined]


def test_the_run_directory_holds_neither_the_engines_url_nor_its_headers(
    harness: Harness,
) -> None:
    made = harness.make(
        environ=variables(
            harness.url, SLM_OCR_ENGINE_HEADERS=f"X-Proxy-Token: {PROXY_VALUE}"
        )
    )

    assert made.code == 0, made.said
    written = [p for p in made.run.path.glob("**/*.json") if "scoring" not in p.parts]
    text = "".join(path.read_text("utf-8") for path in written)
    for secret in (harness.url, "127.0.0.1", PROXY_VALUE, "X-Proxy-Token"):
        assert secret not in text


def test_a_change_of_the_engines_url_or_headers_parses_nothing_again(
    harness: Harness,
) -> None:
    harness.make()

    with engine_server(every_page_reads) as moved:
        made = harness.make(
            environ=variables(
                moved.base_url, SLM_OCR_ENGINE_HEADERS=f"Authorization: {PROXY_VALUE}"
            )
        )

    assert made.code == 0, made.said
    assert moved.asked == []


def test_the_engines_url_and_headers_are_in_no_file_of_results_or_message(
    harness: Harness,
) -> None:
    made = harness.make(
        environ=variables(
            harness.url, SLM_OCR_ENGINE_HEADERS=f"X-Proxy-Token: {PROXY_VALUE}"
        )
    )

    assert made.code == 0, made.said
    text = made.results[0].read_text("utf-8")
    for secret in (harness.url, "127.0.0.1", PROXY_VALUE, "X-Proxy-Token"):
        assert secret not in text
        assert secret not in made.said


def test_a_stand_in_engines_result_is_not_written_under_the_repository(
    harness: Harness,
) -> None:
    made = harness.make(results=harness.repository / "results")

    assert made.code == 1
    assert "not written under the repository" in made.said
    assert made.results == []


def test_a_modal_engines_result_goes_under_the_repositorys_results(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    pinned_fixture(harness.tmp_path, monkeypatch)

    made = harness.make(engine=MODAL_ENGINE, dataset=None)

    assert made.code == 0, made.said
    (path,) = made.results
    assert path.is_relative_to(harness.repository / "results" / "omnidocbench")
    assert made.result().engine.kind == "modal"


def test_a_result_of_another_dataset_is_not_written_under_the_repository(
    harness: Harness,
) -> None:
    made = harness.make(engine=MODAL_ENGINE)

    assert made.code == 0, made.said
    (path,) = made.results
    assert path.is_relative_to(made.run.path)


def test_a_run_whose_ground_truth_did_not_render_is_not_put_in_results(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    pinned_fixture(harness.tmp_path, monkeypatch)
    harness.scorer.renders = FormulaRenders(
        ground_truth=RenderCounts(failed=0, timed_out=1),
        predictions=RenderCounts(failed=0, timed_out=0),
    )
    harness.scorer.overall = 50.0

    made = harness.make(engine=MODAL_ENGINE, dataset=None)

    assert made.code == 1
    assert "not to be committed" in made.said
    (path,) = made.results
    assert path.is_relative_to(made.run.path)
    assert made.result().failures.formula_renders == harness.scorer.renders


def test_renders_of_predictions_that_failed_are_counted_and_allowed(
    harness: Harness,
) -> None:
    harness.scorer.renders = FormulaRenders(
        ground_truth=RenderCounts(failed=0, timed_out=0),
        predictions=RenderCounts(failed=2, timed_out=0),
    )
    harness.scorer.overall = 50.0

    made = harness.make(engine=MODAL_ENGINE)

    assert made.code == 0, made.said
    result = made.result()
    assert result.failures.formula_renders == harness.scorer.renders
    assert result.scores is not None
    assert result.scores.overall is not None
    assert result.scores.overall.value == 50.0


def test_nothing_is_parsed_if_the_scorer_cannot_run(harness: Harness) -> None:
    harness.scorer.failure = "no image here"

    made = harness.make()

    assert made.code == 1
    assert "no image here" in made.said
    assert harness.engine.asked == []  # type: ignore[attr-defined]


def test_a_run_from_a_dirty_tree_is_refused(harness: Harness) -> None:
    (harness.repository / "code.py").write_text("3\n")

    made = harness.make()

    assert made.code == 1
    assert "uncommitted changes" in made.said
    assert harness.engine.asked == []  # type: ignore[attr-defined]


@pytest.mark.parametrize("run_id", ["../elsewhere", "Run One", ""])
def test_a_run_id_a_result_file_could_not_hold_is_refused_at_once(
    harness: Harness, run_id: str
) -> None:
    made = harness.make(run_id=run_id or "_")

    assert made.code == 1
    assert "lower-case letters, digits and hyphens" in made.said
    assert harness.engine.asked == []  # type: ignore[attr-defined]


def test_a_run_without_an_id_is_given_one(harness: Harness) -> None:
    made = harness.make(run_id=None)

    assert made.code == 0, made.said
    (path,) = harness.tmp_path.glob("runs/*/results/omnidocbench/slm-ocr/*.json")
    assert ResultFile.model_validate_json(path.read_bytes()).run.id == (
        path.parents[3].name
    )


def test_an_invocation_that_never_ended_leaves_the_elapsed_time_unknown(
    harness: Harness,
) -> None:
    run = harness.make().run
    written = json.loads((run.path / "run.json").read_text("utf-8"))
    # As a client that was killed leaves its invocation.
    del written["invocations"][0]["parse_seconds"]
    (run.path / "run.json").write_text(json.dumps(written))

    made = harness.make()

    assert made.code == 0, made.said
    result = made.result()
    assert result.elapsed is None
    assert len(result.run.commands) == 2


def test_run_directories_are_outside_the_repository(harness: Harness) -> None:
    made = omnidocbench.run(
        omnidocbench.Arguments(
            engine=engine_file(harness.tmp_path, SIMULATOR_ENGINE),
            command="slm-ocr-bench omnidocbench",
            dataset=FIXTURE,
            runs=harness.repository / "runs",
        ),
        environ=variables(harness.url),
        repository=harness.repository,
        say=lambda line: None,
        scorer=lambda run: harness.scorer,
    )

    assert made == 1


@pytest.mark.parametrize(
    ("engine", "environ", "said"),
    [
        ({"kind": "simulator"}, {}, "does not describe an engine"),
        (SIMULATOR_ENGINE | {"served_name": "other"}, {}, "serves 'other'"),
        (SIMULATOR_ENGINE, {"SLM_OCR_PROFILE": ""}, "SLM_OCR_PROFILE"),
    ],
    ids=["an incomplete engine", "another served name", "a missing setting"],
)
def test_a_run_that_cannot_be_configured_is_refused(
    harness: Harness, engine: dict[str, Any], environ: dict[str, str], said: str
) -> None:
    made = harness.make(engine=engine, environ=variables(harness.url) | environ)

    assert made.code == 1
    assert said in made.said


def copy_of_fixture(tmp_path: Path) -> Path:
    return Path(shutil.copytree(FIXTURE, tmp_path / "dataset"))


def _without_description(dataset: Path) -> None:
    (dataset / "dataset.json").unlink()


def _without_ground_truth(dataset: Path) -> None:
    (dataset / "OmniDocBench.json").unlink()


def _without_an_image(dataset: Path) -> None:
    (dataset / "images" / page_names()[0]).unlink()


def _of_another_benchmark(dataset: Path) -> None:
    path = dataset / "dataset.json"
    path.write_text(path.read_text().replace("omnidocbench", "another"))


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (_without_description, "dataset.json"),
        (_without_ground_truth, "bench-fetch"),
        (_without_an_image, "is not there"),
        (_of_another_benchmark, "holds another"),
    ],
    ids=["undescribed", "no ground truth", "no image", "another benchmark"],
)
def test_a_dataset_that_is_not_whole_is_refused(
    harness: Harness, change: Callable[[Path], None], said: str
) -> None:
    dataset = copy_of_fixture(harness.tmp_path)
    change(dataset)

    made = harness.make(dataset=dataset)

    assert made.code == 1
    assert said in made.said


@pytest.mark.parametrize(
    ("image_path", "said"),
    [("one.tiff", "not a .jpg or .png"), (None, "twice")],
    ids=["another kind of image", "a page twice"],
)
def test_a_ground_truth_the_scorer_would_misread_is_refused(
    harness: Harness, image_path: str | None, said: str
) -> None:
    dataset = copy_of_fixture(harness.tmp_path)
    listed = json.loads((dataset / "OmniDocBench.json").read_text("utf-8"))
    listed[1]["page_info"]["image_path"] = (
        image_path or listed[0]["page_info"]["image_path"]
    )
    (dataset / "OmniDocBench.json").write_text(json.dumps(listed))
    if image_path:
        (dataset / "images" / image_path).write_bytes(b"II*\x00")

    made = harness.make(dataset=dataset)

    assert made.code == 1
    assert said in made.said


def test_a_stopped_run_writes_no_result_file(harness: Harness) -> None:
    made = harness.make(environ=variables("http://127.0.0.1:1"), wait_ready=0.2)

    assert made.code == 1
    assert "2 pages remain" in made.said
    assert "--run-id one" in made.said
    assert made.results == []


def pinned_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The fixture, as the pinned dataset in a home directory of the test's
    own."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    files = {
        path.relative_to(FIXTURE).as_posix(): path.read_bytes()
        for path in FIXTURE.rglob("*")
        if path.is_file()
    }
    manifest = manifest_of(files)
    manifests = tmp_path / "manifests"
    manifests.mkdir()
    (manifests / "omnidocbench.json").write_text(manifest.to_json())
    monkeypatch.setattr(datasets, "MANIFESTS", manifests)
    pin = datasets.PinnedDataset(manifest.repository, REVISION)
    monkeypatch.setitem(datasets.DATASETS, "omnidocbench", pin)
    directory = datasets.dataset_dir("omnidocbench")
    shutil.copytree(FIXTURE, directory)
    return directory


def test_the_pinned_dataset_is_named_by_its_revision_and_checked(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = pinned_fixture(harness.tmp_path, monkeypatch)

    made = harness.make(dataset=None)

    assert made.code == 0, made.said
    result = made.result()
    assert result.benchmark.version == "v1.6"
    assert result.benchmark.dataset.revision == REVISION

    image = directory / "images" / page_names()[0]
    image.write_bytes(image.read_bytes() + b"\x00")
    changed = harness.make(dataset=None, run_id="two")

    assert changed.code == 1
    assert "not the file of the pinned dataset" in changed.said


def large_png(directory: Path, name: str) -> Path:
    """A PNG page of more than 10 MiB, made so by a chunk decoders skip."""
    buffer = BytesIO()
    Image.new("RGB", (64, 64), "white").save(buffer, format="PNG")
    png = buffer.getvalue()
    head, end = png[:-12], png[-12:]  # The last 12 bytes are the IEND chunk.
    path = directory / name
    path.write_bytes(head + png_chunk(b"paDd", bytes(11 * 1024 * 1024)) + end)
    return path


def test_a_page_over_10_mib_is_parsed_and_listed_and_otherwise_refused(
    harness: Harness,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = copy_of_fixture(harness.tmp_path)
    large = large_png(dataset / "images", page_names()[0])

    made = harness.make(dataset=dataset)

    assert made.code == 0, made.said
    result = made.result()
    assert [page.outcome for page in result.pages] == ["succeeded", "succeeded"]
    assert [(p.name, p.bytes) for p in result.pages_over_10_mib] == [
        (large.name, large.stat().st_size)
    ]
    assert result.system.max_document_bytes == 33_554_432  # type: ignore[union-attr]

    with pytest.raises(DocumentTooLargeError):
        open_document(large.read_bytes(), DocumentConfig())
    for name, value in variables(harness.url).items():
        monkeypatch.setenv(name, value)
    assert slm_ocr_cli.main(["parse", str(large)]) == 1
    assert "document_too_large" in capsys.readouterr().err


def test_an_empty_ground_truth_selects_no_page(harness: Harness) -> None:
    dataset = copy_of_fixture(harness.tmp_path)
    (dataset / "OmniDocBench.json").write_text("[]")

    made = harness.make(dataset=dataset)

    assert made.code == 1
    assert "no page is selected" in made.said


@pytest.mark.parametrize(
    ("cdm", "said"),
    [(True, "docker pull"), (False, "uv is not on PATH")],
    ids=["CDM", "no CDM"],
)
def test_without_the_tools_of_its_scorer_a_run_says_so_before_it_starts(
    harness: Harness, cdm: bool, said: str
) -> None:
    told: list[str] = []

    code = omnidocbench.run(
        omnidocbench.Arguments(
            engine=engine_file(harness.tmp_path, SIMULATOR_ENGINE),
            command="slm-ocr-bench omnidocbench",
            dataset=FIXTURE,
            runs=harness.tmp_path / "runs",
            cdm=cdm,
        ),
        # Neither docker nor uv.
        environ=variables(harness.url, PATH=str(harness.tmp_path)),
        repository=harness.repository,
        say=told.append,
    )

    assert code == 1
    assert said in "\n".join(told)
    assert harness.engine.asked == []  # type: ignore[attr-defined]


def test_the_command_passes_its_arguments_to_the_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    given: list[omnidocbench.Arguments] = []

    def run(arguments: omnidocbench.Arguments, **kwargs: Any) -> int:
        given.append(arguments)
        kwargs["say"]("said")
        return 3

    monkeypatch.setattr(omnidocbench, "run", run)

    code = cli.main(
        [
            "omnidocbench",
            "--engine",
            "engine.json",
            "--page",
            "a b.png",
            "--limit",
            "2",
            "--documents-at-once",
            "4",
            "--wait-ready",
            "30",
            "--no-cdm",
            "--reparse",
        ]
    )

    assert code == 3
    (arguments,) = given
    assert arguments.command == (
        "slm-ocr-bench omnidocbench --engine engine.json --page 'a b.png' "
        "--limit 2 --documents-at-once 4 --wait-ready 30 --no-cdm --reparse"
    )
    assert (arguments.page_names, arguments.limit) == (("a b.png",), 2)
    assert (arguments.documents_at_once, arguments.wait_ready) == (4, 30.0)
    assert not arguments.cdm
    assert arguments.reparse
    assert "slm-ocr-bench omnidocbench: said" in capsys.readouterr().err


def test_the_score_command_passes_its_arguments_on(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    given: list[omnidocbench.ScoreArguments] = []

    def score(arguments: omnidocbench.ScoreArguments, **kwargs: Any) -> int:
        given.append(arguments)
        kwargs["say"]("said")
        return 3

    monkeypatch.setattr(omnidocbench, "score", score)

    code = cli.main(
        ["score", "--run-id", "one", "--dataset", "data", "--no-cdm", "--workers", "2"]
    )

    assert code == 3
    (arguments,) = given
    assert arguments == omnidocbench.ScoreArguments(
        run_id="one",
        command="slm-ocr-bench score --run-id one --dataset data --no-cdm --workers 2",
        dataset=Path("data"),
        cdm=False,
        workers=2,
    )
    assert "slm-ocr-bench score: said" in capsys.readouterr().err


@pytest.mark.parametrize(
    "arguments",
    [["--limit", "0"], ["--wait-ready", "0"], ["--system", "other"]],
)
def test_a_wrong_argument_of_the_command_is_refused(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["omnidocbench", "--engine", "engine.json", *arguments])

    assert stopped.value.code == 2
