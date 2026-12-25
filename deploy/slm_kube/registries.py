"""The local registries of C109: one CNCF Distribution container for each
upstream the cluster pulls from, published on 127.0.0.1 only, holding every
third-party image of the manifests under its own digest. Each node's containerd
reads ``hosts.toml`` files naming them in place of the upstreams, and one of them
in place of every other registry, with nothing to fall back to."""

import json
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass

from slm_kube import pins

UPSTREAMS = ("docker.io", "ghcr.io", "quay.io")
# containerd's directory for every registry that has no directory of its own.
DEFAULT_HOSTS = "_default"
_MANIFEST_TYPES = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)
_ATTEMPTS = 4


@dataclass(frozen=True)
class Image:
    """A third-party image pinned by digest, ``repository:tag@digest``."""

    upstream: str
    repository: str
    tag: str
    digest: str

    @classmethod
    def parse(cls, reference: str) -> "Image":
        name, separator, digest = reference.partition("@")
        if not separator:
            raise ValueError(f"{reference} is not pinned by a digest")
        first, slash, rest = name.partition("/")
        if slash and ("." in first or ":" in first or first == "localhost"):
            upstream, path = first, rest
        else:
            upstream, path = "docker.io", name
        repository, colon, tag = path.rpartition(":")
        if not colon or "/" in tag:
            repository, tag = path, ""
        if upstream == "docker.io" and "/" not in repository:
            repository = f"library/{repository}"
        if upstream not in UPSTREAMS:
            raise ValueError(f"{reference}: the local registry has no {upstream}")
        return cls(upstream, repository, tag or "pinned", digest)

    @property
    def source(self) -> str:
        return f"{self.upstream}/{self.repository}@{self.digest}"


def container(upstream: str) -> str:
    return f"slm-ocr-registry-{upstream.replace('.', '-')}"


def docker(*arguments: str, stdin: str | None = None, check: bool = True) -> str:
    program = shutil.which("docker")
    if program is None:
        raise RuntimeError("docker is not installed")
    ran = subprocess.run(  # noqa: S603 - no shell
        [program, *arguments],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    if check and ran.returncode != 0:
        raise RuntimeError(f"docker {' '.join(arguments)} failed:\n{ran.stderr}")
    return ran.stdout.strip() if ran.returncode == 0 else ""


def _inspect(name: str) -> dict[str, object] | None:
    found = docker("container", "inspect", name, check=False)
    return json.loads(found)[0] if found else None


def start() -> None:
    """Every registry, running. Their images are kept in a volume each, so that a
    machine fetches each image once."""
    for upstream in UPSTREAMS:
        name = container(upstream)
        found = _inspect(name)
        if found is not None and found["Config"]["Image"] != pins.REGISTRY_IMAGE:  # type: ignore[index]
            # The pin moved: a new container on the same volume.
            docker("rm", "--force", name)
            found = None
        if found is None:
            docker(
                "run",
                "--detach",
                "--name",
                name,
                "--publish",
                "127.0.0.1::5000",
                "--volume",
                f"{name}:/var/lib/registry",
                pins.REGISTRY_IMAGE,
            )
        else:
            docker("start", name)
        _wait(upstream)


def address(upstream: str) -> str:
    """Where the host reaches the registry of ``upstream``."""
    published = docker("port", container(upstream), "5000/tcp")
    return f"localhost:{published.splitlines()[0].rpartition(':')[2]}"


def _wait(upstream: str) -> None:
    deadline = time.monotonic() + 60
    while True:
        try:
            with urllib.request.urlopen(f"http://{address(upstream)}/v2/", timeout=5):
                return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)


def holds(image: Image) -> bool:
    """Whether the registry of the image's upstream holds it by its digest."""
    request = urllib.request.Request(
        f"http://{address(image.upstream)}/v2/{image.repository}/manifests/"
        f"{image.digest}",
        method="HEAD",
        headers={"Accept": _MANIFEST_TYPES},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:  # noqa: S310
            return reply.headers.get("Docker-Content-Digest") == image.digest
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise


def fill(images: Iterable[Image]) -> None:
    """Copy each image that the registries do not hold, the whole multi-platform
    index, which keeps its digest."""
    for image in images:
        if holds(image):
            continue
        target = f"{address(image.upstream)}/{image.repository}:{image.tag}"
        print(f"copying {image.source} to the local registry", flush=True)
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                docker(
                    "buildx",
                    "imagetools",
                    "create",
                    "--tag",
                    target,
                    image.source,
                )
                break
            except RuntimeError:
                if attempt == _ATTEMPTS:
                    raise
                time.sleep(5 * attempt)
        if not holds(image):
            raise RuntimeError(f"the registry does not hold {image.source}")


def hosts_toml(upstream: str) -> str:
    """containerd's ``hosts.toml`` for ``upstream``: the local registry alone,
    with no upstream to fall back to."""
    url = f"http://{container(upstream)}:5000"
    return f'server = "{url}"\n\n[host."{url}"]\n  capabilities = ["pull", "resolve"]\n'


def mirror(registry: str) -> str:
    """The upstream whose local registry is asked in the place of ``registry``:
    its own, or Docker Hub's for a registry that is not mirrored, so that an image
    from there fails instead of being pulled from the internet."""
    return registry if registry in UPSTREAMS else UPSTREAMS[0]


def node_hosts() -> dict[str, str]:
    """Each directory of containerd's ``certs.d`` on a node, and its
    ``hosts.toml``."""
    return {
        directory: hosts_toml(mirror(directory))
        for directory in (*UPSTREAMS, DEFAULT_HOSTS)
    }


def connect(network: str) -> None:
    """Put every registry on the Docker ``network`` the cluster's nodes are on."""
    for upstream in UPSTREAMS:
        name = container(upstream)
        found = _inspect(name)
        if found is None:
            raise RuntimeError(f"{name} is not running")
        networks = found["NetworkSettings"]["Networks"]  # type: ignore[index]
        if network not in networks:  # type: ignore[operator]
            docker("network", "connect", network, name)


def remove() -> None:
    """The registries and what they hold."""
    for upstream in UPSTREAMS:
        name = container(upstream)
        docker("rm", "--force", "--volumes", name, check=False)
        docker("volume", "rm", name, check=False)
