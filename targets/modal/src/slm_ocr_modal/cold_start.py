"""The **cold-start file** of one run from zero (C182): its models and its writer.

``results/schema/cold-start.v1.schema.json`` describes the file, and these models
say the same, but for the order of the points, which a schema cannot say. A file
is of one kind: ``engine``, the points of an engine's start (C60), or
``end-to-end``, from submitting a **job** to receiving its result.

A file holds no URL, no header and no home directory's path. The writer also
takes the run's secrets, and writes nothing if one of them, or the machine's
name, is anywhere in it.

The points are UTC times. Each is of one of three clocks: the client's, the
target's (the job's own times) and the engine container's. The points of one
clock are never out of order; two clocks, each NTP-synchronised, may differ by up
to ``CLOCK_TOLERANCE``.
"""

import json
import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Literal, Self, cast

from pydantic import (
    AwareDatetime,
    BeforeValidator,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationInfo,
    model_validator,
)

from slm_ocr_modal.published import (
    Client,
    Machine,
    Part,
    Secrets,
    Text,
    optional,
    refuse,
    shortened,
    write_atomically,
)

SCHEMA_VERSION = "1.0.0"

CLOCK_TOLERANCE = timedelta(seconds=1)

# The points that are written where the engine's container runs (C60). Its
# wrapper records them under these names.
CONTAINER_POINTS = (
    "container_started",
    "engine_process_started",
    "weights_loaded",
    "engine_ready",
)

# What no string of a file may hold: a URL or an address, a header, a home
# directory's path. They are the schema's patterns, so case is spelled out: JSON
# Schema has no flag for it.
REFUSED_IN_TEXT = (
    r"://",
    r"\.[Mm][Oo][Dd][Aa][Ll]\.[Rr][Uu][Nn]",
    r"[0-9]{1,3}(\.[0-9]{1,3}){3}:[0-9]",
    r"[Ll][Oo][Cc][Aa][Ll][Hh][Oo][Ss][Tt]:[0-9]",
    r"[Mm][Oo][Dd][Aa][Ll]-([Kk][Ee][Yy]|[Ss][Ee][Cc][Rr][Ee][Tt])",
    r"[Aa][Uu][Tt][Hh][Oo][Rr][Ii][Zz][Aa][Tt][Ii][Oo][Nn]",
    r"[Bb][Ee][Aa][Rr][Ee][Rr] ",
    r"[Cc][Oo][Oo][Kk][Ii][Ee]",
    r"[Aa][Pp][Ii]-?[Kk][Ee][Yy]",
    r"--(engine-)?header",
    r"(/Users/|/home/)[^/ ]",
    r"[A-Za-z]:[\\/]+[Uu][Ss][Ee][Rr][Ss][\\/]",
)
_REFUSED = re.compile("|".join(f"(?:{pattern})" for pattern in REFUSED_IN_TEXT))

_CLIENT, _TARGET, _CONTAINER = "client", "target", "container"
_CLOCKS = {
    "request_sent": _CLIENT,
    "accepted": _CLIENT,
    "first_token_received": _CLIENT,
    "last_token_received": _CLIENT,
    "result_received": _CLIENT,
    "job_started": _TARGET,
    "job_finished": _TARGET,
    **dict.fromkeys(CONTAINER_POINTS, _CONTAINER),
}

_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z"
)


_HOW_A_TIME_IS_WRITTEN = "write a time as RFC 3339 does, in UTC, ending in Z"


def _read_time(text: str) -> datetime:
    # Pydantic, and ``fromisoformat``, would also read other forms as a time.
    if not _TIMESTAMP.fullmatch(text):
        raise ValueError(_HOW_A_TIME_IS_WRITTEN)
    return datetime.fromisoformat(text)


def _written_time(value: object, info: ValidationInfo) -> object:
    if info.mode == "json" and isinstance(value, str):
        return _read_time(value)
    if isinstance(value, datetime) and value.utcoffset() != timedelta(0):
        raise ValueError("a time is in UTC")
    return value


def timeline_points(entry: object) -> dict[str, datetime]:
    """The points of ``entry``, what the wrapper in an engine's container holds in
    the Dict under its engine's name (results/README.md)::

        {"container": <Modal task ID>, "points": {<point name>: <time>}}

    Raises ``ValueError``, which quotes nothing of it, for anything else."""
    held = cast("dict[str, object]", entry) if isinstance(entry, dict) else {}
    points = held.get("points")
    if (
        set(held) != {"container", "points"}
        or not isinstance(held["container"], str)
        or not isinstance(points, dict)
    ):
        raise ValueError("it is not a container and its points")
    read: dict[str, datetime] = {}
    for name, value in cast("dict[str, object]", points).items():
        if name not in CONTAINER_POINTS:
            raise ValueError(f"a point is none of {', '.join(CONTAINER_POINTS)}")
        try:
            read[name] = _read_time(value if isinstance(value, str) else "")
        except ValueError:
            raise ValueError(
                f"{name} is not a time: {_HOW_A_TIME_IS_WRITTEN}"
            ) from None
    return read


