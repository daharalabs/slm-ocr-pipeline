"""Jobs on the kind cluster, as the tests submit them and watch the workers take
them."""

import contextlib
import json
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from io import BytesIO
from typing import Any

import httpx
from pypdf import PdfReader, PdfWriter

from kind_support import (
    IN,
    Followed,
    Pending,
    following,
    get,
    inspect,
    kubectl,
    pending_entries,
    pods,
    port_forward,
    unfinished,
    wait_until,
)
from slm_kube import ROOT
from slm_ocr_contract.suite.checks import check_response

DOCUMENTS = ROOT / "contracts" / "examples" / "documents"

# The replicas of an idle cluster.
IDLE = {"worker": 0, "engine": 0}


@contextmanager
def api_client() -> Generator[httpx.Client]:
    """A client of the API, through its Service."""
    with (
        port_forward("service/api", 8080) as url,
        httpx.Client(base_url=url, timeout=120) as client,
    ):
        yield client


def submit(client: httpx.Client, document: bytes) -> str:
    response = client.post("/v1/jobs", files={"document": ("document", document)})
    assert response.status_code == 202, response.text
    return response.json()["job_id"]


def finished_job(client: httpx.Client, job_id: str, timeout: float = 180) -> Any:
    """The job once it has ended."""

    def ended() -> Any:
        job = client.get(f"/v1/jobs/{job_id}").json()
        return job if job["status"] in ("succeeded", "partial", "failed") else None

    return wait_until(f"job {job_id} to finish", ended, timeout)


def assert_succeeded(client: httpx.Client, job: Any) -> None:
    """The ended job succeeded, and its result is what the contract describes."""
    assert job["status"] == "succeeded", job
    response = client.get(f"/v1/jobs/{job['job_id']}/result")
    assert response.status_code == 200, response.text
    check_response(response, "get", "/v1/jobs/{job_id}/result")


def seconds(job: Any) -> float:
    """How long the job ran, from the times of its record."""
    started, finished = (
        datetime.fromisoformat(job[name]) for name in ("started_at", "finished_at")
    )
    return (finished - started).total_seconds()


def two_pages() -> bytes:
    return (DOCUMENTS / "two-page-text.pdf").read_bytes()


def four_pages() -> bytes:
    """The two pages of text twice: 20 requests to the slowed engine, which takes
    two at once, so 15 s or more, and a result of about 1.6 MiB, within the 2 MiB
    that the kind workers keep (the simulator echoes each image back)."""
    pages = PdfReader(BytesIO(two_pages())).pages
    writer = PdfWriter()
    for _ in range(2):
        for page in pages:
            writer.add_page(page)
    written = BytesIO()
    writer.write(written)
    return written.getvalue()


def log_lines(text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in text.splitlines() if line.startswith("{")]


def logged(text: str, message: str, job_id: str) -> list[dict[str, Any]]:
    return [
        line
        for line in log_lines(text)
        if line.get("message") == message and line.get("job_id") == job_id
    ]


def drained() -> bool | None:
    """Whether the job stream holds no job."""
    return True if unfinished() == (0, 0) else None


def one_pod(app: str) -> str:
    [found] = pods(app)
    return found["metadata"]["name"]


def holder(timeout: float = 60) -> Pending:
    """The one job's entry, once a worker holds it."""

    def held() -> Pending | None:
        entries = pending_entries()
        return entries[0] if entries else None

    return wait_until("a worker to take the job", held, timeout, every=0.1)


def pod_of(consumer: str) -> str:
    """The pod of a worker's consumer name, ``<hostname>-<pid>-<8 hex>``."""
    return consumer.rsplit("-", 2)[0]


def scaled_replicas() -> dict[str, int]:
    """The replicas each Deployment that KEDA scales is set to."""
    found = get("deployments", "worker", "engine", IN)["items"]
    return {d["metadata"]["name"]: d["spec"]["replicas"] for d in found}


def idle() -> bool | None:
    return True if scaled_replicas() == IDLE else None


def scaled_object(name: str) -> Any:
    """The spec of KEDA's ``ScaledObject`` of that name."""
    return get("scaledobject", name, IN)["spec"]


def one_worker_at_most() -> bool | None:
    """One replica at most, and no pod of a removed one left, being deleted or
    not."""
    left = get("pods", IN, "--selector=app.kubernetes.io/name=worker")["items"]
    return True if scaled_replicas()["worker"] <= 1 and len(left) <= 1 else None


def _has_run(pod: Any) -> bool:
    return any(
        "running" in status["state"] or "terminated" in status["state"]
        for status in pod["status"].get("containerStatuses", [])
    )


@contextmanager
def following_every_worker() -> Generator[list[str]]:
    """The log of every worker pod that runs while the block does, those started
    or removed during it too; the list is filled when the block ends."""
    logs: list[str] = []
    stop = threading.Event()
    followed: list[Followed] = []
    with contextlib.ExitStack() as follows:

        def watch() -> None:
            seen: set[str] = set()
            selector = "--selector=app.kubernetes.io/name=worker"
            while not stop.is_set():
                for found in get("pods", IN, selector)["items"]:
                    name = found["metadata"]["name"]
                    if name not in seen and _has_run(found):
                        seen.add(name)
                        follow = following("logs", "--follow", name, IN)
                        followed.append(follows.enter_context(follow))
                stop.wait(1)

        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            yield logs
            # So that the last lines of a job just ended are heard.
            time.sleep(2)
        finally:
            stop.set()
            watcher.join(timeout=60)
    logs.extend(log() for log in followed)


def dead_letters() -> int:
    [length] = inspect("XLEN slm-ocr:jobs:dead")
    return int(length)


def is_gone(name: str) -> bool | None:
    found = kubectl("get", "pod", name, IN, "--ignore-not-found", "--output=name")
    return True if not found.stdout.strip() else None


# Run in a worker's pod: it asks for the metrics as fast as it can, and prints
# each count of how the worker let go of an entry that it has not seen yet, so
# that what the worker counts as it shuts down is heard before it is gone.
HEAR_ENDINGS = """
import socket
import threading

heard = set()


def ask():
    while True:
        try:
            with socket.create_connection(("127.0.0.1", 8081), timeout=1) as server:
                server.sendall(b"GET /metrics HTTP/1.1\\r\\n\\r\\n")
                answer = b""
                while chunk := server.recv(65536):
                    answer += chunk
        except OSError:
            continue
        for line in answer.decode().splitlines():
            if line.startswith("slm_ocr_worker_attempts_ended_total{"):
                if line not in heard:
                    heard.add(line)
                    print(line, flush=True)


for _ in range(8):
    threading.Thread(target=ask).start()
"""
