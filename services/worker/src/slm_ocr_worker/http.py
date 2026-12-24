"""The worker's HTTP listener (C84): ``GET /healthz``, ``GET /readyz`` and ``GET
/metrics``, on the event loop with the rest of the worker, over the standard
library's ``asyncio`` server (``docs/worker.md``).

It serves probes and a scraper, and nothing else, so it takes one request on a
connection and closes it. What a client can make it read is bounded, and how
long it waits for one too.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from http import HTTPStatus

from slm_ocr_worker.metrics import CONTENT_TYPE

logger = logging.getLogger("slm_ocr_worker")

# Bytes: the longest request line, and the longest request line and headers
# together.
_MAX_LINE = 8 * 1024
_MAX_HEAD = 16 * 1024
# Seconds: how long a client has to send its request, and then to take the
# answer.
_WITHIN = 1.0

_TEXT = "text/plain; charset=utf-8"


@dataclass(frozen=True)
class Answer:
    """What a request is answered with."""

    status: int
    body: str | bytes
    content_type: str = _TEXT


Route = Callable[[], Awaitable[Answer]]
"""What answers a ``GET`` of one path."""


def routes(
    not_ready: Callable[[], Awaitable[str | None]], exposition: Callable[[], bytes]
) -> dict[str, Route]:
    """The worker's endpoints: ``not_ready`` says why it is not ready, or
    ``None``, and ``exposition`` answers its metrics."""

    async def healthz() -> Answer:
        # That the event loop answers is all that liveness says.
        return Answer(HTTPStatus.OK, "OK\n")

    async def readyz() -> Answer:
        why_not = await not_ready()
        if why_not is None:
            return Answer(HTTPStatus.OK, "OK\n")
        return Answer(HTTPStatus.SERVICE_UNAVAILABLE, f"not ready: {why_not}\n")

    async def metrics() -> Answer:
        return Answer(HTTPStatus.OK, exposition(), CONTENT_TYPE)

    return {"/healthz": healthz, "/readyz": readyz, "/metrics": metrics}


class ListenError(Exception):
    """There is no address to listen on. The message says which was asked."""


class _RefusedError(Exception):
    """A request that is answered with ``status`` without being read further."""

    def __init__(self, status: HTTPStatus) -> None:
        super().__init__(status)
        self.status = status


async def _line(reader: asyncio.StreamReader, too_long: HTTPStatus) -> bytes:
    try:
        return await reader.readuntil(b"\n")
    except asyncio.LimitOverrunError:
        raise _RefusedError(too_long) from None


async def _request(reader: asyncio.StreamReader) -> tuple[str, str]:
    """The method and the path of the request on ``reader``, once its headers,
    which say nothing that matters here, have been read."""
    first = await _line(reader, HTTPStatus.REQUEST_URI_TOO_LONG)
    parts = first.decode("latin-1").split()
    if len(parts) != 3 or not parts[2].startswith("HTTP/"):
        raise _RefusedError(HTTPStatus.BAD_REQUEST)
    size = len(first)
    while (
        header := await _line(reader, HTTPStatus.REQUEST_HEADER_FIELDS_TOO_LARGE)
    ) not in (
        b"\r\n",
        b"\n",
    ):
        size += len(header)
        if size > _MAX_HEAD:
            raise _RefusedError(HTTPStatus.REQUEST_HEADER_FIELDS_TOO_LARGE)
    method, target, _ = parts
    return method, target.partition("?")[0]


def _plain(status: HTTPStatus) -> Answer:
    return Answer(status, f"{status.phrase}\n")


def _written(answer: Answer) -> bytes:
    body = answer.body.encode() if isinstance(answer.body, str) else answer.body
    status = HTTPStatus(answer.status)
    head = [
        f"HTTP/1.1 {status.value} {status.phrase}",
        f"Content-Type: {answer.content_type}",
        f"Content-Length: {len(body)}",
        "Connection: close",
    ]
    if status is HTTPStatus.METHOD_NOT_ALLOWED:
        head.append("Allow: GET")
    return "\r\n".join([*head, "", ""]).encode() + body


async def _converse(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    routes: Mapping[str, Route],
) -> None:
    """Read one request and answer it."""
    try:
        async with asyncio.timeout(_WITHIN):
            method, path = await _request(reader)
    except _RefusedError as refused:
        answer = _plain(refused.status)
    else:
        route = routes.get(path)
        if route is None:
            answer = _plain(HTTPStatus.NOT_FOUND)
        elif method != "GET":
            answer = _plain(HTTPStatus.METHOD_NOT_ALLOWED)
        else:
            answer = await route()
    async with asyncio.timeout(_WITHIN):
        writer.write(_written(answer))
        await writer.drain()
        if answer.status >= HTTPStatus.BAD_REQUEST:
            # What was refused may not have been read to its end. A connection
            # closed with bytes unread is reset, and the answer can be lost with
            # it, so what the client is still sending is read away.
            writer.write_eof()
            while await reader.read(_MAX_LINE):
                pass


@asynccontextmanager
async def listening(
    host: str, port: int, routes: Mapping[str, Route]
) -> AsyncGenerator[list[tuple[str, int]]]:
    """Serve ``routes`` on ``host`` and ``port``, port 0 a free one, until the
    block is left. It yields the addresses listened on; ``ListenError`` if there
    is none to listen on."""
    open_: set[asyncio.Task[None]] = set()

    def ended(writer: asyncio.StreamWriter, task: asyncio.Task[None]) -> None:
        open_.discard(task)
        # What a client has not taken by now is dropped with the connection.
        if writer.transport.get_write_buffer_size():
            writer.transport.abort()
        else:
            writer.close()
        if task.cancelled():
            return
        error = task.exception()
        # A client that was too slow, or went away, is nothing to tell of.
        if error is not None and not isinstance(
            error, TimeoutError | OSError | asyncio.IncompleteReadError
        ):
            logger.error(
                "a request to the worker failed",
                extra={"error": type(error).__name__},
            )

    def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # So that ``drain`` returns only once the system has the whole answer.
        writer.transport.set_write_buffer_limits(0)
        task = asyncio.create_task(_converse(reader, writer, routes))
        open_.add(task)
        task.add_done_callback(partial(ended, writer))

    try:
        server = await asyncio.start_server(accept, host, port, limit=_MAX_LINE)
    except OSError as error:
        raise ListenError(f"cannot listen on {host}:{port}: {error}") from error
    try:
        yield [sock.getsockname()[:2] for sock in server.sockets]
    finally:
        server.close()
        for task in open_:
            task.cancel()
        await asyncio.gather(*open_, return_exceptions=True)
