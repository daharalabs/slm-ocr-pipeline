"""Keeping credentials out of everything the server writes (C143).

A credential is matched exactly, so text that a target or a document wrote is
redacted before it is cut or serialised: a cut leaves a part of it, and JSON and
``repr`` write its quotes and backslashes differently.
"""

import logging
from collections.abc import Sequence
from typing import cast


def redact(text: str, secrets: Sequence[str]) -> str:
    """``text`` with each of ``secrets`` replaced, whoever wrote it there: a
    target, a perimeter, a document or a library."""
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return text


def redacted(value: object, secrets: Sequence[str]) -> object:
    """``value``, as read from JSON, with each of ``secrets`` replaced in every
    string it holds, the names of its members included."""
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, list):
        return [redacted(item, secrets) for item in cast("list[object]", value)]
    if isinstance(value, dict):
        members = cast("dict[str, object]", value)
        return {
            redact(name, secrets): redacted(member, secrets)
            for name, member in members.items()
        }
    return value


class RedactingFormatter(logging.Formatter):
    """A log line, its traceback included, without the credentials."""

    def __init__(self, secrets: Sequence[str]) -> None:
        super().__init__("%(levelname)s %(name)s: %(message)s")
        self._secrets = tuple(secrets)

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record), self._secrets)
