"""The autoscaling as ``kubectl kustomize`` renders it (C98, C100 and C101 of
``plans/milestone-09-kubernetes.md``). No cluster: CI's Python job runs these.
The scaled Deployments have no ``replicas`` field, which ``test_workloads.py``
checks."""

from typing import Any

import pytest

from slm_kube import cluster
from slm_kube.manifests import Manifests

OVERLAYS = ("kind", "production")
SCALED = ("worker", "engine")
# The GPUs of a production cluster's GPU pool, one engine on each.
PRODUCTION_GPUS = 4


@pytest.fixture(params=OVERLAYS)
def overlay(
    request: pytest.FixtureRequest, rendered: dict[str, Manifests]
) -> Manifests:
    return rendered[request.param]


def scaled_object(overlay: Manifests, name: str) -> dict[str, Any]:
    return overlay.one("ScaledObject", name)


def spec(overlay: Manifests, name: str) -> dict[str, Any]:
    return scaled_object(overlay, name)["spec"]


def environment(overlay: Manifests, name: str) -> dict[str, str]:
    [container] = overlay.one("Deployment", name)["spec"]["template"]["spec"][
        "containers"
    ]
    return overlay.environment(container)


@pytest.mark.parametrize("name", SCALED)
def test_each_is_scaled_from_zero(overlay: Manifests, name: str) -> None:
    assert spec(overlay, name)["scaleTargetRef"] == {"name": name}
    assert spec(overlay, name)["minReplicaCount"] == 0


@pytest.mark.parametrize("name", SCALED)
def test_each_scaler_reads_the_job_streams_length(
    overlay: Manifests, name: str
) -> None:
    [trigger] = spec(overlay, name)["triggers"]
    assert trigger["type"] == "redis-streams"
    assert trigger["name"] == "jobs"
    metadata = trigger["metadata"]
    # With no consumer group, KEDA reads XLEN, its streamLength mode.
    assert "consumerGroup" not in metadata
    assert metadata["stream"] == "slm-ocr:jobs"
    # KEDA runs in another namespace, so the address names this one.
    namespace = scaled_object(overlay, name)["metadata"]["namespace"]
    assert metadata["address"] == f"valkey.{namespace}.svc.cluster.local:6379"
    assert trigger["authenticationRef"] == {"name": "keda-redis"}


def test_the_scalers_sign_in_as_the_user_keda(overlay: Manifests) -> None:
    authentication = overlay.one("TriggerAuthentication", "keda-redis")
    assert authentication["spec"]["secretTargetRef"] == [
        {"parameter": "username", "name": "keda-redis", "key": "username"},
        {"parameter": "password", "name": "keda-redis", "key": "password"},
    ]


def test_the_workers_target_is_the_jobs_one_takes_at_once(overlay: Manifests) -> None:
    [trigger] = spec(overlay, "worker")["triggers"]
    slots = environment(overlay, "worker").get("WORKER_MAX_JOBS", "1")
    assert trigger["metadata"]["streamLength"] == slots


@pytest.mark.parametrize(("name", "workers"), [("kind", 2), ("production", 20)])
def test_the_workers_maximum_is_within_the_cpu_pool(
    rendered: dict[str, Manifests], name: str, workers: int
) -> None:
    overlay = rendered[name]
    assert spec(overlay, "worker")["maxReplicaCount"] == workers
    # And never more workers than there can be jobs for.
    slots = int(environment(overlay, "worker").get("WORKER_MAX_JOBS", "1"))
    assert workers * slots <= int(environment(overlay, "api")["API_MAX_UNFINISHED"])


@pytest.mark.parametrize(
    ("name", "gpus"), [("kind", cluster.GPUS), ("production", PRODUCTION_GPUS)]
)
def test_the_engines_maximum_is_the_gpus_of_the_overlays_cluster(
    rendered: dict[str, Manifests], name: str, gpus: int
) -> None:
    assert spec(rendered[name], "engine")["maxReplicaCount"] == gpus


def test_any_unfinished_job_asks_for_one_engine(overlay: Manifests) -> None:
    modifiers = spec(overlay, "engine")["advanced"]["scalingModifiers"]
    assert modifiers == {"formula": "(jobs ?? 1) > 0 ? 1 : 0", "target": "1"}


@pytest.mark.parametrize(
    ("name", "behavior"),
    [("worker", "currentReplicas"), ("engine", "scalingModifiers")],
)
def test_an_unreadable_job_store_scales_nothing_down(
    overlay: Manifests, name: str, behavior: str
) -> None:
    # For a store that answers PING while XLEN fails. One replica, not none: with
    # 0, KEDA scales a target whose trigger fails to zero after the cool-down,
    # whatever it is doing.
    assert spec(overlay, name)["fallback"] == {
        "failureThreshold": 3,
        "replicas": 1,
        "behavior": behavior,
    }


@pytest.mark.parametrize(
    ("name", "polling", "cooldown", "window"),
    [("kind", 5, 30, 0), ("production", 30, 300, 300)],
)
@pytest.mark.parametrize("target", SCALED)
def test_the_polling_the_cool_down_and_the_scale_down_window(
    rendered: dict[str, Manifests],
    target: str,
    name: str,
    polling: int,
    cooldown: int,
    window: int,
) -> None:
    scaled = spec(rendered[name], target)
    assert scaled["pollingInterval"] == polling
    assert scaled["cooldownPeriod"] == cooldown
    behavior = scaled["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]
    assert behavior["scaleDown"] == {"stabilizationWindowSeconds": window}
