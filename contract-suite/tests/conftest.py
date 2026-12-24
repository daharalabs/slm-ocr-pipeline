"""The job store's server for the stand-in worker's tests: Valkey, started from
``compose.yaml``.

Without Docker those tests are skipped. With ``SLM_OCR_REQUIRE_VALKEY=1``, as in
CI, they fail instead.
"""

from collections.abc import Iterator

import pytest
import redis

from valkey_support import client_of, require_docker, running_valkey


@pytest.fixture(scope="session")
def valkey_url() -> Iterator[str]:
    """The URL of the server, started once for the session."""
    require_docker()
    with running_valkey() as url:
        yield url


@pytest.fixture
def valkey(valkey_url: str) -> Iterator[redis.Redis]:
    """A connection of the test's own to the server, which starts empty."""
    with client_of(valkey_url) as client:
        client.flushall()  # pyright: ignore[reportUnknownMemberType]
        yield client
