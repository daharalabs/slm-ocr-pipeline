"""The milestone's exit evidence on kind (task 9.8 of
``plans/milestone-09-kubernetes.md``): from no worker and no engine to many and
back, with every job completed; a busy worker removed by a scale-down, and a
worker killed with the last job, lose nothing. Run with ``just kind-test``,
after ``just kind-up``, ``just kind-secrets`` and ``just kind-deploy``.

Every test ends by checking that the job store refused no program's user (C98).
The first two also watch for restarts while they run, since they remove pods.
"""

import contextlib
import json
import time
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import httpx
import pytest

from exit_timeline import Sample, handed_back_by_scale_down, timeline
from kind_jobs import (
    HEAR_ENDINGS,
    IDLE,
    api_client,
    assert_succeeded,
    dead_letters,
    drained,
    finished_job,
    following_every_worker,
    four_pages,
    holder,
    idle,
    is_gone,
    log_lines,
    logged,
    one_worker_at_most,
    pod_of,
    scaled_object,
    scaled_replicas,
    submit,
    two_pages,
)
from kind_support import (
    IN,
    assert_no_program_was_refused,
    engine_client,
    engine_waiting,
    following,
    get,
    is_ready,
    kubectl,
    pending_entries,
    pods,
    reset_refusals,
    sampling,
    unfinished,
    wait_until,
    without_restarts,
)
from slm_kube import registries, scaling

pytestmark = pytest.mark.kubernetes

# Enough to want the second worker, and for it to have work once it is ready.
JOBS = 6


@pytest.fixture(autouse=True)
def refused_nothing() -> Iterator[None]:
    """No job is left over from the test before, and the job store refuses no
    program during this one."""
    wait_until("the job stream to be empty", drained, 600)
    reset_refusals()
    yield
    assert_no_program_was_refused()


def _at_rest() -> bool | None:
    """No worker and no engine asked for, and no pod of either left."""
    if not idle():
        return None
    left = get("pods", IN, "--selector=app.kubernetes.io/name in (worker,engine)")
    return True if not left["items"] else None


def _ready_replicas(app: str) -> int:
    return sum(map(is_ready, pods(app)))


def _sample(began: float) -> Sample:
    found = get("deployments", "worker", "engine", IN)["items"]
    return Sample(
        at=time.monotonic() - began,
        replicas={d["metadata"]["name"]: d["spec"]["replicas"] for d in found},
        ready={
            d["metadata"]["name"]: d["status"].get("readyReplicas", 0) for d in found
        },
    )


def _assert_watched(restarts: dict[str, int]) -> None:
    """The restart counts read while the block ran included the workers' and the
    engine's."""
    containers = {name.partition("/")[2] for name in restarts}
    assert {"worker", "engine"} <= containers, restarts
    print(f"no restart while it ran, of: {', '.join(sorted(restarts))}")


def _assert_nothing_is_left(dead_before: int) -> None:
    assert unfinished() == (0, 0)
    assert dead_letters() == dead_before == 0


def test_from_no_worker_and_no_engine_to_many_and_back() -> None:
    wait_until("an idle cluster", _at_rest, 300)
    maximum = {
        name: scaled_object(name)["maxReplicaCount"] for name in ("worker", "engine")
    }
    dead_before = dead_letters()

    with (
        without_restarts() as restarts,
        following_every_worker() as logs,
        api_client() as client,
    ):
        began = time.monotonic()
        idle_before = _sample(began)
        with sampling(lambda: _sample(began), every=2) as during:
            jobs = [submit(client, four_pages()) for _ in range(JOBS)]
            ended = [finished_job(client, job_id, 400) for job_id in jobs]
            jobs_ended = time.monotonic() - began
            wait_until("no worker and no engine again", idle, 180)
            # Long enough for a sample to show it.
            time.sleep(5)
        samples = [idle_before, *during]
        for job in ended:
            assert_succeeded(client, job)
    _assert_watched(restarts)

    assert samples[0].replicas == IDLE, samples[0]
    assert samples[-1].replicas == IDLE, samples[-1]
    seen = timeline(samples, jobs_ended)
    handed_back = handed_back_by_scale_down(logs)
    ran_jobs = [
        log for log in logs if any(logged(log, "the job is succeeded", j) for j in jobs)
    ]
    print(
        "seconds after the first submission:",
        f"  a ready engine          {seen.engine_ready:6.1f}",
        f"  a ready worker          {seen.worker_ready:6.1f}",
        f"  most workers ({seen.most_workers})        {seen.most_workers_at:6.1f}",
        f"  most engines ({seen.most_engines})        {seen.most_engines_at:6.1f}",
        f"  every job ended         {seen.jobs_ended:6.1f}",
        f"  no worker again         {seen.workers_none:6.1f}",
        f"  no engine again         {seen.engine_none:6.1f}",
        sep="\n",
    )
    print(
        f"{JOBS} jobs on {len(ran_jobs)} workers, {seen.most_workers_ready} ready at "
        f"once; {len(handed_back)} jobs handed back by a scale-down"
    )

    assert 2 <= seen.most_workers <= maximum["worker"]
    assert seen.most_workers_ready >= 2
    assert len(ran_jobs) >= 2, f"{len(ran_jobs)} workers finished a job"
    assert 1 <= seen.most_engines <= maximum["engine"]
    assert seen.jobs_ended <= min(seen.workers_none, seen.engine_none)
    every_log = "\n".join(logs)
    for job_id in jobs:
        assert len(logged(every_log, "the job is succeeded", job_id)) == 1, job_id
    _assert_nothing_is_left(dead_before)


