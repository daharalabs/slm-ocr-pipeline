"""A pytest plugin for ``test_suite.py``: every write to a connection fails, as
when it breaks while a request is sent. The traceback then holds the request with
its headers."""

from collections.abc import Buffer

import httpcore
from httpcore._backends.sync import SyncStream


def _broken(self: SyncStream, buffer: Buffer, timeout: float | None = None) -> None:
    raise httpcore.WriteTimeout("the connection broke")


SyncStream.write = _broken
