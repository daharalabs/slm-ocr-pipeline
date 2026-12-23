"""The two readers of the month's spend, through the guard (C53)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import modal
import pytest
from filelock import FileLock

from slm_ocr_modal import budget
from slm_ocr_modal.budget import (
    BillingSpendReader,
    Guard,
    LedgerSpendReader,
    RefusedError,
    SpendReader,
    create_ledger,
    modal_summary,
    read_ledger,
    record_outside_spend,
)

LIMIT = timedelta(minutes=30)
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
DAY = timedelta(hours=24)


class Summary(NamedTuple):
    metered_cost: Decimal
    billed_cost: Decimal


class Billing:
    """Stands in for Modal's billing summary."""

    def __init__(self, metered: str = "0") -> None:
        self.metered = Decimal(metered)
        self.asked: list[datetime] = []

    def __call__(self, cycle: datetime) -> Summary:
        self.asked.append(cycle)
        return Summary(self.metered, Decimal(0))


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    path = tmp_path / "ledger.json"
    create_ledger(path)
    return path


def month_spend(reader: SpendReader, ledger: Path, now: datetime) -> Decimal:
    return reader.month_spend(read_ledger(ledger), now)


def run_session(
    ledger: Path,
    clock: Clock,
    ceiling: str,
    *,
    started: datetime,
    ended: datetime | None,
) -> None:
    """A session in the ledger with these times, admitted whatever the budget."""
    free = Guard(ledger, BillingSpendReader(Billing()), clock=clock)
    clock.now = started
    session = free.admit("engine", Decimal(ceiling), LIMIT)
    if ended is not None:
        clock.now = ended
        free.end(session)
    clock.now = NOW


def test_the_billing_reader_asks_for_the_month_and_takes_the_metered_cost(
    ledger: Path,
) -> None:
    billing = Billing("12.34")

    assert month_spend(BillingSpendReader(billing), ledger, NOW) == Decimal("12.34")
    assert billing.asked == [datetime(2026, 12, 1, tzinfo=UTC)]


def test_the_billing_reader_adds_open_and_recently_ended_sessions(
    ledger: Path,
) -> None:
    clock = Clock()
    hour = timedelta(hours=1)
    run_session(ledger, clock, "1", started=NOW - hour, ended=None)
    run_session(ledger, clock, "2", started=NOW - DAY, ended=NOW - DAY + hour)
    # Ended just under 24 hours ago, and just 24 hours ago.
    edge = NOW - DAY + timedelta(seconds=1)
    run_session(ledger, clock, "4", started=edge - hour, ended=edge)
    run_session(ledger, clock, "8", started=NOW - DAY - hour, ended=NOW - DAY)
    # Open since last month, so still counted: its end is not known.
    run_session(ledger, clock, "16", started=NOW - 40 * DAY, ended=None)

    spend = month_spend(BillingSpendReader(Billing("100")), ledger, NOW)

    assert spend == Decimal(100 + 1 + 2 + 4 + 16)


def test_a_failed_billing_read_refuses_and_reads_nothing_else(ledger: Path) -> None:
    # The ledger alone would allow the session, if it were read instead.
    record_outside_spend(ledger, Decimal(0), NOW)

    def failing(cycle: datetime) -> Summary:
        raise ConnectionError("cannot reach Modal")

    stand_in = Guard(ledger, BillingSpendReader(failing), clock=Clock())

    with pytest.raises(RefusedError, match="cannot reach Modal"):
        stand_in.admit("engine", Decimal(1), LIMIT)


def test_the_billing_reader_refuses_a_missing_ledger(tmp_path: Path) -> None:
    billing = Billing()
    stand_in = Guard(tmp_path / "none.json", BillingSpendReader(billing))

    with pytest.raises(RefusedError, match="--create-ledger"):
        stand_in.admit("engine", Decimal(1), LIMIT)


