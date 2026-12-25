"""Health and readiness (C84) of ``slm-ocr-worker`` as it runs, with the job
store and the engine stopped and started under it."""

import asyncio
import os
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from http_support import free_port, get, samples
from loop_support import Engine, ScriptedParser, play, settings, until, working
from valkey_support import client_of, require_docker, restartable_valkey
from worker_support import PIPELINE, Server, document, status, submit

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the worker runs on POSIX"
)


class StoppableEngine:
    """An engine's ``/health`` on a port it keeps when it is stopped and started.
    It answers one request on a connection, so that a stopped one answers none."""

    def __init__(self) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self._server: ThreadingHTTPServer | None = None

    def start(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if server := self._server:
            self._server = None
            server.shutdown()
            server.server_close()


@contextmanager
def stoppable_engine() -> Generator[StoppableEngine]:
    engine = StoppableEngine()
    engine.start()
    try:
        yield engine
    finally:
        engine.stop()


@contextmanager
def worker_process(
    valkey_url: str, engine_url: str, port: int, **variables: str
) -> Generator[subprocess.Popen[bytes]]:
    """``slm-ocr-worker``, with attempts that take ``TEST_ATTEMPT_SECONDS``, its
    listener on ``port``."""
    others = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("WORKER_", "SLM_OCR_"))
    }
    process = subprocess.Popen(  # noqa: S603 - the project's own script
        [sys.executable, str(Path(__file__).parent / "worker_process.py")],
        env=others
        | PIPELINE
        | {
            "SLM_OCR_ENGINE_URL": engine_url,
            "WORKER_REDIS_URL": valkey_url,
            "WORKER_LISTEN_ADDR": f"127.0.0.1:{port}",
            "TEST_ATTEMPT_SECONDS": "300",
        }
        | variables,
        stdout=subprocess.DEVNULL,
    )
    try:
        yield process
    finally:
        process.kill()
        process.wait()


def answers(port: int, path: str) -> int | None:
    """The status of ``path``, or ``None`` when nothing listens."""
    try:
        return get(port, path).status
    except OSError:
        return None


def becomes(port: int, wanted: int, *, within: float) -> None:
    """``/readyz`` answers ``wanted`` within ``within`` seconds, and ``/healthz``
    200 all the while."""
    since = time.monotonic()
    while True:
        answer = answers(port, "/readyz")
        assert answers(port, "/healthz") == 200
        took = time.monotonic() - since
        if answer == wanted:
            assert took < within, f"{wanted} after {took:.2f} s"
            return
        assert took < within, f"still {answer} after {took:.2f} s"
        time.sleep(0.05)


def running_attempts(port: int) -> float:
    exposition = get(port, "/metrics").body
    return samples(exposition)[("slm_ocr_worker_attempts_running", ())]


def test_readiness_follows_the_job_store_and_the_engine_with_every_slot_busy() -> None:
    require_docker()
    port = free_port()
    with (
        restartable_valkey() as store,
        stoppable_engine() as engine,
        client_of(store.url) as client,
    ):
        server: Server = client
        submit(server)
        # So that it does not expire while the server is stopped.
        server.expire(document("job-1"), 600)
        with worker_process(
            store.url, engine.url, port, WORKER_MAX_JOBS="1"
        ) as process:
            deadline = time.monotonic() + 30
            while answers(port, "/readyz") != 200 or status(server) != "running":
                assert time.monotonic() < deadline, "the worker never got ready"
                time.sleep(0.05)
            assert running_attempts(port) == 1

            for stop, start in (
                (engine.stop, engine.start),
                (store.stop, store.start),
            ):
                stop()
                becomes(port, 503, within=3)
                start()
                becomes(port, 200, within=10)

            assert running_attempts(port) == 1
            assert process.poll() is None


def test_health_and_metrics_are_answered_before_a_job_is_taken(
    valkey: Server, valkey_url: str, engine: Engine, tmp_path: Path
) -> None:
    submit(valkey)
    parser = tmp_path / "parser"
    parser.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(60)\n")
    parser.chmod(0o755)
    port = free_port()
    others = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("WORKER_", "SLM_OCR_"))
    }
    process = subprocess.Popen(  # noqa: S603 - the project's own script
        [str(Path(sys.executable).with_name("slm-ocr-worker"))],
        env=others
        | PIPELINE
        | {
            "SLM_OCR_ENGINE_URL": engine.url,
            "WORKER_REDIS_URL": valkey_url,
            "WORKER_LISTEN_ADDR": f"127.0.0.1:{port}",
            "WORKER_PARSER": str(parser),
        },
        stdout=subprocess.DEVNULL,
    )
    try:
        # The check of the parse process is under way, and never ends.
        deadline = time.monotonic() + 30
        while answers(port, "/healthz") != 200:
            assert time.monotonic() < deadline, "the worker never listened"
            time.sleep(0.05)
        assert answers(port, "/readyz") == 503
        assert answers(port, "/metrics") == 200
        assert status(valkey) == "queued"
    finally:
        process.kill()
        process.wait()


def test_a_stopping_worker_is_listening_until_its_attempts_have_ended(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    submit(valkey)
    port = free_port()
    with worker_process(
        valkey_url, engine.url, port, WORKER_SHUTDOWN_TIMEOUT="3"
    ) as process:
        deadline = time.monotonic() + 30
        while status(valkey) != "running":
            assert time.monotonic() < deadline, "the job was not taken"
            time.sleep(0.05)

        process.terminate()
        time.sleep(1.5)

        assert answers(port, "/healthz") == 200
        assert running_attempts(port) == 1
        assert process.wait(timeout=20) == 0
        assert answers(port, "/healthz") is None


def test_the_worker_is_not_ready_while_the_job_store_is_slow_to_answer(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    async def scenario() -> None:
        async with working(settings(valkey_url, engine), ScriptedParser()) as running:
            worker = running.worker
            assert await worker.not_ready() == "the engine is not ready"
            await until(lambda: engine.asked)
            async with asyncio.timeout(5):
                while await worker.not_ready() is not None:
                    await asyncio.sleep(0.05)
            valkey.client_pause(2500)
            since = time.monotonic()
            assert await worker.not_ready() == "the job store does not answer"
            assert 0.9 <= time.monotonic() - since < 2
            async with asyncio.timeout(5):
                while await worker.not_ready() is not None:
                    await asyncio.sleep(0.05)

    play(scenario())
