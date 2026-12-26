"""``just modal-target-cold-start``: record one **cold start** of the Modal target,
end to end (C182).

It counts the containers of the app and starts only if none runs. Then it submits
``two-page-text.pdf``, polls the job every 0.5 s, reads the result, and writes a
cold-start file of kind ``end-to-end`` under ``results/cold-start/``. The points
of the engine's container, where the wrapper in it gives them (C60), are read from
the engine's entry in the Dict named with ``--timeline-dict``
(results/README.md).

The headers the target's proxy asks for come from ``SLM_OCR_CONTRACT_HEADERS``,
as for the contract suite, so that no token is on a command line. Nothing it
prints or writes holds the target's URL or a header, and an argument it does not
take is not printed back, as it may be one.
"""

import argparse
import json
import os
import platform
import re
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast

import httpx
import modal
from pydantic import JsonValue, ValidationError

from slm_ocr.pipeline.settings import SettingsError, read_header_variable
from slm_ocr_modal import cold_start
from slm_ocr_modal.published import (
    Machine,
    SecretFoundError,
    Secrets,
    UncommittedChangesError,
    clean_commit,
    client,
    recorded_command,
    refuse,
)

# As for the contract suite (C176).
HEADERS_VARIABLE = "SLM_OCR_CONTRACT_HEADERS"
# The app of C172.
APP = "slm-ocr-target"
POLL_INTERVAL = 0.5
# A cold start may take long, as the suite's --poll-timeout of 6.8 allows.
POLL_TIMEOUT = 1200.0

REPOSITORY = Path(__file__).resolve().parents[5]
DOCUMENT = REPOSITORY / "contracts/examples/documents/two-page-text.pdf"

# The container's points an end-to-end file takes (C182).
_CONTAINER_POINTS = ("container_started", "weights_loaded", "engine_ready")
_UNFINISHED = ("queued", "running")

# A word that is an option's name and nothing else, so that it can be repeated.
_OPTION_NAME = re.compile(r"--[a-z]+(-[a-z]+)*")

Timeline = Callable[[], Mapping[str, datetime]]
"""Reads the points the engine's container has written."""


class RecorderError(Exception):
    """A cold start that cannot be recorded. Its message holds no URL and no
    header."""


class Containers(Protocol):
    def running(self) -> Mapping[str, int]:
        """The containers of each function of the app."""
        ...


class ModalContainers:
    """The containers of a deployed app, as Modal counts them."""

    def __init__(
        self,
        app: str,
        *,
        lookup: Callable[[str], Any] | None = None,
        function: Callable[[str, str], Any] | None = None,
    ) -> None:
        self._app = app
        # Looked up when used, so that a stand-in can be given.
        self._lookup = lookup or cast("Callable[[str], Any]", modal.App.lookup)
        self._function = function or cast("Any", modal.Function).from_name

    def running(self) -> Mapping[str, int]:
        info = self._lookup(self._app).info(refresh=True)
        # A function that is not listed would not be counted, and nor is a server.
        if not info.functions or info.servers:
            raise RecorderError(
                "the containers of the app cannot be counted: it lists no function, "
                "or it has a server"
            )
        return {
            name: self._function(self._app, name).get_current_stats().num_total_runners
            for name in info.functions
        }


def modal_dict_timeline(
    name: str, engine: str, *, from_name: Callable[[str], Any] | None = None
) -> Timeline:
    """The points of ``engine``'s entry in the Modal Dict ``name``; none where it
    has no entry. An entry of another layout raises ``RecorderError``."""
    open_dict = from_name or cast("Callable[[str], Any]", modal.Dict.from_name)

    def read() -> Mapping[str, datetime]:
        entry = open_dict(name).get(engine)
        if entry is None:
            return {}
        try:
            return cold_start.timeline_points(entry)
        except ValueError as error:
            raise RecorderError(
                f"the Dict's entry for {engine} cannot be used: {error}"
            ) from None

    return read


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _check_containers(containers: Containers) -> None:
    """Refuse a run that would not be from zero. What Modal answers is not
    repeated: it can name the workspace."""
    try:
        running = containers.running()
    except RecorderError:
        raise
    except Exception as error:
        raise RecorderError(
            f"the containers could not be counted ({type(error).__name__})"
        ) from None
    if busy := sorted(name for name, count in running.items() if count):
        raise RecorderError(
            f"a container of {', '.join(busy)} is running: a cold start begins "
            "with none"
        )


def _read_timeline(timeline: Timeline | None) -> Mapping[str, datetime]:
    if timeline is None:
        return {}
    try:
        return timeline()
    except RecorderError:
        raise
    except Exception as error:
        raise RecorderError(
            f"the Dict could not be read ({type(error).__name__})"
        ) from None


def _container_points(
    timeline: Timeline | None, since: datetime
) -> dict[str, datetime]:
    """The container's points of this run. One left by an earlier run, or that
    cannot be read, is left out and said, and costs no point of another clock."""
    if timeline is None:
        return {}
    try:
        held = _read_timeline(timeline)
    except RecorderError as error:
        _say(f"{error}: its points are not recorded")
        return {}
    points: dict[str, datetime] = {}
    for name in _CONTAINER_POINTS:
        at = held.get(name)
        if at is not None and at >= since - cold_start.CLOCK_TOLERANCE:
            points[name] = at
        else:
            _say(f"{name} is not recorded: the Dict holds no time of this run for it")
    return points


