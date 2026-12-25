"""The workspace folder: the only place a document is read from (C139), and the
checks made on a file before it is sent (C140).

A path is resolved, refused unless it is inside the workspace, and then opened so
that nothing changed after that check can lead the open outside: on POSIX from
the workspace's own directory descriptor, one component at a time and following
no link; on Windows by checking where the opened handle really is. Nothing is
read before the opened file has passed its checks.
"""

import os
import stat
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path, PurePath

from slm_ocr_mcp.refusal import RefusedError

# Each system's opener, in a block of its own: neither is measured here, as the
# other system's runs cannot cover it.
if sys.platform == "win32":  # pragma: no cover
    from slm_ocr_mcp._open_windows import Opener
if sys.platform != "win32":  # pragma: no cover
    from slm_ocr_mcp._open_posix import Opener

# The contract's limit on a document: 10 MiB.
DOCUMENT_LIMIT = 10 * 1024 * 1024
# The first bytes of each type the contract accepts: PDF, PNG and JPEG.
_SIGNATURES = (b"%PDF-", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")


def _shown(file_path: str) -> str:
    """The path as it was given, with what would not print made visible."""
    return file_path if file_path.isprintable() else repr(file_path)


@contextmanager
def _refusing(shown: str) -> Generator[None]:
    """Turn what the system says of a path into a refusal of it."""
    try:
        yield
    except FileNotFoundError:
        raise RefusedError(f"{shown}: no such file in the workspace") from None
    except (OSError, ValueError) as error:
        # The error's own text would name the path the workspace was opened at,
        # so only the reason is kept. A ``ValueError`` is a name that the system
        # takes no file by.
        why = error.strerror if isinstance(error, OSError) else "not a file name"
        raise RefusedError(f"{shown} could not be opened: {why}") from None


class Workspace:
    """A folder, resolved once, that documents are read from."""

    def __init__(
        self,
        directory: str,
        *,
        before_open: Callable[[Path], None] | None = None,
        before_read: Callable[[Path], None] | None = None,
    ) -> None:
        """``before_open`` is called between the resolve of a path and its open,
        and ``before_read`` between the checks of the opened file and its read:
        the tests change the file system there.

        Raises ``ValueError`` if ``directory`` is not an absolute path of a
        directory.
        """
        if not Path(directory).is_absolute():
            raise ValueError("is not an absolute path")
        self.root = Path(os.path.realpath(directory))
        if not self.root.is_dir():
            raise ValueError("does not name a directory")
        self._opener = Opener(self.root)
        self._before_open = before_open
        self._before_read = before_read

    def read(self, file_path: str) -> bytes:
        """The content of the document at ``file_path``, which is relative to the
        workspace.

        Raises ``RefusedError`` if the path leads outside the workspace, or does
        not name a single-linked regular file of at most ``DOCUMENT_LIMIT`` bytes
        that begins as a PDF, a PNG or a JPEG.
        """
        shown = _shown(file_path)
        self._check_name(file_path, shown)
        with _refusing(shown):
            resolved = Path(os.path.realpath(self.root / file_path))
        if not resolved.is_relative_to(self.root):
            raise RefusedError(f"{shown} is outside the workspace")
        if self._before_open is not None:
            self._before_open(resolved)
        with _refusing(shown):
            descriptor = self._opener.open(
                resolved, resolved.relative_to(self.root).parts
            )
        try:
            data = self._read_checked(descriptor, resolved, shown)
        finally:
            os.close(descriptor)
        if not data.startswith(_SIGNATURES):
            raise RefusedError(
                f"{shown} is not a PDF, a PNG or a JPEG: its first bytes are not "
                "those of any of the three"
            )
        return data

    def _check_name(self, file_path: str, shown: str) -> None:
        if not file_path:
            raise RefusedError("the path is empty")
        # Absolute, rooted, or on a drive or a share.
        if PurePath(file_path).anchor:
            raise RefusedError(
                f"{shown} is not relative: give a path relative to the workspace"
            )
        # A NUL byte, and on Windows the colon of an alternate data stream.
        if any(character in file_path for character in Opener.FORBIDDEN):
            raise RefusedError(f"{shown} has a character that a file name cannot")

    def _read_checked(self, descriptor: int, resolved: Path, shown: str) -> bytes:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            raise RefusedError(f"{shown} is not a regular file")
        # Another name of the same file could be outside the workspace, and
        # cannot be found cheaply.
        if status.st_nlink != 1:
            raise RefusedError(
                f"{shown} has more than one hard link: copy it into the workspace"
            )
        too_large = f"{shown} is over the limit of {DOCUMENT_LIMIT} bytes"
        if status.st_size > DOCUMENT_LIMIT:
            raise RefusedError(too_large)
        if self._before_read is not None:
            self._before_read(resolved)
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            data = stream.read(DOCUMENT_LIMIT + 1)
        # It grew after its size was read.
        if len(data) > DOCUMENT_LIMIT:
            raise RefusedError(too_large)
        return data
