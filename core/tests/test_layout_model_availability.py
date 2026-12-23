"""What the layout model's tests do when its weights are not there.

Each test runs pytest again, with an empty models directory.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from layout_model_support import REQUIRE_LAYOUT_MODEL_VARIABLE

REPOSITORY = Path(__file__).resolve().parents[2]


def run_layout_model_tests_without_the_weights(
    models_dir: Path, require: str
) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "SLM_OCR_MODELS_DIR": str(models_dir)}
    environment[REQUIRE_LAYOUT_MODEL_VARIABLE] = require
    # Options meant for the outer run.
    environment.pop("PYTEST_ADDOPTS", None)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--no-cov",
            "-p",
            "no:cacheprovider",
            "-m",
            "layout_model",
        ],
        cwd=REPOSITORY,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize(
    ("require", "exit_code", "outcome"),
    [("", 0, " skipped"), ("1", 1, " error")],
    ids=["skipped", "required"],
)
def test_without_the_weights_the_layout_model_tests_say_how_to_get_them(
    tmp_path: Path, require: str, exit_code: int, outcome: str
) -> None:
    run = run_layout_model_tests_without_the_weights(tmp_path, require)

    assert run.returncode == exit_code, run.stdout
    assert "slm-ocr models fetch" in run.stdout
    assert outcome in run.stdout
    assert " passed" not in run.stdout