def test_the_ledger_reader_refuses_without_an_outside_spend_figure(
    ledger: Path,
) -> None:
    # Last month's figure does not stand for this month's.
    record_outside_spend(ledger, Decimal(0), NOW - 30 * DAY)
    stand_in = Guard(ledger, LedgerSpendReader(), clock=Clock())

    with pytest.raises(RefusedError) as refused:
        stand_in.admit("engine", Decimal(1), LIMIT)

    message = str(refused.value)
    assert "month's spend is missing" in message
    assert "no outside-spend figure for 2026-12" in message
    assert "--outside-spend" in message


def test_the_ledger_reader_refuses_a_missing_ledger(tmp_path: Path) -> None:
    stand_in = Guard(tmp_path / "none.json", LedgerSpendReader(), clock=Clock())

    with pytest.raises(RefusedError, match="--create-ledger"):
        stand_in.admit("engine", Decimal(1), LIMIT)


def test_the_ledger_sums_the_launches_and_the_outside_spend(ledger: Path) -> None:
    record_outside_spend(ledger, Decimal("40"), NOW)
    clock = Clock()
    stand_in = Guard(ledger, LedgerSpendReader(), clock=clock)

    stand_in.end(stand_in.admit("engine", Decimal(2), LIMIT))
    stand_in.admit("engine", Decimal(2), LIMIT)

    assert month_spend(LedgerSpendReader(), ledger, NOW) == Decimal(44)
    # $1 is left before the reserve.
    with pytest.raises(RefusedError, match=r"month's spend \$44\.00"):
        stand_in.admit("engine", Decimal("1.01"), LIMIT)


def test_a_new_month_starts_the_ledger_afresh(ledger: Path) -> None:
    clock = Clock()
    record_outside_spend(ledger, Decimal("40"), NOW)
    stand_in = Guard(ledger, LedgerSpendReader(), clock=clock)
    stand_in.end(stand_in.admit("engine", Decimal(4), LIMIT))
    with pytest.raises(RefusedError):
        stand_in.admit("engine", Decimal(4), LIMIT)

    clock.now = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    record_outside_spend(ledger, Decimal(0), clock.now)

    assert month_spend(LedgerSpendReader(), ledger, clock.now) == Decimal(0)
    stand_in.admit("engine", Decimal(45), LIMIT)


def test_a_session_across_the_months_end_counts_in_both(ledger: Path) -> None:
    before = datetime(2026, 12, 31, 23, 50, tzinfo=UTC)
    after = datetime(2027, 1, 1, 0, 10, tzinfo=UTC)
    for moment in (before, after):
        record_outside_spend(ledger, Decimal(0), moment)
    clock = Clock()
    run_session(ledger, clock, "1", started=before, ended=after)
    # Open: it could have run to its limit, past midnight.
    run_session(ledger, clock, "2", started=before, ended=None)

    assert month_spend(LedgerSpendReader(), ledger, before) == Decimal(3)
    assert month_spend(LedgerSpendReader(), ledger, after) == Decimal(3)


def test_modals_summary_is_asked_for_the_cycle_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    billing = Billing("5")

    workspace = SimpleNamespace(billing=SimpleNamespace(summary=billing))
    monkeypatch.setattr(modal.Workspace, "from_context", lambda: workspace)
    cycle = datetime(2026, 12, 1, tzinfo=UTC)

    assert modal_summary(cycle) == Summary(Decimal(5), Decimal(0))
    assert billing.asked == [cycle]


def test_a_lock_that_stays_held_refuses(
    ledger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(budget, "LOCK_TIMEOUT_SECONDS", 0.1)
    stand_in = Guard(ledger, BillingSpendReader(Billing()), clock=Clock())

    with (
        FileLock(f"{ledger}.lock"),
        pytest.raises(RefusedError, match="cannot be locked"),
    ):
        stand_in.admit("engine", Decimal(1), LIMIT)

    assert read_ledger(ledger).sessions == []


@pytest.mark.parametrize(
    "reader",
    [BillingSpendReader(Billing()), LedgerSpendReader()],
    ids=["billing", "ledger"],
)
def test_an_unreadable_ledger_refuses_with_either_reader(
    ledger: Path, reader: SpendReader
) -> None:
    ledger.write_text("not a ledger")

    with pytest.raises(RefusedError, match="cannot be read"):
        Guard(ledger, reader, clock=Clock()).admit("engine", Decimal(1), LIMIT)
