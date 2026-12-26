"""Schemathesis run as ``just schemathesis`` runs it: the headers of
``SLM_OCR_CONTRACT_HEADERS`` are sent with every request, and no header's value
is in the requests it prints. A response is printed as the target sent it."""

import os
import subprocess
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HEADERS_VARIABLE = "SLM_OCR_CONTRACT_HEADERS"
# Made up. The second name does not look secret, so Schemathesis would print it.
PLANTED = "planted-token-9f8e7d6c5b4a"
PLANTED_ID = "planted-id-0a1b2c3d4e5f"


@contextmanager
def failing_target() -> Generator[tuple[str, list[Message]]]:
    """A target that records the headers of each request and answers 500, so
    that Schemathesis prints every request it made as a curl command."""
    seen: list[Message] = []

    class Recorder(BaseHTTPRequestHandler):
        def answer(self) -> None:
            self.rfile.read(int(self.headers.get("content-length", 0)))
            seen.append(self.headers)
            self.send_error(500)

        def do_GET(self) -> None:
            self.answer()

        def do_POST(self) -> None:
            self.answer()

    with ThreadingHTTPServer(("127.0.0.1", 0), Recorder) as server:
        serving = threading.Thread(
            target=server.serve_forever, args=(0.01,), daemon=True
        )
        serving.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", seen
        finally:
            server.shutdown()


def run_schemathesis(
    url: str, *options: str, headers: str
) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, HEADERS_VARIABLE: headers}
    return subprocess.run(  # noqa: S603
        [
            *(sys.executable, "-m", "schemathesis.cli"),
            *("--config-file", "contract-suite/schemathesis.toml"),
            *("run", "contracts/openapi.yaml", "--url", url),
            *("--max-examples", "2"),
            *options,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        env=environment,
    )


def test_the_variable_s_headers_are_sent_and_none_is_printed() -> None:
    with failing_target() as (url, seen):
        finished = run_schemathesis(
            url, headers=f"Modal-Secret: {PLANTED}\nCF-Access-Client-Id: {PLANTED_ID}\n"
        )

    assert finished.returncode == 1, finished.stdout + finished.stderr
    assert seen
    assert all(request["modal-secret"] == PLANTED for request in seen)
    assert all(request["cf-access-client-id"] == PLANTED_ID for request in seen)
    printed = finished.stdout + finished.stderr
    assert "curl" in printed
    assert PLANTED not in printed
    assert PLANTED_ID not in printed


def test_a_header_given_as_an_option_wins_and_is_not_printed_either() -> None:
    with failing_target() as (url, seen):
        finished = run_schemathesis(
            url,
            "--header",
            f"cf-access-client-id: {PLANTED_ID}",
            headers=f"CF-Access-Client-Id: from-the-variable\nModal-Key: {PLANTED}",
        )

    assert seen
    assert all(
        request.get_all("cf-access-client-id") == [PLANTED_ID] for request in seen
    )
    printed = finished.stdout + finished.stderr
    assert PLANTED not in printed
    assert PLANTED_ID not in printed


def test_a_variable_that_cannot_be_read_stops_the_run_without_its_value() -> None:
    with failing_target() as (url, seen):
        finished = run_schemathesis(url, headers=PLANTED)

    assert finished.returncode != 0
    assert seen == []
    printed = finished.stdout + finished.stderr
    assert HEADERS_VARIABLE in printed
    assert PLANTED not in printed
