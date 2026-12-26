"""The worker and the engine scaled by KEDA on kind (task 9.5 of
``plans/milestone-09-kubernetes.md``). Run with ``just kind-test``, after
``just kind-up``, ``just kind-secrets`` and ``just kind-deploy``. The kind
overlay polls every 5 s and cools down for 30 s.

A worker killed while it holds the last job is in ``test_kind_exit.py``.

Every test ends by checking that the job store refused no program's user, the
scaler's ``keda`` among them (C98).
"""

import json
import time
from collections.abc import Iterator
from typing import Any

import pytest

from kind_jobs import (
    IDLE,
    api_client,
    dead_letters,
    drained,
    finished_job,
    following_every_worker,
    four_pages,
    idle,
    logged,
    scaled_object,
    scaled_replicas,
    submit,
    two_pages,
)
from kind_support import (
    IN,
    Prometheus,
    apply,
    assert_no_program_was_refused,
    get,
    kubectl,
    prometheus,
    reset_refusals,
    sampling,
    scale,
    unfinished,
    wait_until,
)
from slm_kube import NAMESPACE, scaling

pytestmark = pytest.mark.kubernetes


@pytest.fixture(autouse=True)
def refused_nothing() -> Iterator[None]:
    """No job is left over from the test before, and the job store refuses no
    program during this one."""
    wait_until("the job stream to be empty", drained, 600)
    reset_refusals()
    yield
    assert_no_program_was_refused()


def _cool_down_and_two_polls(name: str) -> int:
    spec = scaled_object(name)
    return spec["cooldownPeriod"] + 2 * spec["pollingInterval"]


@pytest.fixture(scope="module")
def metrics() -> Iterator[Prometheus]:
    with prometheus() as server:
        yield server


def _value(metrics: Prometheus, expr: str) -> float | None:
    found = metrics.query(expr)
    if not found:
        return None
    [series] = found
    return float(series["value"][1])


def _queue_trigger() -> tuple[int, Any]:
    """Where the engine's trigger ``queue`` is among its triggers, and it."""
    [found] = [
        (at, t)
        for at, t in enumerate(scaled_object("engine")["triggers"])
        if t.get("name") == "queue"
    ]
    return found


def _status(name: str) -> Any:
    return get("scaledobject", name, IN)["status"]


def _condition(name: str, kind: str) -> str:
    [found] = [c for c in _status(name)["conditions"] if c["type"] == kind]
    return found["status"]


def _queue_health() -> Any:
    """How KEDA has found the trigger ``queue``, the second of the engine's."""
    return _status("engine").get("health", {}).get("s1-prometheus", {})


def test_a_job_starts_a_worker_and_an_engine_from_none_and_both_go_back() -> None:
    wait_until("no worker and no engine", idle, 180)
    bound = _cool_down_and_two_polls("worker")
    assert _cool_down_and_two_polls("engine") == bound

    with api_client() as client:
        began = time.monotonic()
        job_id = submit(client, two_pages())

        def both_asked_for() -> bool | None:
            return True if all(scaled_replicas().values()) else None

        wait_until("a worker and an engine", both_asked_for, 60, every=0.5)
        print(f"both were asked for {time.monotonic() - began:.1f} s after the job")
        job = finished_job(client, job_id)
        ended = time.monotonic()
        print(f"the job ended {ended - began:.1f} s after it was submitted, from none")

    assert job["status"] == "succeeded", job
    wait_until("no worker and no engine again", idle, 2 * bound, every=0.5)
    after = time.monotonic() - ended
    print(f"both were at none {after:.1f} s after the job ended, within {bound} s")
    assert after <= bound


