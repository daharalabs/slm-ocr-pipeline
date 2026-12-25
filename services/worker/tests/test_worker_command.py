"""``slm-ocr-worker`` with its **parse processes**, as it runs (tasks 8.2 and
8.3): a job from the stream to its result, against the **simulator**, and a stop
while a parse process runs, which has to end within the time a stop has."""

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

from http_support import free_port, get, samples
from loop_support import Engine
from simulator_support import MODEL, Simulator
from slm_ocr.result import Result
from worker_support import (
    STREAM,
    Server,
    deliveries,
    document,
    drained,
    result,
    status,
    submit,
)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the worker runs its parse processes on POSIX"
)

ROOT = Path(__file__).resolve().parents[3]
TWO_PAGES = ROOT / "contracts/examples/documents/two-page-text.pdf"
# The console script, beside the interpreter that runs the tests.
WORKER = str(Path(sys.executable).with_name("slm-ocr-worker"))


@contextmanager
def worker(url: str, engine: str, **variables: str) -> Generator[subprocess.Popen[str]]:
    """``slm-ocr-worker`` as a process of its own, with the engine at ``engine``."""
    others = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("WORKER_", "SLM_OCR_"))
    }
    process = subprocess.Popen(  # noqa: S603 - the project's own script
        [WORKER],
        env=others
        | {
            "SLM_OCR_ENGINE_URL": engine,
            "SLM_OCR_MODEL": MODEL,
            "SLM_OCR_PROFILE": "glm-ocr",
            "WORKER_REDIS_URL": url,
            "WORKER_LISTEN_ADDR": "127.0.0.1:0",
        }
        | variables,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        yield process
    finally:
        process.kill()
        process.communicate()


def wait_until(true: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + 60
    while not true():
        assert time.monotonic() < deadline, what
        time.sleep(0.02)


def stopped(process: subprocess.Popen[str]) -> tuple[float, str]:
    """Send SIGTERM: how long the worker then took to exit, and its log."""
    since = time.monotonic()
    process.send_signal(signal.SIGTERM)
    output, _ = process.communicate(timeout=30)
    return time.monotonic() - since, output


@pytest.mark.usefixtures("layout_weights")
def test_the_worker_parses_a_job_in_a_parse_process(
    # Before Valkey, so that without Docker the test is skipped as the other
    # simulator tests are.
    simulator: Simulator,
    valkey: Server,
    valkey_url: str,
) -> None:
    submit(valkey)
    valkey.set(document("job-1"), TWO_PAGES.read_bytes(), ex=50)

    port = free_port()
    # Above the echo of the largest image the document gives.
    with worker(
        valkey_url,
        simulator.url,
        SLM_OCR_MAX_TOKENS="1000000",
        WORKER_LISTEN_ADDR=f"127.0.0.1:{port}",
    ) as process:
        wait_until(lambda: status(valkey) == "succeeded", "the job did not succeed")
        scraped = get(port, "/metrics")
        _, output = stopped(process)

    assert process.returncode == 0, output
    assert drained(valkey)
    stored = Result.model_validate_json(str(valkey.get(result("job-1"))))
    assert [page.number for page in stored.pages] == [1, 2]
    [report] = [
        line["report"]
        for line in map(json.loads, output.splitlines())
        if "report" in line
    ]
    assert report["pages"] == 2
    # The stages' times come from the report the parse process sent.
    assert scraped.status == 200
    assert scraped.headers["content-type"].startswith("text/plain; version=0.0.4")
    metrics = samples(scraped.body)
    for stage, seconds in report["seconds"].items():
        if stage != "total":
            of_stage = (("stage", stage),)
            assert metrics[("slm_ocr_worker_stage_seconds_count", of_stage)] == 1
            found = metrics[("slm_ocr_worker_stage_seconds_sum", of_stage)]
            assert found == pytest.approx(seconds)
    assert metrics[("slm_ocr_worker_pages_total", ())] == 2
    assert (
        metrics[("slm_ocr_worker_recognition_requests_total", ())]
        == (report["recognition_requests"])
    )


def stand_in(tmp_path: Path, hangs_at: str) -> str:
    """A parse process that hangs at the check or at a job, and writes to
    ``pids`` itself and a process of its own outside its group, which holds its
    pipes: the slowest end an attempt has."""
    path = tmp_path / "parse-job"
    path.write_text(
        f"#!{sys.executable}\n"
        "import os, subprocess, sys, time\n"
        f"if ('--check-config' in sys.argv) != {hangs_at == 'the check'}:\n"
        '    print(\'{"outcome": "ready"}\')\n'
        "    sys.exit()\n"
        "holder = subprocess.Popen([sys.executable, '-c', 'import time; "
        "time.sleep(60)'], start_new_session=True)\n"
        f"with open({str(tmp_path / 'writing')!r}, 'w') as writing:\n"
        "    writing.write(f'{os.getpid()} {holder.pid}')\n"
        f"os.rename({str(tmp_path / 'writing')!r}, {str(tmp_path / 'pids')!r})\n"
        "time.sleep(60)\n"
    )
    path.chmod(0o755)
    return str(path)


def running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("hangs_at", ["a job", "the check"])
def test_a_stop_ends_the_parse_process_in_the_time_it_has(
    hangs_at: str,
    valkey: Server,
    valkey_url: str,
    engine: Engine,
    tmp_path: Path,
) -> None:
    submit(valkey)
    pids = tmp_path / "pids"

    with worker(
        valkey_url,
        engine.url,
        WORKER_PARSER=stand_in(tmp_path, hangs_at),
        WORKER_SHUTDOWN_TIMEOUT="1",
    ) as process:
        try:
            wait_until(pids.exists, "no parse process hangs")
            parse_process = int(pids.read_text().split()[0])
            took, output = stopped(process)
        finally:
            if pids.exists():
                os.kill(int(pids.read_text().split()[1]), signal.SIGKILL)

    assert process.returncode == 0, output
    assert not running(parse_process)
    # The 1 s of the attempts and the 3 s of what is left to do, and room for a
    # busy machine.
    assert took < 6, output
    if hangs_at == "a job":
        # Handed back, so that the attempt is not counted.
        assert status(valkey) == "running"
        assert deliveries(valkey) == [0], output
    else:
        # The check comes before any job is taken.
        assert valkey.xinfo_groups(STREAM) == []
