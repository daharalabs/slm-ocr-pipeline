"""Serve the Modal target's application here: ``just serve-modal-local``.

The store is in this process's memory and the delivery is the stand-in, so no
document is parsed and nothing of Modal is used. The target's settings are read
from the environment, as on Modal.
"""

import argparse
import math
import os
from pathlib import Path

import uvicorn

from slm_ocr_modal.target.http import create_app
from slm_ocr_modal.target.jobs import JobStatus
from slm_ocr_modal.target.settings import Settings, SettingsError
from slm_ocr_modal.target.standin import Outcome, StandInDelivery
from slm_ocr_modal.target.store import MemoryDictionary, Store
from slm_ocr_worker import logs

# The results a job that has one is given, from the contract's examples, which
# are in the checkout: this module is run from one.
_EXAMPLES = Path(__file__).resolve().parents[5] / "contracts" / "examples" / "valid"
_RESULTS = {
    JobStatus.SUCCEEDED: "two-stage-pdf.json",
    JobStatus.PARTIAL: "partial-with-failed-elements.json",
}
_OUTCOMES: dict[str, Outcome] = {
    "succeeded": JobStatus.SUCCEEDED,
    "partial": JobStatus.PARTIAL,
    "failed": JobStatus.FAILED,
}


def _seconds(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"not a number of seconds from 0: {text!r}")
    return value


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18040)
    parser.add_argument(
        "--outcome",
        choices=list(_OUTCOMES),
        default="succeeded",
        help="how every job ends (default: %(default)s)",
    )
    parser.add_argument(
        "--delay-before-running",
        type=_seconds,
        default=0.0,
        metavar="SECONDS",
        help="how long a job is queued (default: %(default)s)",
    )
    parser.add_argument(
        "--delay-before-end",
        type=_seconds,
        default=0.0,
        metavar="SECONDS",
        help="how long a job is then running (default: %(default)s)",
    )
    options = parser.parse_args(arguments)
    try:
        settings = Settings.from_env(os.environ)
    except SettingsError as error:
        parser.error(str(error))

    logs.configure()
    store = Store(MemoryDictionary())
    delivery = StandInDelivery(
        store,
        results={
            status: (_EXAMPLES / file).read_bytes() for status, file in _RESULTS.items()
        },
        outcome=_OUTCOMES[options.outcome],
        delay_before_running=options.delay_before_running,
        delay_before_end=options.delay_before_end,
    )
    uvicorn.run(
        create_app(store, delivery, settings),
        host=options.host,
        port=options.port,
        # The server's own lines go through the logs as they are configured, and
        # none of a request's line.
        log_config=None,
        access_log=False,
    )


if __name__ == "__main__":
    main()
