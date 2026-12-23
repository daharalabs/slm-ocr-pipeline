"""The guard, with a stand-in reader, and a clock of its own (C53)."""

import json
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from slm_ocr_modal.budget import (
    Budget,
    Guard,
    LedgerData,
    RefusedError,
    create_ledger,
    read_ledger,
    record_outside_spend,
)

LIMIT = timedelta(minutes=30)
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class StandInReader:
    """A reader that gives a figure, or fails."""

    def __init__(self, spend: str = "0", failure: Exception | None = None) -> None:
        self.spend = Decimal(spend)
        self.failure = failure

    def month_spend(self, ledger: LedgerData, now: datetime) -> Decimal:
        if self.failure is not None:
            raise self.failure
        return self.spend


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    path = tmp_path / "ledger.json"
    create_ledger(path)
    return path


def guard(
    ledger: Path, spend: str = "0", clock: Callable[[], datetime] | None = None
) -> Guard:
    return Guard(ledger, StandInReader(spend), clock=clock or Clock())


def test_a_session_that_fits_is_recorded_before_it_starts(ledger: Path) -> None:
    session = guard(ledger, "10").admit("engine", Decimal("1.50"), LIMIT)

    [recorded] = read_ledger(ledger).sessions
    assert recorded.id == session
    assert recorded.app == "engine"
    assert recorded.started == NOW
    assert recorded.limit_seconds == 1800
    assert recorded.ceiling == Decimal("1.50")
    assert recorded.ended is None


@pytest.mark.parametrize(
    ("spend", "ceiling", "fits"),
    [
        # The default budget of $50 less the reserve of $5 leaves $45.
        ("43", "2", True),
        ("43", "2.000001", False),
        ("45", "0.01", False),
        ("0", "45", True),
    ],
)
def test_a_session_fits_up_to_the_budget_less_the_reserve(
    ledger: Path, spend: str, ceiling: str, fits: bool
) -> None:
    if fits:
        guard(ledger, spend).admit("engine", Decimal(ceiling), LIMIT)
    else:
        with pytest.raises(RefusedError):
            guard(ledger, spend).admit("engine", Decimal(ceiling), LIMIT)

    assert len(read_ledger(ledger).sessions) == (1 if fits else 0)


def test_the_refusal_names_the_four_figures(ledger: Path) -> None:
    budget = Budget(budget=Decimal(30), reserve=Decimal(3))
    stand_in = Guard(ledger, StandInReader("26.50"), budget=budget, clock=Clock())

    with pytest.raises(RefusedError) as refused:
        stand_in.admit("engine", Decimal("0.75"), LIMIT)

    message = str(refused.value)
    assert "month's spend $26.50" in message
    assert "ceiling $0.75" in message
    assert "budget $30.00" in message
    assert "reserve $3.00" in message


def test_a_reader_that_fails_refuses(ledger: Path) -> None:
    failing = StandInReader(failure=RuntimeError("no route to Modal"))

    with pytest.raises(RefusedError) as refused:
        Guard(ledger, failing, clock=Clock()).admit("engine", Decimal(1), LIMIT)

    message = str(refused.value)
    assert "month's spend is missing" in message
    assert "no route to Modal" in message
    assert "ceiling $1.00" in message
    assert "budget $50.00" in message
    assert "reserve $5.00" in message
    assert read_ledger(ledger).sessions == []


@pytest.mark.parametrize("spend", ["-1", "NaN", "Infinity"])
def test_a_spend_that_is_no_amount_refuses(ledger: Path, spend: str) -> None:
    with pytest.raises(RefusedError, match="month's spend is missing"):
        guard(ledger, spend).admit("engine", Decimal(1), LIMIT)


def test_a_missing_ledger_refuses_and_is_not_created(tmp_path: Path) -> None:
    path = tmp_path / "nowhere" / "ledger.json"

    with pytest.raises(RefusedError) as refused:
        guard(path).admit("engine", Decimal(1), LIMIT)

    message = str(refused.value)
    assert "month's spend is missing" in message
    assert "--create-ledger" in message
    assert "ceiling $1.00" in message
    assert not path.parent.exists()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not JSON",
        b"\xff\xfe",
        b"{}",
        b'{"version": 2, "sessions": [], "outside_spend": {}}',
        b'{"version": 1, "sessions": [{"id": "a"}], "outside_spend": {}}',
        b'{"version": 1, "sessions": [], "outside_spend": {"2026-12": "-1"}}',
        b'{"version": 1, "sessions": [], "outside_spend": {}, "extra": 1}',
    ],
)
def test_an_unreadable_ledger_refuses_and_is_left_as_it_is(
    ledger: Path, content: bytes
) -> None:
    ledger.write_bytes(content)

    with pytest.raises(RefusedError, match="cannot be read"):
        guard(ledger).admit("engine", Decimal(1), LIMIT)

    assert ledger.read_bytes() == content


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("ceiling", "-1"),
        ("ceiling", "NaN"),
        ("limit_seconds", 0),
        ("started", "2026-12-24T12:00:00"),
        ("ended", "not a time"),
    ],
)
def test_a_session_with_a_wrong_field_makes_the_ledger_unreadable(
    ledger: Path, field: str, value: object
) -> None:
    guard(ledger).admit("engine", Decimal(1), LIMIT)
    data = json.loads(ledger.read_text())
    data["sessions"][0][field] = value
    ledger.write_text(json.dumps(data))

    with pytest.raises(RefusedError, match="cannot be read"):
        guard(ledger).admit("engine", Decimal(1), LIMIT)


