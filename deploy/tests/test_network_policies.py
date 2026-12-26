"""Default-deny network policies as ``kubectl kustomize`` renders them (C108 of
``plans/milestone-09-kubernetes.md``). No cluster: CI's Python job runs these;
``test_kind_network_policies.py`` checks that kind enforces them."""

import itertools

import pytest

from policy_support import Peer, connects
from slm_kube import measure
from slm_kube.manifests import Manifests

OVERLAYS = ("kind", "production")
NAMESPACE = "slm-ocr"
PORTS = (53, 443, 6379, 8000, 8080, 8081, 8082, 9090)

# What may reach what: (source, destination, port, protocol). Every other
# connection from or to a pod of the stack is refused.
_CLIENTS = (
    "api",
    "worker",
    "engine",
    "valkey",
    "unlabelled",
    "elsewhere",
    "monitoring",
    "prometheus",
    "keda",
    "keda-operator",
    "dns",
)
ALLOWED = (
    # Anyone reaches the API.
    {(client, "api", 8080, "TCP") for client in _CLIENTS if client != "api"}
    # The API and the worker reach the job store, and the worker its engine.
    | {
        ("api", "valkey", 6379, "TCP"),
        ("worker", "valkey", 6379, "TCP"),
        ("worker", "engine", 8000, "TCP"),
    }
    # KEDA's operator reads the job stream.
    | {("keda-operator", "valkey", 6379, "TCP")}
    # Prometheus scrapes; the engine's one port serves its metrics too.
    | {
        ("prometheus", "api", 8082, "TCP"),
        ("prometheus", "worker", 8081, "TCP"),
        ("prometheus", "engine", 8000, "TCP"),
    }
    # Every pod of the stack asks the cluster's DNS.
    | {
        (program, "dns", 53, protocol)
        for program in ("api", "worker", "engine", "valkey", "unlabelled")
        for protocol in ("TCP", "UDP")
    }
)


@pytest.fixture(params=OVERLAYS)
def overlay(
    request: pytest.FixtureRequest, rendered: dict[str, Manifests]
) -> Manifests:
    return rendered[request.param]


def _peers(overlay: Manifests) -> dict[str, Peer]:
    """Each program's pods by the labels its workload gives them, and the others
    by the labels their publishers give them."""
    peers = {
        name: Peer(
            NAMESPACE,
            overlay.one(kind, name)["spec"]["template"]["metadata"]["labels"],
        )
        for kind, name in (
            ("Deployment", "api"),
            ("Deployment", "worker"),
            ("Deployment", "engine"),
            ("StatefulSet", "valkey"),
        )
    }
    return peers | {
        "unlabelled": Peer(NAMESPACE),
        "elsewhere": Peer("default", {"app.kubernetes.io/name": "api"}),
        "monitoring": Peer("monitoring", {"app.kubernetes.io/name": "grafana"}),
        "prometheus": Peer("monitoring", {"app.kubernetes.io/name": "prometheus"}),
        "keda": Peer("keda", {"app": "keda-metrics-apiserver"}),
        "keda-operator": Peer("keda", {"app": "keda-operator"}),
        "dns": Peer("kube-system", {"k8s-app": "kube-dns"}),
    }


def test_only_the_listed_connections_of_the_stacks_pods_are_allowed(
    overlay: Manifests,
) -> None:
    peers = _peers(overlay)
    allowed = {
        (source, destination, port, protocol)
        for (source, one), (destination, other) in itertools.permutations(
            peers.items(), 2
        )
        if NAMESPACE in (one.namespace, other.namespace)
        for port in PORTS
        for protocol in ("TCP", "UDP")
        if connects(overlay.objects, one, other, port, protocol)
    }
    assert allowed - ALLOWED == set()
    assert ALLOWED - allowed == set()


def test_a_label_borrowed_outside_its_namespace_admits_nothing(
    overlay: Manifests,
) -> None:
    peers = _peers(overlay)
    borrowed = (
        Peer("default", {"app": "keda-operator"}),
        Peer("default", {"app.kubernetes.io/name": "prometheus"}),
        Peer("default", {"app.kubernetes.io/name": "worker"}),
    )
    for source in borrowed:
        for name, port in (("valkey", 6379), ("engine", 8000), ("worker", 8081)):
            assert not connects(overlay.objects, source, peers[name], port)


def test_the_policies_come_before_every_workload(overlay: Manifests) -> None:
    """``kubectl apply`` makes objects in the order they are rendered, so no pod
    starts before the policies are there."""
    kinds = [o["kind"] for o in overlay.objects]
    last_policy = max(at for at, kind in enumerate(kinds) if kind == "NetworkPolicy")
    first_workload = min(
        at for at, kind in enumerate(kinds) if kind in ("Deployment", "StatefulSet")
    )
    assert last_policy < first_workload


def test_the_measurements_pod_is_let_through_to_the_job_store(
    rendered: dict[str, Manifests],
) -> None:
    """``just kind-measure`` benchmarks the job store from a pod of its own,
    which the stack's policies do not name."""
    overlay = rendered["kind"]
    bench = Peer(NAMESPACE, {"app.kubernetes.io/name": measure.BENCH})
    valkey = _peers(overlay)["valkey"]
    assert not connects(overlay.objects, bench, valkey, 6379)
    objects = [*overlay.objects, *measure.bench_policies()]
    assert connects(objects, bench, valkey, 6379)
    # And the pod's policies let in nothing else.
    assert not connects(objects, Peer(NAMESPACE), valkey, 6379)
