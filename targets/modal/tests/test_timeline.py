"""The wrapper that runs inside an engine's container, with a stand-in engine
(C57, C60)."""

import io
import json
import os
import re
import signal
import socket
import sys
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from http.client import HTTPConnection
from pathlib import Path

import modal
import pytest

from slm_ocr_modal import engines, timeline
from slm_ocr_modal.weights import MARKER, WeightsError

ENGINE = engines.VLLM_GLM_OCR
STAND_IN = Path(__file__).with_name("stand_in_engine.py")
# As each engine's log writes the line, at the pinned releases.
VLLM_LINE = (
    "(EngineCore pid=12) INFO 12-26 10:00:00 [default_loader.py:581] "
    "Loading weights took 12.34 seconds"
)
SGLANG_LINE = (
    "[2026-12-26 10:00:00] Load weight end. elapsed=3.21 s, "
    "type=GlmOcrForConditionalGeneration, avail mem=20.00 GB, mem usage=2.50 GB."
)
POINTS = [
    "container_started",
    "engine_process_started",
    "weights_loaded",
    "engine_ready",
]


class Record:
    """Keeps what is published, as the timing command would read it."""

    def __init__(self) -> None:
        self.published: list[dict[str, str]] = []

    def __call__(self, points: Mapping[str, str]) -> None:
        self.published.append(dict(points))

    def last(self) -> dict[str, str]:
        return self.published[-1] if self.published else {}


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def marked(root: Path, content: str | None = None) -> Path:
    """A weights root whose copy of the engine's weights has a marker."""
    directory = root / ENGINE.weights.directory
    directory.mkdir(parents=True)
    (directory / MARKER).write_text(content or ENGINE.weights.marker, encoding="ascii")
    return root


class StandIn:
    def __init__(self, directory: Path, line: str = VLLM_LINE, status: int = 0) -> None:
        self.port = free_port()
        self.started = directory / "started"
        self.command = [
            sys.executable,
            str(STAND_IN),
            str(self.port),
            line,
            str(status),
            str(self.started),
        ]

    def answers(self) -> bool:
        with socket.socket() as probe:
            return probe.connect_ex(("127.0.0.1", self.port)) == 0

    def quit(self) -> None:
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request("GET", "/quit")
        connection.getresponse().read()
        connection.close()


