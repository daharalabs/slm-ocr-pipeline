"""The network policies on kind, as kindnet enforces them (task 9.7 of
``plans/milestone-09-kubernetes.md``). Run with ``just kind-test``, after
``just kind-up``, ``just kind-secrets`` and ``just kind-deploy``.

Each connection is a new one, from a pod to another's address: one made before a
policy is applied would survive it. A refused one is dropped, so it times out,
where one to a port that nothing listens on is answered at once; the two are told
apart, and only the first counts as refused. The tests of the other modules run
with the policies in place too: they show that the allowed flows carry jobs, and
KEDA's operator reading the job store.
"""

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from subprocess import CompletedProcess

import pytest

from kind_support import (
    IN,
    apply,
    get,
    kubectl,
    pod,
    pods,
    scale,
)
from slm_kube import NAMESPACE

pytestmark = pytest.mark.kubernetes

# A namespace of the tests', which no policy restricts.
OUTSIDE = "slm-ocr-outside"
PROMETHEUS = "prometheus-slm-ocr-0"
# A name every pod of the stack asks the cluster's DNS for.
NAME = f"valkey.{NAMESPACE}.svc.cluster.local"

# The pods that the tests make. Those that borrow a program's labels get its
# policies, and are never ready, so that no Service sends them anything.
_NEVER_READY = {"exec": {"command": ["false"]}, "periodSeconds": 60}
_STAND_INS: dict[str, tuple[str, dict[str, str]]] = {
    "unlabelled": (NAMESPACE, {}),
    "engine": (NAMESPACE, {"app.kubernetes.io/name": "engine"}),
    "outside": (OUTSIDE, {}),
    "monitoring": ("monitoring", {}),
    "keda": ("keda", {}),
    "keda-operator": ("keda", {"app": "keda-operator"}),
}

# Who reaches what, of the addresses below. Every other connection is refused.
# A program is not tried against its own pod.
REACHES = {
    "unlabelled": {"api"},
    "engine": {"api"},
    "api": {"valkey"},
    "worker": {"api", "valkey", "engine"},
    "valkey": {"api"},
    "outside": {"api", "server", "server-80"},
    "monitoring": {"api", "server", "server-80"},
    "prometheus": {"api", "api-metrics", "worker", "engine", "server", "server-80"},
    "keda": {"api", "server", "server-80"},
    "keda-operator": {"api", "server", "server-80", "valkey"},
}
_OWN = {"api": {"api", "api-metrics"}, "worker": {"worker"}, "valkey": {"valkey"}}


def _stand_in(name: str) -> str:
    return f"network-{name}"


@pytest.fixture(scope="module", autouse=True)
def one_of_each(scaled_by_hand: None) -> None:
    for app in ("api", "engine", "worker"):
        scale(f"deployment/{app}", 1)


def _outside_server() -> dict[str, object]:
    """A pod that listens on a port the policies name, 6379, and on one they do
    not, 80, which its user may bind with this sysctl."""
    lowest = {"name": "net.ipv4.ip_unprivileged_port_start", "value": "0"}
    server = pod(
        "network-server", namespace=OUTSIDE, securityContext={"sysctls": [lowest]}
    )
    [sleeper] = server["spec"]["containers"]  # type: ignore[index]
    serve = ["valkey-server", "--protected-mode", "no", "--save", "", "--port"]
    server["spec"]["containers"] = [  # type: ignore[index]
        sleeper
        | {
            "name": f"port-{port}",
            "command": [*serve, str(port)],
            "readinessProbe": {"tcpSocket": {"port": port}},
        }
        for port in (6379, 80)
    ]
    return server


@pytest.fixture(scope="module")
def addresses(one_of_each: None) -> Iterator[dict[str, str]]:
    """The address and port of what the stack serves, and of a server outside it,
    with the pods the tests make, which are deleted after."""
    served = {
        "api": ("api", 8080),
        "api-metrics": ("api", 8082),
        "worker": ("worker", 8081),
        "engine": ("engine", 8000),
        "valkey": ("valkey", 6379),
    }
    # Before the stand-ins, which share a program's labels.
    found = {}
    for name, (app, port) in served.items():
        [running] = pods(app)
        found[name] = f"{running['status']['podIP']}:{port}"

    kubectl("create", "namespace", OUTSIDE)
    try:
        apply(_outside_server())
        for name, (namespace, labels) in _STAND_INS.items():
            made = pod(_stand_in(name), namespace=namespace, labels=labels)
            if labels:
                [container] = made["spec"]["containers"]  # type: ignore[index]
                container["readinessProbe"] = _NEVER_READY
            apply(made)
        for name, (namespace, _) in _STAND_INS.items():
            kubectl(
                "wait",
                f"pod/{_stand_in(name)}",
                f"--namespace={namespace}",
                "--for=jsonpath={.status.phase}=Running",
                "--timeout=180s",
            )
        kubectl(
            "wait",
            "pod/network-server",
            f"--namespace={OUTSIDE}",
            "--for=condition=Ready",
            "--timeout=180s",
        )
        outside = get("pod", "network-server", f"--namespace={OUTSIDE}")
        found["server"] = f"{outside['status']['podIP']}:6379"
        found["server-80"] = f"{outside['status']['podIP']}:80"
        yield found
    finally:
        for name, (namespace, _) in _STAND_INS.items():
            if namespace != OUTSIDE:
                kubectl(
                    "delete",
                    "pod",
                    _stand_in(name),
                    f"--namespace={namespace}",
                    "--ignore-not-found",
                )
        kubectl("delete", "namespace", OUTSIDE, "--ignore-not-found")


