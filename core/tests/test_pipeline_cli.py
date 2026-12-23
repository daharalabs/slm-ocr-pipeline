"""The ``slm-ocr`` command."""

import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from slm_ocr.pipeline import cli, models


def _refuse(request: httpx.Request) -> httpx.Response:
    return httpx.Response(404)


def test_models_fetch_exits_1_and_says_why_when_a_download_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(
        ["models", "fetch", "--models-dir", str(tmp_path)],
        transport=httpx.MockTransport(_refuse),
    )

    out = capsys.readouterr()
    assert code == 1
    assert "404" in out.err
    assert out.out == ""


def test_models_fetch_exits_1_and_says_why_when_the_files_cannot_be_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    models_dir = tmp_path / "a-file"
    models_dir.write_text("not a directory")

    code = cli.main(
        ["models", "fetch", "--models-dir", str(models_dir)],
        transport=httpx.MockTransport(_refuse),
    )

    out = capsys.readouterr()
    assert code == 1
    [line] = out.err.splitlines()
    assert line.startswith("slm-ocr: ")
    assert str(models_dir) in line
    assert out.out == ""


def test_models_fetch_reads_the_directory_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SLM_OCR_MODELS_DIR", str(tmp_path))
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(404)

    cli.main(["models", "fetch"], transport=httpx.MockTransport(answer))

    assert asked
    assert models.layout_model_dir(tmp_path).is_dir()


@pytest.mark.parametrize(
    "arguments",
    [[], ["models"], ["models", "fetch", "--unknown"], ["unknown"]],
    ids=["no command", "no subcommand", "unknown option", "unknown command"],
)
def test_a_wrong_command_line_is_a_usage_error(
    arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(arguments)

    out = capsys.readouterr()
    assert exit_info.value.code == 2
    assert "usage: slm-ocr" in out.err
    assert out.out == ""


def test_the_console_script_is_installed() -> None:
    script = Path(sys.executable).with_name("slm-ocr")

    run = subprocess.run(  # noqa: S603 - the project's own script
        [str(script), "models", "fetch", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert run.returncode == 0, run.stderr
    assert "--models-dir" in run.stdout
