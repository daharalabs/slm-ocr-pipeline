"""The kind cluster as the tests reach it, only ever through its own kubeconfig
and context."""

import json
import time
from collections.abc import Callable, Sequence
from typing import Any

import yaml

from slm_kube import NAMESPACE, ROOT, cluster, kind_secrets

# The job store's image, which the test of the overlays keeps equal to compose's.
VALKEY_IMAGE = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))[
    "services"
]["valkey"]["image"]

kubectl = cluster.kubectl


def get(*arguments: str) -> Any:
    return json.loads(kubectl("get", *arguments, "--output", "json").stdout)


def wait_until[T](what: str, probe: Callable[[], T | None], timeout: float = 180) -> T:
    deadline = time.monotonic() + timeout
    while True:
        if (found := probe()) is not None:
            return found
        if time.monotonic() > deadline:
            raise TimeoutError(what)
        time.sleep(1)


def valkey_cli(user: str | None, lines: Sequence[str]) -> str:
    """``valkey-cli`` in the server's pod, as ``user`` or as no user."""
    command = ["exec", "--stdin", "--namespace", NAMESPACE, "valkey-0", "--"]
    if user is None:
        command += ["env", "--unset=VALKEYCLI_AUTH", "valkey-cli"]
    else:
        password = kind_secrets.password(user)
        command += [
            "env",
            f"VALKEYCLI_AUTH={password}",
            "valkey-cli",
            "--user",
            user,
        ]
    ran = kubectl(*command, stdin="\n".join(lines) + "\n", check=False)
    return ran.stdout + ran.stderr


def pod(name: str, image: str = VALKEY_IMAGE, **spec: object) -> dict[str, object]:
    """A pod that the namespace admits, running ``sleep``."""
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {
            "automountServiceAccountToken": False,
            "restartPolicy": "Never",
            "terminationGracePeriodSeconds": 1,
            "containers": [
                {
                    "name": "c",
                    "image": image,
                    "imagePullPolicy": "IfNotPresent",
                    "command": ["sleep", "3600"],
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 999,
                        "runAsGroup": 999,
                        "allowPrivilegeEscalation": False,
                        "capabilities": {"drop": ["ALL"]},
                        "readOnlyRootFilesystem": True,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                }
            ],
            **spec,
        },
    }


def apply(manifest: dict[str, object]) -> None:
    kubectl("apply", "--filename=-", stdin=json.dumps(manifest))


def delete_pod(name: str) -> None:
    kubectl(
        "delete",
        "pod",
        name,
        "--namespace",
        NAMESPACE,
        "--ignore-not-found",
        "--wait",
        "--timeout=120s",
    )


def read_pod(name: str) -> Any:
    return get("pod", name, "--namespace", NAMESPACE)
