import os
from collections.abc import Iterator

import pytest

from simulator_support import (
    REQUIRE_VARIABLE,
    Simulator,
    running_simulator,
    why_docker_is_unavailable,
)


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


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Before `-m` deselects anything, mark every test that needs Docker to run the
    # simulator, directly or through the `simulator` fixture.
    for item in items:
        if isinstance(item, pytest.Function) and "docker" in item.fixturenames:
            item.add_marker(pytest.mark.simulator)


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