def wait_for(holds: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not holds():
        assert time.monotonic() < deadline, "waited 30 s"
        time.sleep(0.01)


def start(
    stand_in: StandIn,
    root: Path,
    record: Record,
    out: io.BytesIO | None = None,
    software: str = "vllm",
) -> timeline.RunningEngine:
    return timeline.start(
        stand_in.command,
        directory=root / ENGINE.weights.directory,
        manifest=ENGINE.weights,
        loaded_line=timeline.LOADED_LINES[software],
        port=stand_in.port,
        record=record,
        environment=os.environ,
        out=out or io.BytesIO(),
        # Slow enough that the line of the loaded weights is read well before the
        # engine answers ready, on a loaded machine too.
        poll_seconds=0.05,
    )


@pytest.mark.parametrize(
    ("software", "line"), [("vllm", VLLM_LINE), ("sglang", SGLANG_LINE)]
)
def test_the_points_are_recorded_in_order(
    tmp_path: Path, software: str, line: str
) -> None:
    stand_in, record = StandIn(tmp_path, line), Record()

    running = start(stand_in, marked(tmp_path / "weights"), record, software=software)
    wait_for(lambda: "engine_ready" in record.last())
    stand_in.quit()
    running.wait()

    # Each point is published once, though the engine wrote its line twice.
    assert [list(published) for published in record.published] == [
        POINTS[:count] for count in (1, 2, 3, 4)
    ]
    points = record.last()
    moments = [datetime.fromisoformat(points[point]) for point in POINTS]
    assert all(points[point].endswith("Z") for point in POINTS)
    assert moments == sorted(moments)
    assert len(set(moments)) == 4


def test_the_engines_output_is_passed_through(tmp_path: Path) -> None:
    stand_in, record, out = StandIn(tmp_path), Record(), io.BytesIO()

    running = start(stand_in, marked(tmp_path / "weights"), record, out=out)
    wait_for(lambda: "engine_ready" in record.last())
    stand_in.quit()
    running.wait()

    assert out.getvalue().decode().splitlines() == [
        "starting",
        VLLM_LINE,
        VLLM_LINE,
        "stopping",
    ]


@pytest.mark.parametrize("status", [0, 3])
def test_the_engines_exit_status_is_passed_on(tmp_path: Path, status: int) -> None:
    stand_in, record = StandIn(tmp_path, status=status), Record()

    running = start(stand_in, marked(tmp_path / "weights"), record)
    wait_for(lambda: "engine_ready" in record.last())
    stand_in.quit()

    assert running.wait() == status


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_an_engine_ended_by_a_signal_gives_128_and_the_signal(tmp_path: Path) -> None:
    record = Record()

    running = start(StandIn(tmp_path), marked(tmp_path / "weights"), record)
    wait_for(lambda: "engine_ready" in record.last())
    running.process.send_signal(signal.SIGKILL)

    assert running.wait() == 128 + signal.SIGKILL


def test_an_engine_that_ends_before_it_is_ready_has_no_ready_point(
    tmp_path: Path,
) -> None:
    record = Record()

    running = timeline.start(
        [sys.executable, "-c", "raise SystemExit(7)"],
        directory=marked(tmp_path) / ENGINE.weights.directory,
        manifest=ENGINE.weights,
        loaded_line=timeline.LOADED_LINES["vllm"],
        port=free_port(),
        record=record,
        environment=os.environ,
        out=io.BytesIO(),
        poll_seconds=0.01,
    )

    assert running.wait() == 7
    assert list(record.last()) == ["container_started", "engine_process_started"]


@pytest.mark.parametrize(
    ("content", "message"),
    [(None, "no marker"), ("0" * 64 + "\n", "another manifest")],
)
def test_the_engine_is_not_started_without_the_marker_of_its_manifest(
    tmp_path: Path, content: str | None, message: str
) -> None:
    stand_in, record = StandIn(tmp_path), Record()
    root = tmp_path / "weights"
    if content is not None:
        marked(root, content)

    with pytest.raises(WeightsError, match=message):
        start(stand_in, root, record)

    time.sleep(0.2)
    assert not stand_in.started.exists()
    assert record.published == []


def test_a_record_that_fails_leaves_the_engine_running(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stand_in, failed = StandIn(tmp_path, status=3), threading.Event()

    def record(points: Mapping[str, str]) -> None:
        failed.set()
        raise OSError("no network")

    running = timeline.start(
        stand_in.command,
        directory=marked(tmp_path / "weights") / ENGINE.weights.directory,
        manifest=ENGINE.weights,
        loaded_line=timeline.LOADED_LINES["vllm"],
        port=stand_in.port,
        record=record,
        environment=os.environ,
        out=io.BytesIO(),
        poll_seconds=0.01,
    )
    wait_for(failed.is_set)
    # The engine still serves.
    wait_for(stand_in.answers)
    stand_in.quit()

    assert running.wait() == 3
    assert (
        "the timeline was not recorded: OSError: no network" in capsys.readouterr().err
    )


def test_serve_starts_the_engine_and_ends_the_container_with_its_status(
    tmp_path: Path,
) -> None:
    stand_in, record, ended = StandIn(tmp_path, status=3), Record(), threading.Event()
    statuses: list[int] = []

    def leave(status: int) -> None:
        statuses.append(status)
        ended.set()

    timeline.serve(
        ENGINE,
        record=record,
        leave=leave,
        weights_mount=str(marked(tmp_path / "weights")),
        command=stand_in.command,
        port=stand_in.port,
        out=io.BytesIO(),
    )

    # It returns while the engine still starts, as Modal's web server has to.
    assert statuses == []
    wait_for(lambda: "engine_ready" in record.last())
    stand_in.quit()
    wait_for(ended.is_set)
    assert statuses == [3]
    assert list(record.last()) == POINTS


@pytest.mark.skipif(sys.platform == "win32", reason="a script run by its shebang")
def test_serve_runs_the_engines_command_line_unbuffered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran, ended = tmp_path / "ran.json", threading.Event()
    # A `vllm` of the test's own, which writes what it was started with.
    fake = tmp_path / "bin" / "vllm"
    fake.parent.mkdir()
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "kept = ['PYTHONUNBUFFERED', 'VLLM_CACHE_ROOT']\n"
        f"Path({str(ran)!r}).write_text(json.dumps("
        "[sys.argv[1:], [os.environ.get(name) for name in kept]]))\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("VLLM_CACHE_ROOT", "/cache/vllm-glm-ocr")

    timeline.serve(
        ENGINE,
        record=Record(),
        leave=lambda status: ended.set(),
        weights_mount=str(marked(tmp_path / "weights")),
        port=free_port(),
        out=io.BytesIO(),
    )
    wait_for(ended.is_set)

    arguments, variables = json.loads(ran.read_text(encoding="utf-8"))
    assert ["vllm", *arguments] == engines.command_line(ENGINE)
    assert variables == ["1", "/cache/vllm-glm-ocr"]


def test_each_server_has_the_line_of_its_loaded_weights() -> None:
    assert re.search(timeline.LOADED_LINES["vllm"], VLLM_LINE.encode())
    assert re.search(timeline.LOADED_LINES["sglang"], SGLANG_LINE.encode())


def test_the_points_go_to_the_dict_under_the_engines_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored: dict[str, object] = {}
    asked: list[tuple[str, bool]] = []

    class Dict:
        def put(self, key: str, value: object) -> None:
            stored[key] = value

    def from_name(name: str, *, create_if_missing: bool) -> Dict:
        asked.append((name, create_if_missing))
        return Dict()

    monkeypatch.setattr(modal.Dict, "from_name", from_name)
    monkeypatch.setenv("MODAL_TASK_ID", "ta-1")

    record = timeline.dict_record(ENGINE.name)
    record({"container_started": "2026-12-26T10:00:00Z"})

    assert asked == [("slm-ocr-cold-start", True)]
    assert stored == {
        "vllm-glm-ocr": {
            "container": "ta-1",
            "points": {"container_started": "2026-12-26T10:00:00Z"},
        }
    }
