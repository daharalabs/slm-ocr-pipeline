"""The worker's HTTP listener (C84): what it answers, and how little a client can
make it read or wait."""

import asyncio
import contextlib
import logging
import os
import socket
import sys
import time
from collections.abc import Awaitable, Callable, Generator

import pytest

from http_support import ask, get, parsed
from slm_ocr_worker.http import Answer, ListenError, listening, routes


async def _up() -> Answer:
    return Answer(200, "ok\n")


ROUTES = {"/healthz": _up}


def serving(client: Callable[[int], object]) -> None:
    """Run ``client``, given the port of a listener, beside it."""

    async def scenario() -> None:
        async with listening("127.0.0.1", 0, ROUTES) as addresses:
            [(_, port)] = addresses
            await asyncio.to_thread(client, port)

    asyncio.run(scenario(), debug=True)


def test_a_route_is_answered_and_the_connection_closed() -> None:
    def client(port: int) -> None:
        answer = get(port, "/healthz")
        assert answer.status == 200
        assert answer.body == "ok\n"
        assert answer.headers["content-length"] == "3"
        assert answer.headers["connection"] == "close"
        # A query changes nothing.
        assert get(port, "/healthz?verbose=1").status == 200

    serving(client)


def test_another_path_is_404_and_another_method_405() -> None:
    def client(port: int) -> None:
        assert get(port, "/").status == 404
        assert get(port, "/healthz/").status == 404
        assert get(port, "/jobs", "POST").status == 404
        for method in ("POST", "HEAD", "DELETE", "get"):
            refused = get(port, "/healthz", method)
            assert refused.status == 405, method
            assert refused.headers["allow"] == "GET"

    serving(client)


def test_the_answer_to_a_head_has_no_body() -> None:
    def client(port: int) -> None:
        long_header = b"x: " + b"a" * 20_000 + b"\r\n"
        for request, status, phrase in (
            (b"HEAD /healthz HTTP/1.1\r\n\r\n", 405, "Method Not Allowed"),
            (b"HEAD /nowhere HTTP/1.1\r\n\r\n", 404, "Not Found"),
            (
                b"HEAD /healthz HTTP/1.1\r\n" + long_header + b"\r\n",
                431,
                "Request Header Fields Too Large",
            ),
        ):
            answer = parsed(ask(port, request))
            assert (answer.status, answer.body) == (status, "")
            # The length of what a ``GET`` would have been sent.
            assert answer.headers["content-length"] == str(len(phrase) + 1)

    serving(client)


def test_a_connection_that_sends_nothing_is_closed_after_a_second() -> None:
    def client(port: int) -> None:
        for sent in (b"", b"GET /healthz HT", b"GET /healthz HTTP/1.1\r\n"):
            since = time.monotonic()
            assert ask(port, sent) == b""
            assert 0.9 <= time.monotonic() - since < 2, sent
        assert get(port, "/healthz").status == 200

    serving(client)


def test_a_request_line_longer_than_the_bound_is_refused() -> None:
    def client(port: int) -> None:
        for length in (9_000, 1_000_000):
            path = b"/" + b"a" * length
            answer = parsed(ask(port, b"GET " + path + b" HTTP/1.1\r\n\r\n"))
            assert answer.status == 414, length
        assert get(port, "/healthz").status == 200

    serving(client)


def test_headers_beyond_the_bound_are_refused() -> None:
    def client(port: int) -> None:
        head = b"GET /healthz HTTP/1.1\r\n"
        one_long = head + b"x: " + b"a" * 20_000 + b"\r\n\r\n"
        many = head + b"x: aaaaaaaaaaaaaaaaaaaa\r\n" * 2_000 + b"\r\n"
        for request in (one_long, many):
            assert parsed(ask(port, request)).status == 431
        assert get(port, "/healthz").status == 200

    serving(client)


def test_what_is_not_a_request_is_400() -> None:
    def client(port: int) -> None:
        for request in (b"hello\r\n\r\n", b"GET /healthz\r\n\r\n", b"\r\n\r\n"):
            assert parsed(ask(port, request)).status == 400, request
        # A client that goes away part way is left alone.
        with socket.create_connection(("127.0.0.1", port)) as gone:
            gone.sendall(b"GET /heal")
        assert get(port, "/healthz").status == 200

    serving(client)


