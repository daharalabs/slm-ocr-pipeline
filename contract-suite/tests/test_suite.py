"""The suite as a program: its options, and that it is black-box."""

import ast
import socket
import subprocess
import sys
import threading
from collections.abc import Generator, Iterator
from contextlib import contextmanager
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


def run_suite(
    *options: str, test: str = "test_submit.py::test_each_document_gets_its_own_job"
) -> subprocess.CompletedProcess[str]:
    """One test of the suite, run as ``just contract`` runs the suite."""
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