@contextmanager
def _answering_after(engine: httpx.Client, latency: str) -> Generator[None]:
    """The engine takes ``latency`` to answer while the block runs, set through
    its admin endpoint, so that no pod of it is replaced."""

    def set_to(value: str) -> None:
        response = engine.post(
            "/admin/config", json={"latencies": {"time-to-first-token": value}}
        )
        assert response.status_code == 200, response.text

    before = engine.get("/admin/config").json()["latencies"]["time-to-first-token"]
    set_to(latency)
    try:
        yield
    finally:
        set_to(before)


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def test_a_worker_removed_by_a_scale_down_hands_its_job_to_the_one_left() -> None:
    wait_until("an idle cluster", _at_rest, 300)
    dead_before = dead_letters()
    # One engine throughout, so that the two jobs' times are the test's to set:
    # the scale-down seen here is the workers'.
    with (
        without_restarts() as restarts,
        scaling.paused(replicas=1, names=("engine",)),
    ):
        wait_until("a ready engine", lambda: _ready_replicas("engine") or None, 120)
        [engine_pod] = pods("engine")
        with (
            engine_client(engine_pod["metadata"]["name"]) as engine,
            # So that the longer job, of 20 requests at two at once, runs for a
            # minute, and the shorter, of 10, for a third of it.
            _answering_after(engine, "4s"),
            api_client() as client,
            contextlib.ExitStack() as follows,
        ):
            # Two workers, each given a job, with the scaler looking away.
            with scaling.paused(replicas=2, names=("worker",)):
                wait_until(
                    "two ready workers",
                    lambda: _ready_replicas("worker") == 2 or None,
                    180,
                )
                short_job = submit(client, two_pages())
                wait_until(
                    "the shorter job's requests at the engine",
                    lambda: engine_waiting(engine) > 0 or None,
                    60,
                    0.2,
                )
                [first] = pending_entries()
                long_job = submit(client, four_pages())

                def both_held() -> Any:
                    entries = pending_entries()
                    return entries if len(entries) == 2 else None

                held = wait_until("each worker to hold a job", both_held, 60, 0.2)
                [second] = [e for e in held if e.entry != first.entry]
                busy, other = pod_of(second.consumer), pod_of(first.consumer)
                assert busy != other
                # A ReplicaSet asked for one pod fewer removes the cheaper.
                kubectl(
                    "annotate",
                    "pod",
                    busy,
                    IN,
                    "controller.kubernetes.io/pod-deletion-cost=-1000",
                )
                samples = follows.enter_context(sampling(pending_entries))
                log = follows.enter_context(following("logs", "--follow", busy, IN))
                heard = follows.enter_context(
                    following("exec", IN, busy, "--", "python", "-c", HEAR_ENDINGS)
                )
                wait_until("the metrics to be read", lambda: heard() or None, 30)

            # The scaler looks again: the shorter job ends, it asks for one
            # worker, and the busy one goes.
            wait_until("the busy worker to be removed", lambda: is_gone(busy), 120)
            left = [p["metadata"]["name"] for p in pods("worker")]
            assert left == [other], left
            assert scaled_replicas()["worker"] == 1
            finished = finished_job(client, long_job, 300)
            log.to_its_end()
            heard.to_its_end()
            short = finished_job(client, short_job)
            assert_succeeded(client, short)
            assert_succeeded(client, finished)
    _assert_watched(restarts)

    [stopping] = [
        line
        for line in log_lines(log())
        if line["message"] == "stopping: no more jobs are taken"
    ]
    after = _at(stopping["timestamp"]) - _at(short["finished_at"])
    print(
        f"the worker was told to stop {after.total_seconds():.1f} s after the other "
        "job ended, with its own running"
    )
    assert after.total_seconds() > 0
    assert handed_back_by_scale_down([log()]) == [long_job]
    assert 'slm_ocr_worker_attempts_ended_total{ending="handed_back"} 1.0' in heard()
    assert not logged(log(), "the job is succeeded", long_job)
    # Never a second delivery counted, and finished by the worker left.
    entries = [e for sample in samples for e in sample if e.entry == second.entry]
    assert max(e.deliveries for e in entries) == 1
    assert pod_of(entries[-1].consumer) == other
    assert logged(kubectl("logs", other, IN).stdout, "the job is succeeded", long_job)
    _assert_nothing_is_left(dead_before)


def test_a_worker_killed_holding_the_last_job_leaves_one_that_takes_it_back(
    restarts_seen: dict[str, int],
) -> None:
    cool_down = scaled_object("worker")["cooldownPeriod"]
    dead_before = dead_letters()
    # A second worker, left by the test before and removed after the kill, would
    # be the killed pod itself: a ReplicaSet deletes one that is not ready first.
    wait_until("at most one worker", one_worker_at_most, 180)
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
            return scaled_replicas()["worker"], [p.consumer for p in entries]

        with sampling(state) as samples:
            job = finished_job(client, job_id, 300)
        waited = time.monotonic() - killed
        [after] = get("pod", busy, IN)["status"]["containerStatuses"]
        assert_succeeded(client, job)

    print(f"the job ended {waited:.0f} s after its worker was killed")
    assert after["restartCount"] == status["restartCount"] + 1
    assert after["lastState"]["terminated"]["exitCode"] == 137
    # Held, pending, for longer than the cool-down, and a worker kept throughout.
    assert waited > cool_down
    assert min(workers for workers, _ in samples) >= 1
    assert any(c != held.consumer for _, consumers in samples for c in consumers)
    wait_until("no worker again", lambda: scaled_replicas()["worker"] == 0 or None, 180)
    _assert_nothing_is_left(dead_before)
