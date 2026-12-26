"""The **result file** of a **run**: its models and its writer (C112).

``results/schema/result.v1.schema.json`` describes the file, and these models
say the same. A figure that is not known is absent, never estimated.

Nothing secret is written. The writer is given the run's secrets, leaves every
key that names a header, a key, a token or a URL out of a recorded
configuration, and refuses to write a file in which a secret still appears.

Nothing that says whose machine it was is written either: the home directory
becomes ``~``, and a file that still holds another home directory's path or a
machine's name is refused. A run's command lines are recorded without the
machine's absolute paths (``recorded_command``).
"""

import base64
import hashlib
import json
import os
import platform
import re
import shlex
import tempfile
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal, Self, cast
from urllib.parse import parse_qsl, unquote, urlsplit

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    ValidationInfo,
    model_validator,
)

from slm_ocr.pipeline.config import PipelineConfig
from slm_ocr.pipeline.documents import MAX_DOCUMENT_BYTES

SCHEMA_VERSION = "1.1.0"


# The models read what the schema accepts, and nothing else.


def _whole_number(value: object) -> object:
    # JSON has one kind of number, and JSON Schema calls 2.0 an integer.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


# The forms the schema's patterns give. Pydantic would also read "20270105" as a
# time, and "0" as a day.
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?"
    r"(Z|[+-][0-9]{2}:[0-9]{2})"
)
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _written_time(value: object, info: ValidationInfo) -> object:
    if info.mode == "json" and isinstance(value, str):
        if not _TIMESTAMP.fullmatch(value):
            raise ValueError("write a time as RFC 3339 does, with Z or an offset")
        return datetime.fromisoformat(value)
    return value


def _written_date(value: object, info: ValidationInfo) -> object:
    if info.mode == "json" and isinstance(value, str):
        if not _DATE.fullmatch(value):
            raise ValueError("write a date as YYYY-MM-DD")
        return date.fromisoformat(value)
    return value


def _finite(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    # JSON has no NaN and no Infinity, and allow_inf_nan does not reach inside
    # a JsonValue.
    json.dumps(value, allow_nan=False)
    return value


_Slug = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]
_Text = Annotated[str, Field(min_length=1)]
_Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
_ImageDigest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
_Integer = Annotated[int, BeforeValidator(_whole_number)]
_Count = Annotated[_Integer, Field(ge=0)]
_PositiveCount = Annotated[_Integer, Field(ge=1)]
_Amount = Annotated[float, Field(ge=0)]
_Timestamp = Annotated[AwareDatetime, BeforeValidator(_written_time)]
_Date = Annotated[date, BeforeValidator(_written_date)]
_Configuration = Annotated[dict[str, JsonValue], AfterValidator(_finite)]


def _false(value: bool) -> bool:
    # Not Literal[False], which reads 0 as false.
    if value:
        raise ValueError("it is false")
    return value


_False = Annotated[bool, AfterValidator(_false)]


def _is_none(value: object) -> bool:
    return value is None


# A field that the file leaves out when there is nothing to say.
def _optional() -> None:
    return Field(default=None, exclude_if=_is_none)


class _Part(BaseModel):
    """A part of a result file. It refuses a field it does not have, a value of
    another type, and a ``null`` in a file: an unknown is absent."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        allow_inf_nan=False,
        ser_json_inf_nan="constants",
        hide_input_in_errors=True,
    )

    # After validation: a validator that runs before would have the file read by
    # the looser rules for Python values.
    @model_validator(mode="after")
    def _no_null(self, info: ValidationInfo) -> Self:
        if info.mode == "json":
            nulls = [n for n in self.model_fields_set if getattr(self, n) is None]
            if nulls:
                raise ValueError(f"an unknown is absent, not null: {', '.join(nulls)}")
        return self


class Run(_Part):
    id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
    kind: Literal["accuracy", "throughput"]
    commands: Annotated[tuple[_Text, ...], Field(min_length=1)]
    harness_commit: _Commit
    """This repository's commit the run was made from, whatever system ran: a
    baseline's figures depend on its driver and settings too. Where a run's
    predictions were scored again, it is the commit they were scored at, and a
    pipeline's ``system.commit`` is the one that parsed."""
    started_at: _Timestamp
    ended_at: _Timestamp
    diagnostic: _Text | None = _optional()