def test_the_end_of_a_session_is_recorded(ledger: Path) -> None:
    clock = Clock()
    stand_in = guard(ledger, clock=clock)
    first = stand_in.admit("engine", Decimal(1), LIMIT)
    second = stand_in.admit("engine", Decimal(2), LIMIT)
    clock.now = NOW + timedelta(minutes=12)

    stand_in.end(first)

    ended = {s.id: s.ended for s in read_ledger(ledger).sessions}
    assert ended == {first: NOW + timedelta(minutes=12), second: None}


def test_ending_a_session_twice_or_one_never_started_is_refused(ledger: Path) -> None:
    stand_in = guard(ledger)
    session = stand_in.admit("engine", Decimal(1), LIMIT)
    stand_in.end(session)

    with pytest.raises(RefusedError, match="already ended"):
        stand_in.end(session)
    with pytest.raises(RefusedError, match="no session"):
        stand_in.end("nothing")


def test_an_existing_ledger_is_never_overwritten(ledger: Path) -> None:
    guard(ledger).admit("engine", Decimal(1), LIMIT)
    before = ledger.read_bytes()

    with pytest.raises(RefusedError, match="already"):
        create_ledger(ledger)

    assert ledger.read_bytes() == before


def test_outside_spend_is_recorded_for_the_month_and_replaced(ledger: Path) -> None:
    record_outside_spend(ledger, Decimal("3"), NOW)
    record_outside_spend(ledger, Decimal("0"), NOW)
    record_outside_spend(ledger, Decimal("7.5"), NOW + timedelta(days=30))

    assert read_ledger(ledger).outside_spend == {
        "2026-12": Decimal(0),
        "2027-01": Decimal("7.5"),
    }


def test_outside_spend_needs_a_ledger_and_an_amount(
    tmp_path: Path, ledger: Path
) -> None:
    with pytest.raises(RefusedError, match="--create-ledger"):
        record_outside_spend(tmp_path / "none.json", Decimal(1), NOW)
    for amount in ("-1", "NaN", "Infinity"):
        with pytest.raises(RefusedError, match="not an amount"):
            record_outside_spend(ledger, Decimal(amount), NOW)

    assert read_ledger(ledger).outside_spend == {}


@pytest.mark.parametrize(
    ("budget", "reserve"),
    [("0", "0"), ("-1", "0"), ("NaN", "0"), ("50", "-1"), ("50", "Infinity")],
)
def test_a_budget_or_reserve_that_is_no_amount_is_refused(
    budget: str, reserve: str
) -> None:
    with pytest.raises(RefusedError):
        Budget(budget=Decimal(budget), reserve=Decimal(reserve))


@pytest.mark.parametrize("ceiling", ["-1", "NaN", "Infinity"])
def test_a_ceiling_that_is_no_amount_refuses(ledger: Path, ceiling: str) -> None:
    with pytest.raises(RefusedError, match="not an amount"):
        guard(ledger).admit("engine", Decimal(ceiling), LIMIT)

    assert read_ledger(ledger).sessions == []


@pytest.mark.parametrize(
    ("behind", "fits"),
    [
        (timedelta(minutes=5), True),
        (timedelta(minutes=5, seconds=1), False),
        # It would read November, where the sessions of December are not.
        (timedelta(days=30), False),
    ],
)
def test_a_clock_behind_the_ledger_refuses(
    ledger: Path, behind: timedelta, fits: bool
) -> None:
    guard(ledger).admit("engine", Decimal(1), LIMIT)
    behind_it = guard(ledger, clock=Clock(NOW - behind))

    if fits:
        behind_it.admit("engine", Decimal(1), LIMIT)
    else:
        with pytest.raises(RefusedError) as refused:
            behind_it.admit("engine", Decimal(1), LIMIT)
        message = str(refused.value)
        assert "clock" in message
        assert "2026-12-24 12:00Z" in message
        assert "ceiling $1.00" in message

    assert len(read_ledger(ledger).sessions) == (2 if fits else 1)


def test_a_clock_behind_the_end_of_a_session_refuses(ledger: Path) -> None:
    clock = Clock()
    session = guard(ledger, clock=clock).admit("engine", Decimal(1), LIMIT)
    clock.now = NOW + LIMIT
    guard(ledger, clock=clock).end(session)
    clock.now = NOW + timedelta(minutes=20)

    with pytest.raises(RefusedError, match="2026-12-24 12:30Z"):
        guard(ledger, clock=clock).admit("engine", Decimal(1), LIMIT)


def test_a_ledger_that_cannot_be_written_refuses(
    ledger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = ledger.read_bytes()

    def read_only(**options: object) -> tuple[int, str]:
        raise PermissionError("the directory is read-only")

    monkeypatch.setattr(tempfile, "mkstemp", read_only)

    with pytest.raises(RefusedError) as refused:
        guard(ledger, "10").admit("engine", Decimal("1.50"), LIMIT)

    message = str(refused.value)
    assert "could not be written" in message
    assert "the directory is read-only" in message
    assert "month's spend $10.00" in message
    assert "ceiling $1.50" in message
    assert "budget $50.00" in message
    assert "reserve $5.00" in message
    assert ledger.read_bytes() == before
