"""How the worker's tests speak to its HTTP listener: a request as bytes, over a
connection of the test's own, so that a test says exactly what is sent."""

import socket
from dataclasses import dataclass

from prometheus_client.parser import text_string_to_metric_families


@dataclass(frozen=True)
class Answered:
    status: int
    headers: dict[str, str]
    """The names in lower case."""

    body: str


def free_port() -> int:
    """A port that was free a moment ago."""
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        return unused.getsockname()[1]


def ask(port: int, request: bytes, *, within: float = 10) -> bytes:
    """What the listener answers ``request`` with, read until it closes."""
    with socket.create_connection(("127.0.0.1", port), timeout=within) as connection:
        connection.sendall(request)
        answer = b""
        while part := connection.recv(65536):
            answer += part
        return answer


def parsed(answer: bytes) -> Answered:
    head, _, body = answer.decode().partition("\r\n\r\n")
    first, *lines = head.split("\r\n")
    headers = dict(line.split(": ", 1) for line in lines)
    return Answered(
        int(first.split(" ")[1]),
        {name.lower(): value for name, value in headers.items()},
        body,
    )


def get(port: int, path: str, method: str = "GET") -> Answered:
    request = f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n\r\n"
    return parsed(ask(port, request.encode()))


def samples(exposition: str) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    """Each sample of a Prometheus text exposition, by its name and its labels."""
    return {
        (sample.name, tuple(sorted(sample.labels.items()))): sample.value
        for family in text_string_to_metric_families(exposition)
        for sample in family.samples
    }
