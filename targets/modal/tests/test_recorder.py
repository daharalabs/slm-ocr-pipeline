"""``just modal-target-cold-start`` (C182): the recorder of an end-to-end cold
start. It is run against the local server of the Modal target, or a stand-in for
the target, with stand-ins for Modal's container counts and for the Dict of the
engine's container. Nothing contacts Modal."""

import json
import os
import runpy
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import Message
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import modal
import pytest

from engine_server_support import Answer, Asked, engine_server
from parse_program_support import answers_with_the_example
from slm_ocr_modal import cold_start
from slm_ocr_modal.target import recorder

ROOT = Path(__file__).resolve().parents[3]
DOCUMENT = ROOT / "contracts/examples/documents/two-page-text.pdf"

ENGINE_DIGEST = "sha256:" + "a" * 64
BASE_DIGEST = "sha256:" + "b" * 64
UV_DIGEST = "sha256:" + "c" * 64
# Made up. Neither may be written or printed.
PLANTED = "planted-token-9f8e7d6c5b4a"
PLANTED_ID = "planted-id-0a1b2c3d4e5f"
HEADERS = f"Modal-Key: {PLANTED_ID}\nModal-Secret: {PLANTED}\n"

FACTS = [
    *("--engine", "vllm-glm-ocr", "--engine-version", "0.35.0"),
    *("--image", f"engine={ENGINE_DIGEST}", "--image", f"base={BASE_DIGEST}"),
    *("--image", f"uv={UV_DIGEST}"),
    *("--gpu", "NVIDIA L4", "--compile-cache", "filled"),
]


@pytest.fixture(autouse=True)
def no_headers_of_the_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(recorder.HEADERS_VARIABLE, raising=False)


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A checkout with one commit."""
    directory = tmp_path / "checkout"
    directory.mkdir()
    git = shutil.which("git")
    assert git
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    for arguments in (
        ["init", "--quiet"],
        [*identity, "commit", "--quiet", "--allow-empty", "-m", "one"],
    ):
        subprocess.run([git, "-C", str(directory), *arguments], check=True)  # noqa: S603
    return directory


def head(repository: Path) -> str:
    git = shutil.which("git")
    assert git
    return subprocess.run(  # noqa: S603
        [git, "-C", str(repository), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@dataclass
class Counts:
    """A stand-in for Modal's count of the app's containers."""

    running_now: Mapping[str, int] = field(
        default_factory=lambda: {"api": 0, "parse": 0, "engine": 0, "sweep": 0}
    )
    asked: list[str] = field(default_factory=list[str])

    def __call__(self, app: str) -> "Counts":
        self.asked.append(app)
        return self

    def running(self) -> Mapping[str, int]:
        return self.running_now


Read = Callable[[], Mapping[str, datetime]]


def no_timeline(name: str, engine: str) -> Read:
    raise AssertionError("no Dict was named")


def stand_in_dict(
    entries: Mapping[str, object], named: list[str] | None = None
) -> Callable[[str, str], Read]:
    """The recorder's own reader, over a stand-in for the Modal Dict that holds
    ``entries`` under their keys. The names it was opened by go into ``named``."""

    def from_name(name: str) -> Any:
        if named is not None:
            named.append(name)
        return SimpleNamespace(get=entries.get)

    return partial(recorder.modal_dict_timeline, from_name=from_name)


def entry(**points: str) -> dict[str, object]:
    """An entry as the wrapper in the engine's container writes it."""
    return {"container": "ta-01JEXAMPLE", "points": points}


def run(
    repository: Path,
    url: str,
    *options: str,
    containers: Counts | None = None,
    timeline: Callable[[str, str], Read] = no_timeline,
    facts: list[str] | None = None,
) -> int:
    return recorder.main(
        [url, *(FACTS if facts is None else facts), *options],
        containers=containers or Counts(),
        timeline=timeline,
        repository=repository,
        # Not the half second of a real run.
        poll_interval=0.01,
    )


