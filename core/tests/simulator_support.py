"""Runs the engine **simulator** for tests: the services in ``compose.yaml``."""

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# The model name the simulator serves; `model` in simulator/config.yaml.
MODEL = "test/recogniser"

COMPOSE_FILE = Path(__file__).resolve().parents[2] / "compose.yaml"

# Set to 1, as CI does, to fail rather than skip when Docker is not available.
REQUIRE_VARIABLE = "SLM_OCR_REQUIRE_SIMULATOR"

# Requests to the simulator stay on this machine, whatever proxy is configured.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


def send(
    url: str, body: object | None = None, headers: Mapping[str, str] | None = None
) -> Response:
    """GET ``url``, or POST ``body`` to it as JSON.

    An error status is returned, not raised.
    """
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(  # noqa: S310 - always http on 127.0.0.1
        url, data=data, headers={"Content-Type": "application/json", **(headers or {})}
    )
    try:
        with _opener.open(request, timeout=30) as response:
            return Response(response.status, response.read())
    except urllib.error.HTTPError as error:
        with error:
            return Response(error.code, error.read())


@dataclass(frozen=True)
class Simulator:
    """The base URLs of a running simulator, such as ``http://127.0.0.1:55000``.

    ``url`` is the simulator as the project uses it. ``strict_url`` also rejects
    requests that break vLLM's request schema.
    """

    url: str
    strict_url: str

    @contextmanager
    def time_to_first_token(self, duration: str) -> Generator[None]:
        """Delay the first token of later requests to ``url``, by ``2s`` for example.

        The delay goes back to zero on the way out, so that no later test meets it.
        """
        self._set_time_to_first_token(duration)
        try:
            yield
        finally:
            self._set_time_to_first_token("0s")

    def _set_time_to_first_token(self, duration: str) -> None:
        response = send(
            f"{self.url}/admin/config", {"latencies": {"time-to-first-token": duration}}
        )
        if response.status != 200:
            raise RuntimeError(
                f"/admin/config answered {response.status}: {response.body!r}"
            )


def why_docker_is_unavailable() -> str | None:
    """Why the simulator cannot be started here, or ``None`` if it can."""
    docker = shutil.which("docker")
    if docker is None:
        return "there is no `docker` command on PATH"
    # `version` asks the daemon; `compose version` asks for the plugin.
    for arguments in (["version"], ["compose", "version"]):
        command = f"`docker {' '.join(arguments)}`"
        try:
            result = subprocess.run(  # noqa: S603 - fixed arguments, no shell
                [docker, *arguments], capture_output=True, text=True, timeout=30
            )
        except subprocess.TimeoutExpired:
            return f"{command} did not answer in 30 s"
        if result.returncode != 0:
            return f"{command} failed: {result.stderr.strip()}"
    return None


@contextmanager
def running_simulator() -> Generator[Simulator]:
    """Start the services on free ports and remove them afterwards.

    Yields once both answer ``/health/ready``.
    """
    docker = shutil.which("docker")
    assert docker is not None
    # A project of its own, so that a test run never stops `just sim`, or the
    # other way round.
    project = f"slm-ocr-sim-test-{uuid.uuid4().hex[:8]}"
    # Empty ports are free ports.
    environment = {**os.environ, "SLM_OCR_SIM_PORT": "", "SLM_OCR_SIM_STRICT_PORT": ""}

    def compose(*arguments: str) -> str:
        result = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [
                docker,
                "compose",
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

    def base_url(service: str) -> str:
        return f"http://{compose('port', service, '8000').strip()}"

    def wait_until_ready(url: str) -> None:
        deadline = time.monotonic() + 60
        while True:
            try:
                if send(f"{url}/health/ready").status == 200:
                    return
            except OSError:
                pass  # Not listening yet.
            if time.monotonic() > deadline:
                logs = compose("logs", "--tail", "50")
                raise RuntimeError(
                    f"the simulator at {url} was not ready in 60 s:\n{logs}"
                )
            time.sleep(0.1)

    try:
        compose("up", "--detach")
        simulator = Simulator(
            url=base_url("simulator"), strict_url=base_url("simulator-strict")
        )
        wait_until_ready(simulator.url)
        wait_until_ready(simulator.strict_url)
        yield simulator
    finally:
        compose("down", "--remove-orphans", "--timeout", "5")
