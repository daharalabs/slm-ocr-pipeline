"""The worker's HTTP listener (C84): what it answers, and how little a client can
make it read or wait."""

import asyncio
import contextlib
import socket
import time
from collections.abc import Callable

import pytest

from http_support import ask, get, parsed
from slm_ocr_worker.http import Answer, listening, routes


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