def written(repository: Path) -> list[Path]:
    return sorted((repository / "results").rglob("*.json"))


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass
class Target:
    """A stand-in for the target: it takes a document, and answers its job
    ``queued``, then ``running``, then ``succeeded``."""

    url: str = ""
    asked: list[tuple[str, str, Message]] = field(
        default_factory=list[tuple[str, str, Message]]
    )
    submitted: bytes = b""
    submit_status: int = 202
    statuses: list[str] = field(
        default_factory=lambda: ["queued", "running", "succeeded"]
    )
    # Answered 503 before this many of the reads are answered.
    unavailable: int = 0
    result_status: int = 200
    # Answered 503 before this many reads of the result are answered.
    results_unavailable: int = 0
    finished_at: str | None = None
    drop_reads: int = 0
    # Answered in place of the job.
    job_body: object = None
    started: bool = True


def serve(server: ThreadingHTTPServer) -> None:
    """Serve on a thread, which stops as soon as it is asked to."""
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()


@contextmanager
def target(**settings: Any) -> Generator[Target]:
    fake = Target(**settings)
    started: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def send(self, status: int, body: object) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            fake.asked.append(("POST", self.path, self.headers))
            fake.submitted = self.rfile.read(int(self.headers["content-length"]))
            self.send(fake.submit_status, {"job_id": "a-job", "status": "queued"})

        def do_GET(self) -> None:
            fake.asked.append(("GET", self.path, self.headers))
            if fake.drop_reads:
                fake.drop_reads -= 1
                self.close_connection = True
                return
            if fake.unavailable:
                fake.unavailable -= 1
                self.send(503, {})
                return
            if self.path.endswith("/result"):
                status_code = fake.result_status
                if fake.results_unavailable:
                    fake.results_unavailable -= 1
                    status_code = 503
                self.send(status_code, {})
                return
            if fake.job_body is not None:
                self.send(200, fake.job_body)
                return
            left = fake.statuses
            status = left.pop(0) if len(left) > 1 else left[0]
            job: dict[str, str] = {"status": status}
            if status != "queued" and fake.started:
                if not started:
                    started.append(now())
                job["started_at"] = started[0]
            if status in ("succeeded", "partial", "failed"):
                job["finished_at"] = fake.finished_at or now()
            self.send(200, job)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        serve(server)
        fake.url = f"http://127.0.0.1:{server.server_port}"
        try:
            yield fake
        finally:
            server.shutdown()


def free_port() -> int:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        return unused.getsockname()[1]


@dataclass
class Wrapper:
    """A stand-in for the wrapper in the engine's container, and for the Dict it
    writes to: the engine stand-in writes the entry of ``engine`` when it is
    first asked whether it is ready."""

    engine: str = "vllm-glm-ocr"
    entries: dict[str, object] = field(default_factory=dict[str, object])
    names: list[str] = field(default_factory=list[str])

    def start(self, asked: Asked) -> Answer:
        if self.engine not in self.entries:
            points = {point: now() for point in cold_start.CONTAINER_POINTS}
            self.entries[self.engine] = entry(**points)
        return (200, {}, "")

    def __call__(self, name: str, engine: str) -> Read:
        return stand_in_dict(self.entries, self.names)(name, engine)


def never(number: int, request: Asked) -> Answer:
    raise AssertionError("the engine is asked for no completion")


@contextmanager
def local_server(tmp_path: Path, wrapper: Wrapper) -> Generator[str]:
    """``just serve-modal-local`` as a process of its own, whose engine and
    parse program are stand-ins; gives its URL."""
    programs = tmp_path / "bin"
    programs.mkdir()
    answers_with_the_example(programs)
    port = free_port()
    with engine_server(never, get=wrapper.start) as engine:
        environment = dict(os.environ)
        environment |= {
            "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
            "SLM_OCR_ENGINE_URL": engine.base_url,
        }
        server = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "slm_ocr_modal.target.local", "--port", str(port)],
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            url = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 30
            while True:
                try:
                    httpx.get(f"{url}/v1/jobs/none", trust_env=False)
                    break
                except httpx.TransportError:
                    assert time.monotonic() < deadline, "the server did not start"
                    assert server.poll() is None, "the server stopped"
                    time.sleep(0.05)
            yield url
        finally:
            server.terminate()
            server.wait(30)


