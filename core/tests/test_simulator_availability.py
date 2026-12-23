"""What the simulator tests do when Docker cannot be reached.

Each test runs pytest again, against a daemon that does not exist, so these
need no Docker of their own.
"""

import os
import subprocess
import sys
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]


def run_simulator_tests_without_docker(
    require: str,
) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "DOCKER_HOST": "unix:///nonexistent"}
    environment["SLM_OCR_REQUIRE_SIMULATOR"] = require
    # Options meant for the outer run, and a context that would name a daemon.
    for name in ("PYTEST_ADDOPTS", "DOCKER_CONTEXT"):
        environment.pop(name, None)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--no-cov",
            "-p",
            "no:cacheprovider",
            "-m",
            "simulator",
        ],
        cwd=REPOSITORY,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_simulator_tests_are_skipped_with_the_reason_when_docker_is_unreachable() -> (
    None
):
    run = run_simulator_tests_without_docker(require="")

    assert run.returncode == 0, run.stdout
    assert "Docker is not available, so the simulator cannot start" in run.stdout
    assert " skipped" in run.stdout
    assert " passed" not in run.stdout


def test_simulator_tests_fail_instead_when_the_simulator_is_required() -> None:
    run = run_simulator_tests_without_docker(require="1")

    assert run.returncode == 1, run.stdout
    assert "Docker is not available, so the simulator cannot start" in run.stdout
    assert " skipped" not in run.stdout