def test_the_listener_closes_with_a_connection_still_open() -> None:
    async def scenario() -> float:
        async with listening("127.0.0.1", 0, ROUTES) as addresses:
            [(_, port)] = addresses
            _, writer = await asyncio.open_connection("127.0.0.1", port)
            await asyncio.sleep(0.1)
            since = time.monotonic()
        took = time.monotonic() - since
        writer.close()
        return took

    assert asyncio.run(scenario(), debug=True) < 0.5


def test_a_client_that_does_not_take_the_answer_is_dropped() -> None:
    async def large() -> Answer:
        return Answer(200, b"x" * 32_000_000)

    async def scenario() -> None:
        async with listening("127.0.0.1", 0, {"/large": large}) as addresses:
            [(_, port)] = addresses
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET /large HTTP/1.1\r\n\r\n")
            await asyncio.sleep(1.5)
            taken = 0
            with contextlib.suppress(ConnectionError):
                while part := await reader.read(1_000_000):
                    taken += len(part)
            assert taken < 32_000_000
            writer.close()

    asyncio.run(scenario())


def test_a_route_that_fails_is_logged_by_its_type_and_the_listener_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def failing() -> Answer:
        raise ValueError("what the error says")

    def client(port: int) -> None:
        assert ask(port, b"GET /failing HTTP/1.1\r\n\r\n") == b""
        assert get(port, "/healthz").status == 200

    async def scenario() -> None:
        routes = ROUTES | {"/failing": failing}
        async with listening("127.0.0.1", 0, routes) as addresses:
            [(_, port)] = addresses
            await asyncio.to_thread(client, port)

    asyncio.run(scenario())

    [logged] = [each for each in caplog.records if each.name == "slm_ocr_worker"]
    assert logged.getMessage() == "a request to the worker failed"
    assert vars(logged)["error"] == "ValueError"
    assert "what the error says" not in caplog.text


def test_the_worker_s_endpoints_say_what_they_are_told() -> None:
    reasons: list[str | None] = [None, "the job store does not answer"]

    async def not_ready() -> str | None:
        return reasons.pop(0)

    def client(port: int) -> None:
        assert get(port, "/healthz").status == 200
        assert get(port, "/readyz").status == 200
        unready = get(port, "/readyz")
        assert unready.status == 503
        assert unready.body == "not ready: the job store does not answer\n"
        metrics = get(port, "/metrics")
        assert metrics.status == 200
        assert metrics.headers["content-type"].startswith("text/plain; version=0.0.4")
        assert metrics.body == "# exposition\n"

    async def scenario() -> None:
        endpoints = routes(not_ready, lambda: b"# exposition\n")
        async with listening("127.0.0.1", 0, endpoints) as addresses:
            [(_, port)] = addresses
            await asyncio.to_thread(client, port)

    asyncio.run(scenario(), debug=True)


def still_open(connection: socket.socket) -> bool:
    """Whether the listener has left ``connection``, which does not block and has
    sent nothing, open."""
    try:
        return connection.recv(1) != b""
    except BlockingIOError:
        return True
    except ConnectionResetError:
        return False