class Dataset(_Part):
    repository: _Text
    revision: _Commit


class PageSet(_Part):
    sha256: _Sha256
    pages: _PositiveCount
    subset: bool


class Scorer(_Part):
    repository: _Text
    commit: _Commit
    environment: _Text
    image_digest: _ImageDigest | None = _optional()
    pins: dict[str, _Text]
    configuration: _Configuration


class Benchmark(_Part):
    name: _Slug
    version: _Text | None = _optional()
    dataset: Dataset
    page_set: PageSet
    scorer: Scorer | None = _optional()


class PipelineSystem(_Part):
    """This project's **pipeline**."""

    kind: Literal["pipeline"]
    name: _Slug
    version: _Text
    commit: _Commit
    shape: Literal["two-stage", "single-stage"]
    profile: _Text
    layout_model_revision: _Text | None = _optional()
    max_document_bytes: _PositiveCount
    configuration: _Configuration
    configuration_sha256: _Sha256


class BaselineSystem(_Part):
    """A **baseline**."""

    kind: Literal["baseline"]
    name: _Slug
    version: _Text
    layout_model_revision: _Text | None = _optional()
    configuration: _Configuration


class Recogniser(_Part):
    repository: _Text
    revision: _Commit


# What a modal engine says about itself, that another kind may not know.
_MODAL_FIELDS = (
    "version",
    "image_digest",
    "recogniser",
    "app",
    "function",
    "gpu",
    "max_containers",
)


class Engine(_Part):
    kind: Literal["modal", "simulator", "mac-local"]
    engine: _Text
    version: _Text | None = _optional()
    image_digest: _ImageDigest | None = _optional()
    recogniser: Recogniser | None = _optional()
    served_name: _Text
    app: _Text | None = _optional()
    function: _Text | None = _optional()
    gpu: _Text | None = _optional()
    max_containers: _PositiveCount | None = _optional()

    @model_validator(mode="after")
    def _a_modal_engine_says_what_served(self) -> Self:
        missing = [name for name in _MODAL_FIELDS if getattr(self, name) is None]
        if self.kind == "modal" and missing:
            raise ValueError(f"a modal engine needs: {', '.join(missing)}")
        return self


class Client(_Part):
    """The hardware and operating system, and never the machine's name."""

    architecture: _Text
    processor: _Text | None = _optional()
    operating_system: _Text


class Interval(_Part):
    low: float
    high: float
    level: Annotated[float, Field(gt=0, lt=1)]
    resamples: _PositiveCount | None = _optional()
    seed: _Integer | None = _optional()


class Score(_Part):
    value: float
    interval: Interval | None = _optional()


class Scores(_Part):
    overall: Score | None = _optional()
    metrics: dict[str, Score]
    categories: dict[str, Score]
    attributes: dict[str, dict[str, dict[str, float]]]


class Elapsed(_Part):
    seconds: _Amount
    pages_per_second: _Amount


class PageRecord(_Part):
    name: _Text
    outcome: Literal["succeeded", "cut_off", "refused", "failed"]
    seconds: _Amount | None = _optional()
    completed_seconds: _Amount | None = _optional()
    """In a throughput run, when the page's result was there, after the run
    started sending pages."""
    metrics: dict[str, float]


class RenderCounts(_Part):
    failed: _Count
    timed_out: _Count


class FormulaRenders(_Part):
    ground_truth: RenderCounts
    predictions: RenderCounts


