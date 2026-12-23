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
def simulator() -> Iterator[Simulator]:
    """The running simulator, started once for the session.

    Without Docker, the tests that use it are skipped, or fail where the
    simulator is required.
    """
    reason = why_docker_is_unavailable()
    if reason is not None:
        message = f"Docker is not available, so the simulator cannot start: {reason}"
        if os.environ.get(REQUIRE_VARIABLE) == "1":
            pytest.fail(f"{message} ({REQUIRE_VARIABLE}=1)", pytrace=False)
        pytest.skip(message)
    with running_simulator() as running:
        yield running


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Before `-m` deselects anything, mark every test that uses the fixture.
    for item in items:
        if isinstance(item, pytest.Function) and "simulator" in item.fixturenames:
            item.add_marker(pytest.mark.simulator)
