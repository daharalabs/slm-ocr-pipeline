"""The ``slm-ocr`` command.

It has one command so far, ``models fetch``, which downloads the layout model's
weights. Its exit codes are 0 for success, 1 for a failure and 2 for a wrong
command line.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from slm_ocr.pipeline import models


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="slm-ocr", description="Turn documents into Markdown and elements."
    )
    commands = parser.add_subparsers(required=True, metavar="command")

    model_commands = commands.add_parser(
        "models", help="manage model weights"
    ).add_subparsers(required=True, metavar="subcommand")
    fetch = model_commands.add_parser(
        "fetch", help="download the layout model's weights and check them"
    )
    fetch.add_argument(
        "--models-dir",
        type=Path,
        help=f"where to keep them (default: ${models.MODELS_DIR_VARIABLE}, "
        "or ~/.cache/slm-ocr/models)",
    )
    fetch.set_defaults(run=_fetch)
    return parser


def _fetch(arguments: argparse.Namespace, transport: httpx.BaseTransport | None) -> int:
    try:
        directory = models.fetch_layout_model(arguments.models_dir, transport=transport)
    except (models.ModelError, OSError) as error:
        print(f"slm-ocr: {error}", file=sys.stderr)
        return 1
    print(directory)
    return 0


def main(
    argv: Sequence[str] | None = None, *, transport: httpx.BaseTransport | None = None
) -> int:
    """Run the command in ``argv``, and return its exit code.

    A wrong command line exits with status 2. ``transport`` takes the place of
    the network in tests.
    """
    arguments = _parser().parse_args(argv)
    return arguments.run(arguments, transport)