def test_against_the_local_server_it_writes_every_point_of_an_end_to_end_run(
    tmp_path: Path,
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(recorder.HEADERS_VARIABLE, HEADERS)
    wrapper, counts = Wrapper(), Counts()

    with local_server(tmp_path, wrapper) as url:
        code = run(
            repository,
            url,
            "--timeline-dict",
            "a-timeline",
            containers=counts,
            timeline=wrapper,
        )

    output = capsys.readouterr()
    assert code == 0, output.err
    [path] = written(repository)
    text = path.read_text(encoding="utf-8")
    file = cold_start.parse(text)
    assert isinstance(file, cold_start.EndToEndColdStart)
    points = file.points
    order = [
        points.request_sent,
        points.accepted,
        points.result_received,
    ]
    assert order == sorted(order)
    assert points.container_started is not None
    assert points.weights_loaded is not None
    assert points.engine_ready is not None
    chain = [
        points.request_sent,
        points.container_started,
        points.weights_loaded,
        points.engine_ready,
        points.job_started,
        points.job_finished,
        points.result_received,
    ]
    assert chain == sorted(chain)
    assert path == repository / "results/cold-start" / cold_start.place(file)
    assert file.app == "slm-ocr-target"
    assert file.commit == head(repository)
    assert (file.engine.name, file.engine.version) == ("vllm-glm-ocr", "0.35.0")
    images = file.images
    assert (images.engine, images.base, images.uv) == (
        ENGINE_DIGEST,
        BASE_DIGEST,
        UV_DIGEST,
    )
    # Which container it was goes into no file.
    assert "ta-01JEXAMPLE" not in text
    assert (file.gpu, file.compile_cache) == ("NVIDIA L4", "filled")
    assert file.command.startswith("just modal-target-cold-start '<base-url>' ")
    assert "--timeline-dict a-timeline" in file.command
    assert counts.asked == ["slm-ocr-target"]
    # Once before the run and once after it.
    assert wrapper.names == ["a-timeline", "a-timeline"]
    for unwanted in (url, "127.0.0.1", PLANTED, PLANTED_ID, "Modal-", str(tmp_path)):
        assert unwanted not in text, unwanted
        assert unwanted not in output.out + output.err, unwanted
    assert "results/cold-start/slm-ocr-target/" in output.out


def test_the_headers_of_the_variable_go_with_every_request(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(recorder.HEADERS_VARIABLE, HEADERS)

    with target() as fake:
        assert run(repository, f"{fake.url}/behind/a/prefix/") == 0

    methods = [(method, path) for method, path, _ in fake.asked]
    assert methods[0] == ("POST", "/behind/a/prefix/v1/jobs")
    assert methods[-1] == ("GET", "/behind/a/prefix/v1/jobs/a-job/result")
    assert ("GET", "/behind/a/prefix/v1/jobs/a-job") in methods
    for _, _, headers in fake.asked:
        assert headers["modal-key"] == PLANTED_ID
        assert headers["modal-secret"] == PLANTED
    assert DOCUMENT.read_bytes() in fake.submitted
    assert b'name="document"' in fake.submitted


def test_without_a_dict_the_file_has_no_container_point(repository: Path) -> None:
    with target() as fake:
        assert run(repository, fake.url) == 0

    [path] = written(repository)
    assert set(json.loads(path.read_text())["points"]) == {
        "request_sent",
        "accepted",
        "job_started",
        "job_finished",
        "result_received",
    }


def test_a_point_left_by_an_earlier_run_is_left_out(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    left = {"vllm-glm-ocr": entry(container_started="2020-01-01T00:00:00Z")}

    with target() as fake:
        code = run(
            repository,
            fake.url,
            "--timeline-dict",
            "d",
            timeline=stand_in_dict(left),
        )

    assert code == 0
    [path] = written(repository)
    points = json.loads(path.read_text())["points"]
    assert not set(points) & set(cold_start.CONTAINER_POINTS)
    errors = capsys.readouterr().err
    for point in ("container_started", "weights_loaded", "engine_ready"):
        assert f"{point} is not recorded" in errors


def test_reads_that_fail_for_a_while_are_made_again(repository: Path) -> None:
    with target(unavailable=2, drop_reads=2, results_unavailable=2) as fake:
        assert run(repository, fake.url) == 0

    assert written(repository)
    assert [path for _, path, _ in fake.asked].count("/v1/jobs/a-job/result") == 3


@pytest.mark.parametrize(
    ("settings", "options", "said"),
    [
        ({"submit_status": 503}, [], "the submission was answered 503"),
        ({"statuses": ["failed"]}, [], "the job ended failed"),
        ({"statuses": ["partial"]}, [], "the job ended partial"),
        ({"result_status": 404}, [], "the result was answered 404"),
        ({"statuses": ["running"]}, ["--poll-timeout", "0.2"], "not finished"),
        ({"unavailable": 10_000}, ["--poll-timeout", "0.2"], "not finished"),
        ({"job_body": ["a", "list"]}, [], "the job cannot be read"),
    ],
    ids=[
        "refused",
        "failed",
        "partial",
        "no-result",
        "slow",
        "never-available",
        "not-a-job",
    ],
)
def test_a_run_that_does_not_end_in_a_result_writes_nothing(
    settings: dict[str, Any],
    options: list[str],
    said: str,
    repository: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with target(**settings) as fake:
        assert run(repository, fake.url, *options) == 1

    assert said in capsys.readouterr().err
    assert written(repository) == []


def test_a_job_without_a_time_is_not_written_and_its_points_are_printed(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with target(started=False) as fake:
        assert run(repository, fake.url) == 1

    errors = capsys.readouterr().err
    assert "points.job_started" in errors
    assert "  result_received " in errors
    assert written(repository) == []


def test_a_base_url_that_is_none_is_said_without_it(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(repository, "http://127.0.0.1:planted") == 1

    output = capsys.readouterr()
    assert "InvalidURL" in output.err
    assert "planted" not in output.out + output.err


def test_a_target_that_cannot_be_reached_is_said_without_its_url(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    url = f"http://127.0.0.1:{free_port()}"

    assert run(repository, url) == 1

    output = capsys.readouterr()
    assert "ConnectError" in output.err
    assert "127.0.0.1" not in output.out + output.err


def test_a_file_that_would_be_refused_is_not_written_and_its_points_are_printed(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with target(finished_at="2030-01-01T00:00:00Z") as fake:
        assert run(repository, fake.url) == 1

    errors = capsys.readouterr().err
    assert "points out of order" in errors
    assert "job_finished 2030-01-01T00:00:00" in errors
    assert "request_sent " in errors
    assert written(repository) == []


@pytest.mark.parametrize(
    ("running", "named"),
    [({"api": 0, "parse": 1}, "parse"), ({"api": 2, "sweep": 1}, "api, sweep")],
)
def test_it_refuses_to_start_while_a_container_runs(
    running: dict[str, int],
    named: str,
    repository: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with target() as fake:
        code = run(repository, fake.url, containers=Counts(running))

    assert code == 1
    assert f"a container of {named} is running" in capsys.readouterr().err
    assert fake.asked == []
    assert written(repository) == []


class Unreachable:
    def __init__(self, app: str) -> None:
        pass

    def running(self) -> Mapping[str, int]:
        raise modal.exception.ConnectionError("the workspace someone is not reachable")


def test_it_refuses_to_start_where_the_containers_cannot_be_counted(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with target() as fake:
        code = recorder.main(
            [fake.url, *FACTS], containers=Unreachable, repository=repository
        )

    errors = capsys.readouterr().err
    assert code == 1
    assert "containers could not be counted (ConnectionError)" in errors
    assert "someone" not in errors
    assert fake.asked == []


def test_it_refuses_to_start_where_the_dict_cannot_be_read(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(name: str, engine: str) -> Read:
        def read() -> Mapping[str, datetime]:
            raise modal.exception.NotFoundError("no Dict in the workspace someone")

        return read

    with target() as fake:
        code = run(repository, fake.url, "--timeline-dict", "d", timeline=broken)

    errors = capsys.readouterr().err
    assert code == 1
    assert "the Dict could not be read (NotFoundError)" in errors
    assert "someone" not in errors
    assert fake.asked == []


def test_a_dict_that_fails_after_the_run_loses_no_other_point(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    reads: list[None] = []

    def breaks(name: str, engine: str) -> Read:
        def read() -> Mapping[str, datetime]:
            reads.append(None)
            if len(reads) > 1:
                raise modal.exception.ConnectionError("gone")
            return {}

        return read

    with target() as fake:
        assert run(repository, fake.url, "--timeline-dict", "d", timeline=breaks) == 0

    assert "could not be read (ConnectionError)" in capsys.readouterr().err
    assert written(repository)


@pytest.mark.parametrize(
    ("changed", "value"),
    [
        ("--image", "engine=latest"),
        ("--image", "other=sha256:" + "a" * 64),
        ("--image", "sha256:" + "a" * 64),
        ("--engine", "Not A Name"),
        ("--gpu", "see https://example.test"),
        ("--compile-cache", "cold"),
        ("--poll-timeout", "0"),
    ],
)
def test_a_fact_that_cannot_be_written_is_refused_before_anything_runs(
    changed: str,
    value: str,
    repository: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    facts = list(FACTS)
    if changed == "--image":
        facts[facts.index("--image") + 1] = value
    else:
        facts += [changed, value]
    counts = Counts()

    with target() as fake, pytest.raises(SystemExit) as stopped:
        run(repository, fake.url, facts=facts, containers=counts)

    assert stopped.value.code == 2
    assert fake.asked == []
    assert counts.asked == []
    assert "https://example.test" not in capsys.readouterr().err


@pytest.mark.parametrize("missing", ["--engine", "--gpu", "--compile-cache", "--image"])
def test_every_fact_has_to_be_given(missing: str, repository: Path) -> None:
    facts = list(FACTS)
    while missing in facts:
        at = facts.index(missing)
        del facts[at : at + 2]

    with target() as fake, pytest.raises(SystemExit):
        run(repository, fake.url, facts=facts)

    assert fake.asked == []


def test_a_variable_that_cannot_be_read_stops_the_run_without_its_value(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(recorder.HEADERS_VARIABLE, PLANTED)

    with target() as fake, pytest.raises(SystemExit):
        run(repository, fake.url)

    errors = capsys.readouterr().err
    assert recorder.HEADERS_VARIABLE in errors
    assert PLANTED not in errors
    assert fake.asked == []


def test_a_secret_of_the_run_in_a_fact_stops_it_before_anything_runs(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(recorder.HEADERS_VARIABLE, HEADERS)

    with target() as fake:
        code = run(repository, fake.url, "--gpu", f"L4 {PLANTED}")

    assert code == 1
    assert PLANTED not in capsys.readouterr().err
    assert fake.asked == []


def test_it_refuses_a_checkout_with_uncommitted_changes(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repository / "code.py").write_text("changed = True\n")

    with target() as fake:
        assert run(repository, fake.url) == 1

    assert "uncommitted changes" in capsys.readouterr().err
    assert fake.asked == []


def test_a_second_run_is_made_beside_the_first_one_s_file(repository: Path) -> None:
    with target() as fake:
        assert run(repository, fake.url) == 0
        fake.statuses = ["queued", "running", "succeeded"]
        assert run(repository, fake.url) == 0

    assert len(written(repository)) == 2


# The adapters to Modal, with stand-ins that answer as 1.7.1 does.


def modal_app(functions: list[str], servers: list[str] | None = None) -> Any:
    info = SimpleNamespace(
        functions={name: f"fu-{name}" for name in functions},
        servers={name: f"sv-{name}" for name in servers or []},
    )
    asked: list[bool] = []

    def read(refresh: bool = False) -> Any:
        asked.append(refresh)
        return info

    return SimpleNamespace(info=read, refreshed=asked)


def stats_of(runners: Mapping[str, int]) -> Callable[[str, str], Any]:
    def function(app: str, name: str) -> Any:
        stats = SimpleNamespace(num_total_runners=runners[name])
        return SimpleNamespace(get_current_stats=lambda: stats)

    return function


def test_modal_counts_the_containers_of_every_function_of_the_app() -> None:
    app = modal_app(["api", "parse", "sweep"])
    looked_up: list[str] = []

    def lookup(name: str) -> Any:
        looked_up.append(name)
        return app

    containers = recorder.ModalContainers(
        "slm-ocr-target",
        lookup=lookup,
        function=stats_of({"api": 1, "parse": 0, "sweep": 2}),
    )

    assert containers.running() == {"api": 1, "parse": 0, "sweep": 2}
    assert looked_up == ["slm-ocr-target"]
    # As the app is now, not as it was when it was looked up.
    assert app.refreshed == [True]


@pytest.mark.parametrize("app", [modal_app([]), modal_app(["api"], servers=["engine"])])
def test_modal_counts_nothing_of_an_app_it_cannot_count_in_full(app: Any) -> None:
    containers = recorder.ModalContainers(
        "slm-ocr-target", lookup=lambda name: app, function=stats_of({"api": 0})
    )

    with pytest.raises(recorder.RecorderError, match="cannot be counted"):
        containers.running()


def test_an_app_that_cannot_be_counted_is_refused(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def containers(app: str) -> recorder.Containers:
        return recorder.ModalContainers(app, lookup=lambda name: modal_app([]))

    with target() as fake:
        code = recorder.main(
            [fake.url, *FACTS], containers=containers, repository=repository
        )

    assert code == 1
    assert "cannot be counted" in capsys.readouterr().err
    assert fake.asked == []


def test_the_entry_of_the_engine_is_read_as_the_wrapper_writes_it() -> None:
    # The layout of results/README.md, written out: the two sides share no code.
    entries: dict[str, object] = {
        "vllm-glm-ocr": {
            "container": "ta-01JEXAMPLE",
            "points": {
                "container_started": "2027-01-05T10:00:20.000001Z",
                "engine_process_started": "2027-01-05T10:00:21Z",
                "weights_loaded": "2027-01-05T10:01:30.5Z",
                "engine_ready": "2027-01-05T10:02:00Z",
            },
        },
        "sglang-glm-ocr": {"container": "", "points": {}},
    }
    named: list[str] = []
    timeline = stand_in_dict(entries, named)

    assert timeline("slm-ocr-cold-start", "vllm-glm-ocr")() == {
        "container_started": datetime(2027, 1, 5, 10, 0, 20, 1, tzinfo=UTC),
        "engine_process_started": datetime(2027, 1, 5, 10, 0, 21, tzinfo=UTC),
        "weights_loaded": datetime(2027, 1, 5, 10, 1, 30, 500_000, tzinfo=UTC),
        "engine_ready": datetime(2027, 1, 5, 10, 2, tzinfo=UTC),
    }
    assert timeline("slm-ocr-cold-start", "sglang-glm-ocr")() == {}
    # An engine that has written nothing yet.
    assert timeline("slm-ocr-cold-start", "vllm-qwen3.5-4b")() == {}
    assert set(named) == {"slm-ocr-cold-start"}


def of(**points: object) -> dict[str, object]:
    return {"container": "ta-planted", "points": points}


NOT_A_TIME = "weights_loaded is not a time"
NOT_AN_ENTRY = "it is not a container and its points"


@pytest.mark.parametrize(
    ("held", "said"),
    [
        ("2027-01-05T10:00:00Z", NOT_AN_ENTRY),
        ({}, NOT_AN_ENTRY),
        ({"points": {}}, NOT_AN_ENTRY),
        ({"container": "ta-planted"}, NOT_AN_ENTRY),
        ({"container": 1, "points": {}}, NOT_AN_ENTRY),
        ({"container": "ta-planted", "points": []}, NOT_AN_ENTRY),
        (of() | {"planted": 1}, NOT_AN_ENTRY),
        (of(planted="2027-01-05T10:00:00Z"), "a point is none of container_"),
        (of(weights_loaded=3), NOT_A_TIME),
        (of(weights_loaded="planted"), NOT_A_TIME),
        (of(weights_loaded="2027-01-05T15:30:20+05:30"), NOT_A_TIME),
        (of(weights_loaded="20270105T100130+0000"), NOT_A_TIME),
        (of(weights_loaded="2027-01-05T10:01:30"), NOT_A_TIME),
        (of(weights_loaded="2027-02-30T10:01:30Z"), NOT_A_TIME),
    ],
)
def test_an_entry_of_another_layout_is_refused_and_not_quoted(
    held: object, said: str
) -> None:
    read = stand_in_dict({"vllm-glm-ocr": held})("d", "vllm-glm-ocr")

    with pytest.raises(recorder.RecorderError, match=said) as refused:
        read()

    assert "the Dict's entry for vllm-glm-ocr" in str(refused.value)
    assert "planted" not in str(refused.value)


def test_an_entry_of_another_layout_stops_the_run_before_anything_is_sent(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    held = {"vllm-glm-ocr": of(weights_loaded="soon")}

    with target() as fake:
        code = run(
            repository, fake.url, "--timeline-dict", "d", timeline=stand_in_dict(held)
        )

    assert code == 1
    assert NOT_A_TIME in capsys.readouterr().err
    assert fake.asked == []


def test_an_entry_that_turns_out_wrong_after_the_run_loses_no_other_point(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    held: dict[str, object] = {}

    def timeline(name: str, engine: str) -> Read:
        read = stand_in_dict(held)(name, engine)

        def then_wrong() -> Mapping[str, datetime]:
            try:
                return read()
            finally:
                held[engine] = of(weights_loaded="soon")

        return then_wrong

    with target() as fake:
        assert run(repository, fake.url, "--timeline-dict", "d", timeline=timeline) == 0

    errors = capsys.readouterr().err
    assert NOT_A_TIME in errors
    assert "its points are not recorded" in errors
    assert written(repository)


@pytest.mark.parametrize(
    "extra",
    [
        ["--header", f"Modal-Secret: {PLANTED}"],
        [f"--header=Modal-Secret: {PLANTED}"],
        [f"http://{PLANTED}.example.test"],
        [f"--{PLANTED}: x"],
        [f"--eng=Modal-Secret: {PLANTED}"],
        ["--compile-cache", f"Modal-Secret: {PLANTED}"],
        ["--poll-timeout", f"Modal-Secret: {PLANTED}"],
    ],
    ids=[
        "header",
        "header-equals",
        "second-url",
        "as-an-option",
        "abbreviation",
        "as-a-choice",
        "as-a-number",
    ],
)
def test_an_argument_it_does_not_take_is_not_printed_back(
    extra: list[str], repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    counts = Counts()

    with target() as fake, pytest.raises(SystemExit) as stopped:
        run(repository, fake.url, *extra, containers=counts)

    assert stopped.value.code == 2
    output = capsys.readouterr()
    assert PLANTED not in output.out + output.err
    assert fake.asked == []
    assert counts.asked == []


def test_the_options_it_does_not_take_are_named(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with target() as fake, pytest.raises(SystemExit):
        run(repository, fake.url, "--header", f"Modal-Secret: {PLANTED}")

    errors = capsys.readouterr().err
    assert "--header" in errors
    assert recorder.HEADERS_VARIABLE in errors


@pytest.mark.parametrize("image", ["base", "uv"])
def test_every_image_of_an_end_to_end_run_has_to_be_given(
    image: str, repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    facts = list(FACTS)
    at = next(i for i, word in enumerate(facts) if word.startswith(f"{image}="))
    del facts[at - 1 : at + 1]

    with target() as fake, pytest.raises(SystemExit) as stopped:
        run(repository, fake.url, facts=facts)

    assert stopped.value.code == 2
    assert "base and uv" in capsys.readouterr().err
    assert fake.asked == []


# Modal's own client, called as the adapters call it: with no profile and a
# server at a closed port (conftest), so it gets as far as the network would.
_OFFLINE = """
import modal
from slm_ocr_modal.target import recorder

for call in (
    recorder.ModalContainers("slm-ocr-target").running,
    recorder.modal_dict_timeline("a-timeline", "vllm-glm-ocr"),
):
    try:
        call()
    except modal.exception.Error as error:
        print(type(error).__name__)
"""


def test_modal_s_own_calls_fail_offline_as_the_recorder_makes_them() -> None:
    # In a process of its own. The client starts a thread, which in this process
    # would be traced for coverage and stay so: a `no_cover` test run later would
    # then be as slow as a traced one, as CPython instruments the code of every
    # thread while one has a tracer.
    finished = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _OFFLINE],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert finished.stdout.split() == ["AuthError", "AuthError"], finished.stderr


def test_it_says_what_to_give_it(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        recorder.main(["--help"])

    assert stopped.value.code == 0
    assert "base-url" in capsys.readouterr().out


def test_it_runs_as_a_module(monkeypatch: pytest.MonkeyPatch) -> None:
    # What `just modal-target-cold-start` runs.
    monkeypatch.setattr(sys, "argv", ["recorder", "--help"])
    # A module already imported would be run a second time, and warned about.
    monkeypatch.delitem(sys.modules, recorder.__name__)

    with pytest.raises(SystemExit) as stopped:
        runpy.run_module(recorder.__name__, run_name="__main__")

    assert stopped.value.code == 0


def test_the_recorder_writes_into_this_checkout_by_default() -> None:
    assert recorder.REPOSITORY == ROOT
