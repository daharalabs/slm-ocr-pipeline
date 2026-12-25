"""Keeping credentials out of everything the server writes (C143)."""

import logging
from collections.abc import Sequence


def redact(text: str, secrets: Sequence[str]) -> str:
    """``text`` with each of ``secrets`` replaced, whoever wrote it there: a
    target, a perimeter, a document or a library."""
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return text


class RedactingFormatter(logging.Formatter):
    """A log line, its traceback included, without the credentials."""

    def __init__(self, secrets: Sequence[str]) -> None:
        super().__init__("%(levelname)s %(name)s: %(message)s")
        self._secrets = tuple(secrets)

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record), self._secrets)
