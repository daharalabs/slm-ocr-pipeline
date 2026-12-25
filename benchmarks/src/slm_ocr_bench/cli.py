"""``slm-ocr-bench``, the harness's one command.

Each subcommand is filled by the task that builds what it runs; until then it
says which task that is and fails.
"""

import argparse
import sys
from collections.abc import Sequence
from typing import cast

_PROGRAM = "slm-ocr-bench"

# Each subcommand, what it is for, and the milestone 5 task that builds it.
_SUBCOMMANDS = (
    ("fetch", "download a benchmark's dataset and check it", "5.2"),
    ("omnidocbench", "run a system on OmniDocBench and score it", "5.3"),
    ("olmocrbench", "run a system on olmOCR-bench and score it", "5.4"),
    ("baseline-glmocr", "run the GLM-OCR SDK baseline", "5.5"),
    ("throughput", "measure pages per second and latency", "5.6"),
    ("cost", "compute the engine cost of a throughput run", "5.6"),
    ("charts", "draw the charts and the benchmark page", "5.7"),
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=_PROGRAM, description="The evaluation harness."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, purpose, _ in _SUBCOMMANDS:
        commands.add_parser(name, help=purpose, description=purpose)
    command = cast(str, parser.parse_args(argv).command)
    task = next(task for name, _, task in _SUBCOMMANDS if name == command)
    print(f"{_PROGRAM} {command}: not built yet (task {task})", file=sys.stderr)
    return 1
