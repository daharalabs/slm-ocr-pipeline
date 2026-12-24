"""The job store's server for the worker's tests, Valkey, and the engine
**simulator**, both started from ``compose.yaml``, and the layout model's
weights.

Without Docker or the weights those tests are skipped. With
``SLM_OCR_REQUIRE_VALKEY=1``, ``SLM_OCR_REQUIRE_SIMULATOR=1`` and
``SLM_OCR_REQUIRE_LAYOUT_MODEL=1``, as in CI, they fail instead.
"""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from layout_model_support import REQUIRE_LAYOUT_MODEL_VARIABLE
from loop_support import Engine, running_engine
from simulator_support import (
    REQUIRE_VARIABLE,
    Simulator,
    running_simulator,
    why_docker_is_unavailable,
)
from slm_ocr.pipeline import models
from valkey_support import client_of, require_docker, running_valkey
from worker_support import MAXMEMORY, Server

# The worst cases take minutes, so only `just parse-limits` collects them. They
# are left out rather than skipped: with the simulator required, no test that
# needs it may be skipped.
collect_ignore = (
    []
    if os.environ.get("SLM_OCR_MEASURE_PARSE") == "1"
    else ["test_parse_job_limits.py"]
)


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


# The simulator's and the weights' fixtures have the names they have for the
# core's tests, whose hook marks by them the tests that need Docker or the model.


@pytest.fixture(scope="session")
def docker() -> None:
    """Docker, to run the simulator with."""
    reason = why_docker_is_unavailable()
    if reason is not None:
        message = f"Docker is not available, so the simulator cannot start: {reason}"
        if os.environ.get(REQUIRE_VARIABLE) == "1":
            pytest.fail(f"{message} ({REQUIRE_VARIABLE}=1)", pytrace=False)
        pytest.skip(message)


@pytest.fixture(scope="session")
def simulator(docker: None) -> Iterator[Simulator]:
    """The running simulator, started once for the session."""
    with running_simulator() as running:
        yield running


@pytest.fixture(scope="session")
def layout_weights() -> Path:
    """The directory of the layout model's weights (``just fetch-models``)."""
    try:
        return models.check_layout_model()
    except models.MissingWeightsError as error:
        if os.environ.get(REQUIRE_LAYOUT_MODEL_VARIABLE) == "1":
            pytest.fail(f"{error} ({REQUIRE_LAYOUT_MODEL_VARIABLE}=1)", pytrace=False)
        pytest.skip(str(error))
