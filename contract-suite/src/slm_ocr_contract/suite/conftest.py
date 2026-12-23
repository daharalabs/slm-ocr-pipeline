"""The options of the contract suite, and the client it reaches the target with."""

from collections.abc import Iterator
from typing import cast

import httpx
import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("contract", "the contract suite")
    group.addoption("--base-url", help="Where the target under test is served.")
    group.addoption(
        "--header",
        action="append",
        default=[],
        metavar="NAME:VALUE",
        help="A header to send with every request, such as one the target's "
        "perimeter asks for. Repeatable.",
    )


def _headers(config: pytest.Config) -> list[str]:
    return cast("list[str]", config.getoption("--header"))


def pytest_configure(config: pytest.Config) -> None:
    if not config.getoption("--base-url"):
        raise pytest.UsageError("the contract suite needs --base-url")
    for header in _headers(config):
        name, colon, _ = header.partition(":")
        if not colon or not name.strip():
            # The value may be a secret, so it is not repeated here.
            raise pytest.UsageError("--header takes NAME:VALUE")


@pytest.fixture(scope="session")
def client(pytestconfig: pytest.Config) -> Iterator[httpx.Client]:
    """A client of the target under test."""
    headers: list[tuple[str, str]] = []
    for header in _headers(pytestconfig):
        name, _, value = header.partition(":")
        headers.append((name.strip(), value.strip()))
    with httpx.Client(
        base_url=cast("str", pytestconfig.getoption("--base-url")),
        headers=headers,
        # A document at the size limit over a slow link takes a while.
        timeout=120,
    ) as client:
        yield client
