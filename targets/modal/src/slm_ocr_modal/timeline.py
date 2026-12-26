"""The container side of a **cold start**'s timeline (C60): the wrapper that
starts an **engine** as a child process inside its container.

It refuses to start an engine whose weights have no checked marker (C57), passes
the engine's output through, records its points and writes them to a
``modal.Dict``, where the timing command reads them, and ends the container with
the engine's exit status. The points are UTC times as RFC 3339 writes them,
under the names the cold-start files give them (C182):

- ``container_started``: the wrapper's first line;
- ``engine_process_started``: the engine's process;
- ``weights_loaded``: the engine's log line saying so;
- ``engine_ready``: ``/health`` answering 200 inside the container.

The standard library and ``modal`` only: it runs on the image's own Python
(C58).
"""

import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import IO, cast

import modal

from slm_ocr_modal import engines
from slm_ocr_modal.engines import EngineSpec
from slm_ocr_modal.weights import Manifest, check_marker

DICT_NAME = "slm-ocr-cold-start"

LOADED_LINES: Mapping[str, bytes] = {
    # vllm/model_executor/model_loader/default_loader.py
    "vllm": rb"Loading weights took [0-9.]+ seconds",
    # python/sglang/srt/model_executor/model_runner.py
    "sglang": rb"Load weight end",
}
"""A pattern for the line each engine's software logs once its weights are loaded, as at
the pinned releases."""

Record = Callable[[Mapping[str, str]], None]
"""Takes all the points recorded so far, each time there is another."""

# How long the relay of the output and the last record are waited for once the
# engine has ended. A process it left behind can hold its output open.
_DRAIN_SECONDS = 10.0


def _now() -> datetime:
    return datetime.now(UTC)


def dict_record(engine: str) -> Record:
    """A record into the ``modal.Dict`` ``slm-ocr-cold-start``, under the
    engine's name, with the ID of the container that wrote it."""
    stored = modal.Dict.from_name(DICT_NAME, create_if_missing=True)

    def record(points: Mapping[str, str]) -> None:
        stored.put(
            engine,
            {"container": os.environ.get("MODAL_TASK_ID", ""), "points": dict(points)},
        )

    return record


class _Points:
    """The points so far, published from a thread of its own, so that a slow or
    failing record holds up neither the engine nor its output."""

    def __init__(self, record: Record) -> None:
        self._record = record
        self._points: dict[str, str] = {}
        self._lock = threading.Lock()
        self._changed: queue.SimpleQueue[dict[str, str] | None] = queue.SimpleQueue()
        self._publisher = threading.Thread(target=self._publish, daemon=True)
        self._publisher.start()

    def mark(self, point: str, moment: datetime) -> None:
        with self._lock:
            if point not in self._points:
                self._points[point] = moment.isoformat().replace("+00:00", "Z")
                self._changed.put(dict(self._points))

    def close(self) -> None:
        self._changed.put(None)
        self._publisher.join(_DRAIN_SECONDS)

    def _publish(self) -> None:
        while (points := self._changed.get()) is not None:
            try:
                self._record(points)
            # The engine serves whether or not its start is timed.
            except Exception as error:
                print(
                    f"the timeline was not recorded: {type(error).__name__}: {error}",
                    file=sys.stderr,
                    flush=True,
                )


class RunningEngine:
    """An engine that has been started, and the threads that watch it."""

    def __init__(
        self,
        process: subprocess.Popen[bytes],
        watchers: Sequence[threading.Thread],
        points: _Points,
    ) -> None:
        self.process = process
        self._watchers = watchers
        self._points = points

    def wait(self) -> int:
        """Wait until the engine ends and give its exit status, or 128 and the
        number of the signal that ended it, as a shell does."""
        status = self.process.wait()
        for watcher in self._watchers:
            watcher.join(_DRAIN_SECONDS)
        self._points.close()
        return status if status >= 0 else 128 - status


def _relay(
    source: IO[bytes], out: IO[bytes], loaded_line: bytes, points: _Points
) -> None:
    """Copy the engine's output as it comes, and mark when its weights are
    loaded."""
    pattern = re.compile(loaded_line)
    pending = b""
    with source:
        while chunk := os.read(source.fileno(), 65_536):
            out.write(chunk)
            out.flush()
            # A progress bar ends its lines with a carriage return alone.
            *lines, pending = re.split(rb"[\r\n]", pending + chunk)
            if any(pattern.search(line) for line in lines):
                points.mark("weights_loaded", _now())
            pending = pending[-4096:]


def _await_health(
    process: subprocess.Popen[bytes], port: int, points: _Points, poll_seconds: float
) -> None:
    """Mark the engine ready once ``/health`` answers 200, and ask no more:
    SGLang runs a generation for each ask of an idle engine."""
    while process.poll() is None:
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("GET", "/health")
            if connection.getresponse().status == 200:
                points.mark("engine_ready", _now())
                return
        # Not listening yet, or not answering as a server.
        except (OSError, HTTPException):
            pass
        finally:
            connection.close()
        time.sleep(poll_seconds)


def start(
    command: Sequence[str],
    *,
    directory: Path,
    manifest: Manifest,
    loaded_line: bytes,
    port: int,
    record: Record,
    environment: Mapping[str, str],
    out: IO[bytes] | None = None,
    poll_seconds: float = 0.5,
) -> RunningEngine:
    """Start the engine of ``command``, whose weights are in ``directory``, and
    watch it. Raises ``WeightsError``, and starts nothing, unless the marker
    there is ``manifest``'s."""
    started = _now()
    check_marker(directory, manifest)
    process = subprocess.Popen(  # noqa: S603 - a specification's command, no shell
        list(command),
        env=dict(environment),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    spawned = _now()
    points = _Points(record)
    points.mark("container_started", started)
    points.mark("engine_process_started", spawned)
    source = cast("IO[bytes]", process.stdout)
    watchers = [
        threading.Thread(
            target=_relay,
            args=(source, out or sys.stdout.buffer, loaded_line, points),
            daemon=True,
        ),
        threading.Thread(
            target=_await_health,
            args=(process, port, points, poll_seconds),
            daemon=True,
        ),
    ]
    for watcher in watchers:
        watcher.start()
    return RunningEngine(process, watchers, points)


def serve(
    spec: EngineSpec,
    *,
    record: Record | None = None,
    leave: Callable[[int], None] = os._exit,
    weights_mount: str = engines.WEIGHTS_MOUNT,
    command: Sequence[str] | None = None,
    port: int = engines.PORT,
    out: IO[bytes] | None = None,
) -> None:
    """What the function of an engine's app does at container start: start the
    engine and return, as Modal's web server has it, and end the container with
    the engine's exit status once it ends."""
    running = start(
        command or engines.command_line(spec),
        directory=Path(weights_mount) / spec.weights.directory,
        manifest=spec.weights,
        loaded_line=LOADED_LINES[spec.software],
        port=port,
        record=record or dict_record(spec.name),
        # An engine's Python holds back what it prints into a pipe, which would
        # date a point late.
        environment={**os.environ, "PYTHONUNBUFFERED": "1"},
        out=out,
    )
    threading.Thread(target=lambda: leave(running.wait()), daemon=True).start()
