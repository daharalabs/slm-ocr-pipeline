"""The ``slm-ocr`` command.

``parse`` turns a document into its result, a thin wrapper on ``Pipeline``
(C16), and ``models fetch`` downloads the layout model's weights.

``parse`` is configured by flags and ``SLM_OCR_*`` variables, a flag winning
over its variable, and a variable that is empty counting as not set (C30). Its
exit codes are 0 for a result with no failed element, 3 for one with some, 1 for
a failed parse or a command that could not run, and 2 for a wrong command line
or variable. ``models fetch`` exits with 0, 1 or 2.
"""

import argparse
import asyncio
import os
import re
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, TextIO

import httpx

from slm_ocr.engine import EngineError, EngineTimeoutError
from slm_ocr.pipeline import models
from slm_ocr.pipeline.documents import MAX_DOCUMENT_BYTES
from slm_ocr.pipeline.settings import (
    HEADER_FLAG,
    HEADERS_VARIABLE,
    REPORT_FLAG,
    REPORT_VARIABLE,
    SETTINGS,
    VARIABLES,
    Options,
    SettingsError,
    read_options,
)

# Imported by ``_pipeline`` when a parse is made, and here only for its types.
if TYPE_CHECKING:
    from slm_ocr.pipeline.parsing import ParseOutcome, Pipeline

__all__ = ["VARIABLES", "main"]
"""``VARIABLES`` is every variable that configures ``parse``."""

# By ``Outcome``.
_EXIT_CODES = {"succeeded": 0, "partial": 3, "failed": 1}

# As much of an argument as names a flag.
_FLAG_NAME = re.compile(r"--[A-Za-z][A-Za-z-]*")


def _standard_error() -> TextIO | None:
    """``sys.stderr``, which is ``None`` in a process started with it closed, as
    by ``2>&-``."""
    return sys.stderr


def _say(line: str) -> None:
    """Write ``line`` to standard error, if there is one. ``print`` would write
    it to standard output if given ``None``."""
    if (stream := _standard_error()) is not None:
        print(line, file=stream)


def _flush_standard_error() -> None:
    if (stream := _standard_error()) is not None:
        stream.flush()


def _without_typed_text(message: str) -> str:
    """``message``, a usage error, without what ``argparse`` quotes in it of the
    command line."""
    before, found, after = message.partition("invalid choice: ")
    if found:
        # The choices are argparse's own, and come last.
        choices = after.rpartition("(choose from ")[2]
        return f"{before}invalid choice (choose from {choices}"
    before, found, _ = message.partition("ignored explicit argument")
    return before + found


class _ArgumentParser(argparse.ArgumentParser):
    """A parser whose errors quote nothing that was typed and not recognised, as
    any of it can be a header's secret. Its subparsers are of this class too."""

    def error(self, message: str) -> NoReturn:
        if _standard_error() is None:
            sys.exit(2)  # ``argparse`` would write the usage to standard output.
        super().error(_without_typed_text(message))


def _parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="slm-ocr",
        description="Turn documents into Markdown and elements.",
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(required=True, metavar="command")

    parse = commands.add_parser(
        "parse",
        help="turn a document into its result",
        description="Parse a PDF, PNG or JPEG and write its result as JSON.",
        epilog="Each option but those naming the input and output files can be "
        "set by the variable in brackets; a flag wins over its variable. Exit "
        "status: 0 succeeded, 3 partial (at least one element failed), 1 failed, "
        "2 a wrong command line or variable.",
        allow_abbrev=False,
    )
    _add_parse_arguments(parse)
    parse.set_defaults(run=_parse, parser=parse)

    model_commands = commands.add_parser(
        "models", help="manage model weights", allow_abbrev=False
    ).add_subparsers(required=True, metavar="subcommand")
    fetch = model_commands.add_parser(
        "fetch",
        help="download the layout model's weights and check them",
        allow_abbrev=False,
    )
    fetch.add_argument(
        "--models-dir",
        type=Path,
        help=f"where to keep them (default: ${models.MODELS_DIR_VARIABLE}, "
        "or ~/.cache/slm-ocr/models)",
    )
    fetch.set_defaults(run=_fetch)
    return parser


def _add_parse_arguments(parse: argparse.ArgumentParser) -> None:
    parse.add_argument("file", type=Path, help="the document")
    parse.add_argument(
        "--output",
        type=Path,
        metavar="FILE",
        help="write the result there, not to standard output",
    )
    parse.add_argument(
        "--markdown",
        type=Path,
        metavar="FILE",
        help="also write the result's Markdown there",
    )
    for setting in SETTINGS:
        parse.add_argument(
            setting.flag,
            metavar=setting.metavar,
            help=f"{setting.help} [{setting.variable}]",
        )
    parse.add_argument(
        HEADER_FLAG,
        action="append",
        metavar="'NAME: VALUE'",
        help="a header sent to the engine with every request; repeat it for more "
        f"[{HEADERS_VARIABLE}, one header a line]",
    )
    parse.add_argument(
        REPORT_FLAG,
        action="store_true",
        help=f"write the parse report to standard error [{REPORT_VARIABLE}]",
    )


