"""Runs the engine **simulator** for tests: the services in ``compose.yaml``."""

import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Generator, Mapping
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
    url: str,
    body: object | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30,
) -> Response:
    """GET ``url``, or POST ``body`` to it as JSON.

    An error status is returned, not raised.
    """
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(  # noqa: S310 - always http on 127.0.0.1
        url, data=data, headers={"Content-Type": "application/json", **(headers or {})}
    )
    try:
        with _opener.open(request, timeout=timeout) as response:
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

    kill: Callable[[], None]
    """Kill the service of ``url``, as an engine that dies does."""

    restart: Callable[[], str]
    """Start it again and give its URL, once it answers ready."""

    def gauge(self, name: str) -> float:
        """The value of the gauge ``vllm:<name>`` of ``url``."""
        metrics = send(f"{self.url}/metrics").body.decode()
        found = re.search(rf"^vllm:{name}\{{[^}}]*\}} (\S+)$", metrics, re.MULTILINE)
        assert found is not None, metrics
        return float(found[1])

    @contextmanager
    def time_to_first_token(self, duration: str) -> Generator[None]:
        """Delay the first token of later requests to ``url``, by ``2s`` for example.

        On the way out the delay goes back to zero, and the requests that met it
        are waited for. That includes those a client gave up on, which the
        simulator does not cancel. So leaving takes as long as the delay, and no
        later test meets it.
        """
        seconds = _seconds(duration)
        self._set_time_to_first_token(duration)
        try:
            yield
        finally:
            self._set_time_to_first_token("0s")
            self._wait_for_delayed_requests(seconds)

    def _wait_for_delayed_requests(self, delay: float) -> None:
        # A request running at the reset ends within `delay`, and those queued
        # behind it then start without one. `num_requests_running` cannot say when
        # that is: the simulator can lose updates to it, and it then stays wrong.
        time.sleep(delay + 0.2)
        deadline = time.monotonic() + 5
        while (waiting := self.gauge("num_requests_waiting")) > 0:
            if time.monotonic() > deadline:
                raise RuntimeError(
                    f"{waiting:g} requests are still waiting for a slot, more than "
                    f"{delay + 5:g} s after the {delay:g} s delay was reset"
                )
            time.sleep(0.05)

    def _set_time_to_first_token(self, duration: str) -> None:
        response = send(
            f"{self.url}/admin/config", {"latencies": {"time-to-first-token": duration}}
        )
        if response.status != 200:
            raise RuntimeError(
                f"/admin/config answered {response.status}: {response.body!r}"
            )


def _seconds(duration: str) -> float:
    """A duration such as ``2s`` or ``500ms``, in seconds."""
    found = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s)", duration)
    if found is None:
        raise ValueError(f"give the duration in s or ms, not as {duration!r}")
    return float(found[1]) / (1000 if found[2] == "ms" else 1)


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
def running_simulator(*overrides: Path) -> Generator[Simulator]:
    """Start the services on free ports and remove them afterwards.

    ``overrides`` are Compose files applied on top of ``compose.yaml``. Yields once
    both services answer ``/health/ready``.
    """
    docker = shutil.which("docker")
    assert docker is not None
    # A project of its own, so that a test run never stops `just sim`, or the
    # other way round.
    project = f"slm-ocr-sim-test-{uuid.uuid4().hex[:8]}"
    # Empty ports are free ports.
    environment = {**os.environ, "SLM_OCR_SIM_PORT": "", "SLM_OCR_SIM_STRICT_PORT": ""}

    files = [
        part for path in (COMPOSE_FILE, *overrides) for part in ("--file", str(path))
    ]

    def compose(*arguments: str) -> str:
        result = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [
                docker,
                "compose",
                *files,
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
            if exited := compose("ps", "--status", "exited", "--services").split():
                raise RuntimeError(f"exited at startup: {', '.join(exited)}")
            if time.monotonic() > deadline:
                raise RuntimeError(f"the simulator at {url} was not ready in 60 s")
            time.sleep(0.1)

    def last_logs() -> str:
        try:
            return compose("logs", "--tail", "50")
        except RuntimeError as error:
            return str(error)  # Reported below the failure that led here.

    def kill() -> None:
        compose("kill", "simulator")

    def restart() -> str:
        compose("start", "simulator")
        url = base_url("simulator")
        wait_until_ready(url)
        return url

    try:
        # A failed start has its reason only in the container logs, which `down`
        # removes, so they go into the error.
        try:
            compose("up", "--detach")
            simulator = Simulator(
                url=base_url("simulator"),
                strict_url=base_url("simulator-strict"),
                kill=kill,
                restart=restart,
            )
            wait_until_ready(simulator.url)
            wait_until_ready(simulator.strict_url)
        except RuntimeError as error:
            raise RuntimeError(f"{error}\n{last_logs()}") from error
        yield simulator
    finally:
        compose("down", "--remove-orphans", "--timeout", "5")
