"""**Engine cost** (C122): what the engine's container alone costs for 1,000
pages, warm and before credits, over a throughput run's window.

The price is the price table's of ``slm_ocr_modal.budget``, the one the budget
guard reads, with its source and date. Layout detection on the client is not in
it.

``record_session`` sets the session's metered cost, from Modal's billing summary
before and after, beside the computed figure in a result file: a check, never
the figure. The two readings are totals of the account's month, and a result file
is public, so they stay in the run directory.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from slm_ocr_bench import pages, runs
from slm_ocr_bench.results import (
    EngineCost,
    ResultFile,
    Secrets,
    Writer,
    recorded_command,
    write_atomically,
)
from slm_ocr_modal.budget import (
    PRICES,
    CostSummary,
    FunctionResources,
    RefusedError,
    modal_summary,
    month_of,
    month_start,
    session_ceiling,
)

# What each engine container of milestone 4 requests and is limited to (C54):
# (memory=(16384, 24576), cpu=(4, 4)). Constants only until the engine
# specifications of task 4.3 exist: this module will read them from there, so
# that the price follows the engine that ran.
_CPU_CORES = 4.0
_MEMORY_REQUEST_MIB = 16384
_MEMORY_LIMIT_MIB = 24576

_SECOND = timedelta(seconds=1)


def _usd_per_second(gpu: str, memory_mib: int) -> Decimal:
    container = FunctionResources("engine", gpu, _CPU_CORES, memory_mib, 1)
    try:
        # The most a container can cost in a second, at these resources.
        return session_ceiling([container], _SECOND, PRICES)
    except RefusedError as error:
        raise runs.RunError(f"the engine cost cannot be computed: {error}") from error


def check_priced(gpu: str, max_containers: int) -> None:
    """Refuse an engine whose cost cannot be computed, before it is used."""
    if max_containers != 1:
        raise runs.RunError(
            f"engine cost is computed for one engine container, and the engine has "
            f"max_containers {max_containers}"
        )
    _usd_per_second(gpu, _MEMORY_REQUEST_MIB)


def engine_cost(
    *, gpu: str, max_containers: int, window_seconds: float, window_pages: int
) -> EngineCost:
    """The engine cost of ``window_pages`` pages parsed in ``window_seconds``."""
    check_priced(gpu, max_containers)
    requests = _usd_per_second(gpu, _MEMORY_REQUEST_MIB)
    limits = _usd_per_second(gpu, _MEMORY_LIMIT_MIB)

    def per_1000_pages(usd_per_second: Decimal) -> float:
        seconds = Decimal(str(window_seconds))
        return float(usd_per_second * seconds / window_pages * 1000)

    return EngineCost(
        gpu=gpu,
        prices_source=PRICES.source,
        prices_checked=PRICES.checked,
        usd_per_second_at_requests=float(requests),
        usd_per_second_at_limits=float(limits),
        usd_per_1000_pages_at_requests=per_1000_pages(requests),
        usd_per_1000_pages_at_limits=per_1000_pages(limits),
        layout_priced=False,
    )


# How ``record_session``'s command starts, among a run's.
_COMMAND = "slm-ocr-bench cost "
# In a throughput run's directory: what was read when it started, and the two
# readings its session's figure is the difference of.
_BILLING = "billing.json"
_READINGS = "billing-session.json"


class _Billing(BaseModel):
    """What the month had cost before a run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    month: str
    metered_usd: Decimal


