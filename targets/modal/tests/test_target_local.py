"""``just serve-modal-local``: the application with a store in memory and the
local delivery, which runs the body of ``parse`` in the server's process. CI's
``contract-modal-local`` job runs the contract suite against it, with the
simulator as its engine.

Here the engine is a stand-in that only answers that it is ready, and the parse
program is a stand-in too, found on ``PATH`` in place of ``slm-ocr-parse-job``,
so that no weights are needed."""

import asyncio
import json
import logging
import os
import runpy
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette

from engine_server_support import Answer, Asked, engine_server
from slm_ocr_contract.suite.checks import check_response
from slm_ocr_contract.suite.documents import (
    MULTIPART,
    document_part,
    multipart,
    pdf_of_pages,
)
from slm_ocr_modal.target import local
from slm_ocr_modal.target.delivery import LocalDelivery

_EXAMPLE = Path(__file__).parents[3] / "contracts/examples/valid/two-stage-pdf.json"
_ENGINE_VARIABLES = ("SLM_OCR_ENGINE_URL", "SLM_OCR_MODEL", "SLM_OCR_PROFILE")

On = Callable[[Starlette], None]


@pytest.fixture(autouse=True)
def logging_restored() -> Iterator[None]:
    """The server configures the logs of its process."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:], root.level = handlers, level


def program(directory: Path, body: str) -> None:
    """A parse program in ``directory``, which stands in for the installed one."""
    path = directory / "slm-ocr-parse-job"
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(0o755)


def answers_with_the_example(directory: Path) -> Path:
    """A parse program that answers every job ``succeeded``, and writes the
    environment it was given to the file whose path is returned."""
    seen = directory / "environment.json"
    program(
        directory,
        "import json, os, sys\n"
        "sys.stdin.buffer.read()\n"
        f"with open({str(seen)!r}, 'w') as file:\n"
        "    json.dump(dict(os.environ), file)\n"
        f"with open({str(_EXAMPLE)!r}) as file:\n"
        "    result = json.load(file)\n"
        'json.dump({"outcome": "succeeded", "result": result}, sys.stdout)\n',
    )
    return seen


def never(number: int, request: Asked) -> Answer:
    raise AssertionError("the engine is asked for no completion")


@pytest.fixture
def engine() -> Iterator[str]:
    """The URL of an engine that is ready."""
    with engine_server(never, get=lambda request: (200, {}, "")) as server:
        yield server.base_url


@pytest.fixture
def programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: str) -> Path:
    """A directory first on ``PATH``, with the engine the stand-in."""
    directory = tmp_path / "bin"
    directory.mkdir()
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("SLM_OCR_ENGINE_URL", engine)
    return directory


def served(
    monkeypatch: pytest.MonkeyPatch, on: On | None = None, *arguments: str
) -> dict[str, Any]:
    """What ``local.main`` gives the server to run; ``on`` is called with the
    application while it is served."""
    given: dict[str, Any] = {}

    def run(app: Starlette, **options: Any) -> None:
        given.update(options, app=app)
        if on is not None:
            on(app)

    monkeypatch.setattr(uvicorn, "run", run)
    local.main(list(arguments))
    return given


def submit_and_watch(app: Starlette, document: bytes) -> list[httpx.Response]:
    """Submits, and gives the answer, the first finished status read and the
    result read."""

    async def watch() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            accepted = await c.post(
                "/v1/jobs",
                content=multipart(document_part(document)),
                headers={"content-type": MULTIPART},
            )
            if accepted.status_code != 202:
                return [accepted]
            job_url = f"/v1/jobs/{accepted.json()['job_id']}"
            async with asyncio.timeout(30):
                while (job := await c.get(job_url)).json()["status"] in (
                    "queued",
                    "running",
                ):
                    await asyncio.sleep(0.01)
            return [accepted, job, await c.get(f"{job_url}/result")]

    return asyncio.run(watch())


def answers(monkeypatch: pytest.MonkeyPatch, document: bytes) -> list[httpx.Response]:
    """What a server started now answers to ``document``."""
    responses: list[httpx.Response] = []
    served(monkeypatch, lambda app: responses.extend(submit_and_watch(app, document)))
    return responses


def test_it_listens_on_this_host_and_logs_no_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = served(monkeypatch)

    assert (options["host"], options["port"]) == ("127.0.0.1", 18040)
    assert (options["log_config"], options["access_log"]) == (None, False)


def test_a_document_is_parsed_by_the_parse_process(
    monkeypatch: pytest.MonkeyPatch, programs: Path, engine: str
) -> None:
    seen = answers_with_the_example(programs)
    monkeypatch.setenv("SLM_OCR_TARGET_PAGE_LIMIT", "10")
    monkeypatch.setenv("SLM_OCR_MAX_PAGES", "7")
    monkeypatch.delenv("SLM_OCR_MODEL", raising=False)

    accepted, job, result = answers(monkeypatch, pdf_of_pages(1))

    check_response(accepted, "post", "/v1/jobs")
    assert check_response(job, "get", "/v1/jobs/{job_id}")["status"] == "succeeded"
    assert check_response(result, "get", "/v1/jobs/{job_id}/result") == json.loads(
        _EXAMPLE.read_text()
    )
    environment = json.loads(seen.read_text())
    # The target's page limit is the parse's.
    assert environment["SLM_OCR_MAX_PAGES"] == "10"
    assert environment["SLM_OCR_ENGINE_URL"] == engine
    assert environment["SLM_OCR_MODEL"] == "test/recogniser"
    assert environment["SLM_OCR_PROFILE"] == "glm-ocr"


def test_the_engine_settings_given_are_the_parse_s(
    monkeypatch: pytest.MonkeyPatch, programs: Path
) -> None:
    seen = answers_with_the_example(programs)
    monkeypatch.setenv("SLM_OCR_MODEL", "another/recogniser")

    answers(monkeypatch, pdf_of_pages(1))

    assert json.loads(seen.read_text())["SLM_OCR_MODEL"] == "another/recogniser"


async def never_run(job_id: str) -> None:
    raise AssertionError("no job is submitted")


def what_the_delivery_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[dict[str, str], object]]:
    """The environment and the deadline of the delivery that a server makes."""
    given: list[tuple[dict[str, str], object]] = []

    def delivery(
        environ: dict[str, str], store: object, *, stop_at: object
    ) -> LocalDelivery:
        given.append((environ, stop_at))
        return LocalDelivery(never_run)

    monkeypatch.setattr(local, "local_delivery", delivery)
    served(monkeypatch)
    return given


def test_without_engine_settings_the_engine_is_the_simulator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in _ENGINE_VARIABLES:
        monkeypatch.setenv(name, "")

    [(environ, _)] = what_the_delivery_is_given(monkeypatch)

    assert [environ[name] for name in _ENGINE_VARIABLES] == [
        "http://127.0.0.1:18000",
        "test/recogniser",
        "glm-ocr",
    ]


def test_the_parse_ends_at_the_deadline_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SLM_OCR_TARGET_STOP_AT", "9999-01-01T00:00:00Z")

    [(_, stop_at)] = what_the_delivery_is_given(monkeypatch)

    assert str(stop_at) == "9999-01-01 00:00:00+00:00"


def test_the_targets_settings_are_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SLM_OCR_TARGET_PAGE_LIMIT", "2")

    (refused,) = answers(monkeypatch, pdf_of_pages(3))

    assert refused.json()["code"] == "too_many_pages"


@pytest.mark.parametrize(
    ("stop_at", "status"),
    [("2000-01-01T00:00:00Z", 503), ("9999-01-01T00:00:00Z", 202)],
)
def test_the_deadline_is_judged_by_the_clock(
    monkeypatch: pytest.MonkeyPatch, programs: Path, stop_at: str, status: int
) -> None:
    answers_with_the_example(programs)
    monkeypatch.setenv("SLM_OCR_TARGET_STOP_AT", stop_at)

    accepted = answers(monkeypatch, pdf_of_pages(1))[0]

    assert accepted.status_code == status


def test_it_runs_as_a_program(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["local", "--help"])

    with pytest.raises(SystemExit) as ended:
        runpy.run_path(local.__file__, run_name="__main__")

    assert ended.value.code == 0
    assert "--port" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("SLM_OCR_TARGET_PAGE_LIMIT", "none"),
        ("SLM_OCR_ENGINE_URL", "not a URL"),
        ("SLM_OCR_TARGET_EXTRA_ENGINE_HEADERS", "Authorization: planted"),
    ],
)
def test_a_setting_that_cannot_be_used_is_refused_by_its_name(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    variable: str,
    value: str,
) -> None:
    monkeypatch.setenv(variable, value)

    with pytest.raises(SystemExit):
        served(monkeypatch)

    error = capsys.readouterr().err
    assert variable in error
    assert "planted" not in error


# The delivery is closed however the server stops, so that no parse process
# outlives it: a parse process has a process group of its own.


@pytest.fixture
def closed(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Fills as deliveries are closed."""
    closed: list[bool] = []
    close = LocalDelivery.close

    def closing(delivery: LocalDelivery) -> None:
        closed.append(True)
        close(delivery)

    monkeypatch.setattr(LocalDelivery, "close", closing)
    return closed