def test_only_so_many_connections_are_open_and_a_probe_still_gets_in(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        async with listening("127.0.0.1", 0, ROUTES) as addresses:
            [(_, port)] = addresses
            flood = [socket.socket() for _ in range(100)]
            try:
                for each in flood:
                    each.setblocking(False)
                    await loop.sock_connect(each, ("127.0.0.1", port))
                    await asyncio.sleep(0.002)
                await asyncio.sleep(0.1)
                # The newest 32 are left, and the older ones are closed.
                left = [still_open(each) for each in flood]
                assert left == [False] * 68 + [True] * 32
                assert (await asyncio.to_thread(get, port, "/healthz")).status == 200
            finally:
                for each in flood:
                    each.close()

    asyncio.run(scenario(), debug=True)

    [logged] = [each for each in caplog.records if each.name == "slm_ocr_worker"]
    assert logged.getMessage() == (
        "more than 32 connections are open, so some are closed"
    )


@contextlib.contextmanager
def no_more_files() -> Generator[None]:
    """Leave this process no file descriptor to open."""
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    with open(os.devnull) as first:  # noqa: PTH123
        highest = first.fileno()
    resource.setrlimit(resource.RLIMIT_NOFILE, (highest + 16, hard))
    held: list[int] = []
    try:
        with contextlib.suppress(OSError):
            while True:
                held.append(os.open(os.devnull, os.O_RDONLY))
        yield
    finally:
        for each in held:
            os.close(each)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


@pytest.mark.skipif(sys.platform == "win32", reason="the worker runs on POSIX")
def test_a_connection_that_cannot_be_accepted_is_logged_once_and_accepting_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        async with listening("127.0.0.1", 0, ROUTES) as addresses:
            [(_, port)] = addresses
            with socket.socket() as waiting, no_more_files():
                # The system completes it, and the listener cannot accept it.
                waiting.connect(("127.0.0.1", port))
                await asyncio.sleep(0.3)
            assert (await asyncio.to_thread(get, port, "/healthz")).status == 200

    asyncio.run(scenario())

    logged = [each for each in caplog.records if each.levelno >= logging.WARNING]
    assert [(each.name, each.getMessage()) for each in logged] == [
        (
            "slm_ocr_worker",
            "a connection could not be accepted: [Errno 24] Too many open files",
        )
    ]


@pytest.mark.parametrize("handled", [False, True], ids=["by default", "by a handler"])
def test_what_else_the_event_loop_has_to_say_goes_where_it_went(
    caplog: pytest.LogCaptureFixture, handled: bool
) -> None:
    said: list[str] = []

    def handler(loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
        said.append(str(context["message"]))

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        before = handler if handled else None
        loop.set_exception_handler(before)
        async with listening("127.0.0.1", 0, ROUTES):
            loop.call_exception_handler({"message": "something else"})
        assert loop.get_exception_handler() is before

    asyncio.run(scenario())

    if handled:
        assert said == ["something else"]
    else:
        assert "something else" in caplog.messages


def test_an_address_that_is_no_host_name_cannot_be_listened_on() -> None:
    async def scenario() -> None:
        async with listening("a..b", 8081, ROUTES):
            raise AssertionError("listening")

    with pytest.raises(ListenError, match=r"^cannot listen on a\.\.b:8081: "):
        asyncio.run(scenario())


def held_up(release: asyncio.Event) -> dict[str, Callable[[], Awaitable[Answer]]]:
    """A route that is answered once ``release`` is set."""

    async def slow() -> Answer:
        await release.wait()
        return Answer(200, "ok\n")

    return {"/slow": slow}


async def asked(port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """A connection that has sent the whole of a request for ``/slow``."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"GET /slow HTTP/1.1\r\n\r\n")
    await writer.drain()
    await asyncio.sleep(0.01)
    return reader, writer


async def answered(
    connection: tuple[asyncio.StreamReader, asyncio.StreamWriter],
) -> bool:
    reader, writer = connection
    try:
        return (await reader.read()).startswith(b"HTTP/1.1 200 ")
    except ConnectionError:
        return False
    finally:
        writer.close()


def test_a_request_being_answered_is_not_closed_for_one_that_sent_nothing() -> None:
    async def scenario() -> None:
        release = asyncio.Event()
        async with listening("127.0.0.1", 0, held_up(release)) as addresses:
            [(_, port)] = addresses
            probe = await asked(port)
            silent: list[asyncio.StreamWriter] = []
            for _ in range(40):
                _, writer = await asyncio.open_connection("127.0.0.1", port)
                silent.append(writer)
                await asyncio.sleep(0.002)
            release.set()
            assert await answered(probe)
            for writer in silent:
                writer.close()

    asyncio.run(scenario(), debug=True)


def test_the_cap_holds_when_every_connection_has_asked() -> None:
    async def scenario() -> None:
        release = asyncio.Event()
        async with listening("127.0.0.1", 0, held_up(release)) as addresses:
            [(_, port)] = addresses
            all_ = [await asked(port) for _ in range(40)]
            release.set()
            got = [await answered(each) for each in all_]
            assert got == [False] * 8 + [True] * 32

    asyncio.run(scenario(), debug=True)