class Failures(_Part):
    terminal: dict[str, _Count]
    retried: dict[str, _Count]
    failed_requests: _Count | None = _optional()
    unfinished_pages: _Count | None = _optional()
    formula_renders: FormulaRenders | None = _optional()
    scorer_fallbacks: dict[str, _Count] | None = _optional()


class LargePage(_Part):
    name: _Text
    bytes: Annotated[_Integer, Field(gt=MAX_DOCUMENT_BYTES)]


class Window(_Part):
    first_completion: _PositiveCount
    last_completion: _PositiveCount
    pages: _PositiveCount
    seconds: Annotated[float, Field(gt=0)]


class Percentiles(_Part):
    p50: _Amount
    p90: _Amount
    p99: _Amount


class Distribution(_Part):
    min: _Amount
    mean: _Amount
    p50: _Amount
    p90: _Amount
    max: _Amount


class Saturation(_Part):
    samples: _PositiveCount
    expected_samples: _Count
    """What one sample every interval would have given over the window."""
    share_at_stated_concurrency: Annotated[float, Field(ge=0, le=1)]
    """The share of the samples in which as many requests were at the engine,
    running and waiting, as the system keeps in flight at most."""
    max_num_seqs: _PositiveCount
    share_saturated: Annotated[float, Field(ge=0, le=1)]
    saturated: bool
    running: Distribution
    waiting: Distribution


class Throughput(_Part):
    pages_per_second: _Amount
    warm_up_pages: _Count
    window: Window
    concurrency: _PositiveCount | None = _optional()
    max_workers: _PositiveCount | None = _optional()
    latency_seconds: Percentiles | None = _optional()
    layout_seconds: _Amount | None = _optional()
    saturation: Saturation

    @model_validator(mode="after")
    def _one_bound_on_pages_in_flight(self) -> Self:
        if (self.concurrency is None) == (self.max_workers is None):
            raise ValueError("give concurrency or max_workers, and not both")
        return self


class EngineCost(_Part):
    """The engine container alone, warm and before credits."""

    gpu: _Text
    prices_source: _Text
    prices_checked: _Date
    usd_per_second_at_requests: _Amount
    usd_per_second_at_limits: _Amount
    usd_per_1000_pages_at_requests: _Amount
    usd_per_1000_pages_at_limits: _Amount
    layout_priced: _False
    """Layout detection on the client is not in the price."""
    session_metered_usd: _Amount | None = _optional()
    session_metered_before_given: bool | None = _optional()
    """Whether the reading before was given by hand, not read at the run's
    start. The readings themselves are not in the file."""


class ResultFile(_Part):
    schema_version: Literal["1.1.0"]
    run: Run
    benchmark: Benchmark
    system: Annotated[PipelineSystem | BaselineSystem, Field(discriminator="kind")]
    engine: Engine
    client: Client
    scores: Scores | None = _optional()
    elapsed: Elapsed | None = _optional()
    pages: tuple[PageRecord, ...]
    failures: Failures
    pages_over_10_mib: tuple[LargePage, ...]
    throughput: Throughput | None = _optional()
    engine_cost: EngineCost | None = _optional()
    predictions_sha256: _Sha256 | None = _optional()

    @model_validator(mode="after")
    def _holds_what_its_kind_of_run_measures(self) -> Self:
        if self.run.kind == "throughput":
            if self.throughput is None:
                raise ValueError("a throughput run needs: throughput")
            return self
        missing = [
            name
            for name, value in (
                ("scores", self.scores),
                ("benchmark.scorer", self.benchmark.scorer),
                ("predictions_sha256", self.predictions_sha256),
            )
            if value is None
        ]
        if missing:
            raise ValueError(f"an accuracy run needs: {', '.join(missing)}")
        return self


class SecretFoundError(Exception):
    """A result file would have shown a secret of the run, or whose machine it
    ran on. It was not written."""


_REDACTED = "<redacted>"

