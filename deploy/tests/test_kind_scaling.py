"""The worker and the engine scaled by KEDA on kind (task 9.5 of
``plans/milestone-09-kubernetes.md``). Run with ``just kind-test``, after
``just kind-up``, ``just kind-secrets`` and ``just kind-deploy``. The kind
overlay polls every 5 s and cools down for 30 s.

Every test ends by checking that the job store refused no program's user, the
scaler's ``keda`` among them (C98).
"""

import contextlib
import json
import threading
import time
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from kind_jobs import (
    api_client,
    drained,
    finished_job,
    four_pages,
    holder,
    logged,
    pod_of,
    submit,
    two_pages,
)
from kind_support import (
    IN,
    Followed,
    assert_no_program_was_refused,
    following,
    get,
    inspect,
    kubectl,
    pending_entries,
    reset_refusals,
    sampling,
    scale,
    unfinished,
    wait_until,
)
from slm_kube import registries

pytestmark = pytest.mark.kubernetes

IDLE = {"worker": 0, "engine": 0}


@pytest.fixture(autouse=True)
def refused_nothing() -> Iterator[None]:
    """No job is left over from the test before, and the job store refuses no
    program during this one."""
    wait_until("the job stream to be empty", drained, 600)
    reset_refusals()
    yield
    assert_no_program_was_refused()


def _replicas() -> dict[str, int]:
    """The replicas each Deployment that KEDA scales is set to."""
    found = get("deployments", "worker", "engine", IN)["items"]
    return {d["metadata"]["name"]: d["spec"]["replicas"] for d in found}


def _idle() -> bool | None:
    return True if _replicas() == IDLE else None


def _one_worker_at_most() -> bool | None:
    """One replica at most, and no pod of a removed one left, being deleted or
    not."""
    left = get("pods", IN, "--selector=app.kubernetes.io/name=worker")["items"]
    return True if _replicas()["worker"] <= 1 and len(left) <= 1 else None


def _scaled_object(name: str) -> Any:
    return get("scaledobject", name, IN)["spec"]


def _cool_down_and_two_polls(name: str) -> int:
    spec = _scaled_object(name)
    return spec["cooldownPeriod"] + 2 * spec["pollingInterval"]


def _has_run(pod: Any) -> bool:
    return any(
        "running" in status["state"] or "terminated" in status["state"]
        for status in pod["status"].get("containerStatuses", [])
    )


@contextmanager
def _following_every_worker() -> Generator[list[str]]:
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


def _dead_letters() -> int:
    [length] = inspect("XLEN slm-ocr:jobs:dead")
    return int(length)


def test_a_job_starts_a_worker_and_an_engine_from_none_and_both_go_back() -> None:
    wait_until("no worker and no engine", _idle, 180)
    bound = _cool_down_and_two_polls("worker")
    assert _cool_down_and_two_polls("engine") == bound

    with api_client() as client:
        began = time.monotonic()
        job_id = submit(client, two_pages())

        def both_asked_for() -> bool | None:
            return True if all(_replicas().values()) else None

        wait_until("a worker and an engine", both_asked_for, 60, every=0.5)
        print(f"both were asked for {time.monotonic() - began:.1f} s after the job")
        job = finished_job(client, job_id)
        ended = time.monotonic()
        print(f"the job ended {ended - began:.1f} s after it was submitted, from none")

    assert job["status"] == "succeeded", job
    wait_until("no worker and no engine again", _idle, 2 * bound, every=0.5)
    after = time.monotonic() - ended
    print(f"both were at none {after:.1f} s after the job ended, within {bound} s")
    assert after <= bound


def test_more_jobs_than_one_worker_takes_add_a_worker_and_keep_one_engine() -> None:
    worker, engine = _scaled_object("worker"), _scaled_object("engine")
    # With the trigger queue, more engines are right when requests wait.
    stream_alone = [t["name"] for t in engine["triggers"]] == ["jobs"]
    dead_before = _dead_letters()

    def state() -> tuple[dict[str, int], int]:
        # The replicas first: the stream only shrinks once the jobs are in, so a
        # length read after them that is above 0 was above 0 when they were read.
        return _replicas(), unfinished()[0]

    with api_client() as client, _following_every_worker() as logs:
        jobs = [submit(client, four_pages()) for _ in range(4)]
        wait_until("an engine", lambda: _replicas()["engine"] or None, 60)
        with sampling(state) as samples:
            ended = [finished_job(client, job_id, 400) for job_id in jobs]

    during = [replicas for replicas, length in samples if length > 0]
    workers = sorted({replicas["worker"] for replicas in during})
    engines = sorted({replicas["engine"] for replicas in during})
    print(f"{len(during)} samples: workers {workers}, engines {engines}")
    assert max(workers) == worker["maxReplicaCount"] > 1
    assert 1 <= min(engines) <= max(engines) <= engine["maxReplicaCount"]
    if stream_alone:
        assert engines == [1]

    # No job lost, and none finished twice.
    assert [job["status"] for job in ended] == ["succeeded"] * len(jobs), ended
    assert unfinished() == (0, 0)
    assert _dead_letters() == dead_before
    every_log = "\n".join(logs)
    for job_id in jobs:
        assert len(logged(every_log, "the job is succeeded", job_id)) == 1, job_id
    handed_back = sum(
        len(logged(every_log, "the job was handed back", job_id)) for job_id in jobs
    )
    print(f"{len(logs)} workers ran, and {handed_back} jobs were handed back")


