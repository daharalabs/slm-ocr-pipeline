"""Serve the in-memory implementation: ``just serve-memory``."""

import argparse

import uvicorn

from slm_ocr_contract.memory.app import PAGE_LIMIT, create_app
from slm_ocr_contract.outcomes import add_outcome_options


def _pages(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"not a number of pages from 1: {text!r}")
    return int(text)


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18010)
    add_outcome_options(parser)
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
