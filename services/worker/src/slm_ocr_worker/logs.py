"""Logs (C85): JSON lines with ``timestamp``, ``level``, ``message``, ``target``
and the event's own fields, as the API writes them, through ``logging``.

A line about a job holds its ``job_id`` (D24), passed as
``extra={"job_id": job_id}``. No line the worker writes itself holds a
document's content or the job store's URL.
"""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import TextIO

# The attributes a ``LogRecord`` has whatever was logged; any other was given in
# ``extra``.
_STANDARD = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime"}

# The API's names, where they differ from Python's.
_LEVELS = {"WARNING": "WARN", "CRITICAL": "ERROR"}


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
        return json.dumps(line, default=repr)


def configure(stream: TextIO | None = None) -> None:
    """Write what is logged at ``INFO`` and above to ``stream``, standard output
    by default, as JSON lines."""
    handler = logging.StreamHandler(sys.stdout if stream is None else stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
