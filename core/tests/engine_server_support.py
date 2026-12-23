"""A stand-in **engine** that is a server on this machine, so that a request goes
through the HTTP libraries, and reaches a command run as a process of its own."""

import json
import socket
import sys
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


class _Server(ThreadingHTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        # A client that gave up, as at a timeout, is no fault of the stand-in,
        # and the traceback would be on the standard error of a later test.
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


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
    answer: Callable[[int, Asked], Answer],
    *,
    health: int = 200,
    get: Callable[[Asked], Answer] | None = None,
) -> Generator[EngineServer]:
    """A server that answers its chat completion number ``n``, from 0, with
    ``answer(n, asked)``, and ``GET /health`` with the status ``health``, or any
    ``GET`` with ``get(asked)`` where that is given."""
    lock = threading.Lock()
    engine = EngineServer()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            asked = self._record(b"")
            self._send(get(asked) if get else (health, {}, ""))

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

    server = _Server(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        engine.base_url = f"http://127.0.0.1:{server.server_address[1]}"
        yield engine
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


# Of the stand-in for Modal's proxy. It names the running call in a redirect.
_CALL = "__modal_function_call_id"
MODAL_HEADERS = {"modal-key": "wk-1", "modal-secret": "ws-2"}
MODAL_HEADERS_VARIABLE = "Modal-Key: wk-1\nModal-Secret: ws-2"


@contextmanager
def modal_engine_server(text: str) -> Generator[EngineServer]:
    """A stand-in for an engine behind Modal's proxy on a **cold start**: it
    refuses with 401 a request without the proxy headers, answers each question
    and completion with a 303 to the same path with a query, and answers the
    ``GET`` of that: ``/health`` with success, a completion with ``text``."""

    def admitted(asked: Asked, then: Callable[[], Answer]) -> Answer:
        if any(asked.headers.get(n) != v for n, v in MODAL_HEADERS.items()):
            return (401, {}, "modal-http: missing credentials for proxy authorization")
        return then()

    def redirected(path: str, call: str) -> Answer:
        return (303, {"Location": f"{path}?{_CALL}={call}"}, "")

    def post(number: int, asked: Asked) -> Answer:
        return admitted(asked, lambda: redirected(asked.path, f"fc-{number}"))

    def get(asked: Asked) -> Answer:
        def answer() -> Answer:
            path, _, query = asked.path.partition("?")
            if not query:
                return redirected(path, "fc-health")
            return (200, {}, "") if path == "/health" else reads(text)

        return admitted(asked, answer)

    with engine_server(post, get=get) as engine:
        yield engine
