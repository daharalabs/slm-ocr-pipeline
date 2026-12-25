"""``slm-ocr-bench``, the harness's one command.

Each subcommand is filled by the task that builds what it runs; until then it
says which task that is and fails.
"""

import argparse
import os
import shlex
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast

from slm_ocr_bench import charts, datasets, olmocrbench, omnidocbench, runs

_PROGRAM = "slm-ocr-bench"

# The repository the harness runs in, whose commit a run records.
_REPOSITORY = Path(__file__).resolve().parents[3]

# Each subcommand that is not built yet, what it is for, and the milestone 5 task
# that builds it.
_SUBCOMMANDS = (
    ("baseline-glmocr", "run the GLM-OCR SDK baseline", "5.5"),
    ("throughput", "measure pages per second and latency", "5.6"),
    ("cost", "compute the engine cost of a throughput run", "5.6"),
    ("charts", "draw the charts and the benchmark page", "5.7"),
)


def _count(value: str) -> int:
    count = int(value)
    if count < 1:
        raise argparse.ArgumentTypeError("not a whole number above 0")
    return count


def _seconds(value: str) -> float:
    seconds = float(value)
    if not 0 < seconds < float("inf"):
        raise argparse.ArgumentTypeError("not a number of seconds above 0")
    return seconds


def _add_run(parser: argparse.ArgumentParser, subset: str) -> None:
    """What a run takes, whatever the benchmark."""
    parser.add_argument(
        "--system",
        choices=[runs.SYSTEM],
        default=runs.SYSTEM,
        help="what parses the pages: this project's pipeline, configured by the "
        "SLM_OCR_* variables as `slm-ocr parse` is",
    )
    parser.add_argument(
        "--engine",
        type=Path,
        required=True,
        metavar="FILE",
        help="a JSON file describing the engine, as a result file's `engine` does",
    )
    parser.add_argument("--run-id", help="resume this run, or name a new one")
    parser.add_argument(
        "--reparse",
        action="store_true",
        help="parse again the pages of the run that were parsed under another "
        "configuration, such as another commit; without it such a run is refused "
        "before anything is parsed",
    )
    parser.add_argument(
        "--page",
        action="append",
        default=[],
        metavar="NAME",
        help=f"run only this {subset}, a subset; repeat it for more",
    )
    parser.add_argument(
        "--limit", type=_count, help="run only the first N pages, a subset"
    )
    parser.add_argument(
        "--documents-at-once",
        type=_count,
        default=8,
        help="pages parsed side by side (default: 8)",
    )
    parser.add_argument(
        "--wait-ready",
        type=_seconds,
        metavar="SECONDS",
        help="how long to wait for the engine before the first page (default: "
        "SLM_OCR_WAIT_READY, or 900)",
    )


def _add_scoring(parser: argparse.ArgumentParser) -> None:
    """What scoring takes, whether the pages were parsed now or before."""
    parser.add_argument(
        "--dataset",
        type=Path,
        metavar="DIR",
        help="a dataset other than the pinned one, such as the fixtures",
    )
    parser.add_argument(
        "--results", type=Path, metavar="DIR", help="where to write the result file"
    )
    parser.add_argument(
        "--runs",
        type=Path,
        metavar="DIR",
        help="where run directories are kept (default: ~/.cache/slm-ocr/runs)",
    )


def _add_formula_metric(parser: argparse.ArgumentParser) -> None:
    """What OmniDocBench's scorer takes."""
    parser.add_argument(
        "--no-cdm",
        dest="cdm",
        action="store_false",
        help="score OmniDocBench without the formula metric, in the scorer's uv "
        "environment; the result then has no overall score",
    )
    parser.add_argument(
        "--workers", type=_count, help="OmniDocBench's scorer's worker processes"
    )


def _say(command: str) -> Callable[[str], None]:
    def say(line: str) -> None:
        print(f"{_PROGRAM} {command}: {line}", file=sys.stderr, flush=True)

    return say


