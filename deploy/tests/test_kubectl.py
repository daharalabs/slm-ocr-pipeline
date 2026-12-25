"""``kubectl`` as ``slm_kube`` runs it. A password among its arguments must not
reach a terminal or a CI log through an error."""

import subprocess
import traceback
from pathlib import Path
from typing import Any

import pytest

from slm_kube import cluster, tools

AUTH = "0123456789abcdef-password"
# The two ways a password is among the arguments: ``valkey-cli`` reads the
# variable, ``valkey-benchmark`` takes the flag.
COMMANDS = [
    ("exec", "valkey-0", "--", "env", f"VALKEYCLI_AUTH={AUTH}", "valkey-cli"),
    ("exec", "bench", "--", "valkey-benchmark", "--user", "api", "-a", AUTH),
]


@pytest.fixture(autouse=True)
def no_download(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools, "kubectl", lambda: Path("kubectl"))


def _printed(error: BaseException) -> str:
    return "".join(traceback.format_exception(error))


@pytest.mark.parametrize("arguments", COMMANDS)
def test_a_failing_command_hides_its_password(
    monkeypatch: pytest.MonkeyPatch, arguments: tuple[str, ...]
) -> None:
    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, "", f"refused: {AUTH}")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError) as raised:
        cluster.kubectl(*arguments)
    assert AUTH not in _printed(raised.value)
    assert "[redacted]" in str(raised.value)
    assert f"kubectl {arguments[0]} {arguments[1]}" in str(raised.value)


@pytest.mark.parametrize("check", [True, False])
@pytest.mark.parametrize("arguments", COMMANDS)
def test_a_command_that_takes_too_long_hides_its_password(
    monkeypatch: pytest.MonkeyPatch, arguments: tuple[str, ...], check: bool
) -> None:
    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(command, 5)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        cluster.kubectl(*arguments, check=check, timeout=5)
    assert AUTH not in _printed(raised.value)
    assert AUTH not in repr(raised.value.cmd)
    assert "[redacted]" in str(raised.value)
