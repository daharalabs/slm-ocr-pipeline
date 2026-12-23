"""No test contacts Modal, or reads the machine's Modal profile or ledger.

The two variables are set before any test module imports ``modal``, which reads
them; processes the tests start inherit them.
"""

import os
from pathlib import Path

import pytest

os.environ["MODAL_CONFIG_PATH"] = os.devnull + "/no-modal-config.toml"
# Port 9 (discard) has no listener.
os.environ["MODAL_SERVER_URL"] = "http://127.0.0.1:9"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home directory of the test's own, so no test can touch the real ledger."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home
