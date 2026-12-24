"""Logs (C85): JSON lines with ``timestamp``, ``level``, ``message``, ``target``
and the event's own fields, as the API writes them, through ``logging``.

A line about a job holds its ``job_id`` (D24), passed as
``extra={"job_id": job_id}``. No line the worker writes itself holds a
document's content or the job store's URL.
"""

import json
import logging
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TextIO, cast

# The attributes a ``LogRecord`` has whatever was logged; any other was given in
# ``extra``.
_STANDARD = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime"}

# The API's names, where they differ from Python's.
_LEVELS = {"WARNING": "WARN", "CRITICAL": "ERROR"}


def _keyed(value: object) -> object:
    """``value`` with every key of a mapping in it as text: JSON takes no other,
    and ``default`` is not asked about keys."""
    if isinstance(value, Mapping):
        return {
            key if isinstance(key, str) else repr(key): _keyed(item)
            for key, item in cast("Mapping[object, object]", value).items()
        }
    if isinstance(value, list | tuple):
        return [_keyed(item) for item in cast("list[object]", value)]
    return value


class JsonFormatter(logging.Formatter):
    """A record as one line of JSON, in ASCII, so that no text in it can end the
    line early."""

    def format(self, record: logging.LogRecord) -> str:
        at = datetime.fromtimestamp(record.created, UTC)
        line: dict[str, object] = {
            name: value for name, value in vars(record).items() if name not in _STANDARD
        }
        if record.exc_info and record.exc_info[1] is not None:
            error = record.exc_info[1]
            line["error"] = f"{type(error).__name__}: {error}"
            line["traceback"] = self.formatException(record.exc_info)
        # The line's own fields come last, so that no field of the event replaces
        # them.
        line.update(
            timestamp=at.isoformat(timespec="microseconds").removesuffix("+00:00")
            + "Z",
            level=_LEVELS.get(record.levelname, record.levelname),
            message=record.getMessage(),
            target=record.name,
        )
        return json.dumps(_keyed(line), default=repr)


def configure(stream: TextIO | None = None) -> None:
    """Write what is logged at ``INFO`` and above to ``stream``, standard output
    by default, as JSON lines."""
    handler = logging.StreamHandler(sys.stdout if stream is None else stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    # They log every request at INFO, the engine's URL with it, which may hold a
    # password, and the worker asks the engine once a second.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
