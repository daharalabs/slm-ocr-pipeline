"""``slm-ocr parse``, run in this process against a stand-in **engine**.

``test_parse_simulator.py`` runs the command as a process of its own, against
the **simulator**.
"""

import base64
import json
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from engine_server_support import (
    Answer,
    Asked,
    EngineServer,
    closed_port_url,
    engine_server,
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


def test_a_file_that_cannot_be_read_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "absent.pdf"

    with engine_server(read) as engine:
        ran = run(capsys, [*single_stage(engine.base_url), str(path)])

    assert (ran.code, ran.out) == (1, "")
    assert ran.err.startswith("slm-ocr: ")
    assert str(path) in ran.err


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


# Runs the command in a process of its own, in which ONNX Runtime writes to the
# standard error file descriptor as it is imported, as its native logger does
# where it cannot make out a device of the machine.
NOISY_ONNXRUNTIME = """
import importlib.abc, os, sys

class Noisy(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name == "onnxruntime":
            os.write(2, b"[W:onnxruntime:Default] a native warning\\n")
        return None

sys.meta_path.insert(0, Noisy())
from slm_ocr.pipeline import cli

sys.exit(cli.main(sys.argv[1:]))
"""


def test_what_onnxruntime_writes_as_it_is_imported_is_not_the_commands_output(
    document: Path,
) -> None:
    with engine_server(read) as engine:
        ran = subprocess.run(  # noqa: S603 - this interpreter, on the code above
            [
                sys.executable,
                "-c",
                NOISY_ONNXRUNTIME,
                "parse",
                *single_stage(engine.base_url),
                "--report",
                str(document),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    assert ran.returncode == 0, ran.stderr
    [line] = ran.stderr.splitlines()
    assert json.loads(line)["profile"] == "glm-ocr"
    Result.model_validate_json(ran.stdout)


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
        (["--shape", "three-stage", "{file}"], "--shape: Input should be"),
        (["--profile", "none", "{file}"], "--profile: no recogniser profile"),
        (["--engine-url", "engine:8000", "{file}"], "--engine-url: not an http"),
        (["--engine-url", "http://", "{file}"], "--engine-url: not an http"),
        (["--engine-url", "http://h:port", "{file}"], "--engine-url: not an http"),
        (["--model", "", "{file}"], "--model: "),
        (["--engine-header", "secret-token", "{file}"], "given as 'Name: value'"),
        (["--engine-header", "a b: secret-token", "{file}"], "given as"),
        (["--engine-header", "Key: secret-token\x07", "{file}"], "'Key' is not legal"),
        (
            ["--engine-header", "Key: a", "--engine-header", "key: b", "{file}"],
            "the header 'key' is given twice",
        ),
        (["--models-dir", "somewhere", "{file}"], "would do nothing: models_dir"),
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
    """An engine slow enough that requests sent together are in flight
    together, which counts them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._in_flight = 0
        self.most = 0

    def __call__(self, number: int, asked: Asked) -> Answer:
        with self._lock:
            self._in_flight += 1
            self.most = max(self.most, self._in_flight)
        time.sleep(0.3)
        with self._lock:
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
