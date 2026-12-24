"""`scripts/release_check.py`, run as the release workflow runs it, in a
temporary repository."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "release_check.py"

FILES = {
    "core/pyproject.toml": '[project]\nname = "core"\nversion = "0.4.0"\n',
    "services/worker/pyproject.toml": (
        '[project]\nname = "worker"\nversion = "0.4.0"\n'
    ),
    "Cargo.toml": '[workspace]\nmembers = ["services/*"]\n',
    "services/api/Cargo.toml": '[package]\nname = "api"\nversion = "0.4.0"\n',
    "services/api-check/Cargo.toml": '[package]\nname = "check"\nversion = "0.4.0"\n',
    # Not released, so its version is not checked.
    "contract-suite/pyproject.toml": '[project]\nname = "suite"\nversion = "0.0.0"\n',
}

# Without the caller's `GIT_*` variables. Git exports `GIT_DIR` to hooks and to
# `git rebase --exec`, and it overrides `cwd`: these tests would commit to, and
# tag, the repository they are run from.
GIT_ENVIRONMENT = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "A",
    "GIT_AUTHOR_EMAIL": "a@example.invalid",
    "GIT_COMMITTER_NAME": "A",
    "GIT_COMMITTER_EMAIL": "a@example.invalid",
}


class Repository:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(exist_ok=True)
        self.git("init", "--quiet")

    def git(self, *arguments: str) -> str:
        return subprocess.run(  # noqa: S603 - git, on arguments from these tests
            ["git", *arguments],  # noqa: S607 - whichever git is installed
            cwd=self.root,
            env=GIT_ENVIRONMENT,
            check=True,
            capture_output=True,
            encoding="utf-8",
        ).stdout

    def commit(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "chore: the subject of a commit")

    def tag(self, name: str, message: str) -> None:
        self.git("tag", "--annotate", name, "--message", message)

    def check(
        self, tag: str, environment: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - this interpreter, on our script
            [sys.executable, str(SCRIPT), tag],
            cwd=self.root,
            env=GIT_ENVIRONMENT | (environment or {}),
            check=False,
            capture_output=True,
            encoding="utf-8",
        )


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    repository = Repository(tmp_path)
    repository.commit(FILES)
    return repository


@pytest.mark.parametrize(
    "subject",
    ["v0.4.0: milestone 7, Rust API", "v0.4.0 milestone 7: Rust API €", "v0.4.0"],
)
def test_the_title_is_the_subject_of_the_annotated_tag(
    repository: Repository, subject: str
) -> None:
    repository.tag("v0.4.0", f"{subject}\n\nA body, which is not part of the title.")

    result = repository.check("v0.4.0")

    assert (result.returncode, result.stdout) == (0, f"{subject}\n"), result.stderr


def test_the_checked_version_files_are_listed(repository: Repository) -> None:
    repository.tag("v0.4.0", "v0.4.0: milestone 7, Rust API")

    result = repository.check("v0.4.0")

    assert result.stderr == (
        "version 0.4.0: core/pyproject.toml, services/worker/pyproject.toml, "
        "services/api-check/Cargo.toml, services/api/Cargo.toml\n"
    )


def assert_refused(result: subprocess.CompletedProcess[str], *reasons: str) -> None:
    assert (result.returncode, result.stdout) == (1, ""), result.stderr
    assert result.stderr.startswith("::error")
    for reason in reasons:
        assert reason in result.stderr


def test_a_lightweight_tag_is_refused_even_if_the_commit_subject_would_pass(
    repository: Repository,
) -> None:
    repository.git("commit", "--amend", "--quiet", "--message", "v0.4.0: a commit")
    repository.git("tag", "v0.4.0")

    assert_refused(repository.check("v0.4.0"), "v0.4.0 is not an annotated tag")


@pytest.mark.parametrize(
    "subject",
    [
        "milestone 7, Rust API",
        "Release v0.4.0",
        "v0.3.0: milestone 3, pipeline",
        "v0.4.01: milestone 7",
        "v0.4.0.1: milestone 7",
        "v0.4.0-rc1",
    ],
)
def test_a_subject_that_does_not_start_with_the_tag_is_refused(
    repository: Repository, subject: str
) -> None:
    repository.tag("v0.4.0", subject)

    assert_refused(repository.check("v0.4.0"), "must start with v0.4.0", subject)


def test_a_tag_that_does_not_exist_is_refused(repository: Repository) -> None:
    assert_refused(repository.check("v0.4.0"), "v0.4.0 is not an annotated tag")


def test_a_tag_on_another_commit_than_the_checked_out_one_is_refused(
    repository: Repository,
) -> None:
    repository.tag("v0.4.0", "v0.4.0")
    repository.commit({"later.txt": "later\n"})

    result = repository.check("v0.4.0")

    assert_refused(result, "does not point at the checked-out commit")


@pytest.mark.parametrize(
    "path",
    [
        "core/pyproject.toml",
        "services/worker/pyproject.toml",
        "services/api/Cargo.toml",
        "services/api-check/Cargo.toml",
    ],
)
def test_a_version_that_differs_from_the_tag_is_refused(
    repository: Repository, path: str
) -> None:
    repository.commit({path: FILES[path].replace("0.4.0", "0.3.0")})
    repository.tag("v0.4.0", "v0.4.0")

    assert_refused(
        repository.check("v0.4.0"),
        f"::error file={path}::version is 0.3.0, but the tag is v0.4.0.",
    )


def test_a_version_in_the_workspace_table_is_checked(repository: Repository) -> None:
    inherited = '[package]\nname = "api"\nversion.workspace = true\n'
    repository.commit(
        {
            "Cargo.toml": FILES["Cargo.toml"]
            + '[workspace.package]\nversion = "0.3.0"\n',
            "services/api/Cargo.toml": inherited,
        }
    )
    repository.tag("v0.4.0", "v0.4.0")

    result = repository.check("v0.4.0")

    assert_refused(result, "::error file=Cargo.toml::version is 0.3.0")
    assert "services/api/Cargo.toml" not in result.stderr


def test_a_git_dir_inherited_from_the_caller_is_left_alone(tmp_path: Path) -> None:
    other = Repository(tmp_path / "other")
    other.commit({"kept.txt": "kept\n"})

    def state() -> list[str]:
        return [
            other.git("log", "--all", "--format=%H %s"),
            other.git("tag", "--list"),
            other.git("ls-files", "--stage"),
        ]

    before = state()

    # The other tests of this file, as a hook or `git rebase --exec` in `other`
    # would run them.
    result = subprocess.run(  # noqa: S603 - this interpreter, on this file
        [
            sys.executable,
            "-m",
            "pytest",
            __file__,
            "-k",
            "not inherited",
            "--no-cov",
            "-p",
            "no:cacheprovider",
            f"--basetemp={tmp_path / 'run'}",
        ],
        cwd=SCRIPT.parents[1],
        env=os.environ
        | {
            "GIT_DIR": str(other.root / ".git"),
            "GIT_INDEX_FILE": str(other.root / ".git" / "index"),
        },
        check=False,
        capture_output=True,
        encoding="utf-8",
    )

    assert state() == before
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "message",
    [
        "v0.4.0: milestone 7, Rust API\nsecond line",
        "v0.4.0\nmilestone 7, Rust API\n\nA body.",
    ],
)
def test_a_first_paragraph_of_more_than_one_line_is_refused(
    repository: Repository, message: str
) -> None:
    # Git's subject is that whole paragraph, its lines joined by spaces.
    repository.tag("v0.4.0", message)

    assert_refused(repository.check("v0.4.0"), "v0.4.0 spans more than one line")


@pytest.mark.parametrize("path", ["core/pyproject.toml", "services/api/Cargo.toml"])
def test_a_version_bumped_but_not_committed_is_refused(
    repository: Repository, path: str
) -> None:
    repository.commit({path: FILES[path].replace("0.4.0", "0.3.0")})
    repository.tag("v0.4.0", "v0.4.0")
    (repository.root / path).write_text(FILES[path], encoding="utf-8")

    assert_refused(
        repository.check("v0.4.0"),
        f"::error file={path}::version is 0.3.0, but the tag is v0.4.0.",
    )


def test_a_crate_that_is_staged_but_not_committed_is_not_read(
    repository: Repository,
) -> None:
    repository.tag("v0.4.0", "v0.4.0")
    manifest = repository.root / "services/new/Cargo.toml"
    manifest.parent.mkdir()
    manifest.write_text('[package]\nname = "new"\nversion = "0.0.1"\n', "utf-8")
    repository.git("add", "--all")

    result = repository.check("v0.4.0")

    assert result.returncode == 0, result.stderr


def test_the_title_is_printed_as_utf_8_whatever_the_encoding_of_stdout(
    repository: Repository,
) -> None:
    repository.tag("v0.4.0", "v0.4.0: milestone 7, Rust API €")

    # As a piped Python writes on Windows.
    result = repository.check("v0.4.0", {"PYTHONIOENCODING": "cp1252"})

    assert result.stdout == "v0.4.0: milestone 7, Rust API €\n", result.stderr
