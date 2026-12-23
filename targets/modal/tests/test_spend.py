"""``just modal-spend``, and the settings the guard takes from the environment."""

import io
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import modal
import pytest

from slm_ocr_modal import spend
from slm_ocr_modal.budget import (
    BillingSpendReader,
    Guard,
    LedgerSpendReader,
    RefusedError,
    default_ledger_path,
    guard_from_environment,
    read_ledger,
)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
LIMIT = timedelta(minutes=30)


class Summary(NamedTuple):
    metered_cost: Decimal
    billed_cost: Decimal


def summary(cycle: datetime) -> Summary:
    return Summary(Decimal("12.34"), Decimal("0.21"))


def no_summary(cycle: datetime) -> Summary:
    raise PermissionError("billing is not in this plan")


def rates() -> str:
    return "Modal's own table of rates"


class Run(NamedTuple):
    status: int
    output: str


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    return tmp_path / "config" / "ledger.json"


@pytest.fixture
def modal_spend(ledger: Path) -> Callable[..., Run]:
    def run(
        *arguments: str,
        environment: dict[str, str] | None = None,
        billing: Callable[[datetime], Summary] = summary,
        modal_rates: Callable[[], str] = rates,
        now: datetime = NOW,
    ) -> Run:
        out = io.StringIO()
        status = spend.main(
            arguments,
            environment or {},
            out,
            ledger=ledger,
            summary=billing,
            rates=modal_rates,
            clock=lambda: now,
        )
        return Run(status, out.getvalue())

    return run


def test_it_prints_the_cost_and_what_the_guard_would_allow(
    modal_spend: Callable[..., Run], ledger: Path
) -> None:
    modal_spend("--create-ledger")
    before = ledger.read_bytes()

    run = modal_spend()

    assert run.status == 0
    assert "metered $12.34" in run.output
    assert "billed $0.21" in run.output
    # 50 - 5 - 12.34
    assert "a ceiling of up to $32.66" in run.output
    assert "Modal's own table of rates" in run.output
    assert "L4 $0.000206" in run.output
    assert "2026-12-23" in run.output
    assert ledger.read_bytes() == before


def test_it_lists_the_sessions_it_adds(
    modal_spend: Callable[..., Run], ledger: Path
) -> None:
    modal_spend("--create-ledger")
    guard = Guard(ledger, BillingSpendReader(summary), clock=lambda: NOW)
    session = guard.admit("engine", Decimal("2"), LIMIT)

    run = modal_spend()

    assert f"{session} engine" in run.output
    assert "open" in run.output
    # 50 - 5 - 12.34 - 2
    assert "a ceiling of up to $30.66" in run.output


def test_without_being_asked_it_creates_no_ledger(
    modal_spend: Callable[..., Run], ledger: Path
) -> None:
    run = modal_spend()

    assert run.status == 1
    assert "metered $12.34" in run.output
    assert "would refuse" in run.output
    assert "--create-ledger" in run.output
    assert not ledger.parent.exists()


def test_a_failed_billing_read_says_the_guard_would_refuse(
    modal_spend: Callable[..., Run],
) -> None:
    def no_rates() -> str:
        raise PermissionError("rates are not in this plan")

    modal_spend("--create-ledger")

    run = modal_spend(billing=no_summary, modal_rates=no_rates)

    assert run.status == 1
    assert "would refuse" in run.output
    assert "billing is not in this plan" in run.output
    assert "rates are not in this plan" in run.output


def test_with_the_ledger_reader_it_asks_modal_nothing(
    modal_spend: Callable[..., Run], ledger: Path
) -> None:
    def never() -> str:
        raise AssertionError("asked Modal")

    def never_summary(cycle: datetime) -> Summary:
        raise AssertionError("asked Modal")

    environment = {"SLM_OCR_MODAL_SPEND_READER": "ledger"}

    def ledger_spend(*arguments: str) -> Run:
        return modal_spend(
            *arguments,
            environment=environment,
            billing=never_summary,
            modal_rates=never,
        )

    run = ledger_spend("--create-ledger")

    assert run.status == 1
    assert "no outside-spend figure for 2026-12" in run.output

    run = ledger_spend("--outside-spend", "3.50")

    assert run.status == 0
    assert "outside spend $3.50" in run.output
    # 50 - 5 - 3.50
    assert "a ceiling of up to $41.50" in run.output
    assert read_ledger(ledger).outside_spend == {"2026-12": Decimal("3.50")}


@pytest.mark.parametrize("budget", ["10", "17.34", "17.349"])
def test_over_the_budget_it_allows_nothing(
    modal_spend: Callable[..., Run], budget: str
) -> None:
    """Spent past, spent to the cent, and less than a cent left."""
    modal_spend("--create-ledger")

    run = modal_spend(environment={"SLM_OCR_MODAL_BUDGET": budget})

    assert run.status == 1
    assert "a ceiling of up to $0.00" in run.output


def test_it_ends_a_session_whose_launcher_is_gone(
    modal_spend: Callable[..., Run], ledger: Path
) -> None:
    modal_spend("--create-ledger")
    guard = Guard(ledger, BillingSpendReader(summary), clock=lambda: NOW)
    session = guard.admit("engine", Decimal("2"), LIMIT)

    run = modal_spend("--end-session", session, now=NOW + timedelta(days=2))

    assert run.status == 0
    [ended] = read_ledger(ledger).sessions
    # It cannot have run past its limit.
    assert ended.ended == NOW + LIMIT
    assert "a ceiling of up to $32.66" in run.output


