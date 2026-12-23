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
import math
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

import httpx
from pydantic import SecretStr, ValidationError

from slm_ocr.engine import EngineError, EngineTimeoutError, check_headers
from slm_ocr.pipeline import models
from slm_ocr.pipeline.config import PipelineConfig, Shape
from slm_ocr.pipeline.profiles import profile_names

# Imported by ``_pipeline`` when a parse is made, and here only for its types.
if TYPE_CHECKING:
    from slm_ocr.pipeline.parsing import ParseOutcome, Pipeline

# By ``Outcome``.
_EXIT_CODES = {"succeeded": 0, "partial": 3, "failed": 1}

# The characters of an HTTP header's name (RFC 9110, a token).
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def _integer(value: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise ValueError("not a whole number") from None


def _number(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        raise ValueError("not a number") from None


def _seconds(value: str) -> float:
    seconds = _number(value)
    if not (math.isfinite(seconds) and seconds > 0):
        raise ValueError("not a number of seconds above 0")
    return seconds


def _engine_url(value: str) -> str:
    # The value is not quoted: a URL can hold a password.
    wrong = "not an http or https URL with a host"
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        raise ValueError(wrong) from None
    if url.scheme not in ("http", "https") or not url.host:
        raise ValueError(wrong)
    return value


def _switch(value: str) -> bool:
    if value.lower() in ("1", "true", "yes", "on"):
        return True
    if value.lower() in ("0", "false", "no", "off"):
        return False
    raise ValueError("not 1, true, yes, on, 0, false, no or off")


@dataclass(frozen=True)
class _Setting:
    """One option of ``parse`` that takes a value."""

    flag: str
    variable: str
    convert: Callable[[str], object]

    key: tuple[str, ...]
    """Where its value goes in the ``PipelineConfig``; empty if it goes
    nowhere there."""

    metavar: str
    help: str

    @property
    def name(self) -> str:
        """Its attribute in the parsed arguments."""
        return self.flag.removeprefix("--").replace("-", "_")


_ENGINE_URL = _Setting(
    "--engine-url",
    "SLM_OCR_ENGINE_URL",
    _engine_url,
    ("engine", "base_url"),
    "URL",
    "where the engine is, without /v1 (required)",
)
_MODEL = _Setting(
    "--model",
    "SLM_OCR_MODEL",
    str,
    ("engine", "model"),
    "NAME",
    "the name the engine serves the recogniser under (required)",
)
_PROFILE = _Setting(
    "--profile",
    "SLM_OCR_PROFILE",
    str,
    ("recognition", "profile"),
    "NAME",
    f"the recogniser profile, one of {', '.join(profile_names())} (required)",
)
_MODELS_DIR = _Setting(
    "--models-dir",
    models.MODELS_DIR_VARIABLE,
    str,
    ("models_dir",),
    "DIR",
    "where the layout model's weights are (default: ~/.cache/slm-ocr/models)",
)
_WAIT_READY = _Setting(
    "--wait-ready",
    "SLM_OCR_WAIT_READY",
    _seconds,
    (),
    "SECONDS",
    "first wait up to this long for the engine to be ready, for a cold start",
)

_SETTINGS = (
    _ENGINE_URL,
    _MODEL,
    _PROFILE,
    _Setting(
        "--shape",
        "SLM_OCR_SHAPE",
        str,
        ("shape",),
        "SHAPE",
        f"{' or '.join(Shape)} (default: {Shape.TWO_STAGE})",
    ),
    _Setting(
        "--concurrency",
        "SLM_OCR_CONCURRENCY",
        _integer,
        ("concurrency",),
        "N",
        "the most recognition requests in flight (default: 32)",
    ),
    _Setting(
        "--dpi",
        "SLM_OCR_DPI",
        _number,
        ("documents", "dpi"),
        "DPI",
        "the resolution a PDF page is rendered at (default: 200)",
    ),
    _Setting(
        "--max-long-side",
        "SLM_OCR_MAX_LONG_SIDE",
        _integer,
        ("documents", "max_long_side"),
        "PIXELS",
        "the most pixels the longer side of a page image has (default: 3500)",
    ),
    _Setting(
        "--max-pages",
        "SLM_OCR_MAX_PAGES",
        _integer,
        ("documents", "max_pages"),
        "N",
        "refuse a document with more pages (default: 500)",
    ),
    _MODELS_DIR,
    _Setting(
        "--max-tokens",
        "SLM_OCR_MAX_TOKENS",
        _integer,
        ("recognition", "max_tokens"),
        "N",
        "the token limit of a response, in place of the profile's",
    ),
    _WAIT_READY,
)

_HEADER_FLAG = "--engine-header"
_HEADERS_VARIABLE = "SLM_OCR_ENGINE_HEADERS"
_REPORT_FLAG = "--report"
_REPORT_VARIABLE = "SLM_OCR_REPORT"

VARIABLES = (
    *(setting.variable for setting in _SETTINGS),
    _HEADERS_VARIABLE,
    _REPORT_VARIABLE,
)
"""Every variable that configures ``parse``."""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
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
    for setting in _SETTINGS:
        parse.add_argument(
            setting.flag,
            metavar=setting.metavar,
            help=f"{setting.help} [{setting.variable}]",
        )
    parse.add_argument(
        _HEADER_FLAG,
        action="append",
        metavar="'NAME: VALUE'",
        help="a header sent to the engine with every request; repeat it for more "
        f"[{_HEADERS_VARIABLE}, one header a line]",
    )
    parse.add_argument(
        _REPORT_FLAG,
        action="store_true",
        help=f"write the parse report to standard error [{_REPORT_VARIABLE}]",
    )


def _fetch(arguments: argparse.Namespace, transport: httpx.BaseTransport | None) -> int:
    try:
        directory = models.fetch_layout_model(arguments.models_dir, transport=transport)
    except (models.ModelError, OSError) as error:
        print(f"slm-ocr: {error}", file=sys.stderr)
        return 1
    print(directory)
    return 0


@dataclass(frozen=True)
class _Options:
    """What the flags and variables of one ``parse`` say."""

    config: PipelineConfig
    wait_ready: float | None
    report: bool


def _converted[T](
    parser: argparse.ArgumentParser,
    source: str,
    value: str,
    convert: Callable[[str], T],
) -> T:
    """``value`` of ``source``, a flag or a variable, converted."""
    try:
        return convert(value)
    except ValueError as error:
        parser.error(f"{source}: {error}")


def _headers(arguments: argparse.Namespace) -> dict[str, SecretStr]:
    """The engine's headers: those of the flags, or else of the variable. No
    value is quoted in an error, as it can be a secret."""
    parser: argparse.ArgumentParser = arguments.parser
    source = _HEADER_FLAG
    lines: list[str] | None = arguments.engine_header
    if lines is None:
        source = _HEADERS_VARIABLE
        written = os.environ.get(_HEADERS_VARIABLE, "")
        lines = [line for line in written.splitlines() if line.strip()]
    headers: dict[str, str] = {}
    for line in lines:
        name, colon, value = line.partition(":")
        name = name.strip()
        if not colon or not _HEADER_NAME.fullmatch(name):
            parser.error(f"{source}: a header is given as 'Name: value'")
        if name.lower() in (other.lower() for other in headers):
            parser.error(f"{source}: the header {name!r} is given twice")
        headers[name] = value.strip()
    try:
        check_headers(headers)
    except ValueError as error:
        parser.error(f"{source}: {error}")
    return {name: SecretStr(value) for name, value in headers.items()}


def _options(arguments: argparse.Namespace) -> _Options:
    """The flags and variables, checked. A wrong one exits with status 2."""
    parser: argparse.ArgumentParser = arguments.parser
    top: dict[str, object] = {}
    sections: dict[str, dict[str, object]] = {
        "engine": {"headers": _headers(arguments)},
        "documents": {},
        "recognition": {},
    }
    # What gave each value of the configuration, to name it if it is wrong.
    sources: dict[tuple[str, ...], str] = {}
    given: set[_Setting] = set()
    wait_ready: float | None = None
    for setting in _SETTINGS:
        source = setting.flag
        value: str | None = getattr(arguments, setting.name)
        # The library reads the models directory's variable itself, and a
        # single-stage parse, which loads no layout model, has to run with it set.
        if value is None and setting is not _MODELS_DIR:
            source = setting.variable
            value = os.environ.get(source) or None
        if value is None:
            continue
        converted = _converted(parser, source, value, setting.convert)
        given.add(setting)
        sources[setting.key] = source
        match setting.key:
            case (section, field):
                sections[section][field] = converted
            case (field,):
                top[field] = converted
            case _:  # The one option that is not part of the configuration.
                wait_ready = cast("float", converted)
    for setting in (_ENGINE_URL, _MODEL, _PROFILE):
        if setting not in given:
            parser.error(f"{setting.flag} (or {setting.variable}) is required")

    report: bool = arguments.report
    if not report and (value := os.environ.get(_REPORT_VARIABLE)):
        report = _converted(parser, _REPORT_VARIABLE, value, _switch)

    try:
        config = PipelineConfig.model_validate(top | sections)
    except ValidationError as error:
        parser.error(_faults(error, sources))
    return _Options(config=config, wait_ready=wait_ready, report=report)


def _faults(error: ValidationError, sources: Mapping[tuple[str, ...], str]) -> str:
    """What is wrong with a configuration, naming the flag or variable."""
    faults: list[str] = []
    for fault in error.errors(include_input=False, include_url=False):
        source = sources.get(tuple(str(part) for part in fault["loc"]))
        message = fault["msg"].removeprefix("Value error, ")
        faults.append(f"{source}: {message}" if source else message)
    return "; ".join(faults)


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
    sys.stderr.flush()
    kept = os.dup(2)
    try:
        with Path(os.devnull).open("wb") as nowhere:
            os.dup2(nowhere.fileno(), 2)
        from slm_ocr.pipeline.parsing import Pipeline
    finally:
        sys.stderr.flush()
        os.dup2(kept, 2)
        os.close(kept)
    return Pipeline


async def _parsed(
    pipeline_type: "type[Pipeline]", options: _Options, data: bytes
) -> "ParseOutcome":
    async with pipeline_type(options.config) as pipeline:
        if options.wait_ready is not None:
            try:
                await pipeline.wait_until_ready(timeout=options.wait_ready)
            except EngineTimeoutError as error:
                raise _CannotParseError(str(error)) from error  # It says "not ready".
            except EngineError as error:
                raise _CannotParseError(f"the engine was not ready: {error}") from error
        return await pipeline.parse(data)


def _parse(arguments: argparse.Namespace, transport: httpx.BaseTransport | None) -> int:
    options = _options(arguments)
    try:
        data = arguments.file.read_bytes()
        outcome = asyncio.run(_parsed(_pipeline(), options, data))
        _write(arguments, options, outcome)
    except (_CannotParseError, models.ModelError, OSError) as error:
        print(f"slm-ocr: {error}", file=sys.stderr)
        return 1
    return _EXIT_CODES[outcome.outcome]


def _write(
    arguments: argparse.Namespace, options: _Options, outcome: "ParseOutcome"
) -> None:
    """Write what was asked for of ``outcome``: the report, and the result and
    its Markdown, or for a failed parse, which has no result, the error."""
    if options.report:
        print(outcome.report.model_dump_json(), file=sys.stderr)
    if outcome.error is not None:
        print(
            f"slm-ocr: {outcome.error.code}: {outcome.error.message}", file=sys.stderr
        )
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
    arguments = _parser().parse_args(argv)
    return arguments.run(arguments, transport)
