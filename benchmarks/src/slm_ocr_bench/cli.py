"""``slm-ocr-bench``, the harness's one command.

Each subcommand is filled by the task that builds what it runs; until then it
says which task that is and fails.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from slm_ocr_bench import charts, datasets

_PROGRAM = "slm-ocr-bench"

# Each subcommand that is not built yet, what it is for, and the milestone 5 task
# that builds it.
_SUBCOMMANDS = (
    ("omnidocbench", "run a system on OmniDocBench and score it", "5.3"),
    ("olmocrbench", "run a system on olmOCR-bench and score it", "5.4"),
    ("baseline-glmocr", "run the GLM-OCR SDK baseline", "5.5"),
    ("throughput", "measure pages per second and latency", "5.6"),
    ("cost", "compute the engine cost of a throughput run", "5.6"),
    ("charts", "draw the charts and the benchmark page", "5.7"),
)


def _draw_charts(root: Path) -> int:
    try:
        written = charts.write(root)
    except charts.ChartError as refused:
        print(f"{_PROGRAM} charts: error: {refused}", file=sys.stderr)
        return 1
    for path in written:
        print(f"wrote {path.relative_to(root).as_posix()}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=_PROGRAM, description="The evaluation harness."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    purpose = "download a benchmark's dataset and check it"
    fetch = commands.add_parser("fetch", help=purpose, description=purpose)
    fetch.add_argument("benchmark", choices=list(datasets.DATASETS))
    parsers = {
        name: commands.add_parser(name, help=purpose, description=purpose)
        for name, purpose, _ in _SUBCOMMANDS
    }
    parsers["charts"].add_argument(
        "--root",
        type=Path,
        default=Path(),
        help="the repository whose results/ are drawn (default: the current directory)",
    )
    arguments = parser.parse_args(argv)
    command = cast(str, arguments.command)
    if command == "fetch":
        return _fetch(cast(str, arguments.benchmark))
    if command == "charts":
        return _draw_charts(cast(Path, arguments.root))
    task = next(task for name, _, task in _SUBCOMMANDS if name == command)
    print(f"{_PROGRAM} {command}: not built yet (task {task})", file=sys.stderr)
    return 1


def _fetch(benchmark: str) -> int:
    try:
        manifest = datasets.load_manifest(benchmark)
        directory = datasets.dataset_dir(benchmark)
        print(
            f"{benchmark}: {len(manifest.files)} files, {manifest.total_bytes} "
            f"bytes, into {directory}",
            flush=True,
        )
        report = datasets.fetch(manifest, directory, endpoint=datasets.HUB_ENDPOINT)
    except (datasets.FetchError, OSError) as error:
        print(
            f"{_PROGRAM} fetch: {error}\nOnce that is put right, run it again: "
            "the files already checked are kept.",
            file=sys.stderr,
        )
        return 1
    print(
        f"{benchmark}: every file is there and checked: "
        f"{len(report.downloaded)} downloaded, {len(report.kept)} already there"
    )
    return 0