# A query's value, or a host's first label, shorter than this is not taken for a
# secret on its own: a version, a flag, "api" or "engine" would be found
# everywhere.
_SHORTEST_SECRET_ALONE = 8


def _labels_of_host(host: str) -> list[str]:
    """The first label of ``host``, where it says whose engine it is."""
    first, dot, _ = host.partition(".")
    if not dot:
        return []
    if host.endswith(".modal.run"):
        # "<workspace>--<app>...": both say whose it is, however short.
        return [first, first.partition("--")[0]]
    return [first] if len(first) >= _SHORTEST_SECRET_ALONE else []


def _parts_of_url(url: str) -> list[str]:
    """The URL and each part of it that gives the engine or a credential away."""
    # Without the "//" a host would be read as a scheme.
    split = urlsplit(url if "//" in url else f"//{url}")
    host = split.hostname or ""
    userinfo, _, host_and_port = split.netloc.rpartition("@")
    password = unquote(split.password or "")
    # What a client sends a user and password as: "Basic <this>".
    sent = f"{unquote(split.username or '')}:{password}".encode()
    basic = base64.b64encode(sent).decode() if userinfo else ""
    encoded = [pair.partition("=")[2] for pair in split.query.split("&")]
    query_values = [
        value
        for value in (
            # As the URL has them, then decoded, with "+" as a space or as it is.
            *encoded,
            *map(unquote, encoded),
            *(value for _, value in parse_qsl(split.query)),
        )
        if len(value) >= _SHORTEST_SECRET_ALONE
    ]
    return [
        url,
        url.rstrip("/"),
        host_and_port,
        # A single label, such as "vllm", gives nothing away and is an ordinary
        # word.
        host if "." in host or ":" in host else "",
        *_labels_of_host(host),
        userinfo,
        split.password or "",
        password,
        basic,
        split.query,
        *query_values,
    ]


