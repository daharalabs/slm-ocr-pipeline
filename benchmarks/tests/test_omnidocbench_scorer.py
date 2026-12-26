"""The fixture through OmniDocBench's official scorer (C125): predictions written
from its own ground truth score at the top, and a run of the pipeline against
the simulator gives a valid result file with the scores its echo earns.

CDM, the formula metric, is not run here (C115): it needs the pinned image.
"""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator

from conftest import SCHEMA_PATH
from omnidocbench_support import FIXTURE, ground_truth, perfect_predictions
from simulator_support import MODEL, Simulator, running_simulator, send
from slm_ocr_bench import omnidocbench
from slm_ocr_bench.omnidocbench_scorer import COMMIT, Answer, EnvironmentScorer
from slm_ocr_bench.pages import RunDirectory
from slm_ocr_bench.results import ResultFile

REPOSITORY = Path(__file__).resolve().parents[2]

ENGINE = {
    "kind": "simulator",
    "engine": "llm-d-inference-sim",
    "version": "v1.1.0",
    "served_name": MODEL,
}

_SCHEMA: Validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text("utf-8")))


def test_the_ground_truths_own_predictions_score_at_the_top(
    tmp_path: Path, omnidocbench_environment: Path
) -> None:
    perfect_predictions(tmp_path / "predictions")
    scorer = EnvironmentScorer(REPOSITORY, os.environ)

    scorer.check()
    scored = scorer.score(
        FIXTURE / "OmniDocBench.json", tmp_path / "predictions", tmp_path / "work", 2
    )

    metrics = scored.answer.metrics
    assert metrics["text_edit_distance"] == 0
    assert metrics["table_teds"] == 100
    assert metrics["table_teds_s"] == 100
    assert scored.answer.overall is None
    for page in scored.answer.pages.values():
        assert page["text_edit_distance"] == 0
        assert page["table_teds"] == 100


def test_the_image_gets_the_pinned_scorer_which_counts_formulas_not_rendered(
    tmp_path: Path, omnidocbench_environment: Path
) -> None:
    # As the image gets it: the scorer's code and the driver staged into one
    # directory, and imported from there. TeX is replaced by a command that
    # fails, so no formula renders.
    perfect_predictions(tmp_path / "predictions")
    pdflatex = tmp_path / "pdflatex"
    pdflatex.write_text("#!/bin/sh\nexit 1\n")
    pdflatex.chmod(0o755)

    def driver(script: Path, *arguments: str) -> str:
        return subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [  # noqa: S607
                "uv",
                "run",
                "--project",
                str(omnidocbench_environment),
                "--locked",
                "python",
                str(script),
                *arguments,
            ],
            env={**os.environ, "CDM_PDFLATEX": str(pdflatex)},
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    code = tmp_path / "code"
    staged = tmp_path / "commit.txt"
    driver(
        omnidocbench_environment / "driver.py",
        "stage",
        str(code),
        "--output",
        str(staged),
    )
    driver(
        code / "driver.py",
        "score",
        "--scorer",
        str(code),
        "--ground-truth",
        str(FIXTURE / "OmniDocBench.json"),
        "--predictions",
        str(tmp_path / "predictions"),
        "--work",
        str(tmp_path / "work"),
        "--output",
        str(tmp_path / "answer.json"),
        "--cdm",
        "--workers",
        "2",
    )

    assert staged.read_text("utf-8").strip() == COMMIT
    answer = Answer.model_validate_json((tmp_path / "answer.json").read_bytes())
    assert answer.formula_renders is not None
    assert answer.formula_renders.ground_truth.failed == 3
    assert answer.formula_renders.ground_truth.timed_out == 0
    assert answer.formula_renders.predictions.failed == 3
    # The scorer still gives an overall score, which is why the counts matter.
    assert answer.metrics["formula_cdm"] == 0
    assert answer.overall is not None


def _repository(tmp_path: Path) -> Path:
    """A committed tree, as this checkout may hold uncommitted changes."""
    directory = tmp_path / "repository"
    directory.mkdir()
    (directory / "code.py").write_text("1\n")
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    for arguments in (["init"], ["add", "code.py"], ["commit", "-m", "one"]):
        subprocess.run(  # noqa: S603 - fixed arguments, no shell
            ["git", "-C", str(directory), *identity, *arguments],  # noqa: S607
            check=True,
            capture_output=True,
        )
    return directory


