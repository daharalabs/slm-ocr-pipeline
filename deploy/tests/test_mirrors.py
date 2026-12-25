"""What each node's containerd is told about where to pull from (C109). No
cluster: CI's Python job runs these."""

import tomllib

import pytest

from slm_kube import registries


def test_every_registry_but_the_mirrored_ones_has_a_stand_in_too() -> None:
    """containerd reads ``_default`` for a registry that has no directory of its
    own; without it, it goes to that registry on the internet."""
    assert set(registries.node_hosts()) == {*registries.UPSTREAMS, "_default"}


@pytest.mark.parametrize("directory", [*registries.UPSTREAMS, "_default"])
def test_a_node_asks_a_local_registry_and_has_nothing_to_fall_back_to(
    directory: str,
) -> None:
    hosts = tomllib.loads(registries.node_hosts()[directory])
    assert hosts["server"].startswith("http://slm-ocr-registry-")
    assert list(hosts["host"]) == [hosts["server"]]


@pytest.mark.parametrize(
    ("registry", "asked"),
    [
        ("ghcr.io", "ghcr.io"),
        ("registry.k8s.io", "docker.io"),
        ("public.ecr.aws", "docker.io"),
    ],
)
def test_the_local_registry_asked_in_the_place_of_a_registry(
    registry: str, asked: str
) -> None:
    assert registries.mirror(registry) == asked