@pytest.mark.parametrize(
    "ending",
    [KeyboardInterrupt(), SystemExit(3), RuntimeError("boom")],
    ids=["interrupt", "exit", "fault"],
)
def test_the_delivery_is_closed_however_the_server_ends(
    monkeypatch: pytest.MonkeyPatch, closed: list[bool], ending: BaseException
) -> None:
    def end(app: Starlette) -> None:
        raise ending

    with pytest.raises(type(ending)):
        served(monkeypatch, end)

    assert closed == [True]


def test_the_delivery_is_closed_when_the_server_returns(
    monkeypatch: pytest.MonkeyPatch, closed: list[bool]
) -> None:
    served(monkeypatch)

    assert closed == [True]


POSIX = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


@pytest.fixture
def signals_restored() -> Iterator[None]:
    names = ("SIGINT", "SIGTERM", "SIGHUP")
    numbers = [each for each in signal.Signals if each.name in names]
    before = [(each, signal.getsignal(each)) for each in numbers]
    yield
    for each, handler in before:
        signal.signal(each, handler)


@POSIX
@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_a_signal_to_stop_closes_the_delivery(
    monkeypatch: pytest.MonkeyPatch,
    closed: list[bool],
    signals_restored: None,
    name: str,
) -> None:
    number = signal.Signals[name]
    signal.signal(number, signal.SIG_DFL)

    def stop(app: Starlette) -> None:
        signal.raise_signal(number)

    with pytest.raises(SystemExit) as ended:
        served(monkeypatch, stop)

    assert ended.value.code == 128 + number
    assert closed == [True]
    # And the signal does what it did before.
    assert signal.getsignal(number) == signal.SIG_DFL


