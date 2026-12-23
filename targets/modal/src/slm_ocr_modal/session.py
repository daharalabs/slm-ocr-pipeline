"""The launcher every spending command goes through (C52).

It runs an app as an *ephemeral* app, never a deployed one, after the budget
guard has let the session through, and stops it at the session limit or on
Ctrl-C.

A **session** is one such run. Its ceiling is in the ledger before the app
starts, so it counts even if the launcher is killed.
"""

import sys
import time
import warnings
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import timedelta
from typing import Literal, Protocol, TextIO, cast

import modal

from slm_ocr_modal.budget import (
    FunctionResources,
    Guard,
    RefusedError,
    money,
    session_ceiling,
)

DEFAULT_LIMIT = timedelta(minutes=30)
MAX_LIMIT = timedelta(minutes=90)
MAX_SCALEDOWN_WINDOW = 300
"""In seconds (C55)."""

# The longest one sleep, so that a machine that slept through the limit stops
# the app soon after it wakes.
_TICK_SECONDS = 5.0

Ending = Literal["limit", "interrupt"]


class LaunchableApp(Protocol):
    """An app the launcher can run."""

    @property
    def name(self) -> str: ...

    @property
    def functions(self) -> Sequence[FunctionResources]:
        """Every function of the app, with what it may use."""
        ...

    def run(self) -> AbstractContextManager[Sequence[str]]:
        """Start the app, give its web URLs, and stop it on the way out."""
        ...


class _WebFunction(Protocol):
    def get_web_url(self) -> str | None: ...


class _Registry(Protocol):
    """What is read of a ``modal.App``, whose own types are incomplete."""

    @property
    def registered_functions(self) -> Mapping[str, _WebFunction]: ...

    @property
    def registered_classes(self) -> Mapping[str, object]: ...


class ModalApp:
    """A ``modal.App`` as the launcher runs it.

    ``functions`` says what the app's functions may use: their names must be
    the app's, so that none goes unpriced. Their values must be the ones the
    app was built with, which the guard cannot read back from Modal, so both
    are to come from one place.
    """

    def __init__(self, app: modal.App, functions: Sequence[FunctionResources]) -> None:
        self._app = app
        self.name = app.name or "(unnamed)"
        self.functions = tuple(functions)
        registered, classes = _registered(app)
        if classes:
            raise RefusedError(
                f"the app has a class ({', '.join(classes)}); the launcher prices "
                "functions only"
            )
        declared = sorted(function.name for function in functions)
        if declared != sorted(registered):
            raise RefusedError(
                f"the app's functions are {sorted(registered)}, and the resources "
                f"given are for {declared}"
            )

    @contextmanager
    def run(self) -> Generator[list[str]]:
        # `detach` is left off, so Modal also stops the app if this process dies.
        with self._app.run():
            functions, _ = _registered(self._app)
            yield [
                url
                for function in functions.values()
                if (url := function.get_web_url()) is not None
            ]


def _registered(app: modal.App) -> tuple[dict[str, _WebFunction], list[str]]:
    """The functions of ``app`` by name, and the names of its classes."""
    registry = cast("_Registry", app)
    # Modal 1.7 deprecates these, with no other public way to list what an app
    # holds. 1.8 removes them, which would stop every launch rather than let a
    # function go unpriced.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return dict(registry.registered_functions), list(registry.registered_classes)


def _check_limits(app: LaunchableApp, limit: timedelta) -> None:
    if not timedelta(0) < limit <= MAX_LIMIT:
        raise RefusedError(
            f"refused: the session limit is {limit}; it must be above 0 and at most "
            f"{MAX_LIMIT // timedelta(minutes=1)} minutes"
        )
    for function in app.functions:
        if not 0 <= function.scaledown_window <= MAX_SCALEDOWN_WINDOW:
            raise RefusedError(
                f"refused: function {function.name!r} has a scaledown_window of "
                f"{function.scaledown_window} s; it must be at most "
                f"{MAX_SCALEDOWN_WINDOW} s"
            )


def launch(
    app: LaunchableApp,
    guard: Guard,
    limit: timedelta = DEFAULT_LIMIT,
    *,
    sleep: Callable[[float], None] = time.sleep,
    out: TextIO | None = None,
) -> Ending:
    """Run ``app`` until ``limit`` has passed since it was asked to start, or
    until Ctrl-C, and say which. Raises ``RefusedError``, before anything starts, for
    a session that breaks a rule or does not fit in the budget."""
    stream = out or sys.stdout

    def say(line: str) -> None:
        print(line, file=stream, flush=True)

    _check_limits(app, limit)
    try:
        ceiling = session_ceiling(app.functions, limit)
    except RefusedError as error:
        raise RefusedError(
            f"refused: this session's ceiling is missing ({error}). The month's "
            f"spend was not read; budget {money(guard.budget.budget)}, reserve "
            f"{money(guard.budget.reserve)}."
        ) from error
    session = guard.admit(app.name, ceiling, limit)
    try:
        deadline = guard.clock() + limit
        say(
            f"session {session}: starting {app.name} for at most {limit}, ceiling "
            f"{money(ceiling)}, recorded in {guard.ledger}"
        )
        with app.run() as urls:
            # Caught in here, so that the app is left the ordinary way, whatever
            # its context does with an interrupt.
            try:
                say(f"{app.name} is running; Ctrl-C stops it")
                for url in urls:
                    say(f"  {url}")
                while (left := (deadline - guard.clock()).total_seconds()) > 0:
                    sleep(min(left, _TICK_SECONDS))
            except KeyboardInterrupt:
                say("Ctrl-C: stopping")
                return "interrupt"
            say("the session limit is reached: stopping")
        return "limit"
    except KeyboardInterrupt:
        say("Ctrl-C while the app was starting or stopping")
        return "interrupt"
    finally:
        try:
            guard.end(session)
        # A failure here must not hide why the session ended.
        except (RefusedError, OSError) as error:
            say(
                f"session {session} could not be recorded as ended, so it stays open "
                f"in the ledger: {error}"
            )
        else:
            say(f"session {session} ended")