def test_a_worker_killed_holding_the_last_job_leaves_one_that_takes_it_back(
    restarts_seen: dict[str, int],
) -> None:
    cool_down = _scaled_object("worker")["cooldownPeriod"]
    # A second worker, left by the test before and removed after the kill, would
    # be the killed pod itself: a ReplicaSet deletes one that is not ready first.
    wait_until("at most one worker", _one_worker_at_most, 180)
    with api_client() as client:
        job_id = submit(client, four_pages())
        held = holder(timeout=120)
        busy = pod_of(held.consumer)
        found = get("pod", busy, IN)
        [status] = found["status"]["containerStatuses"]
        node = found["spec"]["nodeName"]
        container = status["containerID"].removeprefix("containerd://")
        inspected = registries.docker("exec", node, "crictl", "inspect", container)
        pid = json.loads(inspected)["info"]["pid"]
        # The kubelet starts the container again, the one restart this expects.
        restarts_seen[f"{busy}/worker"] = status["restartCount"] + 1

        # From the node: a process 1 is not killed from inside its own pod.
        registries.docker("exec", node, "sh", "-c", f"kill -9 {pid}")
        killed = time.monotonic()
        assert client.get(f"/v1/jobs/{job_id}").json()["status"] == "running"

        def state() -> tuple[int, list[str]]:
            entries = pending_entries()
            return _replicas()["worker"], [p.consumer for p in entries]

        with sampling(state) as samples:
            job = finished_job(client, job_id, 300)
        waited = time.monotonic() - killed
        [after] = get("pod", busy, IN)["status"]["containerStatuses"]

    assert job["status"] == "succeeded", job
    print(f"the job ended {waited:.0f} s after its worker was killed")
    assert after["restartCount"] == status["restartCount"] + 1
    assert after["lastState"]["terminated"]["exitCode"] == 137
    # Held, pending, for longer than the cool-down, and a worker kept throughout.
    assert waited > cool_down
    assert min(workers for workers, _ in samples) >= 1
    assert any(c != held.consumer for _, consumers in samples for c in consumers)
    wait_until("no worker again", lambda: _replicas()["worker"] == 0 or None, 180)


def test_with_the_job_store_stopped_the_replicas_stay_until_it_is_back() -> None:
    bound = _cool_down_and_two_polls("worker")
    both_scaled = {"worker": 2, "engine": 1}
    with api_client() as client:
        jobs = [submit(client, four_pages()) for _ in range(3)]
        wait_until(
            "two workers and an engine",
            lambda: True if _replicas() == both_scaled else None,
            90,
            every=0.5,
        )
        # A restart of the job store forgets what it refused, so it is asked
        # before.
        assert_no_program_was_refused()
        kubectl("scale", "statefulset/valkey", IN, "--replicas=0")
        try:
            kubectl("wait", "pod/valkey-0", IN, "--for=delete", "--timeout=120s")
            # Past the cool-down, within which nothing would be removed anyway.
            with sampling(_replicas) as samples:
                time.sleep(bound + 10)
            # How KEDA sees the outage, for the log.
            for name in ("worker", "engine"):
                status = get("scaledobject", name, IN)["status"]
                [fallback] = [
                    c["status"] for c in status["conditions"] if c["type"] == "Fallback"
                ]
                print(f"{name}: fallback {fallback}, health {status.get('health')}")
        finally:
            scale("statefulset/valkey", 1)
        print(f"{len(samples)} samples with the job store stopped: {samples[-1]}")
        assert samples == [both_scaled] * len(samples)

        ended = [finished_job(client, job_id, 400) for job_id in jobs]

    assert [job["status"] for job in ended] == ["succeeded"] * len(jobs), ended
    # Scaling goes on: with the jobs done, both return to none.
    wait_until("no worker and no engine", _idle, 180)