@POSIX
def test_a_second_signal_does_not_cut_the_closing_short(
    monkeypatch: pytest.MonkeyPatch, signals_restored: None
) -> None:
    ended: list[bool] = []
    close = LocalDelivery.close

    def closing(delivery: LocalDelivery) -> None:
        for each in signal.Signals:
            if each.name in ("SIGTERM", "SIGHUP", "SIGINT"):
                signal.raise_signal(each)
        close(delivery)
        ended.append(True)

    monkeypatch.setattr(LocalDelivery, "close", closing)

    served(monkeypatch)

    assert ended == [True]


@POSIX
def test_a_signal_that_was_ignored_stays_ignored(
    monkeypatch: pytest.MonkeyPatch, signals_restored: None
) -> None:
    # As under ``nohup``.
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    during: list[object] = []

    served(monkeypatch, lambda app: during.append(signal.getsignal(signal.SIGHUP)))

    assert during == [signal.SIG_IGN]


def a_free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def until[T](condition: Callable[[], T]) -> T:
    deadline = time.monotonic() + 30
    while not (answer := condition()):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return answer


@POSIX
@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP", "SIGINT"])
def test_no_parse_process_outlives_the_server(programs: Path, name: str) -> None:
    started = programs / "pid"
    program(
        programs,
        "import os, time\n"
        f"with open({str(started)!r} + '.new', 'w') as file:\n"
        "    file.write(str(os.getpid()))\n"
        f"os.replace({str(started)!r} + '.new', {str(started)!r})\n"
        "time.sleep(60)\n",
    )
    port = a_free_port()
    server = subprocess.Popen(  # noqa: S603 - this interpreter and a port
        [sys.executable, "-m", "slm_ocr_modal.target.local", f"--port={port}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    parse: int | None = None
    try:

        def submitted() -> bool:
            try:
                accepted = httpx.post(
                    f"http://127.0.0.1:{port}/v1/jobs",
                    content=multipart(document_part(pdf_of_pages(1))),
                    headers={"content-type": MULTIPART},
                )
            except httpx.TransportError:
                return False
            return accepted.status_code == 202

        until(submitted)
        parse = int(until(lambda: started.read_text() if started.exists() else ""))

        server.send_signal(signal.Signals[name])
        server.wait(timeout=30)

        until(lambda: not running(parse or 0))
    finally:
        server.kill()
        server.wait()
        if parse is not None and running(parse):
            os.kill(parse, signal.SIGKILL)
