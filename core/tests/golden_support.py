"""Comparing what the code makes with a committed golden file."""

from pathlib import Path


def check_golden(path: Path, made: str, *, update: bool) -> None:
    """Fail unless ``path`` holds ``made``. With ``update``, write it instead;
    without, no file is written."""
    if update:
        path.write_bytes(made.encode())
        return
    assert path.is_file(), f"{path} is missing: run pytest with --update-golden"
    # Bytes, so that a line ending is compared like any other character.
    assert made == path.read_bytes().decode(), (
        f"{path} differs: run pytest with --update-golden and read the diff"
    )