def _fetch(arguments: argparse.Namespace, transport: httpx.BaseTransport | None) -> int:
    try:
        directory = models.fetch_layout_model(arguments.models_dir, transport=transport)
    except (models.ModelError, OSError) as error:
        _say(f"slm-ocr: {error}")
        return 1
    print(directory)
    return 0


def _options(arguments: argparse.Namespace) -> Options:
    """The flags and variables, checked. A wrong one exits with status 2."""
    parser: argparse.ArgumentParser = arguments.parser
    flags = {
        setting.flag: value
        for setting in SETTINGS
        if (value := getattr(arguments, setting.name)) is not None
    }
    try:
        return read_options(
            os.environ,
            flags=flags,
            header_lines=arguments.engine_header,
            report=arguments.report,
        )
    except SettingsError as error:
        parser.error(str(error))


class _CannotParseError(Exception):
    """Why a parse could not be made, for the person who asked for it."""


def _pipeline() -> "type[Pipeline]":
    """``Pipeline``, imported with what is written to the standard error file
    descriptor discarded.

    Importing it imports ONNX Runtime, whose native logger can write a warning
    there as it starts, about a device of a virtual machine that it cannot make
    out. Nothing can turn that down beforehand, and the command's standard error
    holds its own output: the parse report and why it failed. An import that
    fails still raises.
    """
    _flush_standard_error()
    try:
        kept = os.dup(2)
    except OSError:  # It is closed, so there is nothing to keep clean.
        kept = None
    try:
        if kept is not None:
            with Path(os.devnull).open("wb") as nowhere:
                os.dup2(nowhere.fileno(), 2)
        from slm_ocr.pipeline.parsing import Pipeline
    finally:
        if kept is not None:
            _flush_standard_error()
            os.dup2(kept, 2)
            os.close(kept)
    return Pipeline


def _document(path: Path) -> bytes | int:
    """The bytes of the document at ``path``, or for a file over the limit only
    its size, so that it is not read. A pipe or a device has no size to go by,
    and is read."""
    status = path.stat()
    if stat.S_ISREG(status.st_mode) and status.st_size > MAX_DOCUMENT_BYTES:
        return status.st_size
    return path.read_bytes()


async def _parsed(
    pipeline_type: "type[Pipeline]", options: Options, document: bytes | int
) -> "ParseOutcome":
    async with pipeline_type(options.config) as pipeline:
        if options.wait_ready is not None:
            try:
                await pipeline.wait_until_ready(timeout=options.wait_ready)
            except EngineTimeoutError as error:
                raise _CannotParseError(str(error)) from error  # It says "not ready".
            except EngineError as error:
                raise _CannotParseError(f"the engine was not ready: {error}") from error
        if isinstance(document, int):
            return pipeline.refuse_size(document)
        return await pipeline.parse(document)


def _parse(arguments: argparse.Namespace, transport: httpx.BaseTransport | None) -> int:
    options = _options(arguments)
    try:
        document = _document(arguments.file)
    except OSError as error:
        # The path is not quoted: with a header's quotes forgotten, what was
        # taken for the document can be the header's secret.
        _say(f"slm-ocr: the document cannot be read: {error.strerror or 'an error'}")
        return 1
    try:
        outcome = asyncio.run(_parsed(_pipeline(), options, document))
        _write(arguments, options, outcome)
    except (_CannotParseError, models.ModelError, OSError) as error:
        _say(f"slm-ocr: {error}")
        return 1
    return _EXIT_CODES[outcome.outcome]


def _write(
    arguments: argparse.Namespace, options: Options, outcome: "ParseOutcome"
) -> None:
    """Write what was asked for of ``outcome``: the report, and the result and
    its Markdown, or for a failed parse, which has no result, the error."""
    if options.report:
        _say(outcome.report.model_dump_json())
    if outcome.error is not None:
        _say(f"slm-ocr: {outcome.error.code}: {outcome.error.message}")
    if outcome.result is None:
        return
    if arguments.markdown is not None:
        arguments.markdown.write_bytes(outcome.result.markdown.encode())
    written = outcome.result.model_dump_json(indent=2).encode() + b"\n"
    if arguments.output is not None:
        arguments.output.write_bytes(written)
    else:
        # As bytes, so that it is UTF-8 whatever the locale says.
        sys.stdout.flush()
        sys.stdout.buffer.write(written)


def main(
    argv: Sequence[str] | None = None, *, transport: httpx.BaseTransport | None = None
) -> int:
    """Run the command in ``argv``, and return its exit code.

    A wrong command line exits with status 2. ``transport`` takes the place of
    the network in tests of ``models fetch``.
    """
    parser = _parser()
    arguments, unknown = parser.parse_known_args(argv)
    if unknown:
        names = [
            flag.group() for argument in unknown if (flag := _FLAG_NAME.match(argument))
        ]
        parser.error(f"unrecognized arguments: {' '.join(names) or '(not shown)'}")
    return arguments.run(arguments, transport)
