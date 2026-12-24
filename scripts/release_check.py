"""Check a release tag and print the title of its release.

    python3 scripts/release_check.py vX.Y.Z

Run at the repository root with the tagged commit checked out. The tag must be
annotated, the first line of its message (the title) must start with the tag's
name, and, as committed, `core/pyproject.toml`, `services/worker/pyproject.toml`
and every `Cargo.toml` with a version of its own must hold the tag's version. The
title goes to standard output; everything else goes to standard error, failures
as GitHub Actions annotations.

Only the standard library is used, so the release workflow needs no
environment to run it.
"""

import io
import re
import subprocess
import sys
import tomllib
from pathlib import PurePosixPath
from typing import Any


def git(*arguments: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed subcommands, no shell
        ["git", *arguments],  # noqa: S607 - whichever git is installed
        check=True,
        stdout=subprocess.PIPE,
        encoding="utf-8",
    ).stdout.removesuffix("\n")


def read_title(tag: str) -> str:
    """The first line of the annotated tag's message, or a `ValueError` saying
    what is wrong."""
    ref = f"refs/tags/{tag}"
    # The type of the object the ref names, not of the commit behind it: a
    # lightweight tag would pass the commit's subject off as its own.
    kind, _, rest = git(
        "for-each-ref",
        "--format=%(objecttype)%00%(contents:subject)%00%(contents)",
        ref,
    ).partition("\0")
    if kind != "tag":
        raise ValueError(
            f"{tag} is not an annotated tag. Create it with: "
            f'git tag -a {tag} -m "{tag}: milestone N, <name>"'
        )
    # Git's subject is the whole first paragraph, its lines joined by spaces.
    # `contents` is the message as written, then any signature.
    subject, _, message = rest.partition("\0")
    if subject.rstrip() != message.lstrip("\n").partition("\n")[0].rstrip():
        raise ValueError(
            f"the first paragraph of the message of {tag} spans more than one "
            "line. The first line is the title: leave a blank line before any body."
        )
    if not re.fullmatch(rf"{re.escape(tag)}([: ].*)?", subject):
        raise ValueError(
            f"the subject of the tag is '{subject}'; it must start with {tag}, "
            "followed by a colon or a space, or be the tag's name alone."
        )
    # The versions are read from HEAD, so it must be the tag's commit.
    if git("rev-parse", f"{ref}^{{commit}}") != git("rev-parse", "HEAD"):
        raise ValueError(f"{tag} does not point at the checked-out commit.")
    return subject


def committed_toml(path: str) -> dict[str, Any]:
    return tomllib.loads(git("show", f"HEAD:{path}"))


def declared_versions() -> list[tuple[str, str]]:
    """Each versioned file, with the version it holds at HEAD. The working tree
    is not read: an uncommitted change is not part of the tag."""
    found = [
        (path, committed_toml(path)["project"]["version"])
        for path in ("core/pyproject.toml", "services/worker/pyproject.toml")
    ]
    files = git("ls-tree", "-r", "-z", "--name-only", "HEAD").split("\0")
    for path in (f for f in files if PurePosixPath(f).name == "Cargo.toml"):
        manifest = committed_toml(path)
        for table in (manifest, manifest.get("workspace", {})):
            version = table.get("package", {}).get("version")
            # `version.workspace = true` is a table: the version it takes is
            # checked in the workspace's own manifest.
            if isinstance(version, str):
                found.append((path, version))
    return found


def main(arguments: list[str]) -> int:
    if len(arguments) != 1:
        print("usage: release_check.py vX.Y.Z", file=sys.stderr)
        return 2
    tag = arguments[0]
    try:
        title = read_title(tag)
    except ValueError as problem:
        print(f"::error::{problem}", file=sys.stderr)
        return 1
    want = tag.removeprefix("v")
    versions = declared_versions()
    wrong = [(path, version) for path, version in versions if version != want]
    for path, version in wrong:
        print(
            f"::error file={path}::version is {version}, but the tag is {tag}.",
            file=sys.stderr,
        )
    if wrong:
        return 1
    print(f"version {want}: {', '.join(p for p, _ in versions)}", file=sys.stderr)
    # The workflow and the tests read UTF-8; a pipe's default is not always it.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore[reportUnknownMemberType]
    print(title)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
