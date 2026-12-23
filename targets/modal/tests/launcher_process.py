"""A launcher in a process of its own, for the tests that kill one, interrupt one
or run two side by side. Not a test module.

    launcher_process.py LEDGER MARKERS NAME LIMIT_SECONDS BUDGET [hold]

The app is a stand-in that leaves a file in MARKERS when it starts and when it
stops. With ``hold``, the billing read, which the guard makes under its lock,
waits until MARKERS holds ``go``.
"""

import signal
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

from slm_ocr_modal.budget import (
    BillingSpendReader,
    Budget,
    FunctionResources,
    Guard,
    RefusedError,
)
from slm_ocr_modal.session import launch


class Summary(NamedTuple):
    metered_cost: Decimal
    billed_cost: Decimal


def main(
    ledger: str, markers: str, name: str, limit: str, budget: str, *mode: str
) -> int:
    # A shell that runs the tests in the background, or nohup, may have them
    # ignored.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    for each in signal.Signals:
        if each.name in ("SIGTERM", "SIGHUP"):
            signal.signal(each, signal.SIG_DFL)
    directory = Path(markers)

    def mark(event: str) -> None:
        (directory / f"{event}-{name}").touch()

    def summary(cycle: datetime) -> Summary:
        mark("reading")
        while mode and not (directory / "go").exists():
            time.sleep(0.01)
        return Summary(Decimal(0), Decimal(0))

    class StandInApp:
        name = "engine"
        functions = (
            FunctionResources(
                name="serve",
                gpu="L4",
                cpu_limit=4,
                memory_limit_mib=24_576,
                max_containers=1,
            ),
        )

        @contextmanager
        def run(self) -> Generator[list[str]]:
            mark("started")
            try:
                yield ["https://stand-in.modal.run"]
            finally:
                mark("stopped")

    guard = Guard(
        Path(ledger),
        BillingSpendReader(summary),
        budget=Budget(budget=Decimal(budget), reserve=Decimal(0)),
    )
    mark("asking")
    try:
        launch(StandInApp(), guard, timedelta(seconds=float(limit)))
    except RefusedError as refused:
        print(refused)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
