"""The job store's server for the stand-in worker's tests: Valkey, started from
``compose.yaml`` on a free port and in a Compose project of its own.

Without Docker those tests are skipped. With ``SLM_OCR_REQUIRE_VALKEY=1``, as in
CI, they fail instead.
"""

import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import redis

from simulator_support import why_docker_is_unavailable

COMPOSE_FILE = Path(__file__).resolve().parents[2] / "compose.yaml"

# Set to 1, as CI does, to fail rather than skip without Docker.
REQUIRE_VARIABLE = "SLM_OCR_REQUIRE_VALKEY"


def _client(url: str) -> redis.Redis:
    """A client of the server at ``url``, which answers in text."""
    # redis-py leaves the types of some keyword arguments unannotated.
    return redis.Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        url, decode_responses=True
    )


@contextmanager
def _running_valkey() -> Generator[str]:
    """The URL of a Valkey that is started here and removed afterwards."""
    docker = shutil.which("docker")
    assert docker is not None
    project = f"slm-ocr-valkey-test-{uuid.uuid4().hex[:8]}"
    # An empty port is a free port.
    environment = {**os.environ, "SLM_OCR_VALKEY_PORT": ""}
    environment.pop("SLM_OCR_VALKEY_MAXMEMORY", None)

    def compose(*arguments: str) -> str:
        result = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [
                docker,
                "compose",
                "--profile",
                "valkey",
                "--file",
                str(COMPOSE_FILE),
                "--project-name",
                project,
                *arguments,
            ],
            env=environment,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"`docker compose {' '.join(arguments)}` failed:\n{result.stderr}"
            )
        return result.stdout

    try:
        compose("up", "--detach", "valkey")
        url = f"redis://{compose('port', 'valkey', '6379').strip()}"
        deadline = time.monotonic() + 60
        with _client(url) as client:
            while True:
                try:
                    client.ping()  # pyright: ignore[reportUnknownMemberType]
                    break
                except redis.ConnectionError:
                    if time.monotonic() > deadline:
                        logs = compose("logs", "--tail", "50", "valkey")
                        raise RuntimeError(
                            f"Valkey at {url} was not ready in 60 s:\n{logs}"
                        ) from None
                    time.sleep(0.05)
        yield url
    finally:
        compose("down", "--volumes", "--remove-orphans", "--timeout", "5")


@pytest.fixture(scope="session")
def valkey_url() -> Iterator[str]:
    """The URL of the server, started once for the session."""
    reason = why_docker_is_unavailable()
    if reason is not None:
        message = f"Docker is not available, so Valkey cannot start: {reason}"
        if os.environ.get(REQUIRE_VARIABLE) == "1":
            pytest.fail(f"{message} ({REQUIRE_VARIABLE}=1)", pytrace=False)
        pytest.skip(message)
    with _running_valkey() as url:
        yield url


@pytest.fixture
def valkey(valkey_url: str) -> Iterator[redis.Redis]:
    """A connection of the test's own to the server, which starts empty."""
    with _client(valkey_url) as client:
        client.flushall()  # pyright: ignore[reportUnknownMemberType]
        yield client
