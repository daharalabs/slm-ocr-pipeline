"""The fixture through olmOCR-bench's official scorer (C116, C125): predictions
that hold what each test expects pass them all, and the driver's figures are the
ones the scorer's own command prints.

No test of the fixture is a math test, so only the tests here that add one need
the browser (``just bench-chromium``). Without it those tests are skipped, or
fail with ``SLM_OCR_REQUIRE_SCORERS=1``, as in CI.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from make_documents import two_sizes

from conftest import REQUIRE_SCORERS_VARIABLE, SCHEMA_PATH
from make_olmocrbench_fixture import COLUMNS, HEADER, RUNNING_HEAD, STEPS
from olmocrbench_support import CATEGORIES, FIXTURE, PDFS, PERFECT, bench_with
from runner_support import MODEL, SIMULATOR_ENGINE, committed_tree
from simulator_support import Simulator
from slm_ocr.pipeline.markdown import to_markdown
from slm_ocr.result import Element, ElementStatus, ElementType
from slm_ocr_bench import olmocrbench
from slm_ocr_bench.olmocrbench_scorer import COMMIT, Answer, EnvironmentScorer
from slm_ocr_bench.results import ResultFile
from slm_ocr_bench.scorer_environment import ScoringError

REPOSITORY = Path(__file__).resolve().parents[2]

_SCHEMA: Validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text("utf-8")))


def _scored(bench: Path, work: Path, seed: int = 0) -> Answer:
    scorer = EnvironmentScorer(REPOSITORY, os.environ)
    scorer.check(bench, work / "check")
    return scorer.score(bench, "slm-ocr", work / "score", seed=seed)


def _counts(answer: Answer) -> dict[str, tuple[int, int]]:
    return {
        name: (category.passed, category.tests)
        for name, category in answer.categories.items()
    }


def test_predictions_that_hold_each_tests_text_pass_every_test(
    tmp_path: Path, olmocrbench_environment: Path
) -> None:
    answer = _scored(bench_with(tmp_path / "bench", PERFECT), tmp_path)

    assert _counts(answer) == {
        "baseline": (3, 3),
        "headers_footers": (3, 3),
        "multi_column": (4, 4),
        "table_tests": (2, 2),
    }
    assert answer.overall == 1
    assert (answer.interval.low, answer.interval.high) == (1, 1)
    assert answer.commit == COMMIT
    assert all(test.passed for test in answer.tests)
    assert len(answer.tests) == 12


def test_an_empty_prediction_fails_the_baseline_test(
    tmp_path: Path, olmocrbench_environment: Path
) -> None:
    answer = _scored(bench_with(tmp_path / "bench", dict.fromkeys(PDFS, "")), tmp_path)

    assert _counts(answer)["baseline"] == (0, 3)
    # What a page lacks, an empty one lacks too.
    assert _counts(answer)["headers_footers"] == (3, 3)
    assert _counts(answer)["multi_column"] == (0, 4)


def _mixed() -> dict[str, str]:
    """Predictions that pass some tests of each category, not all."""
    return PERFECT | {
        COLUMNS: PERFECT[COLUMNS].replace("## 2. Reading them", ""),
        STEPS: "No table here.\n",
        RUNNING_HEAD: f"{HEADER}\n\n{PERFECT[RUNNING_HEAD]}",
    }


def _printed_by_the_scorer(bench: Path, home: Path, environment: Path) -> str:
    """What the scorer's own command prints for ``bench``."""
    home.mkdir()
    done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
        [  # noqa: S607
            "uv",
            "run",
            "--project",
            str(environment),
            "--locked",
            "python",
            "-m",
            "olmocr.bench.benchmark",
            "--dir",
            str(bench),
        ],
        env={**os.environ, "HOME": str(home), "UV_CACHE_DIR": _uv_cache()},
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout


