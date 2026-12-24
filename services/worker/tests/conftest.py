"""The job store's server for the worker's tests: Valkey, started from
``compose.yaml``.

Without Docker those tests are skipped. With ``SLM_OCR_REQUIRE_VALKEY=1``, as in
CI, they fail instead.
"""

from collections.abc import Iterator

import pytest

from loop_support import Engine, running_engine
from valkey_support import client_of, require_docker, running_valkey
from worker_support import MAXMEMORY, Server


@pytest.fixture(scope="session")
def valkey_url() -> Iterator[str]:
    """The URL of the server, started once for the session."""
    require_docker()
    with running_valkey() as url:
        yield url


@pytest.fixture
def valkey(valkey_url: str) -> Iterator[Server]:
    """A connection of the test's own to the server, which starts empty and has
    its memory limit back afterwards."""
    with client_of(valkey_url) as client:
        server: Server = client
        server.flushall()
        yield server
        server.config_set("maxmemory", MAXMEMORY)


@pytest.fixture
def engine() -> Iterator[Engine]:
    """A stand-in engine that answers ``/health`` as the test says."""
    with running_engine() as running:
        yield running
