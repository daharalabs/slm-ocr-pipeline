import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from layout_model_support import REQUIRE_LAYOUT_MODEL_VARIABLE
from simulator_support import (
    REQUIRE_VARIABLE,
    Simulator,
    running_simulator,
    why_docker_is_unavailable,
)
from slm_ocr.pipeline import models


@pytest.fixture(scope="session")
def docker() -> None:
    """Docker, to run the simulator with.

    Without it, the tests that use this are skipped, or fail where the simulator
    is required.
    """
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
    """The directory of the layout model's weights, in the models directory.

    Without them, the tests that use this are skipped, or fail where the model is
    required. Fetch them with ``just fetch-models``.
    """
    try:
        return models.check_layout_model()
    except models.MissingWeightsError as error:
        if os.environ.get(REQUIRE_LAYOUT_MODEL_VARIABLE) == "1":
            pytest.fail(f"{error} ({REQUIRE_LAYOUT_MODEL_VARIABLE}=1)", pytrace=False)
        pytest.skip(str(error))


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Before `-m` deselects anything, mark every test that needs Docker to run the
    # simulator, directly or through the `simulator` fixture, and every test that
    # needs the layout model's weights.
    for item in items:
        if isinstance(item, pytest.Function):
            if "docker" in item.fixturenames:
                item.add_marker(pytest.mark.simulator)
            if "layout_weights" in item.fixturenames:
                item.add_marker(pytest.mark.layout_model)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-golden",
        action="store_true",
        help="rewrite the golden files under core/tests/golden/ from what the "
        "code makes, so that a change shows in the diff",
    )


@pytest.fixture
def update_golden(pytestconfig: pytest.Config) -> bool:
    return bool(pytestconfig.getoption("--update-golden"))
