"""``slm-ocr parse``, run in this process against a stand-in **engine**.

``test_parse_simulator.py`` runs the command as a process of its own, against
the **simulator**.
"""

import base64
import json
import os
import subprocess
import sys
import threading
import time
import tracemalloc
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from engine_server_support import (
    MODAL_HEADERS_VARIABLE,
    Answer,
    Asked,
    EngineServer,
    closed_port_url,
    engine_server,
    modal_engine_server,
    reads,
)
from pipeline_support import small_pdf
from slm_ocr.pipeline import cli, models
from slm_ocr.result import ElementStatus, Result

MODEL = "test/recogniser"

CONTRACT_DOCUMENTS = (
    Path(__file__).resolve().parents[2] / "contracts/examples/documents"
)

MARKER = "zebra-7f3a9c-marker"

DOCUMENT = small_pdf(["page one"])
# In a single-stage parse, each page is an element.
TWO_PAGES = small_pdf([f"{MARKER} one", f"{MARKER} two"])


@pytest.fixture
def document(tmp_path: Path) -> Path:
    path = tmp_path / "document.pdf"
    path.write_bytes(DOCUMENT)
    return path


@pytest.fixture(autouse=True)
def no_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """No variable of the machine that runs the tests configures the command."""
    for name in cli.VARIABLES:
        if name != "SLM_OCR_MODELS_DIR":  # It says where the weights are.
            monkeypatch.delenv(name, raising=False)


def read(number: int, asked: Asked) -> Answer:
    return reads("what was read")


def single_stage(base_url: str) -> list[str]:
    """The options of a parse that needs no layout model."""
    return [
        "--engine-url",
        base_url,
        "--model",
        MODEL,
        "--profile",
        "glm-ocr",
        "--shape",
        "single-stage",
    ]


@dataclass(frozen=True)
class Ran:
    code: int
    out: str
    err: str


def run(capsys: pytest.CaptureFixture[str], arguments: Sequence[str]) -> Ran:
    """``slm-ocr parse`` with ``arguments``, a usage error included."""
    try:
        code = cli.main(["parse", *arguments])
    except SystemExit as stopped:
        code = stopped.code
    assert isinstance(code, int)
    captured = capsys.readouterr()
    return Ran(code, captured.out, captured.err)


@pytest.fixture
def two_pages(tmp_path: Path) -> Path:
    path = tmp_path / "two-pages.pdf"
    path.write_bytes(TWO_PAGES)
    return path