# How each kind of pod opens a connection to each "address:port" it is given,
# printing "open", "dropped" or "refused" for each, in their order.

# In the job store's image, which has bash: a dropped connection is still being
# tried when timeout ends it, with 124.
_BASH = """
for target in "$@"; do
  timeout 3 bash -c 'exec 3<>"/dev/tcp/${0%:*}/${0##*:}"' "$target" 2>/dev/null
  case $? in 0) echo open ;; 124) echo dropped ;; *) echo refused ;; esac
done
"""

_PYTHON = """
import socket, sys
for target in sys.argv[1:]:
    host, _, port = target.rpartition(":")
    try:
        socket.create_connection((host, int(port)), timeout=3).close()
        print("open")
    except TimeoutError:
        print("dropped")
    except ConnectionRefusedError:
        print("refused")
"""

# Prometheus's image has BusyBox's wget alone: it says "timed out" of what is
# dropped and "can't connect" of what is refused, and anything else it says
# comes from a server that it reached.
_WGET = """
for target in "$@"; do
  said=$(wget -T 3 -q -O /dev/null "http://$target/metrics" 2>&1)
  case $said in
    *"timed out"*) echo dropped ;;
    *"can't connect"*) echo refused ;;
    *) echo open ;;
  esac
done
"""


@dataclass(frozen=True)
class Source:
    """A pod, and how to run a program in it that opens connections."""

    name: str
    namespace: str
    command: tuple[str, ...]
    container: str | None = None

    def tries(self, targets: list[str]) -> list[str]:
        chosen = [] if self.container is None else ["--container", self.container]
        ran = kubectl(
            "exec",
            f"--namespace={self.namespace}",
            self.name,
            *chosen,
            "--",
            *self.command,
            *targets,
        )
        return ran.stdout.split()


def _bash(name: str, namespace: str) -> Source:
    return Source(name, namespace, ("bash", "-c", _BASH, "bash"))


def _deployed(app: str) -> str:
    """The name of the Deployment's pod, not of a stand-in with its label."""
    [running] = [p for p in pods(app) if "pod-template-hash" in p["metadata"]["labels"]]
    return running["metadata"]["name"]


def _python(app: str) -> Source:
    return Source(_deployed(app), NAMESPACE, ("python", "-c", _PYTHON))


SOURCES: Mapping[str, Callable[[], Source]] = {
    **{
        name: (lambda name=name, ns=namespace: _bash(_stand_in(name), ns))
        for name, (namespace, _) in _STAND_INS.items()
    },
    "api": lambda: _python("api"),
    "worker": lambda: _python("worker"),
    "valkey": lambda: _bash("valkey-0", NAMESPACE),
    "prometheus": lambda: Source(
        PROMETHEUS,
        "monitoring",
        ("sh", "-c", _WGET, "sh"),
        "prometheus",
    ),
}


@pytest.mark.parametrize("source", REACHES)
def test_a_pod_reaches_what_it_may_and_nothing_else(
    addresses: dict[str, str], source: str
) -> None:
    tried = [name for name in addresses if name not in _OWN.get(source, set())]
    answers = SOURCES[source]().tries([addresses[name] for name in tried])
    found = dict(zip(tried, answers, strict=True))
    print(source, found)
    assert found == {
        name: "open" if name in REACHES[source] else "dropped" for name in tried
    }


@pytest.mark.parametrize("source", ["unlabelled", "engine", "valkey"])
def test_a_pod_of_the_stack_asks_the_clusters_dns(
    addresses: dict[str, str], source: str
) -> None:
    found = SOURCES[source]()
    ran = kubectl("exec", IN, found.name, "--", "getent", "hosts", NAME, check=False)
    assert ran.returncode == 0, ran.stderr


def test_the_api_servers_proxy_is_restricted_too(addresses: dict[str, str]) -> None:
    """It connects from the control-plane node, which no rule of the engine's
    admits, so what it sends to a pod on another node is dropped. What it sends
    to the API's 8080, which anyone reaches, is answered."""

    def through_the_proxy(app: str, port: int, path: str) -> CompletedProcess[str]:
        return kubectl(
            "get",
            "--raw",
            f"/api/v1/namespaces/{NAMESPACE}/pods/{_deployed(app)}:{port}/proxy{path}",
            "--request-timeout=5s",
            check=False,
        )

    answered = through_the_proxy("api", 8080, "/healthz")
    assert answered.returncode == 0, answered.stderr
    dropped = through_the_proxy("engine", 8000, "/metrics")
    print(dropped.stderr)
    assert dropped.returncode != 0
    assert "deadline" in dropped.stderr.lower() or "timeout" in dropped.stderr.lower()


def test_no_workload_is_older_than_a_policy() -> None:
    """Fails on a cluster that ran the stack before the policies were added: make
    it again, with ``just kind-down``. It cannot show the order on a fresh
    cluster, where all are made within about the one second that a creation time
    tells apart; ``test_the_policies_come_before_every_workload`` checks the
    order they are rendered in."""

    def created(kind: str) -> list[str]:
        return [o["metadata"]["creationTimestamp"] for o in get(kind, IN)["items"]]

    policies = created("networkpolicies")
    workloads = created("deployments,statefulsets")
    print(json.dumps({"policies": policies, "workloads": workloads}))
    assert policies
    assert workloads
    # Times of one format, so their order as text is their order in time.
    assert max(policies) <= min(workloads)