class _Readings(BaseModel):
    """The two readings of the month's metered cost a session's figure is the
    difference of."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    month: str
    before_usd: Decimal
    after_usd: Decimal
    before_given: bool


def keep_metered_before(
    directory: Path, summary: Callable[[datetime], CostSummary], now: datetime
) -> None:
    """Keep, in the run directory ``directory``, Modal's metered cost of the
    month of ``now``, from its billing summary."""
    kept = _Billing(
        month=month_of(now),
        metered_usd=summary(month_start(now)).metered_cost,
    )
    write_atomically(directory / _BILLING, kept.model_dump_json() + "\n")


def _throughput_result(file: Path) -> tuple[ResultFile, EngineCost]:
    try:
        result = ResultFile.model_validate_json(file.read_bytes())
    except (OSError, ValidationError) as error:
        raise runs.RunError(f"{file} is not a result file: {error}") from error
    if result.run.kind != "throughput" or result.engine_cost is None:
        raise runs.RunError(
            f"{file} is no throughput run with an engine cost, which only a run "
            "on a modal engine has"
        )
    named = (
        file.resolve().parents[2]
        / result.benchmark.name
        / result.system.name
        / f"{result.run.started_at:%Y-%m-%d}-{result.run.id}.json"
    )
    if named != file.resolve():
        raise runs.RunError(f"{file} is not named as its contents say: {named}")
    return result, result.engine_cost


def _metered_before(directory: Path, month: str) -> Decimal:
    try:
        kept = _Billing.model_validate_json((directory / _BILLING).read_bytes())
    except (OSError, ValidationError) as error:
        raise runs.RunError(
            f"{directory} holds no reading of the metered cost before the run: give "
            "it with --metered-before, as `just modal-spend` showed it"
        ) from error
    if kept.month != month:
        raise runs.RunError(
            f"the reading before the run is of {kept.month}, another month than the "
            f"run's {month}: give --metered-before"
        )
    return kept.metered_usd


def _command(
    file: Path, runs_directory: Path | None, repository: Path, *, given: bool
) -> str:
    """The ``cost`` command that gives a session's figure, as a result file
    records it: without the amount of ``--metered-before``, which is a total of
    the account's month."""
    words = ["slm-ocr-bench", "cost", str(file)]
    if given:
        words += ["--metered-before", "DOLLARS"]
    if runs_directory:
        words += ["--runs", str(runs_directory)]
    return recorded_command(words, repository)


def _record(
    file: Path,
    repository: Path,
    runs_directory: Path | None,
    metered_before: Decimal | None,
    summary: Callable[[datetime], CostSummary],
    say: Callable[[str], None],
) -> int:
    result, priced = _throughput_result(file)
    month = month_of(result.run.started_at)
    if month_of(result.run.ended_at) != month:
        raise runs.RunError(
            "the run ran in two months, whose billing is apart, so the session's "
            "cost is not one difference"
        )
    run = (runs_directory or pages.runs_directory()) / result.run.id
    given = metered_before is not None
    before = metered_before
    if before is None:
        before = _metered_before(run, month)
    try:
        after = summary(month_start(result.run.started_at)).metered_cost
    except Exception as error:
        raise runs.RunError(
            f"Modal's billing summary could not be read: {type(error).__name__}: "
            f"{error}"
        ) from error
    if after < before:
        raise runs.RunError(
            f"the metered cost now, ${after}, is less than the ${before} before the run"
        )
    readings = _Readings(
        month=month, before_usd=before, after_usd=after, before_given=given
    )
    write_atomically(run / _READINGS, readings.model_dump_json() + "\n")
    priced = priced.model_copy(
        update={
            "session_metered_usd": float(after - before),
            "session_metered_before_given": given,
        }
    )
    # The command that gave these, in place of one that gave earlier figures.
    commands = [c for c in result.run.commands if not c.startswith(_COMMAND)]
    command = _command(file, runs_directory, repository, given=given)
    result = result.model_copy(
        update={
            "engine_cost": priced,
            "run": result.run.model_copy(update={"commands": (*commands, command)}),
        }
    )
    say(f"wrote {Writer(Secrets()).write_result(result, file.resolve().parents[2])}")
    say(
        f"engine cost ${priced.usd_per_1000_pages_at_requests:.4f} per 1,000 pages "
        "at the requests; the metered cost rose by "
        f"${priced.session_metered_usd} over the session, a check and not the "
        "figure: billing data can be late, and holds whatever else ran"
    )
    return 0


def record_session(
    file: Path,
    *,
    repository: Path,
    runs_directory: Path | None,
    metered_before: Decimal | None,
    say: Callable[[str], None],
    summary: Callable[[datetime], CostSummary] = modal_summary,
) -> int:
    """Set in the throughput result file ``file`` what the billing summary says
    the session cost, and return the exit code: 0 once it is written."""
    return runs.reported(
        lambda: _record(file, repository, runs_directory, metered_before, summary, say),
        say,
    )
