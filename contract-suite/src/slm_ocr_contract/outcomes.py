"""How a job ends in the in-memory implementation and in the stand-in worker.

No document is worked on: every job ends with the outcome given at startup,
after the delays given there, and a result is one of the examples in
``contracts/examples/valid/``.
"""

import argparse
import math
from pathlib import Path
from typing import Literal, get_args

# How a job ends.
Outcome = Literal["succeeded", "partial", "failed"]

_EXAMPLES = Path(__file__).resolve().parents[3] / "contracts" / "examples" / "valid"
# The result of each outcome that has one.
_RESULTS: dict[Outcome, str] = {
    "succeeded": "two-stage-pdf.json",
    "partial": "partial-with-failed-elements.json",
}


def example_results() -> dict[Outcome, bytes]:
    """The bytes of the result of each outcome that has one."""
    return {name: (_EXAMPLES / file).read_bytes() for name, file in _RESULTS.items()}


def _seconds(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"not a number of seconds from 0: {text!r}")
    return value


def add_outcome_options(parser: argparse.ArgumentParser) -> None:
    """Add ``--outcome``, ``--delay-before-running`` and ``--delay-before-end``."""
    parser.add_argument(
        "--outcome",
        choices=get_args(Outcome),
        default="succeeded",
        help="How every job ends (default: %(default)s).",
    )
    parser.add_argument(
        "--delay-before-running",
        type=_seconds,
        default=0.0,
        metavar="SECONDS",
        help="How long a job is queued (default: %(default)s).",
    )
    parser.add_argument(
        "--delay-before-end",
        type=_seconds,
        default=0.0,
        metavar="SECONDS",
        help="How long a job is then running (default: %(default)s).",
    )