def _now() -> datetime:
    return datetime.now(UTC)


class _Job:
    """The job of one run, asked of the target."""

    def __init__(
        self, http: httpx.Client, *, poll_interval: float, poll_timeout: float
    ) -> None:
        self._http = http
        self._interval = poll_interval
        self._timeout = poll_timeout
        self._deadline = 0.0

    def submit(self, document: bytes) -> str:
        """The ID of the job of ``document``. It is sent once: sending it again
        would not be the same cold start."""
        try:
            response = self._http.post(
                "v1/jobs",
                files={"document": (DOCUMENT.name, document, "application/pdf")},
            )
            if response.status_code != 202:
                raise RecorderError(
                    f"the submission was answered {response.status_code}"
                )
            job_id = response.json()["job_id"]
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise RecorderError(
                f"the submission failed ({type(error).__name__})"
            ) from None
        self._deadline = time.monotonic() + self._timeout
        return str(job_id)

    def _read(self, path: str, what: str) -> tuple[httpx.Response | None, str]:
        """The answer to a read; or none, and why, while the target cannot give
        one."""
        try:
            response = self._http.get(path)
        except httpx.TransportError as error:
            return None, type(error).__name__
        if response.status_code == 200:
            return response, ""
        if response.status_code < 500 and response.status_code != 429:
            raise RecorderError(f"{what} was answered {response.status_code}")
        return None, str(response.status_code)

    def _wait(self, state: str) -> None:
        """Wait to ask again, unless the run has taken too long."""
        if time.monotonic() >= self._deadline:
            raise RecorderError(f"not finished in {self._timeout:g} s: {state}")
        time.sleep(self._interval)

    def finished(self, job_id: str) -> Mapping[str, str]:
        """The job once it has succeeded."""
        while True:
            response, why = self._read(f"v1/jobs/{job_id}", "the job")
            if response is None:
                self._wait(f"the job could not be read ({why})")
                continue
            try:
                job = cast("Mapping[str, str]", response.json())
                status = job.get("status")
            except (ValueError, AttributeError) as error:
                raise RecorderError(
                    f"the job cannot be read ({type(error).__name__})"
                ) from None
            if status == "succeeded":
                return job
            if status not in _UNFINISHED:
                raise RecorderError(f"the job ended {status}")
            self._wait(f"the job is {status}")

    def result(self, job_id: str) -> None:
        while True:
            response, why = self._read(f"v1/jobs/{job_id}/result", "the result")
            if response is not None:
                return
            self._wait(f"the result could not be read ({why})")


def _record(
    job: _Job, timeline: Timeline | None
) -> tuple[dict[str, datetime | str], datetime]:
    """One run: its points, and when its request was sent."""
    document = DOCUMENT.read_bytes()
    request_sent = _now()
    job_id = job.submit(document)
    accepted = _now()
    finished = job.finished(job_id)
    job.result(job_id)
    result_received = _now()
    points: dict[str, datetime | str] = {
        "request_sent": request_sent,
        "accepted": accepted,
        **_container_points(timeline, request_sent),
        "job_started": finished.get("started_at", ""),
        "job_finished": finished.get("finished_at", ""),
        "result_received": result_received,
    }
    return points, request_sent


def _written(value: datetime | str) -> str:
    """A time as the file writes it: in UTC, ending in ``Z``."""
    if isinstance(value, str):
        return value
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _points(points: Mapping[str, str], since: datetime) -> str:
    """Each point, with the seconds since the request."""
    lines: list[str] = []
    for name, value in points.items():
        try:
            seconds = (datetime.fromisoformat(value) - since).total_seconds()
        except (ValueError, TypeError):
            lines.append(f"  {name} {value}")
        else:
            lines.append(f"  {name} {value}  +{seconds:.3f} s")
    return "\n".join(lines)


def _positive(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        # argparse would print back what it could not read.
        value = 0.0
    if not 0 < value < float("inf"):
        raise argparse.ArgumentTypeError("a number of seconds above 0")
    return value


def _image(text: str) -> tuple[str, str]:
    name, equals, digest = text.partition("=")
    if not equals:
        raise argparse.ArgumentTypeError("an image is given as name=sha256:...")
    return name, digest


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="just modal-target-cold-start",
        description="Record one cold start of the Modal target, end to end, "
        "starting only if no container of the app runs.",
        # An abbreviation that could be two options would be printed back.
        allow_abbrev=False,
    )
    parser.add_argument("base_url", metavar="base-url", help="where the target is")
    parser.add_argument("--app", default=APP, help="the app (default: %(default)s)")
    parser.add_argument("--engine", required=True, help="such as vllm-glm-ocr")
    parser.add_argument("--engine-version", required=True)
    parser.add_argument(
        "--image",
        action="append",
        required=True,
        type=_image,
        metavar="NAME=DIGEST",
        help="the digest of an image: engine, base and uv, each given",
    )
    parser.add_argument("--gpu", required=True, help="as Modal reports it")
    parser.add_argument(
        "--compile-cache",
        required=True,
        # Checked with the other facts: argparse's own choices print back a value
        # that is none of them.
        metavar="{empty,filled}",
        help="the engine's compile cache as the engine starts",
    )
    parser.add_argument(
        "--timeline-dict",
        metavar="NAME",
        help="the Modal Dict the engine container's wrapper writes its points to",
    )
    parser.add_argument(
        "--poll-timeout",
        type=_positive,
        default=POLL_TIMEOUT,
        metavar="SECONDS",
        help="how long the job may take (default: %(default)s)",
    )
    return parser


