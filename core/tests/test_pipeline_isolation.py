"""What a parse leaves behind and where it sends: no document text in a report or
a log, no file (R9), and no host but the engine (S3).

The **engine** here is a server on this machine, so that the HTTP libraries do
and log what they would against a real one.
"""

import ast
import json
import os
import sys
import tempfile
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

import slm_ocr
from pipeline_support import (
    StandInLayout,
    completion,
    grid_of_regions,
    pipeline_config,
    small_pdf,
)
from slm_ocr.pipeline.config import EngineConfig, PipelineConfig
from slm_ocr.pipeline.documents import DocumentConfig
from slm_ocr.pipeline.parsing import Outcome, ParseOutcome, Pipeline

pytestmark = pytest.mark.anyio

DOCUMENTS = Path(__file__).resolve().parent / "documents"

MARKER = "zebra-7f3a9c-marker"

# In the text layer of both pages of the document.
MARKED = small_pdf([f"{MARKER} one", f"{MARKER} two"])

# What the engine answers one request with: a status, headers and a body.
Answer = tuple[int, dict[str, str], str]

READS: Answer = (200, {}, json.dumps(completion(f"It says {MARKER}.")))


@dataclass
class EngineServer:
    base_url: str = ""
    served: int = 0
    """The requests answered so far."""


@contextmanager
def engine_server(answer: Callable[[int], Answer]) -> Generator[EngineServer]:
    """A server that answers its request number ``n``, from 0, with
    ``answer(n)``."""
    lock = threading.Lock()
    engine = EngineServer()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            with lock:
                number = engine.served
                engine.served += 1
            status, headers, body = answer(number)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body.encode())))
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass  # Its own log is no part of what is tested.

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        engine.base_url = f"http://127.0.0.1:{server.server_address[1]}"
        yield engine
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def config_for(base_url: str) -> PipelineConfig:
    return pipeline_config(
        engine=EngineConfig(base_url=base_url, model="test/recogniser"),
        documents=DocumentConfig(dpi=72),
        concurrency=1,  # So that the engine is asked in reading order.
    )


async def parsed(base_url: str, data: bytes = MARKED) -> ParseOutcome:
    async with Pipeline(
        config_for(base_url),
        layout=StandInLayout({1: grid_of_regions(3), 2: grid_of_regions(3)}),
    ) as pipeline:
        return await pipeline.parse(data)


def rejects(body: str) -> Answer:
    return (400, {}, body)


# Each way an engine can fail, with the marker in what it says.
FAILURES: list[Answer] = [
    rejects(f"cannot read {MARKER}"),
    (503, {"Retry-After": "0"}, MARKER),
    (500, {}, MARKER),
    (200, {}, f"not JSON: {MARKER}"),
    (200, {}, json.dumps(completion(MARKER, finish_reason="length"))),
    (200, {}, json.dumps({"choices": MARKER})),
]


def every_region_reads(number: int) -> Answer:
    return READS


def one_region_fails(number: int) -> Answer:
    return rejects(f"cannot read {MARKER}") if number == 1 else READS


# Six regions, each failing its own way. The retried status is sent four times
# for its region.
EVERY_FAILURE_IN_TURN = [0, 1, 1, 1, 1, 2, 3, 4, 5]


def every_region_fails(number: int) -> Answer:
    return FAILURES[EVERY_FAILURE_IN_TURN[number]]