def _omnidocbench(arguments: argparse.Namespace, argv: Sequence[str]) -> int:
    return omnidocbench.run(
        omnidocbench.Arguments(
            engine=cast(Path, arguments.engine),
            command=shlex.join([_PROGRAM, *argv]),
            dataset=cast("Path | None", arguments.dataset),
            run_id=cast("str | None", arguments.run_id),
            page_names=tuple(cast("list[str]", arguments.page)),
            limit=cast("int | None", arguments.limit),
            documents_at_once=cast(int, arguments.documents_at_once),
            wait_ready=cast("float | None", arguments.wait_ready),
            cdm=cast(bool, arguments.cdm),
            workers=cast("int | None", arguments.workers),
            results=cast("Path | None", arguments.results),
            runs=cast("Path | None", arguments.runs),
            reparse=cast(bool, arguments.reparse),
        ),
        environ=os.environ,
        repository=_REPOSITORY,
        say=_say("omnidocbench"),
    )


def _olmocrbench(arguments: argparse.Namespace, argv: Sequence[str]) -> int:
    return olmocrbench.run(
        olmocrbench.Arguments(
            engine=cast(Path, arguments.engine),
            command=shlex.join([_PROGRAM, *argv]),
            dataset=cast("Path | None", arguments.dataset),
            run_id=cast("str | None", arguments.run_id),
            page_names=tuple(cast("list[str]", arguments.page)),
            categories=tuple(cast("list[str]", arguments.category)),
            limit=cast("int | None", arguments.limit),
            documents_at_once=cast(int, arguments.documents_at_once),
            wait_ready=cast("float | None", arguments.wait_ready),
            results=cast("Path | None", arguments.results),
            runs=cast("Path | None", arguments.runs),
            reparse=cast(bool, arguments.reparse),
        ),
        environ=os.environ,
        repository=_REPOSITORY,
        say=_say("olmocrbench"),
    )


def _score(arguments: argparse.Namespace, argv: Sequence[str]) -> int:
    say = _say("score")
    run_id = cast(str, arguments.run_id)
    directory = cast("Path | None", arguments.runs)
    command = shlex.join([_PROGRAM, *argv])
    dataset = cast("Path | None", arguments.dataset)
    results = cast("Path | None", arguments.results)
    cdm = cast(bool, arguments.cdm)
    workers = cast("int | None", arguments.workers)
    # The run says which benchmark it parsed, and so which scorer it takes.
    if runs.benchmark_of(run_id, directory, _REPOSITORY) == olmocrbench.NAME:
        if not cdm or workers is not None:
            say("error: --no-cdm and --workers are OmniDocBench's")
            return 1
        return olmocrbench.score(
            olmocrbench.ScoreArguments(
                run_id=run_id,
                command=command,
                dataset=dataset,
                results=results,
                runs=directory,
            ),
            environ=os.environ,
            repository=_REPOSITORY,
            say=say,
        )
    return omnidocbench.score(
        omnidocbench.ScoreArguments(
            run_id=run_id,
            command=command,
            dataset=dataset,
            cdm=cdm,
            workers=workers,
            results=results,
            runs=directory,
        ),
        environ=os.environ,
        repository=_REPOSITORY,
        say=say,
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
    purpose = "run a system on OmniDocBench and score it"
    omni = commands.add_parser("omnidocbench", help=purpose, description=purpose)
    _add_run(omni, "page")
    _add_scoring(omni)
    _add_formula_metric(omni)
    purpose = "run a system on olmOCR-bench and score it"
    olmocr = commands.add_parser(olmocrbench.COMMAND, help=purpose, description=purpose)
    _add_run(olmocr, "PDF (such as tables/a.pdf)")
    olmocr.add_argument(
        "--category",
        action="append",
        default=[],
        metavar="NAME",
        help="run only this category's PDFs and tests, a subset; repeat it for more",
    )
    _add_scoring(olmocr)
    purpose = "score a benchmark run's predictions again, parsing nothing"
    score = commands.add_parser("score", help=purpose, description=purpose)
    score.add_argument("--run-id", required=True, help="the run to score")
    _add_scoring(score)
    _add_formula_metric(score)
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
    argv = sys.argv[1:] if argv is None else argv
    arguments = parser.parse_args(argv)
    command = cast(str, arguments.command)
    if command == "omnidocbench":
        return _omnidocbench(arguments, argv)
    if command == olmocrbench.COMMAND:
        return _olmocrbench(arguments, argv)
    if command == "score":
        return _score(arguments, argv)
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
