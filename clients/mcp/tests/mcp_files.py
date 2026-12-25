"""A workspace to test in, beside a folder outside it that holds a canary."""

from dataclasses import dataclass
from pathlib import Path

PDF = b"%PDF-1.7 inside"
# What a file outside the workspace holds: it must never be read or sent.
CANARY = b"%PDF-1.7 canary-outside-the-workspace"


@dataclass(frozen=True)
class Layout:
    root: Path
    outside: Path


def lay_out(base: Path) -> Layout:
    """``workspace/`` with ``inside.pdf`` and ``nested/deep/doc.pdf``, beside
    ``outside/`` with files of the same names."""
    layout = Layout(base / "workspace", base / "outside")
    for folder, content in ((layout.root, PDF), (layout.outside, CANARY)):
        (folder / "nested" / "deep").mkdir(parents=True)
        (folder / "inside.pdf").write_bytes(content)
        (folder / "nested" / "deep" / "doc.pdf").write_bytes(content)
    return layout


def link(at: Path, to: Path | str) -> None:
    """A symbolic link at ``at``; GitHub's Windows runners may make them."""
    at.symlink_to(to, target_is_directory=Path(at.parent, to).is_dir())
