"""The two console scripts of the worker's package."""

import json
import logging
import os
import socket
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from loop_support import ScriptedParser
from slm_ocr_worker import cli
from worker_support import STREAM, Server, status, submit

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


def lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, str]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


@pytest.mark.skipif(sys.platform == "win32", reason="the worker runs on POSIX")
def test_the_worker_takes_no_job_when_its_parse_process_does_not_pass_the_check(
    variables: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    valkey: Server,
    valkey_url: str,
    tmp_path: Path,
) -> None:
    variables.setenv("WORKER_REDIS_URL", valkey_url)
    variables.setenv("WORKER_LISTEN_ADDR", "127.0.0.1:0")
    variables.setenv(
        "WORKER_PARSER", parser_saying(tmp_path, '{"outcome": "memory_limit"}')
    )
    submit(valkey)

    assert cli.main() == 1

    [fault] = [line for line in lines(capsys) if line["level"] == "ERROR"]
    assert fault["message"].startswith("WORKER_JOB_MEMORY: ")
    assert "WORKER_PARSER" in fault["message"]
    # The group a job is taken through was never made.
    assert valkey.xinfo_groups(STREAM) == []


def test_the_worker_stops_on_an_address_it_cannot_listen_on(
    variables: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    valkey: Server,
    valkey_url: str,
) -> None:
    variables.setenv("WORKER_REDIS_URL", valkey_url)
    submit(valkey)

    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        variables.setenv("WORKER_LISTEN_ADDR", f"127.0.0.1:{port}")

        assert cli.main(ScriptedParser()) == 1

    [fault] = [line for line in lines(capsys) if line["level"] == "ERROR"]
    assert fault["message"].startswith(
        f"WORKER_LISTEN_ADDR: cannot listen on 127.0.0.1:{port}: "
    )
    assert status(valkey) == "queued"


def test_the_worker_stops_on_an_address_that_is_no_host_name(
    variables: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    valkey_url: str,
) -> None:
    variables.setenv("WORKER_REDIS_URL", valkey_url)
    variables.setenv("WORKER_LISTEN_ADDR", "a..b:8081")

    assert cli.main(ScriptedParser()) == 1

    [fault] = [line for line in lines(capsys) if line["level"] == "ERROR"]
    assert fault["message"].startswith(
        "WORKER_LISTEN_ADDR: cannot listen on a..b:8081: "
    )


def parser_saying(tmp_path: Path, answer: str) -> str:
    """A stand-in parse process that answers ``answer``."""
    path = tmp_path / "parser"
    path.write_text(f"#!{sys.executable}\nprint({answer!r})\n")
    path.chmod(0o755)
    return str(path)


def test_the_worker_script_is_installed() -> None:
    ran = run("slm-ocr-worker", {"WORKER_HEARTBEAT": "soon"})

    assert ran.returncode == 2, ran.stderr
    assert json.loads(ran.stdout)["message"].startswith("WORKER_HEARTBEAT: ")


def test_the_parse_job_script_is_installed() -> None:
    ran = run("slm-ocr-parse-job", {"SLM_OCR_ENGINE_URL": "not a URL"})

    assert ran.returncode == 1
    assert ran.stdout == ""
    assert "SettingsError" in ran.stderr
    assert "not a URL" not in ran.stderr