def test_more_jobs_than_one_worker_takes_add_a_worker_and_keep_one_engine() -> None:
    worker, engine = scaled_object("worker"), scaled_object("engine")
    # With the trigger queue, more engines are right when requests wait.
    stream_alone = [t["name"] for t in engine["triggers"]] == ["jobs"]
    dead_before = dead_letters()

    def state() -> tuple[dict[str, int], int]:
        # The replicas first: the stream only shrinks once the jobs are in, so a
        # length read after them that is above 0 was above 0 when they were read.
        return scaled_replicas(), unfinished()[0]

    with api_client() as client, following_every_worker() as logs:
        jobs = [submit(client, four_pages()) for _ in range(4)]
        wait_until("an engine", lambda: scaled_replicas()["engine"] or None, 60)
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
    assert dead_letters() == dead_before
    every_log = "\n".join(logs)
    for job_id in jobs:
        assert len(logged(every_log, "the job is succeeded", job_id)) == 1, job_id
    handed_back = sum(
        len(logged(every_log, "the job was handed back", job_id)) for job_id in jobs
    )
    print(f"{len(logs)} workers ran, and {handed_back} jobs were handed back")


def test_with_the_job_store_stopped_the_replicas_stay_until_it_is_back() -> None:
    bound = _cool_down_and_two_polls("worker")

    def both_scaled() -> bool | None:
        replicas = scaled_replicas()
        return True if replicas["worker"] == 2 and replicas["engine"] >= 1 else None

    with api_client() as client:
        jobs = [submit(client, four_pages()) for _ in range(3)]
        wait_until("two workers and an engine", both_scaled, 90, every=0.5)
        # A restart of the job store forgets what it refused, so it is asked
        # before.
        assert_no_program_was_refused()
        kubectl("scale", "statefulset/valkey", IN, "--replicas=0")
        try:
            kubectl("wait", "pod/valkey-0", IN, "--for=delete", "--timeout=120s")
            # One engine, or two if its queue has asked for a second by now: with
            # no store KEDA makes no decision, so they stay as they are.
            kept = scaled_replicas()
            assert kept["worker"] == 2, kept
            assert kept["engine"] >= 1, kept
            # Past the cool-down, within which nothing would be removed anyway.
            with sampling(scaled_replicas) as samples:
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
        assert samples == [kept] * len(samples)

        ended = [finished_job(client, job_id, 400) for job_id in jobs]

    assert [job["status"] for job in ended] == ["succeeded"] * len(jobs), ended
    # Scaling goes on: with the jobs done, both return to none.
    wait_until("no worker and no engine", idle, 180)


# The engine's trigger queue (task 9.6), which reads the requests waiting at the
# engines from Prometheus.

QUEUE = 'sum(vllm:num_requests_waiting{namespace="slm-ocr"})'
_QUEUE_READ = 'keda_scaler_metrics_value{scaledObject="engine",scaler="queue"}'
_QUEUE_ERRORS = (
    'sum(keda_scaler_detail_errors_total{scaledObject="engine",scaler="queue"})'
)


def test_with_no_engine_the_queue_reads_0_and_is_no_error(
    metrics: Prometheus,
) -> None:
    wait_until("no worker and no engine", idle, 180)
    wait_until("no series of the queue", lambda: not metrics.query(QUEUE) or None, 60)
    polling = scaled_object("engine")["pollingInterval"]
    errors = _value(metrics, _QUEUE_ERRORS)
    # Three polls of KEDA with no series, and a scrape of what they recorded.
    time.sleep(3 * polling + 5)
    read, health = _value(metrics, _QUEUE_READ), _queue_health()
    print(f"with no engine KEDA reads {read} from the queue; health {health}")
    assert read == 0
    assert _value(metrics, _QUEUE_ERRORS) == errors
    assert _condition("engine", "Ready") == "True"
    assert _condition("engine", "Fallback") == "False"
    assert health.get("numberOfFailures", 0) == 0
    assert scaled_replicas() == IDLE


