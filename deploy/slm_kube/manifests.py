"""The objects that ``kubectl kustomize`` renders, and what every one of them is
held to (C104 and C97 of ``plans/milestone-09-kubernetes.md``)."""

import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml

from slm_kube import tools

Object = dict[str, Any]
# The project's own images, which the kind overlay pins by their tag (C93).
PROJECT_IMAGES = ("slm-ocr-api", "slm-ocr-worker")
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
_POD_TEMPLATES = ("Deployment", "StatefulSet", "DaemonSet", "Job")
_VALKEY_UNITS = {
    "": 1,
    "b": 1,
    "k": 1000,
    "kb": 1024,
    "m": 1000**2,
    "mb": 1024**2,
    "g": 1000**3,
    "gb": 1024**3,
}
_QUANTITY_UNITS = {
    "": 1,
    "k": 1000,
    "M": 1000**2,
    "G": 1000**3,
    "Ki": 1024,
    "Mi": 1024**2,
    "Gi": 1024**3,
}


class _Loader(yaml.SafeLoader):
    """The safe loader, which also reads a lone ``=`` as a string: the operator's
    definitions list it among the operators of a matcher, and YAML 1.1 gives it
    a tag of its own that the safe loader has no constructor for."""


def _scalar(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> str:
    return loader.construct_scalar(node)


_Loader.add_constructor("tag:yaml.org,2002:value", _scalar)


@dataclass(frozen=True)
class Manifests:
    """Rendered objects."""

    objects: list[Object]

    def find(self, kind: str, name: str) -> list[Object]:
        """The objects of ``kind`` whose name is ``name``, or starts with it and
        the hash that a generator appends."""
        generated = re.compile(rf"{re.escape(name)}(-[a-z0-9]{{10}})?")
        return [
            object_
            for object_ in self.objects
            if object_["kind"] == kind
            and generated.fullmatch(object_["metadata"]["name"])
        ]

    def one(self, kind: str, name: str) -> Object:
        found = self.find(kind, name)
        if len(found) != 1:
            raise LookupError(f"{len(found)} objects of kind {kind} named {name}")
        return found[0]

    def pod_specs(self) -> list[Object]:
        """The pod spec of every workload."""
        specs: list[Object] = []
        for object_ in self.objects:
            if object_["kind"] in _POD_TEMPLATES:
                specs.append(object_["spec"]["template"]["spec"])
            elif object_["kind"] == "CronJob":
                specs.append(object_["spec"]["jobTemplate"]["spec"]["template"]["spec"])
            elif object_["kind"] == "Pod":
                specs.append(object_["spec"])
        return specs

    def containers(self) -> list[Object]:
        """Every container, init containers among them."""
        return [c for spec in self.pod_specs() for c in containers_of(spec)]

    def environment(self, container: Mapping[str, Any]) -> dict[str, str]:
        """The variables a container is given in the manifests: those of its
        ConfigMaps and those written out. What a Secret holds is not among
        them."""
        found: dict[str, str] = {}
        for source in container.get("envFrom", []):
            name = source["configMapRef"]["name"]
            [config] = [
                o
                for o in self.objects
                if o["kind"] == "ConfigMap" and o["metadata"]["name"] == name
            ]
            found |= config["data"]
        for variable in container.get("env", []):
            if "value" in variable:
                found[variable["name"]] = variable["value"]
        return found

    def valkey_settings(self) -> dict[str, str]:
        """The directives of the job store's configuration files, ``valkey.conf``
        and the ``size.conf`` it includes."""
        data = self.one("ConfigMap", "valkey-config")["data"]
        settings: dict[str, str] = {}
        for name in ("valkey.conf", "size.conf"):
            for line in data[name].splitlines():
                if line.strip() and not line.lstrip().startswith("#"):
                    directive, _, value = line.strip().partition(" ")
                    settings[directive] = value.strip()
        return settings


def containers_of(spec: Mapping[str, Any]) -> list[Object]:
    return [*spec.get("initContainers", []), *spec["containers"]]


def load(text: str) -> Manifests:
    # A subclass of the safe loader, which constructs no arbitrary object.
    loaded = yaml.load_all(text, Loader=_Loader)
    documents = cast("list[Object | None]", list(loaded))
    return Manifests([d for d in documents if d])


def build(directory: Path, kubectl: str | None = None) -> str:
    """The YAML that ``kubectl kustomize`` renders from ``directory``."""
    program = kubectl or tools.find_kubectl()
    if program is None:
        raise RuntimeError("kubectl is not installed")
    ran = subprocess.run(  # noqa: S603 - fixed arguments, no shell
        [program, "kustomize", str(directory)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if ran.returncode != 0:
        raise RuntimeError(f"kubectl kustomize {directory} failed:\n{ran.stderr}")
    return ran.stdout


def render(directory: Path, kubectl: str | None = None) -> Manifests:
    return load(build(directory, kubectl))


def image_problem(container: Mapping[str, Any]) -> str | None:
    """Why the container's image is not pinned as C104 says, or ``None``: a
    third-party image by its digest, one of the project's own by a tag of its
    own that is never pulled, and neither as ``latest``."""
    image: str = container["image"]
    name, _, digest = image.partition("@")
    repository, separator, tag = name.rpartition(":")
    if not separator or "/" in tag:
        repository, tag = name, ""
    if tag == "latest":
        return f"{image}: the tag latest"
    if digest:
        return None if _DIGEST.search(image) else f"{image}: not a SHA-256 digest"
    if repository.rsplit("/", 1)[-1] not in PROJECT_IMAGES:
        return f"{image}: no digest"
    if not tag or container.get("imagePullPolicy") != "Never":
        return f"{image}: neither a digest nor a tag that is never pulled"
    return None


def security_problems(spec: Mapping[str, Any]) -> list[str]:
    """What of C104's security context a pod spec lacks, for each container."""
    problems: list[str] = []
    if spec.get("automountServiceAccountToken") is not False:
        problems.append("the service account's token is mounted")
    pod: Mapping[str, Any] = spec.get("securityContext") or {}
    for container in containers_of(spec):
        own: Mapping[str, Any] = container.get("securityContext") or {}
        context = {**pod, **own}
        capabilities: Mapping[str, Any] = own.get("capabilities") or {}
        seccomp: Mapping[str, Any] = context.get("seccompProfile") or {}
        held = {
            "runAsNonRoot": context.get("runAsNonRoot") is True,
            "runAsUser": context.get("runAsUser", 0) > 0,
            "runAsGroup": context.get("runAsGroup", 0) > 0,
            "allowPrivilegeEscalation": own.get("allowPrivilegeEscalation") is False,
            "capabilities": capabilities.get("drop") == ["ALL"]
            and not capabilities.get("add"),
            "readOnlyRootFilesystem": own.get("readOnlyRootFilesystem") is True,
            "seccompProfile": seccomp.get("type") == "RuntimeDefault",
        }
        problems += [
            f"container {container['name']}: {setting}"
            for setting, holds in held.items()
            if not holds
        ]
    return problems


def valkey_bytes(value: str) -> int:
    """A size as Valkey's configuration writes one, ``512mb``."""
    match = re.fullmatch(r"([0-9]+)([a-z]*)", value.lower())
    if not match:
        raise ValueError(f"{value!r} is not a size")
    return int(match[1]) * _VALKEY_UNITS[match[2]]


def quantity_bytes(value: str) -> int:
    """A Kubernetes quantity of memory or storage, ``52Gi``."""
    match = re.fullmatch(r"([0-9]+)([A-Za-z]*)", value)
    if not match:
        raise ValueError(f"{value!r} is not a quantity")
    return int(match[1]) * _QUANTITY_UNITS[match[2]]
