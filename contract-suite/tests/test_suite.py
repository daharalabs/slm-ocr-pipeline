"""The suite as a program: its options, and that it is black-box."""

import ast
import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import resolve_name
from pathlib import Path

import pytest
import uvicorn
from pypdf import PdfReader

from slm_ocr_contract.memory.app import create_app

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "contract-suite" / "src" / "slm_ocr_contract" / "suite"
DOCUMENTS = ROOT / "contracts" / "examples" / "documents"
WATCHED = DOCUMENTS / "two-page-text.pdf"


def imports(module: Path) -> Iterator[str]:
    """The full name of everything a module of the suite imports."""
    for node in ast.walk(ast.parse(module.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            package = "slm_ocr_contract.suite"
            source = resolve_name("." * node.level + (node.module or ""), package)
            yield from (f"{source}.{alias.name}" for alias in node.names)


def test_the_suite_imports_nothing_of_its_package_but_itself() -> None:
    modules = sorted(SUITE.rglob("*.py"))
    assert SUITE / "test_submit.py" in modules
    assert SUITE / "test_read.py" in modules

    outside = [
        (module.name, name)
        for module in modules
        for name in imports(module)
        if name.split(".")[0] == "slm_ocr_contract"
        and not name.startswith("slm_ocr_contract.suite.")
    ]

    assert outside == []


HEADERS_VARIABLE = "SLM_OCR_CONTRACT_HEADERS"


def run_suite(
    *options: str,
    test: str = "test_submit.py::test_each_document_gets_its_own_job",
    headers: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """One test of the suite, run as ``just contract`` runs the suite, with
    ``headers`` in ``SLM_OCR_CONTRACT_HEADERS``, which is otherwise unset."""
    environment = {
        name: value for name, value in os.environ.items() if name != HEADERS_VARIABLE
    }
    if headers is not None:
        environment[HEADERS_VARIABLE] = headers
    # Where `-p breaks_on_send` is found.
    environment["PYTHONPATH"] = str(Path(__file__).parent)
    return subprocess.run(  # noqa: S603
        [
            *(sys.executable, "-m", "pytest", f"{SUITE / test}", "--no-cov"),
            *("-p", "no:cacheprovider"),
            *options,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env=environment,
    )


def test_the_suite_needs_a_base_url() -> None:
    finished = run_suite()

    assert finished.returncode == pytest.ExitCode.USAGE_ERROR
    assert "--base-url" in finished.stderr


@pytest.mark.parametrize("header", ["s3cret", ":s3cret"], ids=["no-colon", "no-name"])
def test_a_header_without_a_name_is_refused_and_not_repeated(header: str) -> None:
    finished = run_suite("--base-url", "http://127.0.0.1:9", "--header", header)

    assert finished.returncode == pytest.ExitCode.USAGE_ERROR
    assert "NAME:VALUE" in finished.stderr
    assert "s3cret" not in finished.stderr + finished.stdout


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "soon"])
@pytest.mark.parametrize("option", ["--poll-interval", "--poll-timeout"])
def test_polling_takes_a_positive_number_of_seconds(option: str, value: str) -> None:
    finished = run_suite("--base-url", "http://127.0.0.1:9", f"{option}={value}")

    assert finished.returncode == pytest.ExitCode.USAGE_ERROR
    assert option in finished.stderr


def test_every_request_goes_under_the_base_url_with_the_headers_given() -> None:
    requests: list[tuple[str, str | None, str | None]] = []

    class Recorder(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            seen = (self.path, self.headers["key"], self.headers["authorization"])
            requests.append(seen)
            self.send_error(403)

    with ThreadingHTTPServer(("127.0.0.1", 0), Recorder) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        finished = run_suite(
            "--base-url",
            f"http://127.0.0.1:{server.server_port}/behind/a/prefix",
            "--header",
            "Key:one",
            "--header",
            "Authorization: Bearer two",
        )
        server.shutdown()

    assert finished.returncode == pytest.ExitCode.TESTS_FAILED
    assert requests == [("/behind/a/prefix/v1/jobs", "one", "Bearer two")]


# Made up. A token in either place must show in nothing the suite prints.
PLANTED = "planted-token-9f8e7d6c5b4a"
PLANTED_ID = "planted-id-0a1b2c3d4e5f"


@contextmanager
def recording_target(
    answer: str, *, padding: int = 0
) -> Generator[tuple[str, list[Message]]]:
    """A target that records the headers of each request, and answers it with a
    403, or drops the connection."""
    seen: list[Message] = []

    class Recorder(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            seen.append(self.headers)
            if answer == "drop":
                self.wfile.write(b"HTTP/1.1 200 OK\r\ncontent-length: 9\r\n\r\nx")
                self.close_connection = True
            elif answer == "echo":
                # A target that puts what it was sent into its answer, which a
                # failing check then quotes.
                body = json.dumps(
                    {"job_id": "x", "status": self.headers["modal-secret"]}
                ).encode()
                self.send_response(202)
                self.send_header("content-type", "application/json")
                self.send_header("location", "jobs/x")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif answer == "echo-long":
                self.send(202, {"job_id": "x", "status": "queued"}, "jobs/x")
            else:
                self.send_error(403)

        def do_GET(self) -> None:
            # A failed job whose message is what was sent, over and over, and
            # too long to be shown whole.
            secret = self.headers["modal-secret"]
            error = {
                "code": "processing_failed",
                "message": "x" * padding + secret * 20,
            }
            self.send(200, {"job_id": "x", "status": "failed", "error": error})

        def send(self, status: int, answer: object, location: str = "") -> None:
            body = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            if location:
                self.send_header("location", location)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Recorder) as server:
        serving = threading.Thread(
            target=server.serve_forever, args=(0.01,), daemon=True
        )
        serving.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", seen
        finally:
            server.shutdown()


def test_the_headers_of_the_variable_are_sent_with_every_request() -> None:
    with recording_target("403") as (url, seen):
        run_suite(
            "--base-url",
            url,
            headers=f"Modal-Key: {PLANTED_ID}\n\nModal-Secret:  {PLANTED} \n",
        )

    [request] = seen
    assert request["modal-key"] == PLANTED_ID
    assert request["modal-secret"] == PLANTED


def test_a_header_given_as_an_option_wins_over_the_variable_s() -> None:
    with recording_target("403") as (url, seen):
        run_suite(
            "--base-url",
            url,
            "--header",
            "modal-key: from-the-option",
            headers=f"Modal-Key: {PLANTED_ID}\nOther: kept",
        )

    [request] = seen
    assert request.get_all("modal-key") == ["from-the-option"]
    assert request["other"] == "kept"


@pytest.mark.parametrize(
    "variable",
    [
        PLANTED,
        f": {PLANTED}",
        f"Modal-Key {PLANTED}",
        f"Modal-Key: {PLANTED}\nModal-Key: {PLANTED}",
        f"Modal-Key:\nModal-Secret: {PLANTED}",
        f"Modal-Key: {PLANTED}\x01",
    ],
    ids=["no-colon", "no-name", "spaces", "twice", "no-value", "not-http"],
)
def test_a_variable_that_cannot_be_read_is_refused_without_its_value(
    variable: str,
) -> None:
    finished = run_suite("--base-url", "http://127.0.0.1:9", headers=variable)

    assert finished.returncode == pytest.ExitCode.USAGE_ERROR
    assert HEADERS_VARIABLE in finished.stderr
    assert PLANTED not in finished.stderr + finished.stdout


@pytest.mark.parametrize("answer", ["403", "echo", "drop", "broken-send"])
def test_a_run_that_fails_prints_no_header_s_value(answer: str) -> None:
    plugin = ["-p", "breaks_on_send"] if answer == "broken-send" else []
    with recording_target(answer) as (url, _):
        finished = run_suite(
            "--base-url",
            url,
            # All that pytest can be asked to print.
            *("--tb=long", "--showlocals", "-vv"),
            *plugin,
            "--header",
            f"Option-Token: {PLANTED_ID}",
            "--log-level=DEBUG",
            headers=f"Modal-Secret: {PLANTED}",
        )

    assert finished.returncode == pytest.ExitCode.TESTS_FAILED, finished.stdout
    printed = finished.stdout + finished.stderr
    for value in (PLANTED, PLANTED_ID):
        assert value not in printed


@pytest.mark.parametrize("padding", range(80, 120, 8))
def test_a_shortened_answer_shows_no_part_of_a_header_s_value(padding: int) -> None:
    # At pytest's default verbosity a failing check shows the two ends of a long
    # answer, and the cut can fall inside a value. The answer repeats the value,
    # so that it does, wherever the cut is.
    with recording_target("echo-long", padding=padding) as (url, _):
        finished = run_suite(
            *("--base-url", url, "--poll-interval", "0.01"),
            test="test_read.py::test_a_job_ends_with_the_expected_outcome",
            headers=f"Modal-Secret: {PLANTED}",
        )

    assert finished.returncode == pytest.ExitCode.TESTS_FAILED, finished.stdout
    printed = finished.stdout + finished.stderr
    assert "..." in printed
    assert PLANTED[:6] not in printed
    assert PLANTED[-6:] not in printed


def submitted_for_watching(*options: str) -> bytes:
    """The body the suite posts for the job it watches."""
    bodies: list[bytes] = []

    class Recorder(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            bodies.append(self.rfile.read(int(self.headers["content-length"])))
            self.send_error(403)

    with ThreadingHTTPServer(("127.0.0.1", 0), Recorder) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        run_suite(
            "--base-url",
            f"http://127.0.0.1:{server.server_port}",
            *options,
            test="test_read.py::test_a_job_ends_with_the_expected_outcome",
        )
        server.shutdown()

    [body] = bodies
    return body


def test_the_watched_document_is_two_pages_with_no_text_layer() -> None:
    pages = PdfReader(WATCHED).pages

    assert [page.extract_text() for page in pages] == ["", ""]
    assert [len(page.images) for page in pages] == [1, 1]


def test_the_suite_watches_the_two_page_document() -> None:
    assert WATCHED.read_bytes() in submitted_for_watching()


def test_the_suite_watches_the_document_it_is_given() -> None:
    other = DOCUMENTS / "one-page.pdf"

    body = submitted_for_watching("--document", str(other.relative_to(ROOT)))

    assert other.read_bytes() in body


def test_a_document_that_is_not_a_file_is_refused() -> None:
    finished = run_suite("--base-url", "http://127.0.0.1:9", "--document", "no.pdf")

    assert finished.returncode == pytest.ExitCode.USAGE_ERROR
    assert "--document is not a file: no.pdf" in finished.stderr


@contextmanager
def memory_target(page_limit: int) -> Generator[str]:
    """The in-memory implementation with this page limit, served in this process,
    and the URL it is served at."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        # Before the server starts, so that no request is refused meanwhile.
        listener.listen()
        app = create_app(page_limit=page_limit)
        server = uvicorn.Server(uvicorn.Config(app, ws="none", log_level="warning"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join()


PAGE_TESTS = "test_submit.py::TestThePageLimit"


@pytest.mark.parametrize(
    ("target_limit", "outcome"),
    [
        (3, "2 passed"),
        # A target that refuses one page too early, or one too late.
        (2, "1 failed, 1 passed"),
        (4, "1 failed, 1 passed"),
    ],
    ids=["the-limit", "one-less", "one-more"],
)
def test_the_suite_holds_a_target_to_the_page_limit_it_is_given(
    target_limit: int, outcome: str
) -> None:
    with memory_target(page_limit=target_limit) as url:
        finished = run_suite("--base-url", url, "--page-limit", "3", test=PAGE_TESTS)

    assert outcome in finished.stdout, finished.stdout


def test_without_a_page_limit_the_page_tests_are_skipped_and_say_why() -> None:
    # Nothing listens at this address: a skipped test sends nothing.
    finished = run_suite("--base-url", "http://127.0.0.1:9", test=PAGE_TESTS)

    assert finished.returncode == pytest.ExitCode.OK, finished.stdout
    assert "2 skipped" in finished.stdout
    assert "--page-limit was not given" in finished.stdout


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "many"])
def test_the_page_limit_is_a_whole_number_from_one(value: str) -> None:
    finished = run_suite("--base-url", "http://127.0.0.1:9", f"--page-limit={value}")

    assert finished.returncode == pytest.ExitCode.USAGE_ERROR
    assert "argument --page-limit" in finished.stderr