@pytest.mark.parametrize(
    ("answer", "outcome", "failed", "served"),
    [
        (every_region_reads, Outcome.SUCCEEDED, 0, 6),
        (one_region_fails, Outcome.PARTIAL, 1, 6),
        (every_region_fails, Outcome.FAILED, 6, len(EVERY_FAILURE_IN_TURN)),
    ],
    ids=["succeeded", "partial", "failed"],
)
async def test_no_document_text_reaches_a_report_or_a_log(
    answer: Callable[[int], Answer],
    outcome: Outcome,
    failed: int,
    served: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(1)

    with engine_server(answer) as engine:
        parse = await parsed(engine.base_url)

    assert engine.served == served
    assert parse.outcome is outcome
    assert len(parse.report.failures) == failed
    # The marker did go through the pipeline.
    if parse.result is not None:
        assert MARKER in parse.result.markdown
    assert [t.text_characters > len(MARKER) for t in parse.report.triage] == [
        True,
        True,
    ]
    assert MARKER not in parse.report.model_dump_json()
    assert parse.error is None or MARKER not in parse.error.message
    # The HTTP libraries do log, at the lowest level too.
    assert {"httpx", "httpcore"} <= {r.name.split(".")[0] for r in caplog.records}
    for record in caplog.records:
        assert MARKER not in record.getMessage()
        assert MARKER not in repr(vars(record))


# Audit hooks cannot be taken away again, so this one is added once and records
# only while a test asks.
_written: list[str] | None = None


def _watch(event: str, args: tuple[Any, ...]) -> None:
    if _written is None:
        return
    if event == "open":
        path, mode, flags = args
        writing = os.O_WRONLY | os.O_RDWR | os.O_CREAT
        if set("wax+") & set(mode or "") or flags & writing:
            _written.append(f"{event} {path}")
    elif event.startswith("tempfile.") or event == "os.mkdir":
        _written.append(f"{event} {args}")


sys.addaudithook(_watch)


async def test_a_parse_creates_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    temporary, working = tmp_path / "temporary", tmp_path / "working"
    temporary.mkdir()
    working.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    monkeypatch.chdir(working)
    # Python's own cache of an import made on the way is not the parse's.
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    documents = [MARKED, (DOCUMENTS / "exif-orientation-6.jpg").read_bytes()]
    global _written

    with engine_server(every_region_reads) as engine:
        _written = []
        try:
            outcomes = [await parsed(engine.base_url, data) for data in documents]
            written = _written
        finally:
            _written = None

    assert [parse.outcome for parse in outcomes] == [Outcome.SUCCEEDED] * 2
    assert written == []
    assert list(temporary.iterdir()) == []
    assert list(working.iterdir()) == []


VARIABLES = {
    "ZHIPU_API_KEY": "key-of-a-cloud",
    "GLMOCR_API_KEY": "key-of-a-cloud",
    "OPENAI_API_KEY": "key-of-a-cloud",
    "OPENAI_BASE_URL": "http://elsewhere.invalid/v1",
    "HTTP_PROXY": "http://127.0.0.1:9",
    "HTTPS_PROXY": "http://127.0.0.1:9",
}


@pytest.fixture
def cloud_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in VARIABLES.items():
        monkeypatch.setenv(name, value)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)


async def test_every_request_goes_to_the_configured_engine(
    cloud_environment: None,
) -> None:
    seen: list[httpx.Request] = []

    def engine(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=completion("read"))

    async with Pipeline(
        config_for("http://engine:8000/serve"),
        layout=StandInLayout({1: grid_of_regions(3), 2: grid_of_regions(2)}),
        transport=httpx.MockTransport(engine),
    ) as pipeline:
        outcome = await pipeline.parse(MARKED)

    assert outcome.outcome is Outcome.SUCCEEDED
    assert [str(request.url) for request in seen] == [
        "http://engine:8000/serve/v1/chat/completions"
    ] * 5
    for request in seen:
        assert "authorization" not in request.headers
        assert "key-of-a-cloud" not in str(request.headers)


async def test_no_proxy_is_taken_from_the_environment(
    cloud_environment: None,
) -> None:
    # A request that went through the proxy named would reach no one.
    with engine_server(every_region_reads) as engine:
        outcome = await parsed(engine.base_url)

    assert outcome.outcome is Outcome.SUCCEEDED


def test_the_package_imports_no_cloud_client() -> None:
    imported: set[str] = set()
    for path in Path(slm_ocr.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])

    # The scan sees the imports there are.
    assert {"httpx", "onnxruntime", "slm_ocr"} <= imported
    assert not imported & {"openai", "glmocr", "zai", "zhipuai"}
    assert not {"openai", "glmocr"} & set(sys.modules)
