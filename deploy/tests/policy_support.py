"""What the rendered NetworkPolicies allow, read as Kubernetes reads them: a pod
that no policy selects for a direction takes and makes any connection in it; one
that a policy selects takes or makes only those that some rule of some such
policy admits. It knows the parts of a policy that the manifests use and refuses
the rest, so that a new one cannot be read past."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from slm_kube.manifests import Object

_NAMESPACE_LABEL = "kubernetes.io/metadata.name"


@dataclass(frozen=True)
class Peer:
    """A pod, by where it runs and its labels."""

    namespace: str
    labels: Mapping[str, str] = field(default_factory=dict[str, str])


def _known(found: Mapping[str, Any], *keys: str) -> None:
    if extra := set(found) - set(keys):
        raise ValueError(f"the check does not read {sorted(extra)} of {found}")


def _selects(selector: Mapping[str, Any], labels: Mapping[str, str]) -> bool:
    _known(selector, "matchLabels")
    return selector.get("matchLabels", {}).items() <= labels.items()


def _admits_peer(rule_peer: Mapping[str, Any], peer: Peer, namespace: str) -> bool:
    _known(rule_peer, "namespaceSelector", "podSelector")
    if "namespaceSelector" in rule_peer:
        labels = {_NAMESPACE_LABEL: peer.namespace}
        if not _selects(rule_peer["namespaceSelector"], labels):
            return False
    elif peer.namespace != namespace:
        return False
    return _selects(rule_peer.get("podSelector", {}), peer.labels)


def _admits_port(ports: Sequence[Mapping[str, Any]], port: int, protocol: str) -> bool:
    if not ports:
        return True
    for listed in ports:
        _known(listed, "port", "protocol")
        if not isinstance(listed["port"], int):
            raise ValueError(f"the check reads ports by number, not {listed['port']}")
    return any(
        listed["port"] == port and listed.get("protocol", "TCP") == protocol
        for listed in ports
    )


def _allows(
    policies: Sequence[Object],
    direction: str,
    pod: Peer,
    other: Peer,
    port: int,
    protocol: str,
) -> bool:
    selecting = [
        policy
        for policy in policies
        if policy["metadata"]["namespace"] == pod.namespace
        and direction in policy["spec"]["policyTypes"]
        and _selects(policy["spec"]["podSelector"], pod.labels)
    ]
    if not selecting:
        return True
    rules, side = ("ingress", "from") if direction == "Ingress" else ("egress", "to")
    for policy in selecting:
        for rule in policy["spec"].get(rules, []):
            _known(rule, side, "ports")
            peers = rule.get(side, [])
            namespace = policy["metadata"]["namespace"]
            if (
                not peers or any(_admits_peer(p, other, namespace) for p in peers)
            ) and _admits_port(rule.get("ports", []), port, protocol):
                return True
    return False


def connects(
    objects: Sequence[Object],
    source: Peer,
    destination: Peer,
    port: int,
    protocol: str = "TCP",
) -> bool:
    """Whether ``source`` may open a connection to ``destination``'s ``port``:
    its egress and the other's ingress both allow it."""
    policies = [o for o in objects if o["kind"] == "NetworkPolicy"]
    return _allows(policies, "Egress", source, destination, port, protocol) and _allows(
        policies, "Ingress", destination, source, port, protocol
    )
