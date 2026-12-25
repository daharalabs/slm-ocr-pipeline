"""The in-memory implementation served on a port of its own, and the settings
that point the tool at it."""

import socket
import threading
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

import uvicorn
from starlette.applications import Starlette

from slm_ocr_contract.memory.app import create_app
from slm_ocr_contract.outcomes import Outcome


@dataclass(frozen=True)
class Memory:
    url: str
    app: Starlette

    @property
    def jobs(self) -> int:
        """How many jobs the implementation has made."""
        return len(self.app.state.jobs)


@contextmanager
def serving(app: Starlette, listener: socket.socket | None = None) -> Generator[str]:
    """``app`` served in a thread; its base URL."""
    if listener is None:
        listener = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()
    host, port = listener.getsockname()[:2]
    while not server.started:
        time.sleep(0.01)
    try:
        yield f"http://{host}:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@contextmanager
def memory(
    outcome: Outcome = "succeeded",
    delay_before_running: float = 0.0,
    delay_before_end: float = 0.0,
) -> Generator[Memory]:
    app = create_app(
        outcome=outcome,
        delay_before_running=delay_before_running,
        delay_before_end=delay_before_end,
    )
    with serving(app) as url:
        yield Memory(url, app)


def environment(workspace: str, url: str, **changed: str) -> Mapping[str, str]:
    """The server's environment for ``url``, in the ``none`` mode unless
    ``changed`` says otherwise; the names are without their prefix."""
    variables = {"WORKSPACE": workspace, "URL": url, "AUTH": "none", **changed}
    return {f"SLM_OCR_MCP_{name}": value for name, value in variables.items() if value}
