"""Opening a resolved path on POSIX, so that nothing changed since it was resolved
can lead the open out of the workspace (C139).

The path is walked from a descriptor of the workspace, one component at a time,
following no link: a component that has become a link fails the open.
"""

import os
import sys
from pathlib import Path

if sys.platform != "win32":  # pragma: no branch
    _DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    # Non-blocking, so that the open of a FIFO does not wait for a writer.
    _FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC

    class Opener:
        """The workspace, held open as a directory descriptor."""

        # What a path cannot hold.
        FORBIDDEN: tuple[str, ...] = ("\0",)

        def __init__(self, root: Path) -> None:
            self._root = os.open(root, _DIRECTORY)

        @staticmethod
        def identity(status: os.stat_result) -> tuple[int, ...]:
            """What the name before the open and the open file must agree on: the
            file, and its change time, which linking and unlinking move."""
            return (status.st_dev, status.st_ino, status.st_ctime_ns)

        def open(
            self, resolved: Path, parts: tuple[str, ...]
        ) -> tuple[int, os.stat_result]:
            """A descriptor of the file that ``parts`` names under the
            workspace, and what the name held just before it was opened."""
            if not parts:
                return os.dup(self._root), os.fstat(self._root)
            directory = os.dup(self._root)
            try:
                for name in parts[:-1]:
                    step = os.open(name, _DIRECTORY, dir_fd=directory)
                    os.close(directory)
                    directory = step
                named = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
                return os.open(parts[-1], _FILE, dir_fd=directory), named
            finally:
                os.close(directory)