def _run(
    tmp_path: Path,
    url: str,
    *,
    environ: dict[str, str] | None = None,
    **arguments: Any,
) -> tuple[int, list[str]]:
    engine = tmp_path / "engine.json"
    engine.write_text(json.dumps(ENGINE))
    said: list[str] = []
    code = omnidocbench.run(
        omnidocbench.Arguments(
            engine=engine,
            command="slm-ocr-bench omnidocbench --no-cdm",
            run_id="fixture",
            runs=tmp_path / "runs",
            cdm=False,
            **arguments,
        ),
        environ={
            **os.environ,
            "SLM_OCR_ENGINE_URL": url,
            "SLM_OCR_MODEL": MODEL,
            "SLM_OCR_PROFILE": "glm-ocr",
            **(environ or {}),
        },
        repository=tmp_path / "repository",
        say=said.append,
        # The scorer's environment is this checkout's.
        scorer=lambda run: EnvironmentScorer(REPOSITORY, os.environ),
    )
    return code, said


def _result(tmp_path: Path) -> ResultFile:
    (path,) = tmp_path.glob("runs/fixture/results/omnidocbench/slm-ocr/*.json")
    text = path.read_text("utf-8")
    _SCHEMA.validate(json.loads(text))
    return ResultFile.model_validate_json(text)


def test_a_run_against_the_simulator_writes_a_valid_result_file(
    tmp_path: Path,
    simulator: Simulator,
    layout_weights: Path,
    omnidocbench_environment: Path,
) -> None:
    _repository(tmp_path)
    # The simulator echoes each crop, so the token limit is far above any echo.
    environ = {"SLM_OCR_MAX_TOKENS": "1000000"}

    code, said = _run(tmp_path, simulator.url, environ=environ, dataset=FIXTURE)

    assert code == 0, said
    result = _result(tmp_path)
    assert [(page.name, page.outcome) for page in result.pages] == [
        (entry["page_info"]["image_path"], "succeeded") for entry in ground_truth()
    ]
    assert result.system.kind == "pipeline"
    assert result.system.layout_model_revision is not None
    assert result.engine.kind == "simulator"
    assert result.scores is not None
    # What an echo earns: almost none of the text, and little of the tables.
    assert result.scores.metrics["text_edit_distance"].value > 0.9
    assert result.scores.metrics["table_teds"].value < 50
    assert result.scores.overall is None
    assert result.benchmark.scorer is not None
    assert result.benchmark.scorer.configuration["cdm"] is False
    assert result.failures.formula_renders is None

    code, said = _run(tmp_path, simulator.url, environ=environ, dataset=FIXTURE)

    assert code == 0, said
    assert any("0 of 0 pages recorded, 2 kept" in line for line in said)


def _many_pages(tmp_path: Path, count: int) -> Path:
    """The fixture, its first page ``count`` times over."""
    dataset = Path(shutil.copytree(FIXTURE, tmp_path / "dataset"))
    first = ground_truth()[0]
    image = first["page_info"]["image_path"]
    entries: list[dict[str, Any]] = []
    for number in range(count):
        name = f"copy-{number}.png"
        shutil.copyfile(FIXTURE / "images" / image, dataset / "images" / name)
        entries.append(
            {**first, "page_info": {**first["page_info"], "image_path": name}}
        )
    (dataset / "OmniDocBench.json").write_text(json.dumps(entries))
    return dataset


def test_a_run_whose_simulator_dies_leaves_no_failure_behind(
    tmp_path: Path, docker: None, omnidocbench_environment: Path
) -> None:
    _repository(tmp_path)
    dataset = _many_pages(tmp_path, 6)
    # A single stage, one request a page, so that each page takes a second.
    environ = {"SLM_OCR_SHAPE": "single-stage", "SLM_OCR_MAX_TOKENS": "1000000"}
    run = RunDirectory(tmp_path / "runs" / "fixture")

    with running_simulator() as simulator:

        def die_after_two_pages() -> None:
            while len(run.records()) < 2:
                time.sleep(0.05)
            simulator.kill()

        # Lost when the simulator dies, as it starts again from its config file.
        delayed = {"latencies": {"time-to-first-token": "1s"}}
        assert send(f"{simulator.url}/admin/config", delayed).status == 200
        killer = threading.Thread(target=die_after_two_pages, daemon=True)
        killer.start()
        code, said = _run(
            tmp_path,
            simulator.url,
            environ=environ,
            dataset=dataset,
            documents_at_once=2,
            gone_timeout=2,
        )
        killer.join(timeout=60)
        url = simulator.restart()

        recorded = run.records()
        remaining = 6 - len(recorded)
        assert code == 1, said
        assert 1 <= remaining <= 4
        assert all(record.outcome == "succeeded" for record in recorded)
        assert any(
            f"the engine stopped answering ready. {remaining} pages remain" in line
            for line in said
        ), said

        code, said = _run(
            tmp_path, url, environ=environ, dataset=dataset, documents_at_once=2
        )

    assert code == 0, said
    assert any(f"{remaining} of {remaining} pages recorded" in line for line in said)
    result = _result(tmp_path)
    assert [page.outcome for page in result.pages] == ["succeeded"] * 6
    assert result.failures.retried == {}
    assert result.failures.terminal == {}
