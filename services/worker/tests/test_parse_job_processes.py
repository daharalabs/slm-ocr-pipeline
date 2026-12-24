"""``slm-ocr-parse-job`` run by the ``Parser``, as the worker runs it, with the
real layout model, against the **simulator** (task 8.3); and, on Linux, the
bounds that only Linux has.
"""

import asyncio
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator

from engine_server_support import engine_server, reads
from simulator_support import MODEL, Simulator
from slm_ocr.result import Result
from slm_ocr_worker.config import Config
from slm_ocr_worker.parsing import (
    Attempt,
    DocumentFault,
    Parsed,
    ParseFailed,
    ParserCheckError,
    ProcessParser,
    Unanswered,
)
from worker_support import config_for

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the worker runs its parse processes on POSIX"
)
linux = pytest.mark.skipif(sys.platform != "linux", reason="Linux's bound")

ROOT = Path(__file__).resolve().parents[3]
TWO_PAGES = ROOT / "contracts/examples/documents/two-page-text.pdf"

_SCHEMA: Validator = Draft202012Validator(
    json.loads((ROOT / "contracts" / "result.v1.schema.json").read_text("utf-8"))
)

# The console script, beside the interpreter that runs the tests.
PARSE_JOB = str(Path(sys.executable).with_name("slm-ocr-parse-job"))

# Far above the echo of the largest image a document of these tests gives.
MAX_TOKENS = 1_000_000


def environment(engine: str, **variables: str) -> dict[str, str]:
    """The environment a worker of the engine at ``engine`` would have."""
    others = {n: v for n, v in os.environ.items() if not n.startswith("SLM_OCR_")}
    return others | {
        "SLM_OCR_ENGINE_URL": engine,
        "SLM_OCR_MODEL": MODEL,
        "SLM_OCR_PROFILE": "glm-ocr",
        "SLM_OCR_MAX_TOKENS": str(MAX_TOKENS),
        **variables,
    }


def config_with(**variables: str) -> Config:
    return config_for("redis://127.0.0.1:16379", WORKER_PARSER=PARSE_JOB, **variables)


def parsed(environ: Mapping[str, str], document: bytes, **variables: str) -> Attempt:
    parser = ProcessParser(config_with(**variables), environ)
    return asyncio.run(parser.parse("job-1", document), debug=True)


def checked(environ: Mapping[str, str], **variables: str) -> None:
    asyncio.run(ProcessParser(config_with(**variables), environ).check(), debug=True)


@pytest.mark.usefixtures("layout_weights")
def test_a_document_is_parsed_into_a_result_and_a_report(
    simulator: Simulator,
) -> None:
    attempt = parsed(environment(simulator.url), TWO_PAGES.read_bytes())

    assert isinstance(attempt, Parsed)
    assert attempt.outcome == "succeeded"
    _SCHEMA.validate(json.loads(attempt.result))
    # Parsing it runs the semantic check.
    result = Result.model_validate_json(attempt.result)
    assert [page.number for page in result.pages] == [1, 2]
    assert result.elements
    assert attempt.report is not None
    assert attempt.report.pages == 2
    assert attempt.report.recognition_requests == len(result.elements)
    assert attempt.report.seconds.layout > 0


@pytest.mark.usefixtures("layout_weights")
def test_an_engine_that_fails_every_request_fails_the_parse(
    simulator: Simulator,
) -> None:
    attempt = parsed(
        environment(simulator.url, SLM_OCR_ENGINE_HEADERS="X-Return-Error: 500"),
        TWO_PAGES.read_bytes(),
    )

    assert isinstance(attempt, ParseFailed)
    assert attempt.code == "processing_failed"


@pytest.mark.usefixtures("layout_weights")
def test_an_unreadable_document_fails_the_parse(simulator: Simulator) -> None:
    document = (ROOT / "contracts/examples/documents/encrypted.pdf").read_bytes()

    attempt = parsed(environment(simulator.url), document)

    assert isinstance(attempt, ParseFailed)
    assert attempt.code == "unreadable_document"


@pytest.mark.usefixtures("layout_weights")
def test_the_real_parse_process_passes_the_check() -> None:
    # No engine is asked anything.
    checked(environment("http://127.0.0.1:9"))