def test_a_parse_writes_the_result_to_standard_output_and_exits_0(
    document: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with engine_server(read) as engine:
        ran = run(capsys, [*single_stage(engine.base_url), str(document)])

    assert (ran.code, ran.err) == (0, "")
    result = Result.model_validate_json(ran.out)
    assert [element.text for element in result.elements] == ["what was read"]
    assert ran.out == result.model_dump_json(indent=2) + "\n"


def second_request_refused(number: int, asked: Asked) -> Answer:
    return (400, {}, MARKER) if number == 1 else reads(MARKER)


def refused(number: int, asked: Asked) -> Answer:
    return (400, {}, MARKER)


def test_a_partial_result_is_written_and_exits_3(
    two_pages: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with engine_server(second_request_refused) as engine:
        ran = run(capsys, [*single_stage(engine.base_url), str(two_pages)])

    assert ran.code == 3
    assert ran.err == ""
    result = Result.model_validate_json(ran.out)
    assert sorted(element.status for element in result.elements) == [
        ElementStatus.FAILED,
        ElementStatus.SUCCEEDED,
    ]


def test_a_failed_parse_exits_1_with_its_code_and_no_result(
    two_pages: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output, markdown = tmp_path / "result.json", tmp_path / "result.md"
    with engine_server(refused) as engine:
        ran = run(
            capsys,
            [
                *single_stage(engine.base_url),
                "--output",
                str(output),
                "--markdown",
                str(markdown),
                str(two_pages),
            ],
        )

    assert (ran.code, ran.out) == (1, "")
    assert ran.err.startswith("slm-ocr: processing_failed: ")
    assert not output.exists()
    assert not markdown.exists()


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        (
            "large.pdf",
            b"%PDF-" + bytes(10 * 1024 * 1024 - 4),  # One byte over.
            "document_too_large",
        ),
        (
            "text-named.pdf",
            (CONTRACT_DOCUMENTS / "text-named.pdf").read_bytes(),
            "unsupported_document_type",
        ),
        (
            "encrypted.pdf",  # It needs a user password.
            (CONTRACT_DOCUMENTS / "encrypted.pdf").read_bytes(),
            "unreadable_document",
        ),
    ],
    ids=["over 10 MiB", "a text file named .pdf", "a user-password PDF"],
)
def test_a_refused_document_exits_1_with_the_contracts_code(
    name: str,
    data: bytes,
    code: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / name
    path.write_bytes(data)

    with engine_server(read) as engine:
        ran = run(capsys, [*single_stage(engine.base_url), str(path)])

    assert (ran.code, ran.out) == (1, "")
    assert ran.err.startswith(f"slm-ocr: {code}: ")
    assert engine.asked == []


def test_a_file_over_the_limit_is_refused_without_being_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "large.pdf"
    with path.open("wb") as file:
        file.truncate(64 * 1024 * 1024)

    tracemalloc.start()
    try:
        ran = run(capsys, [*single_stage("http://engine:8000"), "--report", str(path)])
        _, most_held = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert (ran.code, ran.out) == (1, "")
    report, error = ran.err.splitlines()
    assert json.loads(report)["recognition_requests"] == 0
    assert error == (
        "slm-ocr: document_too_large: "
        "the document is 67108864 bytes, more than 10485760"
    )
    assert most_held < 32 * 1024 * 1024


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="there are no named pipes")
def test_a_document_is_read_from_a_pipe(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pipe = tmp_path / "document.pdf"
    os.mkfifo(pipe)
    writer = threading.Thread(target=pipe.write_bytes, args=(DOCUMENT,), daemon=True)
    writer.start()

    with engine_server(read) as engine:
        ran = run(capsys, [*single_stage(engine.base_url), str(pipe)])
    writer.join(timeout=10)

    assert ran.code == 0, ran.err
    Result.model_validate_json(ran.out)


def test_a_file_that_cannot_be_read_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "absent.pdf"

    with engine_server(read) as engine:
        ran = run(capsys, [*single_stage(engine.base_url), str(path)])

    assert (ran.code, ran.out) == (1, "")
    assert (
        ran.err == "slm-ocr: the document cannot be read: No such file or directory\n"
    )
    assert str(path) not in ran.err  # A mistyped header could make it a secret.


def test_the_result_goes_to_the_output_file_and_the_markdown_to_its_own(
    document: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output, markdown = tmp_path / "result.json", tmp_path / "result.md"

    def reads_more_than_ascii(number: int, asked: Asked) -> Answer:
        return reads("Gr\u00f6\u00dfe, 25 \u00b0C\n# not a heading")

    with engine_server(reads_more_than_ascii) as engine:
        ran = run(
            capsys,
            [
                *single_stage(engine.base_url),
                "--output",
                str(output),
                "--markdown",
                str(markdown),
                str(document),
            ],
        )

    assert (ran.code, ran.out, ran.err) == (0, "", "")
    result = Result.model_validate_json(output.read_bytes())
    assert markdown.read_bytes() == result.markdown.encode()
    assert "Gr\u00f6\u00dfe" in result.markdown


@pytest.mark.parametrize("option", ["--output", "--markdown"])
def test_a_file_that_cannot_be_written_exits_1(
    option: str,
    document: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "no-such-directory" / "file"

    with engine_server(read) as engine:
        ran = run(
            capsys, [*single_stage(engine.base_url), option, str(path), str(document)]
        )

    assert (ran.code, ran.out) == (1, "")
    assert str(path) in ran.err


@pytest.mark.parametrize(
    ("answer", "exit_code"),
    [(read, 0), (second_request_refused, 3), (refused, 1)],
    ids=["succeeded", "partial", "failed"],
)
def test_the_report_is_one_line_of_json_on_standard_error(
    answer: Callable[[int, Asked], Answer],
    exit_code: int,
    two_pages: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(1)

    with engine_server(answer) as engine:
        ran = run(
            capsys,
            [
                *single_stage(engine.base_url),
                "--report",
                "--engine-header",
                "Authorization: Bearer secret-token",
                str(two_pages),
            ],
        )

    assert ran.code == exit_code
    report_line, *rest = ran.err.splitlines()
    report = json.loads(report_line)
    assert report["profile"] == "glm-ocr"
    assert report["layout_model_revision"] is None  # Single-stage: it did not run.
    assert report["seconds"]["recognise"] > 0
    assert len(rest) == (1 if exit_code == 1 else 0)
    # No document text, and no secret, in what is written about the parse.
    assert MARKER not in ran.err
    assert "secret-token" not in ran.err
    for record in caplog.records:
        assert MARKER not in record.getMessage()
        assert "secret-token" not in record.getMessage()
    assert engine.completions[0].headers["authorization"] == "Bearer secret-token"


# Runs the command in a process of its own, in which ``{does}`` is run as ONNX
# Runtime is imported.
AS_ONNXRUNTIME_IS_IMPORTED = """
import importlib.abc, os, sys

class Hook(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name == "onnxruntime":
            {does}
        return None

sys.meta_path.insert(0, Hook())
from slm_ocr.pipeline import cli

sys.exit(cli.main(sys.argv[1:]))
"""


def parse_in_a_process(
    does: str, arguments: Sequence[str]
) -> subprocess.CompletedProcess[str]:
    code = AS_ONNXRUNTIME_IS_IMPORTED.format(does=does)
    return subprocess.run(  # noqa: S603 - this interpreter, on the code above
        [sys.executable, "-c", code, "parse", *arguments],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_what_onnxruntime_writes_as_it_is_imported_is_not_the_commands_output(
    document: Path,
) -> None:
    # As its native logger does where it cannot make out a device of the machine.
    warns = 'os.write(2, b"[W:onnxruntime:Default] a native warning\\n")'

    with engine_server(read) as engine:
        ran = parse_in_a_process(
            warns, [*single_stage(engine.base_url), "--report", str(document)]
        )

    assert ran.returncode == 0, ran.stderr
    [line] = ran.stderr.splitlines()
    assert json.loads(line)["profile"] == "glm-ocr"
    Result.model_validate_json(ran.stdout)


def test_an_onnxruntime_that_cannot_be_imported_says_why(document: Path) -> None:
    fails = 'raise ImportError("no ONNX Runtime here")'

    ran = parse_in_a_process(
        fails, [*single_stage("http://engine:8000"), str(document)]
    )

    assert (ran.returncode, ran.stdout) == (1, "")
    assert "ImportError: no ONNX Runtime here" in ran.stderr


# The console script, beside the interpreter that runs the tests.
SLM_OCR = Path(sys.executable).with_name("slm-ocr")


def parse_without_standard_error(
    arguments: Sequence[str],
) -> subprocess.CompletedProcess[str]:
    """``slm-ocr parse`` as a shell runs it with ``2>&-``."""
    shell = ["/bin/sh", "-c", 'exec "$@" 2>&-', "sh"]
    return subprocess.run(  # noqa: S603 - the project's own script
        [*shell, str(SLM_OCR), "parse", *arguments],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.mark.skipif(os.name != "posix", reason="it closes a descriptor with sh")
def test_without_standard_error_the_result_is_still_written_and_alone(
    document: Path, tmp_path: Path
) -> None:
    output = tmp_path / "result.json"

    with engine_server(read) as engine:
        options = [*single_stage(engine.base_url), "--report"]
        printed = parse_without_standard_error([*options, str(document)])
        saved = parse_without_standard_error(
            [*options, "--output", str(output), str(document)]
        )

    assert (printed.returncode, saved.returncode, saved.stdout) == (0, 0, "")
    Result.model_validate_json(printed.stdout)  # No report ahead of it.
    Result.model_validate_json(output.read_bytes())


@pytest.mark.skipif(os.name != "posix", reason="it closes a descriptor with sh")
@pytest.mark.parametrize(
    ("arguments", "exit_code"),
    [
        (["--report", "{text}"], 1),
        (["{absent}"], 1),
        (["--concurrency", "0", "{document}"], 2),
        (["--unknown", "{document}"], 2),
    ],
    ids=["a failed parse", "no such file", "a wrong value", "an unknown flag"],
)
def test_without_standard_error_nothing_meant_for_it_is_on_standard_output(
    arguments: list[str], exit_code: int, document: Path, tmp_path: Path
) -> None:
    places = {
        "document": document,
        "text": CONTRACT_DOCUMENTS / "text-named.pdf",
        "absent": tmp_path / "absent.pdf",
    }
    given = [argument.format(**places) for argument in arguments]

    ran = parse_without_standard_error([*single_stage("http://engine:8000"), *given])

    assert (ran.returncode, ran.stdout) == (exit_code, "")


@contextmanager
def no_standard_error(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """This process as one started with ``2>&-``, for the coverage that a
    process of its own does not give."""
    kept = os.dup(2)
    os.close(2)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stderr", None)
            yield
    finally:
        os.dup2(kept, 2)
        os.close(kept)


@pytest.mark.parametrize(
    ("arguments", "exit_code"),
    [(["--report"], 1), (["--concurrency", "0"], 2)],
    ids=["a failed parse", "a wrong value"],
)
def test_nothing_is_said_where_there_is_no_standard_error(
    arguments: list[str],
    exit_code: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    refused_document = str(CONTRACT_DOCUMENTS / "text-named.pdf")

    with no_standard_error(monkeypatch):
        ran = run(
            capsys,
            [*single_stage("http://engine:8000"), *arguments, refused_document],
        )

    assert (ran.code, ran.out) == (exit_code, "")


def test_headers_of_the_variable_are_one_a_line(
    document: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(
        "SLM_OCR_ENGINE_HEADERS", "Modal-Key: one\nModal-Secret:two: three\n\n"
    )

    with engine_server(read) as engine:
        ran = run(capsys, [*single_stage(engine.base_url), str(document)])

    assert ran.code == 0
    [asked] = engine.completions
    assert asked.headers["modal-key"] == "one"
    assert asked.headers["modal-secret"] == "two: three"


def test_waiting_for_an_engine_that_refuses_the_question_exits_1(
    document: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with engine_server(read, health=404) as engine:
        ran = run(
            capsys,
            [*single_stage(engine.base_url), "--wait-ready", "5", str(document)],
        )

    assert (ran.code, ran.out) == (1, "")
    assert ran.err == (
        "slm-ocr: the engine was not ready: "
        "the engine rejected the request with status 404\n"
    )
    assert engine.completions == []


def test_a_two_stage_parse_without_the_weights_says_how_to_fetch_them(
    document: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with engine_server(read) as engine:
        ran = run(
            capsys,
            [
                "--engine-url",
                engine.base_url,
                "--model",
                MODEL,
                "--profile",
                "glm-ocr",
                "--models-dir",
                str(tmp_path),
                str(document),
            ],
        )

    assert (ran.code, ran.out) == (1, "")
    assert models.FETCH_COMMAND in ran.err
    assert engine.asked == []


# The options of a parse that goes through, by flag.
def options(base_url: str) -> dict[str, str]:
    return {
        "--engine-url": base_url,
        "--model": MODEL,
        "--profile": "glm-ocr",
        "--shape": "single-stage",
    }


def arguments_of(flags: Mapping[str, str]) -> list[str]:
    return [part for flag, value in flags.items() for part in (flag, value)]


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        ([], "the following arguments are required: file"),
        (["--unknown", "{file}"], "unrecognized arguments: --unknown"),
        (["--concur", "2", "{file}"], "unrecognized arguments: --concur"),
        (["--concurrency", "0", "{file}"], "--concurrency: Input should be greater"),
        (["--concurrency", "two", "{file}"], "--concurrency: not a whole number"),
        (["--dpi", "high", "{file}"], "--dpi: not a number"),
        (["--dpi", "nan", "{file}"], "--dpi: "),
        (["--max-long-side", "0", "{file}"], "--max-long-side: Input should be"),
        (["--max-pages", "0", "{file}"], "--max-pages: Input should be greater"),
        (["--max-tokens", "0", "{file}"], "--max-tokens: Input should be greater"),
        (["--wait-ready", "0", "{file}"], "--wait-ready: not a number of seconds"),
        (["--wait-ready", "inf", "{file}"], "--wait-ready: not a number of seconds"),
        (["--read-timeout", "0", "{file}"], "--read-timeout: not a number of seconds"),
        (["--read-timeout=-1", "{file}"], "--read-timeout: not a number of seconds"),
        (["--overall-timeout", "0", "{file}"], "--overall-timeout: not a number of"),
        (["--overall-timeout=-1", "{file}"], "--overall-timeout: not a number of"),
        (["--shape", "three-stage", "{file}"], "--shape: Input should be"),
        (["--profile", "none", "{file}"], "--profile: no recogniser profile"),
        (["--engine-url", "engine:8000", "{file}"], "--engine-url: not an http"),
        (["--engine-url", "http://", "{file}"], "--engine-url: not an http"),
        (["--engine-url", "http://h:port", "{file}"], "--engine-url: not an http"),
        (["--engine-url", "http://h:99999", "{file}"], "--engine-url: its port is not"),
        (["--engine-url", "http://h:65536", "{file}"], "--engine-url: its port is not"),
        (["--engine-url", "http://h:0", "{file}"], "--engine-url: its port is not"),
        (["--engine-url", "http://h:-1", "{file}"], "--engine-url: its port is not"),
        (["--model", "", "{file}"], "--model: "),
        (["--engine-header", "secret-token", "{file}"], "given as 'Name: value'"),
        (["--engine-header", "a b: secret-token", "{file}"], "given as"),
        (["--engine-header", "Key: secret-token\x07", "{file}"], "'Key' is not legal"),
        (
            ["--engine-header", "Key: a", "--engine-header", "key: b", "{file}"],
            "the header 'key' is given twice",
        ),
        (["--models-dir", "somewhere", "{file}"], "would do nothing: --models-dir\n"),
        # What is not recognised is named only if it is a flag, and by no more
        # than that, as the rest can be a header's secret.
        (
            ["{file}", "--engine-headers", "Authorization: Bearer secret-token"],
            "unrecognized arguments: --engine-headers\n",
        ),
        (  # The quotes forgotten.
            ["{file}", "--engine-header", "Authorization:", "Bearer", "secret-token"],
            "unrecognized arguments: (not shown)\n",
        ),
        (
            ["{file}", "--header=Authorization: Bearer secret-token"],
            "unrecognized arguments: --header\n",
        ),
        (
            ["{file}", "--engine-head", "Authorization: Bearer secret-token"],
            "unrecognized arguments: --engine-head\n",
        ),
        (  # The quotes around the flag too.
            ["{file}", "--engine-header Authorization: Bearer secret-token"],
            "unrecognized arguments: --engine-header\n",
        ),
        (["--report=secret-token", "{file}"], "--report: ignored explicit argument\n"),
    ],
)
def test_a_wrong_command_line_exits_2_with_the_usage(
    arguments: list[str],
    said: str,
    document: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    given = [argument.format(file=document) for argument in arguments]

    ran = run(capsys, [*arguments_of(options("http://engine:8000")), *given])

    assert (ran.code, ran.out) == (2, "")
    assert ran.err.startswith("usage: slm-ocr")
    assert said in ran.err
    assert "secret-token" not in ran.err


@pytest.mark.parametrize(
    "arguments",
    [
        ["--engine-header", "X-Key: secret-token", "parse"],
        ["--engine-header=X-Key: secret-token", "parse"],
        ["--engine-header", "Authorization:", "Bearer", "secret-token", "parse"],
        ["models", "--engine-header", "X-Key: secret-token", "fetch"],
    ],
)
def test_an_option_ahead_of_its_command_exits_2_without_its_value(
    arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(arguments)

    captured = capsys.readouterr()
    assert (stopped.value.code, captured.out) == (2, "")
    assert "invalid choice (choose from " in captured.err
    assert "secret-token" not in captured.err
    assert "Authorization" not in captured.err


@pytest.mark.parametrize("missing", ["--engine-url", "--model", "--profile"])
def test_an_option_without_a_default_has_to_be_given(
    missing: str, document: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    flags = options("http://engine:8000")
    del flags[missing]

    ran = run(capsys, [*arguments_of(flags), str(document)])

    assert (ran.code, ran.out) == (2, "")
    variable = "SLM_OCR_" + missing.removeprefix("--").replace("-", "_").upper()
    assert f"{missing} (or {variable}) is required" in ran.err


@pytest.mark.parametrize(
    ("variable", "value", "said"),
    [
        ("SLM_OCR_CONCURRENCY", "0", "SLM_OCR_CONCURRENCY: Input should be greater"),
        ("SLM_OCR_DPI", "high", "SLM_OCR_DPI: not a number"),
        ("SLM_OCR_REPORT", "maybe", "SLM_OCR_REPORT: not 1, true"),
        ("SLM_OCR_READ_TIMEOUT", "0", "SLM_OCR_READ_TIMEOUT: not a number of"),
        ("SLM_OCR_OVERALL_TIMEOUT", "-5", "SLM_OCR_OVERALL_TIMEOUT: not a number of"),
        ("SLM_OCR_ENGINE_HEADERS", "secret-token", "SLM_OCR_ENGINE_HEADERS: a header"),
    ],
)
def test_a_wrong_variable_exits_2_and_is_named(
    variable: str,
    value: str,
    said: str,
    document: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(variable, value)

    ran = run(capsys, [*arguments_of(options("http://engine:8000")), str(document)])

    assert (ran.code, ran.out) == (2, "")
    assert said in ran.err
    assert "secret-token" not in ran.err


@pytest.mark.parametrize(
    ("flags", "variable", "source"),
    [
        (["--engine-header", "X-Key:"], "", "--engine-header"),
        (["--engine-header=X-Key:  "], "", "--engine-header"),
        ([], "Other: one\nX-Key:\n", "SLM_OCR_ENGINE_HEADERS"),
    ],
    ids=["flag", "flag, spaces for a value", "variable"],
)
def test_a_header_without_a_value_exits_2_and_quotes_no_file_name(
    flags: list[str],
    variable: str,
    source: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # With the quotes forgotten and no document, the secret is taken for the
    # document, and a message about that file would quote it.
    monkeypatch.setenv("SLM_OCR_ENGINE_HEADERS", variable)

    ran = run(
        capsys,
        [*arguments_of(options("http://engine:8000")), *flags, "secret-token"],
    )

    assert (ran.code, ran.out) == (2, "")
    assert f"{source}: the header 'X-Key' has no value\n" in ran.err
    assert "secret-token" not in ran.err


@pytest.mark.parametrize(
    ("value", "reported"),
    [
        ("1", True),
        ("TRUE", True),
        ("yes", True),
        ("0", False),
        ("off", False),
        ("", False),
    ],
)
def test_the_report_variable_is_a_switch(
    value: str,
    reported: bool,
    document: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SLM_OCR_REPORT", value)

    with engine_server(read) as engine:
        ran = run(capsys, [*arguments_of(options(engine.base_url)), str(document)])

    assert ran.code == 0
    assert ran.err.startswith("{") is reported


@dataclass
class Seen:
    """What one parse did, for a test to see what configured it."""

    ran: Ran
    engine: EngineServer
    most_in_flight: int

    @property
    def body(self) -> Any:
        return self.engine.completions[0].json()

    @property
    def image_size(self) -> tuple[int, int]:
        url = self.body["messages"][0]["content"][0]["image_url"]["url"]
        data = base64.b64decode(url.partition(",")[2])
        return Image.open(BytesIO(data)).size


class Counting:
    """An engine that counts the requests in flight, and answers none until
    those of all four pages are, so that requests that can be in flight together
    are, however slow the machine. Where a limit keeps some back, it stops
    waiting once none has come for ``patience`` seconds."""

    def __init__(self, patience: float = 5.0) -> None:
        self._changed = threading.Condition()
        self._patience = patience
        self._answering = False
        self._in_flight = 0
        self.most = 0

    def __call__(self, number: int, asked: Asked) -> Answer:
        with self._changed:
            self._in_flight += 1
            self.most = max(self.most, self._in_flight)
            self._changed.notify_all()
            while not self._answering and self._in_flight < 4:
                if not self._changed.wait(self._patience):
                    break
            self._answering = True
            self._changed.notify_all()
            self._in_flight -= 1
        return reads("what was read")


@dataclass
class Case:
    """How one variable shows: its value and what is then seen, and a flag that
    says otherwise and what is then seen. ``{engine}``, ``{closed}``,
    ``{here}`` and ``{there}`` stand for the engine's URL, one where nothing
    listens, and two empty directories."""

    value: str
    seen: Callable[[Seen], object]
    expected: object
    flag: str
    said_otherwise: str
    expected_of_the_flag: object
    changed: Mapping[str, str | None] = field(default_factory=dict[str, str | None])
    """Changes to the options of a parse that goes through."""


def _named_directory(seen: Seen) -> str:
    return "here" if "/here/" in seen.ran.err else "there"


CASES = {
    "SLM_OCR_ENGINE_URL": Case(
        "{engine}",
        lambda seen: seen.ran.code,
        0,
        "--engine-url",
        "{closed}",
        1,
    ),
    "SLM_OCR_MODEL": Case(
        "from-the-variable",
        lambda seen: seen.body["model"],
        "from-the-variable",
        "--model",
        "from-the-flag",
        "from-the-flag",
    ),
    "SLM_OCR_PROFILE": Case(
        "qwen3.5-4b",
        lambda seen: "chat_template_kwargs" in seen.body,
        True,
        "--profile",
        "glm-ocr",
        False,
    ),
    "SLM_OCR_SHAPE": Case(
        # Without the weights, only a single-stage parse goes through.
        "single-stage",
        lambda seen: seen.ran.code,
        0,
        "--shape",
        "two-stage",
        1,
    ),
    "SLM_OCR_CONCURRENCY": Case(
        "1",
        lambda seen: seen.most_in_flight,
        1,
        "--concurrency",
        "4",
        4,
    ),
    "SLM_OCR_DPI": Case(
        "72",  # A page of 200 points, at a side GLM-OCR takes.
        lambda seen: seen.image_size,
        (196, 196),
        "--dpi",
        "144",
        (392, 392),
        changed={"--dpi": None},
    ),
    "SLM_OCR_MAX_LONG_SIDE": Case(
        "280",
        lambda seen: seen.image_size,
        (280, 280),
        "--max-long-side",
        "140",
        (140, 140),
        changed={"--dpi": None},
    ),
    "SLM_OCR_MAX_PAGES": Case(
        "1",
        lambda seen: "too_many_pages" in seen.ran.err,
        True,
        "--max-pages",
        "4",
        False,
    ),
    "SLM_OCR_MODELS_DIR": Case(
        "{here}",
        _named_directory,
        "here",
        "--models-dir",
        "{there}",
        "there",
        changed={"--shape": "two-stage"},
    ),
    "SLM_OCR_MAX_TOKENS": Case(
        "111",
        lambda seen: seen.body["max_tokens"],
        111,
        "--max-tokens",
        "222",
        222,
    ),
    "SLM_OCR_WAIT_READY": Case(
        "1",
        lambda seen: "not ready within 1 s" in seen.ran.err,
        True,
        "--wait-ready",
        "2",
        False,
        changed={"--engine-url": "{closed}"},
    ),
    "SLM_OCR_READ_TIMEOUT": Case(
        "0.000001",  # No answer comes that fast.
        lambda seen: seen.ran.code,
        1,
        "--read-timeout",
        "60",
        0,
    ),
    "SLM_OCR_OVERALL_TIMEOUT": Case(
        "0.000001",
        lambda seen: seen.ran.code,
        1,
        "--overall-timeout",
        "60",
        0,
    ),
    "SLM_OCR_ENGINE_HEADERS": Case(
        "X-From: the variable",
        lambda seen: seen.engine.completions[0].headers["x-from"],
        "the variable",
        "--engine-header",
        "X-From: the flag",
        "the flag",
    ),
    "SLM_OCR_REPORT": Case(
        # A switch has no flag that turns it off: the flag wins by turning it on.
        "1",
        lambda seen: '"package_version"' in seen.ran.err,
        True,
        "--report",
        "",
        True,
    ),
}


def test_every_variable_has_a_case() -> None:
    assert set(CASES) == set(cli.VARIABLES)


@pytest.mark.parametrize("by_flag", [False, True], ids=["variable", "flag wins"])
@pytest.mark.parametrize("variable", list(CASES))
def test_a_variable_configures_a_parse_and_a_flag_wins_over_it(
    variable: str,
    by_flag: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    case = CASES[variable]
    path = tmp_path / "four-pages.pdf"
    path.write_bytes(small_pdf(["one", "two", "three", "four"]))
    counting = Counting()

    with engine_server(counting) as engine:
        places = {
            "engine": engine.base_url,
            "closed": closed_port_url(),
            "here": str(tmp_path / "here"),
            "there": str(tmp_path / "there"),
        }
        # Where nothing is, so that a two-stage parse finds no weights.
        monkeypatch.setenv("SLM_OCR_MODELS_DIR", str(tmp_path / "no-weights"))
        monkeypatch.setenv(variable, case.value.format(**places))
        flags: dict[str, str | None] = {
            **options(engine.base_url),
            "--dpi": "72",
            **case.changed,
        }
        flags.pop(case.flag, None)  # So that the variable is what says.
        arguments = arguments_of(
            {
                flag: value.format(**places)
                for flag, value in flags.items()
                if value is not None
            }
        )
        if by_flag:
            said = case.said_otherwise.format(**places)
            arguments += [case.flag, said] if said else [case.flag]
            if variable == "SLM_OCR_REPORT":
                monkeypatch.setenv(variable, "0")
        ran = run(capsys, [*arguments, str(path)])

    seen = case.seen(Seen(ran, engine, counting.most))
    assert seen == (case.expected_of_the_flag if by_flag else case.expected), ran.err


@pytest.mark.parametrize(
    "arguments",
    [
        # No space after the colon and no quotes, so the secret is taken for
        # the document: it must not be quoted back in the error.
        ["--engine-header", "Authorization:Bearer", "secret-token"],
        ["secret-token"],
    ],
)
def test_a_document_that_cannot_be_read_is_not_named_in_the_error(
    arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    ran = run(capsys, [*arguments_of(options("http://engine:8000")), *arguments])

    assert (ran.code, ran.out) == (1, "")
    assert (
        ran.err == "slm-ocr: the document cannot be read: No such file or directory\n"
    )
    assert "secret-token" not in ran.err


def answers_late(number: int, asked: Asked) -> Answer:
    time.sleep(1)
    return reads("what was read")


@pytest.mark.parametrize(
    ("flag", "said"),
    [
        ("--read-timeout", "ReadTimeout"),
        ("--overall-timeout", "overall timeout of 0.2 s"),
    ],
)
def test_a_call_that_outlasts_a_timeout_fails_and_under_a_longer_one_succeeds(
    flag: str,
    said: str,
    document: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with engine_server(answers_late) as engine:
        arguments = [*single_stage(engine.base_url), str(document)]
        short = run(capsys, [*arguments, flag, "0.2"])
        long = run(capsys, [*arguments, flag, "30"])

    assert (short.code, short.out) == (1, "")
    assert said in short.err
    assert (long.code, long.err) == (0, "")


@pytest.mark.parametrize(
    ("flags", "read_timeout", "overall_timeout"),
    [([], 180, 300), (["--read-timeout", "7", "--overall-timeout", "9"], 7, 9)],
    ids=["defaults", "given"],
)
def test_the_report_says_which_timeouts_a_parse_had(
    flags: list[str],
    read_timeout: float,
    overall_timeout: float,
    document: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with engine_server(read) as engine:
        arguments = [*single_stage(engine.base_url), str(document), "--report"]
        ran = run(capsys, [*arguments, *flags])

    configured = json.loads(ran.err)["configuration"]["engine"]
    assert (configured["read_timeout"], configured["overall_timeout"]) == (
        read_timeout,
        overall_timeout,
    )


def test_a_parse_goes_through_modals_proxy_and_its_cold_start_redirects(
    document: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SLM_OCR_ENGINE_HEADERS", MODAL_HEADERS_VARIABLE)

    with modal_engine_server("what was read") as engine:
        arguments = [*single_stage(engine.base_url), "--wait-ready", "30"]
        ran = run(capsys, [*arguments, str(document)])

    assert (ran.code, ran.err) == (0, "")
    result = Result.model_validate_json(ran.out)
    assert [element.text for element in result.elements] == ["what was read"]
    assert [(asked.method, asked.path) for asked in engine.asked] == [
        ("GET", "/health"),
        ("GET", "/health?__modal_function_call_id=fc-health"),
        ("POST", "/v1/chat/completions"),
        ("GET", "/v1/chat/completions?__modal_function_call_id=fc-0"),
    ]


@pytest.mark.parametrize(
    ("flags", "said"),
    [
        (["--wait-ready", "30"], "the engine rejected the request with status 401"),
        ([], "processing_failed"),
    ],
    ids=["waiting", "not waiting"],
)
def test_without_the_proxy_headers_modals_proxy_refuses_at_once(
    flags: list[str],
    said: str,
    document: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with modal_engine_server("what was read") as engine:
        ran = run(capsys, [*single_stage(engine.base_url), *flags, str(document)])

    assert (ran.code, ran.out) == (1, "")
    assert said in ran.err
    assert "401" in ran.err
    assert len(engine.asked) == 1