def test_a_change_that_cannot_be_made_is_an_error(
    modal_spend: Callable[..., Run],
) -> None:
    modal_spend("--create-ledger")

    again = modal_spend("--create-ledger")
    unknown = modal_spend("--end-session", "nothing")

    assert again.status == 1
    assert "already a ledger" in again.output
    assert unknown.status == 1
    assert "no session nothing" in unknown.output


@pytest.mark.parametrize("amount", ["-1", "much", "NaN", "inf"])
def test_an_outside_spend_that_is_no_amount_is_a_usage_error(
    modal_spend: Callable[..., Run], ledger: Path, amount: str
) -> None:
    modal_spend("--create-ledger")

    with pytest.raises(SystemExit) as stopped:
        modal_spend("--outside-spend", amount)

    assert stopped.value.code == 2
    assert read_ledger(ledger).outside_spend == {}


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("SLM_OCR_MODAL_SPEND_READER", "billing-or-ledger"),
        ("SLM_OCR_MODAL_BUDGET", "fifty"),
        ("SLM_OCR_MODAL_BUDGET", "0"),
        ("SLM_OCR_MODAL_RESERVE", "-1"),
    ],
)
def test_a_wrong_setting_is_an_error(
    modal_spend: Callable[..., Run], ledger: Path, variable: str, value: str
) -> None:
    run = modal_spend("--create-ledger", environment={variable: value})

    assert run.status == 2
    assert variable in run.output
    assert not ledger.exists()


def test_the_billing_reader_is_the_default() -> None:
    guard = guard_from_environment({})

    assert isinstance(guard.reader, BillingSpendReader)
    assert guard.ledger == default_ledger_path()
    assert (guard.budget.budget, guard.budget.reserve) == (Decimal(50), Decimal(5))


def test_the_settings_name_the_reader_the_budget_and_the_reserve() -> None:
    guard = guard_from_environment(
        {
            "SLM_OCR_MODAL_SPEND_READER": "ledger",
            "SLM_OCR_MODAL_BUDGET": "20.50",
            "SLM_OCR_MODAL_RESERVE": "0",
        }
    )

    assert isinstance(guard.reader, LedgerSpendReader)
    assert (guard.budget.budget, guard.budget.reserve) == (Decimal("20.50"), 0)


def test_a_variable_that_is_empty_counts_as_not_set() -> None:
    guard = guard_from_environment(
        {"SLM_OCR_MODAL_SPEND_READER": "", "SLM_OCR_MODAL_BUDGET": ""}
    )

    assert isinstance(guard.reader, BillingSpendReader)
    assert guard.budget.budget == Decimal(50)


def test_a_wrong_setting_refuses_a_guard() -> None:
    with pytest.raises(RefusedError, match="SLM_OCR_MODAL_SPEND_READER"):
        guard_from_environment({"SLM_OCR_MODAL_SPEND_READER": "auto"})


def test_the_ledger_is_in_the_home_directory(home: Path) -> None:
    assert default_ledger_path() == home / ".config" / "slm-ocr" / "modal-ledger.json"


def test_a_cent_left_is_something_to_allow(
    modal_spend: Callable[..., Run],
) -> None:
    modal_spend("--create-ledger")

    run = modal_spend(environment={"SLM_OCR_MODAL_BUDGET": "17.35"})

    assert run.status == 0
    assert "a ceiling of up to $0.01" in run.output


def test_the_command_runs(home: Path) -> None:
    """As the recipe runs it, with the ledger reader, so that nothing is asked
    of Modal."""
    result = subprocess.run(
        [sys.executable, "-m", "slm_ocr_modal.spend", "--create-ledger"],
        env={
            "HOME": str(home),
            "USERPROFILE": str(home),
            "SLM_OCR_MODAL_SPEND_READER": "ledger",
            # The guard rails of conftest.py, which `env` would otherwise drop.
            "MODAL_SERVER_URL": os.environ["MODAL_SERVER_URL"],
            "MODAL_CONFIG_PATH": os.environ["MODAL_CONFIG_PATH"],
        },
        capture_output=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 1, result.stderr
    assert "no outside-spend figure" in result.stdout
    assert (home / ".config" / "slm-ocr" / "modal-ledger.json").is_file()


def test_modals_rates_are_shown_as_modal_lays_them_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = SimpleNamespace(billing=SimpleNamespace(rates=lambda: "the table"))
    monkeypatch.setattr(modal.Workspace, "from_context", lambda: workspace)

    assert spend.modal_rates() == "the table"


def test_what_the_guard_would_allow_is_not_rounded_up(
    modal_spend: Callable[..., Run],
) -> None:
    modal_spend("--create-ledger")

    def fraction(cycle: datetime) -> Summary:
        return Summary(Decimal("12.345"), Decimal(0))

    run = modal_spend(billing=fraction)

    # 32.655 is left: a session of $32.66 would be refused.
    assert "a ceiling of up to $32.65" in run.output
    assert "metered $12.35" in run.output


def test_a_clock_behind_the_ledger_says_the_guard_would_refuse(
    modal_spend: Callable[..., Run], ledger: Path
) -> None:
    modal_spend("--create-ledger")
    guard = Guard(ledger, BillingSpendReader(summary), clock=lambda: NOW)
    guard.admit("engine", Decimal("2"), LIMIT)

    run = modal_spend(now=NOW - timedelta(days=30))

    assert run.status == 1
    assert "would refuse every session: the clock" in run.output
    assert "ceiling of up to" not in run.output
