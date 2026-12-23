"""A stand-in **engine** that is a server on this machine, so that a request goes
through the HTTP libraries, and reaches a command run as a process of its own."""

import json
import socket
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from pipeline_support import completion

# What the engine answers one request with: a status, headers and a body.
Answer = tuple[int, dict[str, str], str]


def reads(text: str) -> Answer:
    """The answer of an engine that read ``text``."""
    return (200, {}, json.dumps(completion(text)))


def closed_port_url() -> str:
    """The URL of an engine on a port that was free a moment ago and has no
    listener."""
    # It is closed rather than held, as macOS leaves a connection to a bound,
    # silent port unanswered.
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{unused.getsockname()[1]}"


@dataclass(frozen=True)
class Asked:
    """One request the engine got."""

    method: str
    path: str

    headers: Mapping[str, str]
    """The names in lower case."""

    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


@dataclass
class EngineServer:
    base_url: str = ""
    asked: list[Asked] = field(default_factory=list[Asked])

    @property
    def completions(self) -> list[Asked]:
        """The requests for a chat completion."""
        return [request for request in self.asked if request.method == "POST"]

    @property
    def served(self) -> int:
        return len(self.completions)


@contextmanager
def engine_server(
    answer: Callable[[int, Asked], Answer], *, health: int = 200
) -> Generator[EngineServer]:
    """A server that answers its chat completion number ``n``, from 0, with
    ``answer(n, asked)``, and ``GET /health`` with the status ``health``."""
    lock = threading.Lock()
    engine = EngineServer()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            self._record(b"")
            self._send((health, {}, ""))

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            with lock:
                number = engine.served
                asked = self._record(body)
            self._send(answer(number, asked))

        def _record(self, body: bytes) -> Asked:
            headers = {name.lower(): value for name, value in self.headers.items()}
            asked = Asked(self.command, self.path, headers, body)
            engine.asked.append(asked)
            return asked

        def _send(self, answered: Answer) -> None:
            status, headers, body = answered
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
