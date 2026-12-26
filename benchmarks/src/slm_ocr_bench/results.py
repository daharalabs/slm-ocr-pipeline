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

import hashlib
import json
import platform
import re
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal, Self, cast

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BeforeValidator,
    Field,
    JsonValue,
    ValidationInfo,
    model_validator,
)

from slm_ocr.pipeline.config import PipelineConfig
from slm_ocr.pipeline.documents import MAX_DOCUMENT_BYTES
from slm_ocr_modal.published import (
    Client as Client,
)
from slm_ocr_modal.published import (
    Machine,
    Part,
    optional,
    refuse,
    shortened,
)
from slm_ocr_modal.published import (
    SecretFoundError as SecretFoundError,
)
from slm_ocr_modal.published import (
    Secrets as Secrets,
)
from slm_ocr_modal.published import (
    recorded_command as recorded_command,
)
from slm_ocr_modal.published import (
    write_atomically as write_atomically,
)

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


class Run(Part):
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
    diagnostic: _Text | None = optional()


class Dataset(Part):
    repository: _Text
    revision: _Commit


class PageSet(Part):
    sha256: _Sha256
    pages: _PositiveCount
    subset: bool


class Scorer(Part):
    repository: _Text
    commit: _Commit
    environment: _Text
    image_digest: _ImageDigest | None = optional()
    pins: dict[str, _Text]
    configuration: _Configuration


class Benchmark(Part):
    name: _Slug
    version: _Text | None = optional()
    dataset: Dataset
    page_set: PageSet
    scorer: Scorer | None = optional()


class PipelineSystem(Part):
    """This project's **pipeline**."""

    kind: Literal["pipeline"]
    name: _Slug
    version: _Text
    commit: _Commit
    shape: Literal["two-stage", "single-stage"]
    profile: _Text
    layout_model_revision: _Text | None = optional()
    max_document_bytes: _PositiveCount
    configuration: _Configuration
    configuration_sha256: _Sha256


class BaselineSystem(Part):
    """A **baseline**."""

    kind: Literal["baseline"]
    name: _Slug
    version: _Text
    layout_model_revision: _Text | None = optional()
    configuration: _Configuration


class Recogniser(Part):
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


class Engine(Part):
    kind: Literal["modal", "simulator", "mac-local"]
    engine: _Text
    version: _Text | None = optional()
    image_digest: _ImageDigest | None = optional()
    recogniser: Recogniser | None = optional()
    served_name: _Text
    app: _Text | None = optional()
    function: _Text | None = optional()
    gpu: _Text | None = optional()
    max_containers: _PositiveCount | None = optional()

    @model_validator(mode="after")
    def _a_modal_engine_says_what_served(self) -> Self:
        missing = [name for name in _MODAL_FIELDS if getattr(self, name) is None]
        if self.kind == "modal" and missing:
            raise ValueError(f"a modal engine needs: {', '.join(missing)}")
        return self


class Interval(Part):
    low: float
    high: float
    level: Annotated[float, Field(gt=0, lt=1)]
    resamples: _PositiveCount | None = optional()
    seed: _Integer | None = optional()


class Score(Part):
    value: float
    interval: Interval | None = optional()


class Scores(Part):
    overall: Score | None = optional()
    metrics: dict[str, Score]
    categories: dict[str, Score]
    attributes: dict[str, dict[str, dict[str, float]]]


class Elapsed(Part):
    seconds: _Amount
    pages_per_second: _Amount


class PageRecord(Part):
    name: _Text
    outcome: Literal["succeeded", "cut_off", "refused", "failed"]
    seconds: _Amount | None = optional()
    completed_seconds: _Amount | None = optional()
    """In a throughput run, when the page's result was there, after the run
    started sending pages."""
    metrics: dict[str, float]


class RenderCounts(Part):
    failed: _Count
    timed_out: _Count


class FormulaRenders(Part):
    ground_truth: RenderCounts
    predictions: RenderCounts


class Failures(Part):
    terminal: dict[str, _Count]
    retried: dict[str, _Count]
    failed_requests: _Count | None = optional()
    unfinished_pages: _Count | None = optional()
    formula_renders: FormulaRenders | None = optional()
    scorer_fallbacks: dict[str, _Count] | None = optional()


class LargePage(Part):
    name: _Text
    bytes: Annotated[_Integer, Field(gt=MAX_DOCUMENT_BYTES)]


class Window(Part):
    first_completion: _PositiveCount
    last_completion: _PositiveCount
    pages: _PositiveCount
    seconds: Annotated[float, Field(gt=0)]


class Percentiles(Part):
    p50: _Amount
    p90: _Amount
    p99: _Amount


class Distribution(Part):
    min: _Amount
    mean: _Amount
    p50: _Amount
    p90: _Amount
    max: _Amount


class Saturation(Part):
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


class Throughput(Part):
    pages_per_second: _Amount
    warm_up_pages: _Count
    window: Window
    concurrency: _PositiveCount | None = optional()
    max_workers: _PositiveCount | None = optional()
    latency_seconds: Percentiles | None = optional()
    layout_seconds: _Amount | None = optional()
    saturation: Saturation

    @model_validator(mode="after")
    def _one_bound_on_pages_in_flight(self) -> Self:
        if (self.concurrency is None) == (self.max_workers is None):
            raise ValueError("give concurrency or max_workers, and not both")
        return self


class EngineCost(Part):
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
    session_metered_usd: _Amount | None = optional()
    session_metered_before_given: bool | None = optional()
    """Whether the reading before was given by hand, not read at the run's
    start. The readings themselves are not in the file."""


class ResultFile(Part):
    schema_version: Literal["1.1.0"]
    run: Run
    benchmark: Benchmark
    system: Annotated[PipelineSystem | BaselineSystem, Field(discriminator="kind")]
    engine: Engine
    client: Client
    scores: Scores | None = optional()
    elapsed: Elapsed | None = optional()
    pages: tuple[PageRecord, ...]
    failures: Failures
    pages_over_10_mib: tuple[LargePage, ...]
    throughput: Throughput | None = optional()
    engine_cost: EngineCost | None = optional()
    predictions_sha256: _Sha256 | None = optional()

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
        self._machine = Machine(
            Path.home() if home is None else home,
            platform.node() if host_name is None else host_name,
        )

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
        data = cast(dict[str, JsonValue], shortened(data, self._machine))
        refuse(data, self._secrets, self._machine)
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