def configuration_hash(
    *,
    config: PipelineConfig,
    commit: str,
    engine_image_digest: str | None,
    recogniser: Recogniser | None,
    layout_model_revision: str | None,
    max_document_bytes: int,
) -> str:
    """The hash under which a page's record counts (C118): everything that
    changes what is computed. The engine's URL and headers, which change from
    one session to the next, are left out, so no secret goes into it, and so is
    where the layout model's weights are, which its revision identifies."""
    covered = {
        "commit": commit,
        "engine_image_digest": engine_image_digest,
        "recogniser": recogniser.model_dump(mode="json") if recogniser else None,
        "layout_model_revision": layout_model_revision,
        "max_document_bytes": max_document_bytes,
        "configuration": config.model_dump(
            mode="json",
            exclude={"engine": {"base_url", "headers"}, "models_dir": True},
        ),
    }
    canonical = json.dumps(covered, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class Secrets:
    """What a run holds that nothing the harness writes may show: the engine's
    URL and its parts, and every request header's name and value."""

    def __init__(
        self,
        engine_url: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        found = _parts_of_url(engine_url) if engine_url else []
        for name, value in (headers or {}).items():
            # A value such as "Bearer <token>" also gives its token away alone.
            found += [name, value, value.rpartition(" ")[2]]
        # Longest first, so that a whole URL goes before the host inside it.
        secrets = sorted({s for s in found if s.strip()}, key=len, reverse=True)
        self._folded = tuple(secret.casefold() for secret in secrets)
        self._pattern = (
            re.compile("|".join(map(re.escape, secrets)), re.IGNORECASE)
            if secrets
            else None
        )

    def redact(self, text: str) -> str:
        """``text`` with every secret replaced, in whatever case it is."""
        return self._pattern.sub(_REDACTED, text) if self._pattern else text

    def appear_in(self, text: str) -> bool:
        folded = text.casefold()
        return any(secret in folded for secret in self._folded)


# The words that make a key of a configuration name a header, a key, a token, a
# URL or another way to reach the engine. "tokens" is not one: a token limit is
# a model's setting.
_SECRET_WORDS = frozenset(
    {
        "address",
        "apikey",
        "auth",
        "authorization",
        "cookie",
        "cookies",
        "credential",
        "credentials",
        "endpoint",
        "headers",
        "host",
        "hostname",
        "hosts",
        "key",
        "keys",
        "passwd",
        "password",
        "port",
        "proxy",
        "secret",
        "secrets",
        "token",
        "uri",
        "uris",
        "url",
        "urls",
    }
)


def _names_a_secret(key: str) -> bool:
    # "apiKey" and "HFToken" hold two words each.
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", key)
    split = [word for word in re.split(r"[^a-z0-9]+", words.casefold()) if word]
    # "auth_header" names a header. "header" alone is a layout label.
    return not _SECRET_WORDS.isdisjoint(split) or (
        len(split) > 1 and split[-1] == "header"
    )


def without_secret_keys(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return {
            key: without_secret_keys(child)
            for key, child in value.items()
            if not _names_a_secret(key)
        }
    if isinstance(value, list):
        return [without_secret_keys(child) for child in value]
    return value


# A path into a user's home directory, on Windows, macOS or Linux, up to the end
# of the user's name. Only a Windows name can hold a space.
_HOME_PATH = re.compile(
    r"""(?i:[a-z]:[\\/]+users[\\/]+)"""
    r"""(?:[^\\/"'<>:|?*\r\n]+(?=[\\/])|[^\\/"'<>:|?*\s]+)"""
    r"""|(?:/Users/|/home/)[^\\/"'<>:\s]+"""
)

# A name a machine gives itself on its local network, which the host name the
# system reports need not be. "config.local.yaml" is a file, and not one.
_LOCAL_NETWORK_NAME = re.compile(
    r"(?<![\w.-])[A-Za-z0-9-]+\.local(?![\w-]|\.\w)", re.IGNORECASE
)

# Names a machine can have that name no one, and that are ordinary words.
_NAMES_OF_NO_ONE = frozenset({"localhost", "mac"})


class _Machine:
    """What says whose machine a run was on: its home directory and its name."""

    def __init__(self, home: Path, host_name: str) -> None:
        # A home directory that is a root says nothing, and would be everywhere.
        self._home = (
            re.compile(re.escape(str(home)) + r"(?![\w-]|\.[\w-])", re.IGNORECASE)
            if home != home.parent
            else None
        )
        # "Name-MacBook.local" is also known as "Name-MacBook".
        names = [
            name
            for name in (host_name, host_name.partition(".")[0])
            if len(name) >= 3
            and not name.isdigit()
            and name.casefold() not in _NAMES_OF_NO_ONE
        ]
        self._names = (
            re.compile(
                rf"(?<![A-Za-z0-9-])(?:{'|'.join(map(re.escape, names))})"
                r"(?![A-Za-z0-9-])",
                re.IGNORECASE,
            )
            if names
            else None
        )

    def shorten(self, text: str) -> str:
        """``text`` with the home directory written as ``~``."""
        return self._home.sub("~", text) if self._home else text

    def redact(self, text: str) -> str:
        """``text`` without another home directory's path or the machine's name."""
        text = _LOCAL_NETWORK_NAME.sub(_REDACTED, _HOME_PATH.sub(_REDACTED, text))
        return self._names.sub(_REDACTED, text) if self._names else text

    def appears_in(self, text: str) -> bool:
        return self.redact(text) != text


def _shortened(value: JsonValue, machine: _Machine) -> JsonValue:
    if isinstance(value, str):
        return machine.shorten(value)
    if isinstance(value, dict):
        return {
            machine.shorten(key): _shortened(child, machine)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [_shortened(child, machine) for child in value]
    return value


def _recorded_word(word: str, repository: Path) -> str:
    option, equals, value = word.partition("=")
    if not (option.startswith("--") and equals):
        option, equals, value = "", "", word
    path = Path(value)
    if not path.is_absolute():
        return word
    path, root = path.resolve(), repository.resolve()
    written = (
        path.relative_to(root).as_posix()
        if path.is_relative_to(root)
        else f"<elsewhere>/{path.name}"
    )
    return f"{option}{equals}{written}"


def recorded_command(words: Sequence[str], repository: Path) -> str:
    """The command line ``words`` as a run records it, in a result file that is
    public. An absolute path, alone or as ``--option=<path>``, is written from
    ``repository``, or, outside it, as ``<elsewhere>/`` and its last name. A
    relative path stays as typed."""
    return shlex.join(_recorded_word(word, repository) for word in words)


def write_atomically(path: Path, content: str) -> None:
    """Put ``content`` at ``path`` whole, or leave what was there."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as written:
            written.write(content)
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class Writer:
    """Writes a run's result file and logs, without the run's secrets and
    without what says whose machine it was: by default this machine, or the one
    with the given home directory and host name."""

    def __init__(
        self,
        secrets: Secrets,
        *,
        home: Path | None = None,
        host_name: str | None = None,
    ) -> None:
        self._secrets = secrets
        self._machine = _Machine(
            Path.home() if home is None else home,
            platform.node() if host_name is None else host_name,
        )

    def _refuse(self, value: JsonValue, at: str) -> None:
        """Look at every name and string of ``value``, as they are before JSON
        escapes them."""
        if isinstance(value, str):
            where = self._machine.redact(self._secrets.redact(at))
            if self._secrets.appear_in(value):
                raise SecretFoundError(
                    f"a secret of the run appears at {where}; nothing was written"
                )
            if self._machine.appears_in(value):
                raise SecretFoundError(
                    f"a home directory or the machine's name appears at {where}; "
                    "nothing was written"
                )
        if isinstance(value, dict):
            for key, child in value.items():
                self._refuse(key, f"{at}.{key}")
                self._refuse(child, f"{at}.{key}")
        if isinstance(value, list):
            for index, child in enumerate(value):
                self._refuse(child, f"{at}.{index}")

    def write_result(self, result: ResultFile, results_dir: Path) -> Path:
        """Write ``result`` under ``results_dir`` as
        ``<benchmark>/<system>/<day>-<run id>.json`` and return that path.

        Keys that name a secret are left out of the recorded configurations, as
        is the pipeline's ``models_dir``, and the home directory is written as
        ``~``. Raise ``SecretFoundError``, and
        write nothing, if a secret, another home directory's path or the
        machine's name is anywhere else in the file."""
        data: dict[str, JsonValue] = result.model_dump(mode="json")
        for owner in (
            data["system"],
            cast(dict[str, JsonValue], data["benchmark"]).get("scorer"),
        ):
            if isinstance(owner, dict):
                owner["configuration"] = without_secret_keys(owner["configuration"])
        system = cast(dict[str, JsonValue], data["system"])
        if system["kind"] == "pipeline":
            # Where a session keeps the weights changes nothing that is computed.
            configuration = cast(dict[str, JsonValue], system["configuration"])
            configuration.pop("models_dir", None)
        data = cast(dict[str, JsonValue], _shortened(data, self._machine))
        self._refuse(data, "file")
        text = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        # The text too, for a secret that would be written as a number.
        if self._secrets.appear_in(text):
            raise SecretFoundError(
                "a secret of the run appears in the file; nothing was written"
            )
        path = (
            results_dir
            / result.benchmark.name
            / result.system.name
            / f"{result.run.started_at:%Y-%m-%d}-{result.run.id}.json"
        )
        write_atomically(path, text)
        return path

    def write_log(self, log: str, path: Path) -> None:
        """Write ``log`` to ``path`` with every secret replaced, the home
        directory written as ``~``, and any other home directory's path and the
        machine's name replaced."""
        shortened = self._machine.shorten(self._secrets.redact(log))
        write_atomically(path, self._machine.redact(shortened))
