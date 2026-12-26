"""Tests of the engine cost of a throughput run (C122)."""

import json
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest

from slm_ocr_bench import cost, pages, runs
from slm_ocr_bench.results import ResultFile
from slm_ocr_modal import engines
from slm_ocr_modal.budget import CostSummary


def test_the_cost_of_a_known_window_is_the_price_table_s_to_the_cent() -> None:
    # 200 pages in 600 s on an L4: at the requests $0.000206 + 4 cores x
    # $0.0000131 + 16 GiB x $0.00000222 = $0.00029392 a second, so
    # $0.00029392 x 600 / 200 x 1000 = $0.88176 for 1,000 pages; at the limits,
    # with 24 GiB, $0.00031168 and $0.93504.
    found = cost.engine_cost(
        gpu="L4", max_containers=1, window_seconds=600.0, window_pages=200
    )

    assert found.usd_per_second_at_requests == 0.00029392
    assert found.usd_per_second_at_limits == 0.00031168
    cent = Decimal("0.01")
    assert [
        Decimal(str(value)).quantize(cent, rounding=ROUND_HALF_UP)
        for value in (
            found.usd_per_1000_pages_at_requests,
            found.usd_per_1000_pages_at_limits,
        )
    ] == [Decimal("0.88"), Decimal("0.94")]
    assert found.usd_per_1000_pages_at_requests == 0.88176
    assert found.usd_per_1000_pages_at_limits == 0.93504
    # Copied from the table, with where it is from and when it was checked.
    assert (found.gpu, found.prices_source, found.prices_checked) == (
        "L4",
        "https://modal.com/pricing",
        date(2026, 12, 23),
    )
    assert found.layout_priced is False
    assert found.session_metered_usd is None


