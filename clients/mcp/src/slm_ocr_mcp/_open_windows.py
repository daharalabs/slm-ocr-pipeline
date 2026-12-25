"""Opening a resolved path on Windows, which has no walk from a directory
descriptor in Python (C139).

The file is opened, and then refused unless the handle's own final path is inside
the workspace's, read the same way when the workspace was opened.
"""

import sys
from pathlib import Path

if sys.platform == "win32":  # pragma: no branch
    import ctypes
    import errno
    import msvcrt
    import os
    from ctypes import wintypes

    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _CREATE_FILE = _KERNEL32.CreateFileW
    _CREATE_FILE.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _CREATE_FILE.restype = wintypes.HANDLE

    _CLOSE_HANDLE = _KERNEL32.CloseHandle
    _CLOSE_HANDLE.argtypes = [wintypes.HANDLE]
    _CLOSE_HANDLE.restype = wintypes.BOOL

    _FINAL_PATH = _KERNEL32.GetFinalPathNameByHandleW
    _FINAL_PATH.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    _FINAL_PATH.restype = wintypes.DWORD

    _SHARE_ALL = 0x1 | 0x2 | 0x4
    _OPEN_EXISTING = 3
    # Without it, a directory cannot be opened.
    _BACKUP_SEMANTICS = 0x02000000
    _INVALID_HANDLE = wintypes.HANDLE(-1).value

    def _final_path(handle: int) -> str:
        length = 32768
        buffer = ctypes.create_unicode_buffer(length)
        written = _FINAL_PATH(handle, buffer, length, 0)
        if not 0 < written < length:
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value

    def _final_path_of_directory(directory: Path) -> str:
        handle = _CREATE_FILE(
            str(directory),
            0,
            _SHARE_ALL,
            None,
            _OPEN_EXISTING,
            _BACKUP_SEMANTICS,
            None,
        )
        if handle == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return _final_path(handle)
        finally:
            _CLOSE_HANDLE(handle)

    class Opener:
        """The workspace, by the final path of its handle."""

        # What a path cannot hold: a colon in a component would name an
        # alternate data stream.
        FORBIDDEN: tuple[str, ...] = ("\0", ":")

        def __init__(self, root: Path) -> None:
            self._prefix = _final_path_of_directory(root).rstrip("\\") + "\\"

        @staticmethod
        def identity(status: os.stat_result) -> tuple[int, ...]:
            """What the name before the open and the open file must agree on: the
            file. Not its change time, which Python 3.12 does not read alike from
            a name and a handle, and which is not needed: a name of the open file
            cannot be removed."""
            return (status.st_dev, status.st_ino)

        def open(
            self, resolved: Path, parts: tuple[str, ...]
        ) -> tuple[int, os.stat_result]:
            """A descriptor of the file at ``resolved``, if the file that was
            opened is inside the workspace, and what the name held just before
            it was opened."""
            # Windows opens no directory as a file, and says "permission denied".
            if resolved.is_dir():
                raise IsADirectoryError(errno.EISDIR, "it is a directory")
            # The file's ID and number of links, read through a handle.
            named = os.lstat(resolved)
            descriptor = os.open(resolved, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
            try:
                final = _final_path(msvcrt.get_osfhandle(descriptor))
                if not final.startswith(self._prefix):
                    raise OSError(0, "it is no longer inside the workspace")
            except BaseException:
                os.close(descriptor)
                raise
            return descriptor, named
