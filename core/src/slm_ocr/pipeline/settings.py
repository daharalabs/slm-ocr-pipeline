"""The settings of a parse: the flags of ``slm-ocr parse`` and the ``SLM_OCR_*``
variables, read into a ``PipelineConfig`` (C30).

The command and the **worker** read them through ``read_options``, so that a
variable means one thing wherever it is read, and a bad value gets the same
message (C83). A flag wins over its variable, and a variable that is empty counts
as not set.
"""

import math
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

import httpx
from pydantic import SecretStr, ValidationError

from slm_ocr.engine import Timeouts, check_headers
from slm_ocr.pipeline import models
from slm_ocr.pipeline.config import PipelineConfig, Shape
from slm_ocr.pipeline.documents import DocumentConfig
from slm_ocr.pipeline.profiles import profile_names

# For the help, so that it says what a parse does when nothing is given.
_DOCUMENT_DEFAULTS = DocumentConfig()
_PIPELINE_DEFAULTS = PipelineConfig.model_fields

# The characters of an HTTP header's name (RFC 9110, a token).
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


class SettingsError(Exception):
    """A setting that cannot be used, named by its flag or variable."""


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
    # ``httpx`` takes any number, and the socket refuses it in mid-parse.
    if url.port is not None and not 0 < url.port <= 65535:
        raise ValueError("its port is not between 1 and 65535")
    return value


def _switch(value: str) -> bool:
    if value.lower() in ("1", "true", "yes", "on"):
        return True
    if value.lower() in ("0", "false", "no", "off"):
        return False
    raise ValueError("not 1, true, yes, on, 0, false, no or off")


@dataclass(frozen=True)
class Setting:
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


_ENGINE_URL = Setting(
    "--engine-url",
    "SLM_OCR_ENGINE_URL",
    _engine_url,
    ("engine", "base_url"),
    "URL",
    "where the engine is, without /v1 (required)",
)
_MODEL = Setting(
    "--model",
    "SLM_OCR_MODEL",
    str,
    ("engine", "model"),
    "NAME",
    "the name the engine serves the recogniser under (required)",
)
_PROFILE = Setting(
    "--profile",
    "SLM_OCR_PROFILE",
    str,
    ("recognition", "profile"),
    "NAME",
    f"the recogniser profile, one of {', '.join(profile_names())} (required)",
)
_MODELS_DIR = Setting(
    "--models-dir",
    models.MODELS_DIR_VARIABLE,
    str,
    ("models_dir",),
    "DIR",
    "where the layout model's weights are (default: ~/.cache/slm-ocr/models)",
)
_WAIT_READY = Setting(
    "--wait-ready",
    "SLM_OCR_WAIT_READY",
    _seconds,
    (),
    "SECONDS",
    "first wait up to this long for the engine to be ready, for a cold start",
)

SETTINGS = (
    _ENGINE_URL,
    _MODEL,
    _PROFILE,
    Setting(
        "--shape",
        "SLM_OCR_SHAPE",
        str,
        ("shape",),
        "SHAPE",
        f"{' or '.join(Shape)} (default: {_PIPELINE_DEFAULTS['shape'].default})",
    ),
    Setting(
        "--concurrency",
        "SLM_OCR_CONCURRENCY",
        _integer,
        ("concurrency",),
        "N",
        "the most recognition requests in flight "
        f"(default: {_PIPELINE_DEFAULTS['concurrency'].default})",
    ),
    Setting(
        "--dpi",
        "SLM_OCR_DPI",
        _number,
        ("documents", "dpi"),
        "DPI",
        "the resolution a PDF page is rendered at "
        f"(default: {_DOCUMENT_DEFAULTS.dpi:g})",
    ),
    Setting(
        "--max-long-side",
        "SLM_OCR_MAX_LONG_SIDE",
        _integer,
        ("documents", "max_long_side"),
        "PIXELS",
        "the most pixels the longer side of a page image has "
        f"(default: {_DOCUMENT_DEFAULTS.max_long_side})",
    ),
    Setting(
        "--max-pages",
        "SLM_OCR_MAX_PAGES",
        _integer,
        ("documents", "max_pages"),
        "N",
        f"refuse a document with more pages (default: {_DOCUMENT_DEFAULTS.max_pages})",
    ),
    _MODELS_DIR,
    Setting(
        "--max-tokens",
        "SLM_OCR_MAX_TOKENS",
        _integer,
        ("recognition", "max_tokens"),
        "N",
        "the token limit of a response, in place of the profile's",
    ),
    _WAIT_READY,
    Setting(
        "--read-timeout",
        "SLM_OCR_READ_TIMEOUT",
        _seconds,
        ("engine", "read_timeout"),
        "SECONDS",
        f"how long to wait for the engine to send more (default: {Timeouts.read:g})",
    ),
    Setting(
        "--overall-timeout",
        "SLM_OCR_OVERALL_TIMEOUT",
        _seconds,
        ("engine", "overall_timeout"),
        "SECONDS",
        "how long one recognition request may take, its retries and redirects "
        f"included (default: {Timeouts.overall:g})",
    ),
)

