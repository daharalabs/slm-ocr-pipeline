"""The suite as a program: its options, and that it is black-box."""

import ast
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import resolve_name
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "contract-suite" / "src" / "slm_ocr_contract" / "suite"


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


def run_suite(*options: str) -> subprocess.CompletedProcess[str]:
    """One test of the suite, run as ``just contract`` runs the suite."""
    test = f"{SUITE / 'test_submit.py'}::test_each_document_gets_its_own_job"
    return subprocess.run(  # noqa: S603
        [
            *(sys.executable, "-m", "pytest", test, "--no-cov"),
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
