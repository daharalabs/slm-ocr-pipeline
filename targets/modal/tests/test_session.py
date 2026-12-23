"""The launcher, with a stand-in app (C52)."""

import io
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

import modal
import pytest

from slm_ocr_modal.budget import (
    FunctionResources,
    Guard,
    LedgerData,
    RefusedError,
    create_ledger,
    read_ledger,
)
from slm_ocr_modal.session import ModalApp, launch

LAUNCHER = Path(__file__).with_name("launcher_process.py")
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
ENGINE = FunctionResources(
    name="serve", gpu="L4", cpu_limit=4, memory_limit_mib=24_576, max_containers=1
)


class NothingSpent:
    def month_spend(self, ledger: LedgerData, now: datetime) -> Decimal:
        return Decimal(0)


class Time:
    """A clock that only sleeping moves."""

    def __init__(self) -> None:
        self.now = NOW
        self.slept = timedelta()

    def clock(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)
        self.slept += timedelta(seconds=seconds)


class StandInApp:
    name = "engine"

    def __init__(
        self,
        ledger: Path,
        functions: Sequence[FunctionResources] = (ENGINE,),
        *,
        start_failure: Exception | None = None,
        starting_takes: Callable[[], None] | None = None,
    ) -> None:
        self.functions = functions
        self.ledger = ledger
        self.start_failure = start_failure
        self.starting_takes = starting_takes
        self.events: list[str] = []
        self.ledger_at_start: LedgerData | None = None

    @contextmanager
    def run(self) -> Generator[list[str]]:
        self.ledger_at_start = read_ledger(self.ledger)
        if self.start_failure is not None:
            raise self.start_failure
        if self.starting_takes is not None:
            self.starting_takes()
        self.events.append("started")
        try:
            yield ["https://stand-in.modal.run"]
        finally:
            self.events.append("stopped")


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    path = tmp_path / "ledger.json"
    create_ledger(path)
    return path


def guard(ledger: Path, at: Time) -> Guard:
    return Guard(ledger, NothingSpent(), clock=at.clock)


def test_the_app_runs_until_the_limit_and_is_stopped(ledger: Path) -> None:
    at, app, out = Time(), StandInApp(ledger), io.StringIO()

    ending = launch(
        app, guard(ledger, at), timedelta(minutes=10), sleep=at.sleep, out=out
    )

    assert ending == "limit"
    assert at.slept == timedelta(minutes=10)
    assert app.events == ["started", "stopped"]
    printed = out.getvalue()
    assert "engine" in printed
    assert "https://stand-in.modal.run" in printed
    # 600 x 0.00031168 = 0.187008, rounded up.
    assert "$0.19" in printed


def test_the_session_is_in_the_ledger_before_the_app_starts(ledger: Path) -> None:
    at, app = Time(), StandInApp(ledger)

    launch(app, guard(ledger, at), sleep=at.sleep, out=io.StringIO())

    assert app.ledger_at_start is not None
    [at_start] = app.ledger_at_start.sessions
    # The default limit is 30 minutes: 1,800 x 0.00031168.
    assert at_start.limit_seconds == 1800
    assert at_start.ceiling == Decimal("0.561024")
    assert at_start.ended is None
    [after] = read_ledger(ledger).sessions
    assert after.ended == NOW + timedelta(minutes=30)


def test_an_interrupt_stops_the_app(ledger: Path) -> None:
    at, app, out = Time(), StandInApp(ledger), io.StringIO()

    def interrupted(seconds: float) -> None:
        at.sleep(2)
        raise KeyboardInterrupt

    ending = launch(app, guard(ledger, at), sleep=interrupted, out=out)

    assert ending == "interrupt"
    assert app.events == ["started", "stopped"]
    assert "Ctrl-C" in out.getvalue()
    [session] = read_ledger(ledger).sessions
    assert session.ended == NOW + timedelta(seconds=2)


def test_an_interrupt_while_the_app_starts_ends_the_session(ledger: Path) -> None:
    at = Time()
    app = StandInApp(ledger, start_failure=None)

    def interrupt() -> None:
        raise KeyboardInterrupt

    app.starting_takes = interrupt

    ending = launch(app, guard(ledger, at), sleep=at.sleep, out=io.StringIO())

    assert ending == "interrupt"
    [session] = read_ledger(ledger).sessions
    assert session.ended is not None


def test_a_start_longer_than_the_limit_leaves_no_time_to_serve(ledger: Path) -> None:
    at = Time()
    app = StandInApp(ledger, starting_takes=lambda: at.sleep(3600))

    ending = launch(app, guard(ledger, at), sleep=at.sleep, out=io.StringIO())

    assert ending == "limit"
    assert at.slept == timedelta(hours=1)
    assert app.events == ["started", "stopped"]


