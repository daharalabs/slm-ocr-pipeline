"""The tag that `scripts/images.py` gives the images it builds (C93), in a
temporary repository."""

import os
import subprocess
from pathlib import Path

import pytest

import images

# Without the caller's `GIT_*` variables, which override `cwd` (as in
# test_release_check.py).
GIT_ENVIRONMENT = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "A",
    "GIT_AUTHOR_EMAIL": "a@example.invalid",
    "GIT_COMMITTER_NAME": "A",
    "GIT_COMMITTER_EMAIL": "a@example.invalid",
}


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(  # noqa: S603 - git, on arguments from these tests
        ["git", *arguments],  # noqa: S607 - whichever git is installed
        cwd=root,
        env=GIT_ENVIRONMENT,
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout.strip()


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    _git(tmp_path, "init", "--quiet")
    (tmp_path / ".gitignore").write_text("target/\n", encoding="utf-8")
    (tmp_path / "source").write_text("one\n", encoding="utf-8")
    _git(tmp_path, "add", "--all")
    _git(tmp_path, "commit", "--quiet", "--message", "one")
    return tmp_path


def test_a_clean_tree_is_tagged_with_its_commit(repository: Path) -> None:
    (repository / "target").mkdir()
    (repository / "target" / "built").write_text("ignored\n", encoding="utf-8")

    assert images.tag(repository) == _git(repository, "rev-parse", "HEAD")[:12]


@pytest.mark.parametrize("name", ["source", "a-new-file"])
def test_a_tree_with_changes_is_tagged_dirty(repository: Path, name: str) -> None:
    (repository / name).write_text("two\n", encoding="utf-8")

    commit = _git(repository, "rev-parse", "HEAD")[:12]
    assert images.tag(repository) == f"{commit}-dirty"
