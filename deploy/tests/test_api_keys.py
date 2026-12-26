"""The gateway's API keys (C133 of ``plans/milestone-12-gateway.md``): how one is
made, and that ``gitleaks`` with the project's configuration finds one committed.
Every key here is made as the test runs, so the repository holds none."""

import base64
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from slm_kube import api_keys, pins, tools

ROOT = Path(__file__).resolve().parents[2]
CONFIGURATION = ROOT / ".gitleaks.toml"
DEPLOY = ROOT / "deploy"


def test_a_key_is_the_prefix_and_32_random_bytes_in_base64url() -> None:
    key = api_keys.new_key()
    assert re.fullmatch(r"slmocr_[A-Za-z0-9_-]{43}", key)
    assert len(base64.urlsafe_b64decode(key.removeprefix("slmocr_") + "=")) == 32
    assert api_keys.new_key() != key


def _keys_new(client: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - this interpreter, no shell
        [sys.executable, "-m", "slm_kube", "keys", "new", client],
        cwd=DEPLOY,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_keys_new_prints_the_key_and_nothing_else() -> None:
    ran = _keys_new("partner.2027-01")
    assert ran.returncode == 0, ran.stderr
    # No newline, which would become part of a key copied into the Secret.
    assert re.fullmatch(r"slmocr_[A-Za-z0-9_-]{43}", ran.stdout)
    # What to do with it names the client and the Secret, and not the key.
    assert "partner.2027-01" in ran.stderr
    assert "gateway-api-keys" in ran.stderr
    assert ran.stdout not in ran.stderr


@pytest.mark.parametrize(
    "client", ["", ".", "..", "a b", "a/b", "a\n", "é", "a" * 254, ".hidden"]
)
def test_keys_new_refuses_a_client_that_a_secret_cannot_name(client: str) -> None:
    ran = _keys_new(client)
    assert ran.returncode != 0
    assert ran.stdout == ""


# gitleaks, with the project's configuration.


def _git(repository: Path, *arguments: str) -> None:
    git = shutil.which("git")
    assert git
    subprocess.run(  # noqa: S603 - no shell
        [
            git,
            "-C",
            str(repository),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *arguments,
        ],
        check=True,
        capture_output=True,
    )


def _found(tmp_path: Path, text: str, *arguments: str) -> list[str]:
    """The rules that ``gitleaks`` reports for a repository whose one commit
    holds ``text``."""
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init", "--quiet")
    (repository / "notes.txt").write_text(text + "\n", encoding="utf-8")
    _git(repository, "add", "notes.txt")
    _git(repository, "commit", "--quiet", "--message", "notes")
    report = tmp_path / "report.json"
    ran = subprocess.run(  # noqa: S603 - the pinned gitleaks, no shell
        [
            str(tools.gitleaks()),
            "git",
            "--redact",
            "--no-banner",
            "--report-format=json",
            f"--report-path={report}",
            *arguments,
            str(repository),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert ran.returncode in (0, 1), ran.stderr
    rules = [leak["RuleID"] for leak in json.loads(report.read_text(encoding="utf-8"))]
    assert bool(rules) == (ran.returncode == 1), ran.stderr
    return rules


# A sentence, so that no default rule takes what follows for a secret.
_SENTENCE = "The client was given {} yesterday."


def test_the_projects_configuration_finds_a_committed_key(tmp_path: Path) -> None:
    text = _SENTENCE.format(api_keys.new_key())
    found = _found(tmp_path, text, f"--config={CONFIGURATION}")
    assert found == ["slm-ocr-api-key"]


def test_the_default_rules_alone_do_not_find_it(tmp_path: Path) -> None:
    assert _found(tmp_path, _SENTENCE.format(api_keys.new_key())) == []


def test_the_projects_configuration_keeps_the_default_rules(tmp_path: Path) -> None:
    # A token of GitHub's shape, made here, which only a default rule knows.
    token = "ghp_" + api_keys.new_key()[-43:].replace("-", "a").replace("_", "b")[:36]
    found = _found(tmp_path, _SENTENCE.format(token), f"--config={CONFIGURATION}")
    assert found == ["github-pat"]


def test_git_ignores_a_key_written_to_a_file_as_the_docs_do() -> None:
    git = shutil.which("git")
    assert git
    ran = subprocess.run(  # noqa: S603 - no shell
        [git, "check-ignore", "--quiet", "partner.api-key"], cwd=DEPLOY, check=False
    )
    assert ran.returncode == 0


def test_the_gitleaks_of_the_test_is_the_one_the_hooks_run() -> None:
    hooks = yaml.safe_load(
        (ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    )
    [repository] = [
        r for r in hooks["repos"] if r["repo"].endswith("gitleaks/gitleaks")
    ]
    text = (ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert f"rev: {repository['rev']} # frozen: v{pins.GITLEAKS_VERSION}" in text
