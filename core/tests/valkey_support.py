"""Runs the job store's server, Valkey, for tests: the service in
``compose.yaml``, on a free port and in a Compose project of its own."""

import os
import shutil
import socket
import subprocess
import time
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
import redis

from simulator_support import why_docker_is_unavailable

COMPOSE_FILE = Path(__file__).resolve().parents[2] / "compose.yaml"

# Set to 1, as CI does, to fail rather than skip without Docker.
REQUIRE_VARIABLE = "SLM_OCR_REQUIRE_VALKEY"


def client_of(url: str) -> redis.Redis:
    """A client of the server at ``url``, which answers in text."""
    # redis-py leaves the types of some keyword arguments unannotated.
    return redis.Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        url, decode_responses=True
    )


@dataclass(frozen=True)
class Valkey:
    """A Valkey that is running, which a test can stop and start again."""

    url: str
    stop: Callable[[], None]
    start: Callable[[], None]
    """Returns once the server answers, with what it held when it was stopped."""


@contextmanager
def running_valkey() -> Generator[str]:
    """The URL of a Valkey that is started here and removed afterwards."""
    with _valkey("") as server:
        yield server.url


@contextmanager
def restartable_valkey() -> Generator[Valkey]:
    """A Valkey of its own, on a port that it keeps when stopped and started."""
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    with _valkey(str(port)) as server:
        yield server


@contextmanager
def _valkey(port: str) -> Generator[Valkey]:
    """A Valkey on ``port``, a free one if it is empty."""
    docker = shutil.which("docker")
    assert docker is not None
    project = f"slm-ocr-valkey-test-{uuid.uuid4().hex[:8]}"
    environment = {**os.environ, "SLM_OCR_VALKEY_PORT": port}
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

    def wait_until_answering(url: str) -> None:
        deadline = time.monotonic() + 60
        with client_of(url) as client:
            while True:
                try:
                    client.ping()  # pyright: ignore[reportUnknownMemberType]
                    return
                # A server still loading what it held answers BusyLoadingError,
                # which is a ConnectionError too.
                except redis.ConnectionError:
                    if time.monotonic() > deadline:
                        logs = compose("logs", "--tail", "50", "valkey")
                        raise RuntimeError(
                            f"Valkey at {url} was not ready in 60 s:\n{logs}"
                        ) from None
                    time.sleep(0.05)

    try:
        compose("up", "--detach", "valkey")
        url = f"redis://{compose('port', 'valkey', '6379').strip()}"
        wait_until_answering(url)

        def stop() -> None:
            compose("stop", "--timeout", "5", "valkey")

        def start() -> None:
            compose("start", "valkey")
            wait_until_answering(url)

        yield Valkey(url, stop, start)
    finally:
        compose("down", "--volumes", "--remove-orphans", "--timeout", "5")


def require_docker() -> None:
    """Skip the test without Docker, or fail it where Valkey is required."""
    reason = why_docker_is_unavailable()
    if reason is not None:
        message = f"Docker is not available, so Valkey cannot start: {reason}"
        if os.environ.get(REQUIRE_VARIABLE) == "1":
            pytest.fail(f"{message} ({REQUIRE_VARIABLE}=1)", pytrace=False)
        pytest.skip(message)