def test_an_app_that_fails_to_start_is_in_the_ledger(ledger: Path) -> None:
    at = Time()
    app = StandInApp(ledger, start_failure=RuntimeError("image build failed"))

    with pytest.raises(RuntimeError, match="image build failed"):
        launch(app, guard(ledger, at), sleep=at.sleep, out=io.StringIO())

    [session] = read_ledger(ledger).sessions
    assert session.ceiling == Decimal("0.561024")
    assert session.ended == NOW


def test_an_end_that_cannot_be_recorded_leaves_the_session_open(
    ledger: Path,
) -> None:
    at, app, out = Time(), StandInApp(ledger), io.StringIO()

    def spoil(seconds: float) -> None:
        ledger.write_text("spoilt")
        at.sleep(seconds)

    launch(app, guard(ledger, at), sleep=spoil, out=out)

    assert app.events == ["started", "stopped"]
    assert "stays open" in out.getvalue()


@pytest.mark.parametrize(
    ("functions", "limit", "message"),
    [
        ((ENGINE,), timedelta(minutes=90, seconds=1), "90 minutes"),
        ((ENGINE,), timedelta(0), "session limit"),
        ((replace(ENGINE, scaledown_window=301),), timedelta(minutes=5), "300 s"),
        ((replace(ENGINE, scaledown_window=-1),), timedelta(minutes=5), "300 s"),
        ((replace(ENGINE, cpu_limit=None),), timedelta(minutes=5), "CPU limit"),
    ],
    ids=["limit", "no-limit", "scaledown", "negative-scaledown", "no-cpu-limit"],
)
def test_a_session_that_breaks_a_rule_is_refused_before_anything_starts(
    ledger: Path,
    functions: tuple[FunctionResources, ...],
    limit: timedelta,
    message: str,
) -> None:
    at, app = Time(), StandInApp(ledger, functions)

    with pytest.raises(RefusedError, match=message):
        launch(app, guard(ledger, at), limit, sleep=at.sleep, out=io.StringIO())

    assert app.events == []
    assert app.ledger_at_start is None
    assert read_ledger(ledger).sessions == []


def test_a_function_with_no_ceiling_names_the_figure_that_is_missing(
    ledger: Path,
) -> None:
    at = Time()
    app = StandInApp(ledger, (replace(ENGINE, memory_limit_mib=None),))

    with pytest.raises(RefusedError) as refused:
        launch(app, guard(ledger, at), sleep=at.sleep, out=io.StringIO())

    message = str(refused.value)
    assert "this session's ceiling is missing" in message
    assert "memory limit" in message
    assert "month's spend was not read" in message
    assert "budget $50.00" in message
    assert "reserve $5.00" in message


def test_the_longest_limit_and_scaledown_window_are_allowed(ledger: Path) -> None:
    at = Time()
    app = StandInApp(ledger, (replace(ENGINE, scaledown_window=300),))

    launch(
        app, guard(ledger, at), timedelta(minutes=90), sleep=at.sleep, out=io.StringIO()
    )

    assert app.events == ["started", "stopped"]


def test_no_launch_creates_a_ledger(tmp_path: Path) -> None:
    at, path = Time(), tmp_path / "config" / "ledger.json"
    app = StandInApp(path)

    with pytest.raises(RefusedError, match="--create-ledger"):
        launch(app, guard(path, at), sleep=at.sleep, out=io.StringIO())

    assert app.events == []
    assert not path.parent.exists()


def test_a_real_limit_stops_the_app(ledger: Path) -> None:
    app = StandInApp(ledger)
    began = time.monotonic()

    launch(
        app, Guard(ledger, NothingSpent()), timedelta(seconds=0.5), out=io.StringIO()
    )

    assert 0.4 < time.monotonic() - began < 30
    assert app.events == ["started", "stopped"]


class Launchers:
    """Launchers in processes of their own, on one ledger."""

    def __init__(self, ledger: Path, markers: Path) -> None:
        self.ledger = ledger
        self.markers = markers
        markers.mkdir()
        self.processes: list[subprocess.Popen[str]] = []

    def start(
        self, name: str, *, limit: float, budget: str, hold: bool = False
    ) -> subprocess.Popen[str]:
        arguments = [str(self.ledger), str(self.markers), name, str(limit), budget]
        process = subprocess.Popen(  # noqa: S603 - this interpreter, on our script
            [sys.executable, str(LAUNCHER), *arguments, *(["hold"] if hold else [])],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
        )
        self.processes.append(process)
        return process

    def wait_for(self, marker: str) -> None:
        deadline = time.monotonic() + 60
        while not (self.markers / marker).exists():
            exited = [p for p in self.processes if p.poll() not in (None, 0)]
            assert not exited, exited[0].communicate()[0]
            assert time.monotonic() < deadline, f"no {marker}"
            time.sleep(0.01)