def test_the_priced_resources_are_the_engine_specification_s(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2 cores, and 8 GiB requested and 32 GiB at most: at the requests $0.000206
    # + 2 x $0.0000131 + 8 x $0.00000222 = $0.00024996 a second, and at the
    # limits, with 4 cores and 32 GiB, $0.00032944.
    container = replace(engines.CONTAINER, cpu=(2.0, 4.0), memory_mib=(8_192, 32_768))
    monkeypatch.setattr(engines, "CONTAINER", container)

    found = cost.engine_cost(
        gpu="L4", max_containers=1, window_seconds=600.0, window_pages=200
    )

    assert found.usd_per_second_at_requests == 0.00024996
    assert found.usd_per_second_at_limits == 0.00032944


@pytest.mark.parametrize(
    ("gpu", "containers", "why"),
    [
        ("A100-80GB", 1, "has no price in the table"),
        ("L4", 2, "one engine container"),
    ],
)
def test_a_cost_that_cannot_be_computed_is_refused(
    gpu: str, containers: int, why: str
) -> None:
    with pytest.raises(runs.RunError, match=why):
        cost.engine_cost(
            gpu=gpu, max_containers=containers, window_seconds=600.0, window_pages=200
        )


@dataclass(frozen=True)
class Summary:
    metered_cost: Decimal
    billed_cost: Decimal = Decimal(0)


@dataclass
class Billing:
    """A stand-in for Modal's billing summary."""

    metered: str = "13.01"
    cycles: list[datetime] = field(default_factory=list[datetime])

    def __call__(self, cycle: datetime) -> CostSummary:
        self.cycles.append(cycle)
        if not self.metered:
            raise ConnectionError("no network")
        return Summary(Decimal(self.metered))


# The command that records a session's cost, of the file ``a_result_file`` writes,
# run in the repository that holds it.
_RECORDED = "slm-ocr-bench cost results/omnidocbench/glmocr/2027-01-05-0a1b2c3d.json"


def a_result_file(tmp_path: Path, run: dict[str, Any]) -> Path:
    path = tmp_path / "results/omnidocbench/glmocr/2027-01-05-0a1b2c3d.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(run))
    return path


def read_before(tmp_path: Path, month: str = "2027-01") -> None:
    path = tmp_path / "runs/0a1b2c3d/billing.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"month": month, "metered_usd": "12.34"}))


def record(
    path: Path, billing: Billing, before: Decimal | None = None
) -> tuple[int, str]:
    said: list[str] = []
    code = cost.record_session(
        path,
        repository=path.parents[3],
        runs_directory=path.parents[3] / "runs",
        metered_before=before,
        say=said.append,
        summary=billing,
    )
    return code, "\n".join(said)


@pytest.mark.parametrize(
    ("before", "read", "session"),
    [(None, "12.34", 0.67), (Decimal("12.00"), "12.00", 1.01)],
)
def test_the_session_s_metered_cost_is_set_beside_the_computed_figure(
    tmp_path: Path,
    throughput_run: dict[str, Any],
    before: Decimal | None,
    read: str,
    session: float,
) -> None:
    del throughput_run["engine_cost"]["session_metered_usd"]
    path = a_result_file(tmp_path, throughput_run)
    read_before(tmp_path)
    billing = Billing()

    code, said = record(path, billing, before)

    assert code == 0, said
    # The billing summary of the month the run was made in.
    assert billing.cycles == [datetime(2027, 1, 1, tzinfo=UTC)]
    written = ResultFile.model_validate_json(path.read_bytes())
    assert written.engine_cost is not None
    assert written.engine_cost.session_metered_usd == session
    # With it, whether the reading before was given and the command; and nothing
    # else is changed, the computed figure least of all.
    given = "" if before is None else " --metered-before DOLLARS"
    throughput_run["engine_cost"] |= {
        "session_metered_usd": session,
        "session_metered_before_given": before is not None,
    }
    # Its paths from the repository's root, not this machine's.
    throughput_run["run"]["commands"] += [f"{_RECORDED}{given} --runs runs"]
    assert written == ResultFile.model_validate_json(json.dumps(throughput_run))
    assert f"${session}" in said
    assert "engine cost" in said
    # The month's two readings stay in the run directory.
    kept = tmp_path / "runs/0a1b2c3d/billing-session.json"
    assert json.loads(kept.read_text("utf-8")) == {
        "month": "2027-01",
        "before_usd": read,
        "after_usd": "13.01",
        "before_given": before is not None,
    }


@pytest.mark.parametrize("given", [False, True])
def test_a_result_file_holds_no_total_of_the_month_s_spend(
    tmp_path: Path, throughput_run: dict[str, Any], given: bool
) -> None:
    # A result file is public, and the month's totals are the account's.
    path = a_result_file(tmp_path, throughput_run)
    kept = tmp_path / "runs/0a1b2c3d/billing.json"
    kept.parent.mkdir(parents=True)
    kept.write_text(json.dumps({"month": "2027-01", "metered_usd": "4817.25"}))

    code, said = record(path, Billing("4819.75"), Decimal("4816.5") if given else None)

    assert code == 0, said
    written = path.read_text("utf-8")
    for total in ("4816", "4817", "4819"):
        assert total not in written
    cost_of = json.loads(written)["engine_cost"]
    assert {key for key in cost_of if key.startswith("session")} == {
        "session_metered_usd",
        "session_metered_before_given",
    }


def test_a_second_reading_takes_the_place_of_the_first_and_its_command(
    tmp_path: Path, throughput_run: dict[str, Any]
) -> None:
    path = a_result_file(tmp_path, throughput_run)
    read_before(tmp_path)

    record(path, Billing())
    code, said = record(path, Billing("14"), Decimal(13))

    assert code == 0, said
    written = ResultFile.model_validate_json(path.read_bytes())
    assert written.engine_cost is not None
    assert written.engine_cost.session_metered_usd == 1
    # The command that gave the figure, not the one before it.
    assert written.run.commands == (
        *throughput_run["run"]["commands"],
        f"{_RECORDED} --metered-before DOLLARS --runs runs",
    )


def test_the_recorded_command_names_no_runs_directory_that_was_not_given(
    tmp_path: Path, throughput_run: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = a_result_file(tmp_path, throughput_run)
    read_before(tmp_path)
    monkeypatch.setattr(pages, "runs_directory", lambda: tmp_path / "runs")

    code = cost.record_session(
        path,
        repository=tmp_path,
        runs_directory=None,
        metered_before=None,
        say=lambda line: None,
        summary=Billing(),
    )

    assert code == 0
    written = ResultFile.model_validate_json(path.read_bytes())
    assert written.run.commands[-1] == _RECORDED
    assert (tmp_path / "runs/0a1b2c3d/billing-session.json").is_file()


@pytest.mark.parametrize(
    ("spoil", "why"),
    [
        ("no reading", "--metered-before"),
        ("another month", "another month"),
        ("less than before", "less than"),
        ("unreadable", "billing summary could not be read"),
        ("two months", "two months"),
        ("an accuracy run", "no throughput run with an engine cost"),
        ("another name", "is not named"),
        ("not a result file", "not a result file"),
    ],
)
def test_a_session_cost_that_cannot_be_known_leaves_the_file_as_it_is(
    tmp_path: Path,
    throughput_run: dict[str, Any],
    accuracy_run: dict[str, Any],
    spoil: str,
    why: str,
) -> None:
    run = accuracy_run if spoil == "an accuracy run" else throughput_run
    if spoil == "two months":
        run["run"]["ended_at"] = "2027-02-01T00:10:00Z"
    path = a_result_file(tmp_path, run)
    if spoil == "another name":
        path = path.rename(path.with_name("kept.json"))
    if spoil == "not a result file":
        path.write_text("{}")
    if spoil != "no reading":
        read_before(tmp_path, "2026-12" if spoil == "another month" else "2027-01")
    billing = Billing({"less than before": "12.00", "unreadable": ""}.get(spoil, "13"))
    before = path.read_bytes()

    code, said = record(path, billing)

    assert code == 1
    assert why in said
    assert path.read_bytes() == before