def _command(arguments: Sequence[str], base_url: str, repository: Path) -> str:
    """The command line as the file records it, without the URL."""
    words = ["<base-url>" if word == base_url else word for word in arguments]
    return recorded_command(["just", "modal-target-cold-start", *words], repository)


def _facts(options: argparse.Namespace, command: str, commit: str) -> dict[str, object]:
    """What a file says of a run besides its points. Raises
    ``pydantic.ValidationError`` for one that cannot be written, before anything
    is sent, so that no run is lost to it."""
    facts: dict[str, object] = {
        "schema_version": cold_start.SCHEMA_VERSION,
        "id": uuid.uuid4().hex[:8],
        "commit": commit,
        "command": command,
        "app": options.app,
        "engine": {"name": options.engine, "version": options.engine_version},
        "images": dict(options.image),
        "gpu": options.gpu,
        "client": client().model_dump(mode="json"),
        "compile_cache": options.compile_cache,
    }
    cold_start.EndToEndFacts.model_validate_json(json.dumps(facts))
    return facts


def _why(error: ValidationError) -> str:
    """What is wrong, without the value that is, which can be a secret."""
    return "; ".join(
        f"{'.'.join(map(str, each['loc']))}: {each['msg']}".removeprefix(": ")
        for each in error.errors(include_input=False, include_url=False)
    )


def _options(
    parser: argparse.ArgumentParser, arguments: Sequence[str]
) -> argparse.Namespace:
    """The options of ``arguments``. What is left over is not repeated, as
    argparse would, but for the names of options: it can be a header."""
    options, rest = parser.parse_known_args(arguments)
    if rest:
        names = [word.partition("=")[0] for word in rest]
        named = " ".join(name for name in names if _OPTION_NAME.fullmatch(name))
        parser.error(
            f"arguments it does not take{f', among them {named}' if named else ''} "
            f"(not repeated in full; headers are read from {HEADERS_VARIABLE} only)"
        )
    return options


def main(
    arguments: list[str] | None = None,
    *,
    containers: Callable[[str], Containers] = ModalContainers,
    timeline: Callable[[str, str], Timeline] = modal_dict_timeline,
    repository: Path = REPOSITORY,
    poll_interval: float = POLL_INTERVAL,
) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    parser = _parser()
    options = _options(parser, arguments)
    try:
        headers = {
            name: value.get_secret_value()
            for name, value in read_header_variable(
                os.environ, HEADERS_VARIABLE
            ).items()
        }
    except SettingsError as error:
        parser.error(str(error))
    secrets = Secrets(options.base_url, headers)
    machine = Machine(Path.home(), platform.node())
    try:
        commit = clean_commit(repository)
        command = _command(arguments, options.base_url, repository)
        try:
            facts = _facts(options, command, commit)
        except ValidationError as error:
            parser.error(f"a fact cannot be written: {_why(error)}")
        refuse(cast("JsonValue", facts), secrets, machine)
        dict_read = (
            timeline(options.timeline_dict, options.engine)
            if options.timeline_dict
            else None
        )
        _read_timeline(dict_read)
        _check_containers(containers(options.app))
        with httpx.Client(
            base_url=options.base_url,
            headers=headers,
            timeout=httpx.Timeout(300.0, connect=30.0),
        ) as http:
            job = _Job(
                http,
                poll_interval=poll_interval,
                poll_timeout=options.poll_timeout,
            )
            points, request_sent = _record(job, dict_read)
    except (RecorderError, SecretFoundError, UncommittedChangesError) as error:
        _say(secrets.redact(str(error)))
        return 1
    except httpx.InvalidURL as error:
        _say(f"the base URL cannot be used ({type(error).__name__})")
        return 1
    written = {name: _written(value) for name, value in points.items()}
    try:
        document = facts | {"kind": "end-to-end", "points": written}
        file = cold_start.parse(json.dumps(document))
        path = cold_start.write(
            file, repository / "results/cold-start", secrets=secrets, machine=machine
        )
    except (ValidationError, SecretFoundError) as error:
        why = _why(error) if isinstance(error, ValidationError) else str(error)
        # The run is paid for, so its points are not lost with the file.
        _say(secrets.redact(f"nothing was written: {why}"))
        _say(secrets.redact(_points(written, request_sent)))
        return 1
    print(f"wrote {path.relative_to(repository).as_posix()}")
    print(_points(written, request_sent))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