# The parse process with a parser that writes to its standard output by every
# way there is: the descriptor itself, Python's print and C's buffered one.
_NOISY = """#!{python}
import ctypes, os
from slm_ocr.pipeline import parsing
from slm_ocr_worker import parse_job

parse = parsing.Pipeline.parse

async def noisy(pipeline, document):
    os.write(1, b"written to descriptor 1\\n")
    print("printed by Python")
    ctypes.CDLL(None).puts(b"printed by C")  # Buffered until the process exits.
    return await parse(pipeline, document)

parsing.Pipeline.parse = noisy
raise SystemExit(parse_job.command())
"""


def test_what_is_printed_in_the_parse_process_is_logged_and_does_not_spoil_its_answer(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    program = tmp_path / "noisy-parse-job"
    program.write_text(_NOISY.format(python=sys.executable))
    program.chmod(0o755)
    caplog.set_level(logging.INFO)

    with engine_server(lambda number, asked: reads("read")) as engine:
        config = config_for("redis://127.0.0.1:16379", WORKER_PARSER=str(program))
        environ = environment(engine.base_url, SLM_OCR_SHAPE="single-stage")
        parser = ProcessParser(config, environ)
        attempt = asyncio.run(parser.parse("job-1", TWO_PAGES.read_bytes()))

    assert isinstance(attempt, Parsed), attempt
    logged = [r.getMessage() for r in caplog.records if r.name == "parse_job.stderr"]
    assert {"written to descriptor 1", "printed by Python", "printed by C"} <= set(
        logged
    )


def test_an_error_inside_the_parse_process_is_logged_by_type_and_module_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    empty = tmp_path / "a-directory-with-no-weights"
    caplog.set_level(logging.INFO)

    attempt = parsed(
        environment("http://127.0.0.1:9", SLM_OCR_MODELS_DIR=str(empty)), b"%PDF-"
    )

    assert attempt == Unanswered(
        "the parse process exited with status 1, without an answer"
    )
    # ONNX Runtime may write a warning of its own, about the machine, beside it.
    [line] = [
        r
        for r in caplog.records
        if r.name == "parse_job.stderr"
        and r.getMessage().startswith("slm-ocr-parse-job")
    ]
    assert line.getMessage() == (
        "slm-ocr-parse-job: slm_ocr.pipeline.models.MissingWeightsError raised in "
        "slm_ocr.pipeline.models"
    )
    assert vars(line)["job_id"] == "job-1"
    assert str(empty) not in caplog.text


def test_the_check_says_what_is_missing(tmp_path: Path) -> None:
    empty = environment("http://127.0.0.1:9", SLM_OCR_MODELS_DIR=str(tmp_path))

    with pytest.raises(ParserCheckError, match=r"^WORKER_PARSER: .*weights"):
        checked(empty)


def test_it_imports_the_pipeline_and_not_the_job_store_s_client() -> None:
    # What the interpreter loaded by itself, a site's own modules, is not
    # counted.
    code = (
        "import sys\n"
        "bare = set(sys.modules)\n"
        "from slm_ocr_worker import parse_job\n"
        "def new():\n"
        "    names = {n.partition('.')[0] for n in set(sys.modules) - bare}\n"
        "    return names - sys.stdlib_module_names\n"
        "print(*new(), flush=True)\n"
        "parse_job.main(['--check-config'])\n"
        "print(*new())\n"
    )
    ran = subprocess.run(  # noqa: S603 - this interpreter, on the code above
        [sys.executable, "-c", code],
        env=environment("http://127.0.0.1:9", SLM_OCR_SHAPE="single-stage"),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )

    at_import, ready, after = ran.stdout.partition('{"outcome": "ready"}')
    assert ready
    # Nothing but our own, before it has asked to end with its worker.
    imported = {name for name in at_import.split() if not name.startswith("_")}
    assert imported == {"slm_ocr", "slm_ocr_worker"}
    assert not {"redis", "prometheus_client"} & set(after.split())


@linux
@pytest.mark.usefixtures("layout_weights")
def test_under_a_cap_too_low_an_allocation_is_refused_and_said_so() -> None:
    # No engine is asked: the layout model does not fit under the cap.
    attempt = parsed(
        environment("http://127.0.0.1:9"),
        TWO_PAGES.read_bytes(),
        WORKER_JOB_MEMORY=str(1024**3),
    )

    assert attempt == DocumentFault(
        "memory_limit",
        "the parse process was refused an allocation under its memory cap of "
        f"{1024**3} bytes",
    )


# Caps under which, on arm64, one run of the layout model fits and a parse of two
# pages does not always: with 4 CPUs at the first, with 12 at the second. x86_64
# takes less; `test_parse_job_limits.py` compares the two peaks on any machine.
@linux
@pytest.mark.usefixtures("layout_weights")
@pytest.mark.parametrize("mib", [1536, 1760])
def test_the_check_refuses_a_cap_that_only_one_page_would_fit_under(mib: int) -> None:
    with pytest.raises(ParserCheckError, match=r"^WORKER_JOB_MEMORY: "):
        checked(environment("http://127.0.0.1:9"), WORKER_JOB_MEMORY=str(mib * 1024**2))


@linux
@pytest.mark.usefixtures("layout_weights")
def test_a_cap_too_low_for_the_layout_model_stops_the_worker_at_startup() -> None:
    worker = subprocess.run(  # noqa: S603 - the project's own script
        [str(Path(sys.executable).with_name("slm-ocr-worker"))],
        env=environment("http://127.0.0.1:9", WORKER_JOB_MEMORY=str(1024**3)),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert worker.returncode == 1, worker.stderr
    *_, last = [json.loads(line) for line in worker.stdout.splitlines()]
    assert last["level"] == "ERROR"
    assert last["message"].startswith(f"WORKER_JOB_MEMORY: {1024**3} bytes")
    assert "WORKER_PARSER" in last["message"]


@pytest.fixture
def silent_engine() -> Iterator[socket.socket]:
    """An engine that takes a connection and never answers."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(60)
        yield server


def children_of(parent: int) -> list[int]:
    """The processes whose parent is ``parent``, on Linux."""
    found: list[int] = []
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = path.read_text().rpartition(")")[2].split()
        except OSError:
            continue
        if int(fields[1]) == parent:
            found.append(int(path.parent.name))
    return found


def ended(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return True
    return stat.rpartition(")")[2].split()[0] == "Z"


# A worker in all that matters here: it runs one attempt with the real parse
# process, which then waits for an engine that does not answer.
_WORKER = """
import asyncio, sys
from slm_ocr_worker.config import load_config
from slm_ocr_worker.parsing import ProcessParser
import os

config = load_config(dict(os.environ))
document = open(sys.argv[1], "rb").read()
asyncio.run(ProcessParser(config).parse("job-1", document))
"""


@linux
@pytest.mark.usefixtures("layout_weights")
def test_a_parse_process_ends_with_a_worker_that_is_killed(
    silent_engine: socket.socket,
) -> None:
    port = silent_engine.getsockname()[1]
    worker = subprocess.Popen(  # noqa: S603 - this interpreter, on the code above
        [sys.executable, "-c", _WORKER, str(TWO_PAGES)],
        env=environment(f"http://127.0.0.1:{port}", WORKER_PARSER=PARSE_JOB),
    )
    try:
        # Its request says that the parse process is at recognition.
        connection, _ = silent_engine.accept()
        with connection:
            [parse_process] = children_of(worker.pid)
            worker.kill()
            worker.wait()
            deadline = time.monotonic() + 2
            while not ended(parse_process):
                assert time.monotonic() < deadline, "it outlived its worker"
                time.sleep(0.01)
    finally:
        worker.kill()
        worker.wait()


# The parse process with a parser that crashes, in a process that may write a
# core file as large as it is allowed to.
_CRASH = """
import ctypes, os, resource
from slm_ocr.pipeline import parsing
from slm_ocr_worker import parse_job

_, hard = resource.getrlimit(resource.RLIMIT_CORE)
resource.setrlimit(resource.RLIMIT_CORE, (hard, hard))

async def crash(*args):
    print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0), flush=True)  # PR_GET_DUMPABLE
    os.abort()

parsing.Pipeline.parse = crash
parse_job.main([])
"""


@linux
def test_a_crash_of_the_parse_process_leaves_no_core(tmp_path: Path) -> None:
    worker = subprocess.Popen(  # noqa: S603 - this interpreter, on the code above
        [sys.executable, "-c", _CRASH],
        env=environment("http://127.0.0.1:9", SLM_OCR_SHAPE="single-stage"),
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
    )
    assert worker.stdout is not None
    with worker.stdout as stdout:
        dumpable = stdout.read()
    _, status = os.waitpid(worker.pid, 0)
    worker.returncode = os.waitstatus_to_exitcode(status)

    assert worker.returncode == -signal.SIGABRT
    assert dumpable.strip() == b"0"
    assert not os.WCOREDUMP(status)
    assert list(tmp_path.iterdir()) == []
