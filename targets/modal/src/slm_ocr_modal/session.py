"""The launcher every spending command goes through (C52).

It runs an app as an *ephemeral* app, never a deployed one, after the budget
guard has let the session through, and stops it at the session limit, on Ctrl-C,
or when asked to end by SIGTERM or SIGHUP.

A **session** is one such run. Its ceiling is in the ledger before the app
starts, so it counts even if the launcher is killed.
"""

import signal
import sys
import threading
import time
import warnings
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress
from datetime import timedelta
from types import FrameType
from typing import Literal, Protocol, TextIO, cast

import modal

from slm_ocr_modal.budget import (
    AlreadyEndedError,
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

# Besides Ctrl-C, what asks a launcher to end: ``kill``, a supervisor or a
# command's timeout, and a closed terminal (SIGHUP, which Windows lacks).
_STOP_SIGNALS = tuple(
    each for each in signal.Signals if each.name in ("SIGTERM", "SIGHUP")
)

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
        self._check()

    def _check(self) -> None:
        """Refuse an app that holds anything ``functions`` does not price."""
        registered, classes = _registered(self._app)
        if classes:
            raise RefusedError(
                f"the app has a class ({', '.join(classes)}); the launcher prices "
                "functions only"
            )
        declared = sorted(function.name for function in self.functions)
        if declared != sorted(registered):
            raise RefusedError(
                f"the app's functions are {sorted(registered)}, and the resources "
                f"given are for {declared}"
            )

    @contextmanager
    def run(self) -> Generator[list[str]]:
        # Again, as the app can have been added to since.
        self._check()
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


@contextmanager
def _signals_as_interrupts() -> Generator[None]:
    """Make the first of ``_STOP_SIGNALS`` to arrive raise ``KeyboardInterrupt``,
    as Ctrl-C does, and restore the handlers on the way out.

    A later one is dropped, so that it does not cut short the stop that the first
    began. One that is ignored stays so, as under ``nohup``.
    """
    # Python sets handlers from the main thread only.
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    interrupted = False

    def interrupt(number: int, frame: FrameType | None) -> None:
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            raise KeyboardInterrupt

    previous = {
        each: signal.signal(each, interrupt)
        for each in _STOP_SIGNALS
        if signal.getsignal(each) != signal.SIG_IGN
    }
    try:
        yield
    finally:
        for each, handler in previous.items():
            # None stands for a handler that was not set from Python.
            signal.signal(each, signal.SIG_DFL if handler is None else handler)


def launch(
    app: LaunchableApp,
    guard: Guard,
    limit: timedelta = DEFAULT_LIMIT,
    *,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    out: TextIO | None = None,
) -> Ending:
    """Run ``app`` until ``limit`` has passed since it was asked to start, or
    until Ctrl-C, SIGTERM or SIGHUP, and say which. Raises ``RefusedError``,
    before anything starts, for a session that breaks a rule or does not fit in
    the budget."""
    stream = out or sys.stdout

    def say(line: str) -> None:
        # A terminal that has closed must not change how the app is left.
        with suppress(OSError):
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
    with _signals_as_interrupts():
        session = guard.admit(app.name, ceiling, limit)
        try:
            # Two deadlines, and the first reached stops the app: the wall clock
            # counts time the machine slept, and the monotonic one cannot be set
            # back.
            deadline = guard.clock() + limit
            monotonic_deadline = monotonic() + limit.total_seconds()

            def left() -> float:
                wall = (deadline - guard.clock()).total_seconds()
                return min(wall, monotonic_deadline - monotonic())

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
                    while (seconds := left()) > 0:
                        sleep(min(seconds, _TICK_SECONDS))
                except KeyboardInterrupt:
                    say("interrupted: stopping")
                    return "interrupt"
                say("the session limit is reached: stopping")
            return "limit"
        except KeyboardInterrupt:
            say("interrupted while the app was starting or stopping")
            return "interrupt"
        finally:
            try:
                guard.end(session)
            except AlreadyEndedError:
                say(f"session {session} was already ended in the ledger")
            # A failure here must not hide why the session ended.
            except (RefusedError, OSError) as error:
                say(f"the end of session {session} was not recorded: {error}")
            else:
                say(f"session {session} ended")