def test_requests_waiting_at_the_engine_add_one_and_an_empty_queue_removes_it(
    metrics: Prometheus,
) -> None:
    wait_until("no worker and no engine", idle, 180)
    began = time.monotonic()

    def engines() -> int:
        return scaled_replicas()["engine"]

    with api_client() as client:
        # 20 requests each to an engine that takes 2 at once, every 1.5 s.
        jobs = [submit(client, four_pages()) for _ in range(4)]
        with sampling(engines) as samples:
            wait_until("a second engine", lambda: engines() == 2 or None, 150)
        print(f"a second engine {time.monotonic() - began:.0f} s after the jobs")
        # The stream alone asks for one engine: the second is the queue's.
        assert 1 in samples
        wait_until(
            "a queue read above 0",
            lambda: _value(metrics, f"max_over_time({_QUEUE_READ}[2m])") or None,
            30,
        )
        # The workers are stopped, and hand their jobs back: the jobs stay
        # unfinished, so one engine is wanted, and no request waits, so no more.
        with scaling.paused(replicas=0, names=("worker",)):
            wait_until("one engine again", lambda: engines() == 1 or None, 180)
            assert unfinished()[0] > 0
            assert _value(metrics, QUEUE) == 0
            print("one engine again, with the jobs unfinished and nothing waiting")
        ended = [finished_job(client, job_id, 400) for job_id in jobs]

    assert [job["status"] for job in ended] == ["succeeded"] * len(jobs), ended


# A Service that nothing answers: it has no endpoints.
_NOWHERE = "prometheus-nowhere"


def _query_from(address: str) -> None:
    """Point the engine's trigger ``queue`` at ``address``."""
    at, _ = _queue_trigger()
    patch = [
        {
            "op": "replace",
            "path": f"/spec/triggers/{at}/metadata/serverAddress",
            "value": address,
        }
    ]
    kubectl(
        "patch",
        "scaledobject",
        "engine",
        IN,
        "--type=json",
        "--patch",
        json.dumps(patch),
    )


def test_with_prometheus_unreachable_a_job_still_starts_an_engine_and_ends_it() -> None:
    wait_until("no worker and no engine", idle, 180)
    spec = scaled_object("engine")
    threshold = spec["fallback"]["failureThreshold"]
    bound = spec["cooldownPeriod"] + (threshold + 2) * spec["pollingInterval"]
    address = _queue_trigger()[1]["metadata"]["serverAddress"]
    apply(
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": _NOWHERE, "namespace": NAMESPACE},
            "spec": {"ports": [{"name": "web", "port": 9090}]},
        }
    )
    try:
        _query_from(f"http://{_NOWHERE}.{NAMESPACE}.svc.cluster.local:9090")

        def failing() -> bool | None:
            failures = _queue_health().get("numberOfFailures", 0)
            return True if failures > threshold else None

        wait_until("the trigger to have failed past its threshold", failing, 120)
        # The change to the ScaledObject itself can wake an engine: KEDA discards
        # a read made while it rebuilds the scalers, so that the formula sees no
        # jobs, which `?? 1` answers with one engine (docs/kubernetes.md,
        # "Scaling on the engine's queue"). It goes again after the cool-down.
        print(f"once the trigger had failed past its threshold: {scaled_replicas()}")
        wait_until("no worker and no engine again", idle, 2 * bound)
        with api_client() as client, sampling(scaled_replicas) as samples:
            began = time.monotonic()
            job_id = submit(client, two_pages())
            wait_until(
                "an engine", lambda: scaled_replicas()["engine"] or None, 60, 0.5
            )
            print(f"an engine {time.monotonic() - began:.1f} s after the job")
            job = finished_job(client, job_id)
            ended = time.monotonic()
            wait_until(
                "no engine again",
                lambda: scaled_replicas()["engine"] == 0 or None,
                2 * bound,
                0.5,
            )
            after = time.monotonic() - ended
        health, fallback = _queue_health(), _condition("engine", "Fallback")
        print(f"no engine {after:.1f} s after the job, within {bound} s; {health}")
        assert job["status"] == "succeeded", job
        assert after <= bound
        # The queue could add none.
        assert max(replicas["engine"] for replicas in samples) == 1
        assert health["status"] == "Failing"
        assert fallback == "True"
    finally:
        _query_from(address)
        kubectl("delete", "service", _NOWHERE, IN, "--ignore-not-found")
        wait_until(
            "the trigger to read Prometheus again",
            lambda: _queue_health().get("numberOfFailures") == 0 or None,
            120,
        )