def _uv_cache() -> str:
    done = subprocess.run(
        ["uv", "cache", "dir"],  # noqa: S607 - fixed arguments, no shell
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def test_the_drivers_figures_are_those_the_scorers_command_prints(
    tmp_path: Path, olmocrbench_environment: Path
) -> None:
    bench = bench_with(tmp_path / "bench", _mixed())

    answer = _scored(bench, tmp_path)
    printed = _printed_by_the_scorer(bench, tmp_path / "home", olmocrbench_environment)

    summary = printed[printed.index("Final Summary") :]
    [overall] = re.findall(r"slm-ocr +: Average Score: ([0-9.]+)%", summary)
    by_category = {
        name: (int(passed), int(tests))
        for name, passed, tests in re.findall(
            r"^ +(\S+) +: [0-9.]+% \((\d+)/(\d+) tests\)", summary, re.MULTILINE
        )
    }
    by_type = {
        name: (share, int(tests))
        for name, share, tests in re.findall(
            r"^ +(\w+) *: ([0-9.]+)% average pass rate over (\d+) tests",
            summary,
            re.MULTILINE,
        )
    }
    assert by_category == {
        f"{name}.jsonl" if name in CATEGORIES else name: counts
        for name, counts in _counts(answer).items()
    }
    assert f"{answer.overall * 100:0.1f}" == overall
    assert by_type == {
        name: (f"{kind.pass_rate * 100:0.1f}", kind.tests)
        for name, kind in answer.types.items()
    }
    # The categories differ in size, so the mean over them is not the share of
    # all the tests that pass.
    passed = sum(passed for passed, _ in _counts(answer).values())
    assert passed / len(answer.tests) != answer.overall
    assert 0 < answer.overall < 1


def test_the_same_seed_gives_the_same_interval_twice(
    tmp_path: Path, olmocrbench_environment: Path
) -> None:
    bench = bench_with(tmp_path / "bench", _mixed())

    first = _scored(bench, tmp_path / "first", seed=7)
    again = _scored(bench, tmp_path / "again", seed=7)

    assert first.interval == again.interval
    assert first.interval.low < first.overall < first.interval.high
    assert first.configuration["seed"] == 7


def _run(tmp_path: Path, url: str, **environ: str) -> tuple[int, list[str]]:
    said: list[str] = []
    repository = tmp_path / "repository"
    if not repository.is_dir():
        committed_tree(repository)
    engine = tmp_path / "engine.json"
    engine.write_text(json.dumps(SIMULATOR_ENGINE))
    code = olmocrbench.run(
        olmocrbench.Arguments(
            engine=engine,
            command="slm-ocr-bench olmocrbench",
            dataset=FIXTURE,
            run_id="fixture",
            runs=tmp_path / "runs",
        ),
        environ={
            "SLM_OCR_ENGINE_URL": url,
            "SLM_OCR_MODEL": MODEL,
            "SLM_OCR_PROFILE": "glm-ocr",
            "PATH": os.environ["PATH"],
        }
        | environ,
        repository=repository,
        say=said.append,
        # The scorer's environment is this checkout's.
        scorer=lambda run: EnvironmentScorer(REPOSITORY, os.environ),
    )
    return code, said


def test_a_run_against_the_simulator_writes_a_valid_result_file_and_resumes(
    tmp_path: Path,
    simulator: Simulator,
    layout_weights: Path,
    olmocrbench_environment: Path,
) -> None:
    # The simulator echoes each crop, so the token limit is far above any echo.
    environ = {"SLM_OCR_MAX_TOKENS": "1000000"}

    code, said = _run(tmp_path, simulator.url, **environ)

    assert code == 0, said
    (path,) = tmp_path.glob("runs/fixture/results/olmocr-bench/slm-ocr/*.json")
    text = path.read_text("utf-8")
    _SCHEMA.validate(json.loads(text))
    result = ResultFile.model_validate_json(text)
    assert [(page.name, page.outcome) for page in result.pages] == [
        (pdf, "succeeded") for pdf in sorted(PDFS)
    ]
    assert result.system.kind == "pipeline"
    assert result.system.layout_model_revision is not None
    assert result.benchmark.scorer is not None
    assert result.benchmark.scorer.configuration["seed"] == 0
    assert "chromium-headless-shell" in result.benchmark.scorer.pins
    assert result.scores is not None
    assert result.scores.overall is not None
    assert result.scores.overall.interval is not None
    assert set(result.scores.categories) == {"baseline", *CATEGORIES}
    # An echo of a crop holds none of the page's text.
    assert result.scores.categories["multi_column"].value == 0

    code, said = _run(tmp_path, simulator.url, **environ)

    assert code == 0, said
    assert any("0 of 0 pages recorded, 3 kept" in line for line in said)


def _with_math(directory: Path, text: str, math: dict[str, str]) -> Path:
    """The fixture with a math test for each entry of ``math``, and ``text`` added
    to the prediction they read."""
    predictions = PERFECT | {COLUMNS: f"{PERFECT[COLUMNS]}\n{text}\n"}
    bench = bench_with(directory, predictions)
    lines = "".join(
        json.dumps({"pdf": COLUMNS, "page": 1, "id": name, "type": "math", "math": of})
        + "\n"
        for name, of in math.items()
    )
    (bench / "math.jsonl").write_text(lines, encoding="utf-8")
    return bench


def _scored_in_the_browser(bench: Path, work: Path) -> Answer:
    """``bench``, which holds math tests, checked and scored; the test is skipped
    without their browser, unless the scorers are required."""
    try:
        return _scored(bench, work)
    except ScoringError:
        log = (work / "check" / "scorer.log").read_text("utf-8")
        if "Executable doesn't exist" not in log:
            raise
        if os.environ.get(REQUIRE_SCORERS_VARIABLE) == "1":
            raise
        pytest.skip("the math tests' browser is not installed: just bench-chromium")


def test_a_math_test_is_checked_and_scored(
    tmp_path: Path, olmocrbench_environment: Path
) -> None:
    # Through the real scorer, which prints as its process exits once it has
    # started its browser.
    bench = _with_math(tmp_path / "bench", "$x$", {"math": "x"})

    answer = _scored_in_the_browser(bench, tmp_path)

    assert _counts(answer)["math"] == (1, 1)


def test_math_tests_pass_on_the_pipelines_spaced_inline_spans(
    tmp_path: Path, olmocrbench_environment: Path
) -> None:
    paragraph = Element(
        id="p1-1",
        type=ElementType.PARAGRAPH,
        page=1,
        bounding_box=(0, 0, 1, 1),
        reading_order=0,
        status=ElementStatus.SUCCEEDED,
        text="Here $ a < b $ and $ f(x) = [x] $ hold.",
    )
    # Each test's math is written without the spaces of the span, so it is the
    # two renderings that the scorer compares, not the two strings.
    bench = _with_math(
        tmp_path / "bench",
        to_markdown([paragraph]),
        {"less-than": "a<b", "bracket": "f(x)=[x]"},
    )

    answer = _scored_in_the_browser(bench, tmp_path)

    judged = {test.id: test.passed for test in answer.tests if test.type == "math"}
    assert judged == {"less-than": True, "bracket": True}


def test_math_tests_without_their_browser_are_refused_before_anything_is_scored(
    tmp_path: Path, olmocrbench_environment: Path
) -> None:
    bench = bench_with(tmp_path / "bench", PERFECT)
    math = {"pdf": COLUMNS, "page": 1, "id": "math", "type": "math", "math": "x"}
    (bench / "math.jsonl").write_text(json.dumps(math) + "\n", encoding="utf-8")
    nowhere = os.environ | {"PLAYWRIGHT_BROWSERS_PATH": str(tmp_path / "none")}

    with pytest.raises(ScoringError, match="just bench-chromium"):
        EnvironmentScorer(REPOSITORY, nowhere).check(bench, tmp_path / "check")

    assert "Executable doesn't exist" in (tmp_path / "check" / "scorer.log").read_text()


def test_a_pdf_of_two_pages_is_refused_before_anything_is_scored(
    tmp_path: Path, olmocrbench_environment: Path
) -> None:
    bench = bench_with(tmp_path / "bench", PERFECT)
    (bench / "pdfs" / COLUMNS).write_bytes(two_sizes())

    with pytest.raises(ScoringError, match="cannot score"):
        EnvironmentScorer(REPOSITORY, os.environ).check(bench, tmp_path / "check")

    assert "has 2 pages" in (tmp_path / "check" / "scorer.log").read_text()
