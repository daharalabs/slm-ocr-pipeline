"""Serve the in-memory implementation: ``just serve-memory``."""

import argparse
import math
from typing import get_args

import uvicorn

from slm_ocr_contract.memory.app import PAGE_LIMIT, Outcome, create_app


def _seconds(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"not a number of seconds from 0: {text!r}")
    return value


def _pages(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"not a number of pages from 1: {text!r}")
    return int(text)


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18010)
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
    parser.add_argument(
        "--page-limit",
        type=_pages,
        default=PAGE_LIMIT,
        metavar="PAGES",
        help="The most pages a PDF may have (default: %(default)s).",
    )
    options = parser.parse_args(arguments)
    app = create_app(
        outcome=options.outcome,
        delay_before_running=options.delay_before_running,
        delay_before_end=options.delay_before_end,
        page_limit=options.page_limit,
    )
    uvicorn.run(app, host=options.host, port=options.port)


if __name__ == "__main__":
    main()
