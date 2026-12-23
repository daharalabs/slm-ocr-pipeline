"""What the helpers in ``simulator_support.py`` promise when something goes wrong."""

from pathlib import Path

import pytest

from simulator_support import COMPOSE_FILE, running_simulator

CONFIG_FILE = COMPOSE_FILE.parent / "simulator" / "config.yaml"


@pytest.mark.usefixtures("docker")
def test_a_simulator_that_exits_at_startup_is_reported_with_its_own_error(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG_FILE.read_text() + "no-such-key: 1\n")
    config.chmod(0o644)  # The container reads it as another user.
    override = tmp_path / "compose.yaml"
    override.write_text(
        "services:\n"
        "  simulator:\n"
        "    volumes:\n"
        f"      - {config}:/etc/simulator/config.yaml:ro\n"
    )

    with pytest.raises(RuntimeError, match="no-such-key"), running_simulator(override):
        pass