@pytest.fixture
def launchers(ledger: Path, tmp_path: Path) -> Generator[Launchers]:
    launchers = Launchers(ledger, tmp_path / "markers")
    yield launchers
    for process in launchers.processes:
        process.kill()
        process.communicate()


def test_a_killed_launcher_is_in_the_ledger(launchers: Launchers) -> None:
    process = launchers.start("a", limit=1800, budget="50")
    launchers.wait_for("started-a")

    process.kill()
    process.communicate(timeout=60)

    assert not (launchers.markers / "stopped-a").exists()
    [session] = read_ledger(launchers.ledger).sessions
    assert session.ceiling == Decimal("0.561024")
    assert session.ended is None


@pytest.mark.skipif(sys.platform == "win32", reason="no SIGINT to a process")
def test_ctrl_c_stops_a_running_launcher(launchers: Launchers) -> None:
    process = launchers.start("a", limit=1800, budget="50")
    launchers.wait_for("started-a")
    # The URL is printed once the app is up, which is after the marker.
    assert process.stdout is not None
    while "stand-in.modal.run" not in (line := process.stdout.readline()):
        assert line, "the launcher ended before it printed its URL"

    process.send_signal(signal.SIGINT)
    output, _ = process.communicate(timeout=60)

    assert process.returncode == 0, output
    assert "Ctrl-C" in output
    assert (launchers.markers / "stopped-a").exists()
    [session] = read_ledger(launchers.ledger).sessions
    assert session.ended is not None


def test_of_two_launches_that_pass_the_budget_together_one_starts(
    launchers: Launchers,
) -> None:
    # Each session's ceiling is $0.000624, so $0.001 holds one and not two.
    first = launchers.start("a", limit=2, budget="0.001", hold=True)
    launchers.wait_for("reading-a")
    second = launchers.start("b", limit=2, budget="0.001", hold=True)
    launchers.wait_for("asking-b")
    # Time for the second to reach the lock, which the first holds. Without the
    # lock it would read the spend too, and both would start.
    time.sleep(1)
    assert not (launchers.markers / "reading-b").exists()

    (launchers.markers / "go").touch()
    first_output, _ = first.communicate(timeout=60)
    second_output, _ = second.communicate(timeout=60)

    assert first.returncode == 0, first_output
    assert second.returncode == 1, second_output
    assert "would pass the budget" in second_output
    assert (launchers.markers / "started-a").exists()
    assert not (launchers.markers / "started-b").exists()
    assert len(read_ledger(launchers.ledger).sessions) == 1


def serve() -> None:
    """A function for the apps below. It is never run."""


def modal_app() -> tuple[modal.App, object]:
    """An app built locally: nothing is sent to Modal until it runs."""
    app = modal.App("slm-ocr-test")
    function = cast("object", app.function(serialized=True, name="serve")(serve))
    return app, function


def test_a_modal_app_names_every_function_it_has() -> None:
    app, _ = modal_app()

    ModalApp(app, [ENGINE])

    for functions in ([], [replace(ENGINE, name="other")], [ENGINE, ENGINE]):
        with pytest.raises(RefusedError, match="serve"):
            ModalApp(app, functions)


def test_a_modal_app_with_a_class_is_refused() -> None:
    app = modal.App("slm-ocr-test")

    @app.cls(serialized=True)
    class Served:
        @modal.method()
        def run(self) -> None: ...

    with pytest.raises(RefusedError, match="class"):
        ModalApp(app, [ENGINE])


def test_a_modal_app_runs_ephemerally_and_gives_its_urls(
    ledger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, function = modal_app()
    events: list[str] = []

    @contextmanager
    def run() -> Generator[modal.App]:
        events.append("started")
        yield app
        events.append("stopped")

    monkeypatch.setattr(app, "run", run)
    monkeypatch.setattr(function, "get_web_url", lambda: "https://served.modal.run")
    at, out = Time(), io.StringIO()

    launch(ModalApp(app, [ENGINE]), guard(ledger, at), sleep=at.sleep, out=out)

    assert events == ["started", "stopped"]
    assert "slm-ocr-test" in out.getvalue()
    assert "https://served.modal.run" in out.getvalue()