HEADER_FLAG = "--engine-header"
HEADERS_VARIABLE = "SLM_OCR_ENGINE_HEADERS"
REPORT_FLAG = "--report"
REPORT_VARIABLE = "SLM_OCR_REPORT"

VARIABLES = (
    *(setting.variable for setting in SETTINGS),
    HEADERS_VARIABLE,
    REPORT_VARIABLE,
)
"""Every variable that configures ``parse``."""


@dataclass(frozen=True)
class Options:
    """What the flags and variables of one ``parse`` say."""

    config: PipelineConfig
    wait_ready: float | None
    report: bool


def _converted[T](source: str, value: str, convert: Callable[[str], T]) -> T:
    """``value`` of ``source``, a flag or a variable, converted."""
    try:
        return convert(value)
    except ValueError as error:
        raise SettingsError(f"{source}: {error}") from None


def _headers(
    environ: Mapping[str, str], lines: Sequence[str] | None
) -> dict[str, SecretStr]:
    """The engine's headers: those of the flags, or else of the variable."""
    if lines is None:
        return read_header_variable(environ, HEADERS_VARIABLE)
    return _checked_headers(HEADER_FLAG, lines)


def read_header_variable(
    environ: Mapping[str, str], variable: str
) -> dict[str, SecretStr]:
    """The headers of ``variable``, written as ``SLM_OCR_ENGINE_HEADERS`` is: one
    ``Name: value`` a line, blank lines left out; none where it is not set. A
    value that cannot be used raises ``SettingsError``, which quotes no value."""
    written = environ.get(variable, "")
    return _checked_headers(
        variable, [line for line in written.splitlines() if line.strip()]
    )


def _checked_headers(source: str, lines: Sequence[str]) -> dict[str, SecretStr]:
    """The headers of ``lines``, each ``Name: value``. No value is quoted in an
    error, as it can be a secret."""
    headers: dict[str, str] = {}
    for line in lines:
        name, colon, value = line.partition(":")
        name = name.strip()
        if not colon or not _HEADER_NAME.fullmatch(name):
            raise SettingsError(f"{source}: a header is given as 'Name: value'")
        if name.lower() in (other.lower() for other in headers):
            raise SettingsError(f"{source}: the header {name!r} is given twice")
        value = value.strip()
        # Most likely a value left out of the quotes, which is then read as the
        # document and would be quoted in an error about that file.
        if not value:
            raise SettingsError(f"{source}: the header {name!r} has no value")
        headers[name] = value
    try:
        check_headers(headers)
    except ValueError as error:
        raise SettingsError(f"{source}: {error}") from None
    return {name: SecretStr(value) for name, value in headers.items()}


def read_options(
    environ: Mapping[str, str],
    *,
    flags: Mapping[str, str] | None = None,
    header_lines: Sequence[str] | None = None,
    report: bool = False,
    ignored: Collection[str] = (),
) -> Options:
    """The settings of a parse, checked; ``SettingsError`` for the first that
    cannot be used.

    ``flags`` holds the values given on a command line, by flag, ``header_lines``
    those of ``--engine-header``, and ``report`` whether ``--report`` was given.
    The variables named in ``ignored`` are not read, for a caller to which what
    they set does not apply.
    """
    flags = flags or {}
    environ = {name: value for name, value in environ.items() if name not in ignored}
    top: dict[str, object] = {}
    sections: dict[str, dict[str, object]] = {
        "engine": {"headers": _headers(environ, header_lines)},
        "documents": {},
        "recognition": {},
    }
    # What gave each value of the configuration, to name it if it is wrong.
    sources: dict[tuple[str, ...], str] = {}
    given: set[Setting] = set()
    wait_ready: float | None = None
    for setting in SETTINGS:
        source = setting.flag
        value = flags.get(setting.flag)
        # The library reads the models directory's variable itself, and a
        # single-stage parse, which loads no layout model, has to run with it set.
        if value is None and setting is not _MODELS_DIR:
            source = setting.variable
            value = environ.get(source) or None
        if value is None:
            continue
        converted = _converted(source, value, setting.convert)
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
            raise SettingsError(f"{setting.flag} (or {setting.variable}) is required")

    if not report and (value := environ.get(REPORT_VARIABLE)):
        report = _converted(REPORT_VARIABLE, value, _switch)

    try:
        config = PipelineConfig.model_validate(top | sections)
    except ValidationError as error:
        raise SettingsError(_faults(error, sources)) from None
    return Options(config=config, wait_ready=wait_ready, report=report)


def _faults(error: ValidationError, sources: Mapping[tuple[str, ...], str]) -> str:
    """What is wrong with a configuration, naming the flag or variable."""
    faults: list[str] = []
    for fault in error.errors(include_input=False, include_url=False):
        source = sources.get(tuple(str(part) for part in fault["loc"]))
        message = fault["msg"].removeprefix("Value error, ")
        if source:
            message = f"{source}: {message}"
        else:
            # A fault of the whole configuration names fields. Of those only
            # this one can come from the command, by its flag.
            message = message.replace(_MODELS_DIR.key[0], _MODELS_DIR.flag)
        faults.append(message)
    return "; ".join(faults)
