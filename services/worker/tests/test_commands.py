"""The two console scripts of the worker's package."""

import json
import logging
import os
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from slm_ocr_worker import cli, parse_job

PIPELINE = {
    "SLM_OCR_ENGINE_URL": "http://127.0.0.1:18000",
    "SLM_OCR_MODEL": "test/recogniser",
    "SLM_OCR_PROFILE": "glm-ocr",
}


@pytest.fixture
def variables(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """An environment holding the pipeline's settings and no other of the
    worker's or the pipeline's, with the root logger restored afterwards."""
    for name in list(os.environ):
        if name.startswith(("WORKER_", "SLM_OCR_")):
            monkeypatch.delenv(name)
    for name, value in PIPELINE.items():
        monkeypatch.setenv(name, value)
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield monkeypatch
    root.handlers[:] = handlers
    root.setLevel(level)


def run(
    script: str, environment: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - the project's own scripts
        [str(Path(sys.executable).with_name(script))],
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_worker_stops_on_a_bad_value_with_a_line_naming_it(
    variables: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    variables.setenv("WORKER_MAX_JOBS", "none")

    assert cli.main() == 2

    [line] = capsys.readouterr().out.splitlines()
    logged = json.loads(line)
    assert logged["level"] == "ERROR"
    assert logged["message"].startswith("WORKER_MAX_JOBS: ")


def test_the_worker_takes_no_job_yet_and_says_so(
    variables: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main() == 1

    [line] = capsys.readouterr().out.splitlines()
    assert "takes no job" in json.loads(line)["message"]


def test_the_parse_process_answers_nothing_yet_and_exits_1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert parse_job.main() == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "slm-ocr-parse-job" in captured.err


def test_the_worker_script_is_installed() -> None:
    ran = run("slm-ocr-worker", {"WORKER_HEARTBEAT": "soon"})

    assert ran.returncode == 2, ran.stderr
    assert json.loads(ran.stdout)["message"].startswith("WORKER_HEARTBEAT: ")


def test_the_parse_job_script_is_installed() -> None:
    ran = run("slm-ocr-parse-job", {})

    assert ran.returncode == 1
    assert ran.stdout == ""