Time = Annotated[AwareDatetime, BeforeValidator(_written_time)]
_Slug = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]
_Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


def _in_order(points: Part, *chains: Sequence[str]) -> None:
    """Raise ``ValueError`` if a point of a chain is before the one ahead of it
    that is there."""
    for chain in chains:
        there = [
            (name, at)
            for name in chain
            if (at := cast("datetime | None", getattr(points, name))) is not None
        ]
        for (earlier, before), (later, after) in pairwise(there):
            same_clock = _CLOCKS[earlier] == _CLOCKS[later]
            if after < before - (timedelta(0) if same_clock else CLOCK_TOLERANCE):
                raise ValueError(f"points out of order: {later} is before {earlier}")


class EnginePoints(Part):
    """Every point of C60."""

    request_sent: Time
    container_started: Time
    engine_process_started: Time
    weights_loaded: Time
    engine_ready: Time
    first_token_received: Time
    last_token_received: Time

    @model_validator(mode="after")
    def _are_in_order(self) -> Self:
        _in_order(
            self,
            (
                "request_sent",
                *CONTAINER_POINTS,
                "first_token_received",
                "last_token_received",
            ),
            # The client's own, which the container's between them would let
            # differ by the tolerance twice.
            ("request_sent", "first_token_received", "last_token_received"),
        )
        return self


class EndToEndPoints(Part):
    """Every point of C182. Those of the engine's container are there where its
    wrapper gives them (C60)."""

    request_sent: Time
    accepted: Time
    container_started: Time | None = optional()
    weights_loaded: Time | None = optional()
    engine_ready: Time | None = optional()
    job_started: Time
    job_finished: Time
    result_received: Time

    @model_validator(mode="after")
    def _are_in_order(self) -> Self:
        # The 202 and the job's start are not ordered: the job may start before
        # the client has its answer.
        _in_order(
            self,
            ("request_sent", "accepted", "result_received"),
            ("request_sent", "job_started", "job_finished", "result_received"),
            (
                "request_sent",
                "container_started",
                "weights_loaded",
                "engine_ready",
                "job_started",
            ),
        )
        return self


class Engine(Part):
    name: _Slug
    version: Text


class Images(Part):
    """The digest of every image of the run."""

    engine: _Digest
    # The images the others are built from or copied from, by what they are.
    base: _Digest | None = optional()
    uv: _Digest | None = optional()


def _strings(value: JsonValue) -> list[str]:
    """Every value of ``value``, which holds no list and no number."""
    if isinstance(value, dict):
        return [text for child in value.values() for text in _strings(child)]
    return [str(value)]


class Facts(Part):
    """What a file says of a run besides its kind and its points."""

    schema_version: Literal["1.0.0"]
    id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
    """With the day of the run, the file's name."""
    commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    command: Text
    app: _Slug
    engine: Engine
    images: Images
    gpu: Text
    """As Modal reports it."""
    client: Client
    compile_cache: Literal["empty", "filled"]
    """The state of the engine's compile cache as the engine started."""

    @model_validator(mode="after")
    def _holds_no_url_header_or_home_path(self) -> Self:
        if any(
            _REFUSED.search(text) for text in _strings(self.model_dump(mode="json"))
        ):
            raise ValueError("it holds a URL, a header or a home directory's path")
        return self


class EndToEndFacts(Facts):
    """The facts of an ``end-to-end`` file, whose run has the project's own images
    (C189)."""

    @model_validator(mode="after")
    def _names_the_images_its_own_are_made_of(self) -> Self:
        if self.images.base is None or self.images.uv is None:
            raise ValueError("give the digests of the base and uv images too")
        return self


class EngineColdStart(Facts):
    kind: Literal["engine"]
    points: EnginePoints


class EndToEndColdStart(EndToEndFacts):
    kind: Literal["end-to-end"]
    points: EndToEndPoints


ColdStart = EngineColdStart | EndToEndColdStart
_COLD_START: TypeAdapter[ColdStart] = TypeAdapter(
    Annotated[ColdStart, Field(discriminator="kind")]
)


def parse(text: str) -> ColdStart:
    """The cold-start file that ``text`` holds. Anything else raises
    ``pydantic.ValidationError``."""
    return _COLD_START.validate_json(text)


def place(cold_start: ColdStart) -> str:
    """Where a file goes under ``results/cold-start/``."""
    day = cold_start.points.request_sent.date()
    return f"{cold_start.app}/{day}-{cold_start.id}.json"


def write(
    cold_start: ColdStart, results_dir: Path, *, secrets: Secrets, machine: Machine
) -> Path:
    """Write ``cold_start`` under ``results_dir`` and return the path. The home
    directory is written as ``~``. Raise ``SecretFoundError``, and write nothing,
    if a secret of the run, another home directory's path or the machine's name
    is anywhere in it."""
    data = shortened(cold_start.model_dump(mode="json"), machine)
    refuse(data, secrets, machine)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    path = results_dir / place(cold_start)
    write_atomically(path, text)
    return path
