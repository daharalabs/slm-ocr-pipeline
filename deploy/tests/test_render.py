"""The overlays of ``deploy/kubernetes/`` as ``kubectl kustomize`` renders them.
No cluster: CI's Python job runs these."""

import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest
import yaml

from slm_kube import manifests
from slm_kube.manifests import Manifests

OVERLAYS = ("kind", "production")
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(params=OVERLAYS)
def overlay(
    request: pytest.FixtureRequest, rendered: dict[str, Manifests]
) -> Manifests:
    return rendered[request.param]


def test_every_overlay_renders(overlay: Manifests) -> None:
    assert overlay.find("StatefulSet", "valkey")
    assert overlay.find("Service", "valkey")


def test_the_namespace_enforces_and_warns_at_restricted(overlay: Manifests) -> None:
    namespace = overlay.one("Namespace", "slm-ocr")
    labels = namespace["metadata"]["labels"]
    assert labels["pod-security.kubernetes.io/enforce"] == "restricted"
    assert labels["pod-security.kubernetes.io/warn"] == "restricted"
    assert {
        object_["metadata"].get("namespace")
        for object_ in overlay.objects
        if object_["kind"] != "Namespace"
    } == {"slm-ocr"}


def test_every_image_is_pinned(overlay: Manifests) -> None:
    assert overlay.containers()
    assert [p for c in overlay.containers() if (p := manifests.image_problem(c))] == []


def test_every_container_has_the_restricted_security_context(
    overlay: Manifests,
) -> None:
    assert overlay.pod_specs()
    assert [
        problem
        for spec in overlay.pod_specs()
        for problem in manifests.security_problems(spec)
    ] == []


def test_valkey_runs_as_its_images_user(overlay: Manifests) -> None:
    [container] = overlay.one("StatefulSet", "valkey")["spec"]["template"]["spec"][
        "containers"
    ]
    assert container["securityContext"]["runAsUser"] == 999


def test_valkeys_image_is_composes(overlay: Manifests) -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    [container] = overlay.one("StatefulSet", "valkey")["spec"]["template"]["spec"][
        "containers"
    ]
    assert container["image"] == compose["services"]["valkey"]["image"]


def test_the_job_stores_configuration(overlay: Manifests) -> None:
    settings = overlay.valkey_settings()
    assert settings["appendonly"] == "yes"
    assert settings["appendfsync"] == "always"
    assert settings["maxmemory-policy"] == "noeviction"
    assert settings["aclfile"] == "/etc/valkey-users/users.acl"
    # No snapshots beside the append-only file, which would fork and use the volume.
    assert settings["save"] == '""'


def test_memory_holds_c99s_arithmetic(overlay: Manifests) -> None:
    api = overlay.one("ConfigMap", "api-config")
    worker = overlay.one("ConfigMap", "worker-config")
    max_unfinished = int(api["data"]["API_MAX_UNFINISHED"])
    max_submissions = int(api["data"]["API_MAX_SUBMISSIONS"])
    # The API's default (docs/api.md), unless the overlay sets another.
    high_water = Fraction(api["data"].get("API_REDIS_HIGH_WATER", "0.8"))
    replicas = int(api["metadata"]["annotations"]["slm-ocr.dev/api-replicas"])
    max_result = int(worker["data"]["WORKER_MAX_RESULT_BYTES"])
    maxmemory = manifests.valkey_bytes(overlay.valkey_settings()["maxmemory"])

    needed = (max_unfinished + max_submissions * replicas) * max_result * Fraction(5, 4)
    assert needed <= (1 - high_water) * maxmemory
    # The API's Deployment, once an overlay has one (9.4), has these replicas.
    for deployment in overlay.find("Deployment", "api"):
        assert deployment["spec"]["replicas"] == replicas


@pytest.mark.parametrize(
    ("name", "maxmemory", "claim"),
    [("kind", 512 * 1024**2, 2 * 1024**3), ("production", 13 * 1024**3, 104 * 1024**3)],
)
def test_the_volume_has_room_for_a_rewrite(
    rendered: dict[str, Manifests], name: str, maxmemory: int, claim: int
) -> None:
    overlay = rendered[name]
    [template] = overlay.one("StatefulSet", "valkey")["spec"]["volumeClaimTemplates"]
    requested = manifests.quantity_bytes(
        template["spec"]["resources"]["requests"]["storage"]
    )
    assert manifests.valkey_bytes(overlay.valkey_settings()["maxmemory"]) == maxmemory
    assert requested == claim
    assert requested >= 4 * maxmemory
    [container] = overlay.one("StatefulSet", "valkey")["spec"]["template"]["spec"][
        "containers"
    ]
    limit = manifests.quantity_bytes(container["resources"]["limits"]["memory"])
    assert limit > maxmemory


def test_valkeys_probes_and_shutdown(overlay: Manifests) -> None:
    spec = overlay.one("StatefulSet", "valkey")["spec"]["template"]["spec"]
    [container] = spec["containers"]
    assert spec["terminationGracePeriodSeconds"] == 60
    assert container["livenessProbe"]["tcpSocket"]["port"] in (6379, "resp")
    assert container["readinessProbe"]["exec"]["command"] == [
        "valkey-cli",
        "-e",
        "--user",
        "probe",
        "PING",
    ]
    [auth] = [e for e in container["env"] if e["name"] == "VALKEYCLI_AUTH"]
    assert auth["valueFrom"]["secretKeyRef"]["key"] == "probe"


def test_the_production_overlay_holds_no_secret(
    rendered: dict[str, Manifests],
) -> None:
    assert not [o for o in rendered["production"].objects if o["kind"] == "Secret"]


def test_no_secret_file_is_tracked_by_git() -> None:
    secrets = "deploy/kubernetes/overlays/kind/secrets"
    git = shutil.which("git")
    assert git
    tracked = subprocess.run(  # noqa: S603 - no shell
        [git, "ls-files", "--", secrets],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert tracked == [f"{secrets}/.gitignore"]


def test_git_ignores_every_new_secret_file() -> None:
    ignore = (ROOT / "deploy/kubernetes/overlays/kind/secrets/.gitignore").read_text(
        encoding="utf-8"
    )
    assert re.search(r"^\*$", ignore, re.MULTILINE)


def _pod(**container: object) -> dict[str, object]:
    security = {
        "runAsNonRoot": True,
        "runAsUser": 999,
        "runAsGroup": 999,
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "readOnlyRootFilesystem": True,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    return {
        "automountServiceAccountToken": False,
        "containers": [{"name": "c", "securityContext": security, **container}],
    }


def test_the_security_check_passes_a_restricted_pod() -> None:
    assert manifests.security_problems(_pod()) == []


@pytest.mark.parametrize(
    "setting",
    [
        "runAsNonRoot",
        "runAsUser",
        "runAsGroup",
        "allowPrivilegeEscalation",
        "capabilities",
        "readOnlyRootFilesystem",
        "seccompProfile",
    ],
)
def test_the_security_check_fails_a_missing_setting(setting: str) -> None:
    pod = _pod()
    [container] = pod["containers"]  # type: ignore[misc]
    del container["securityContext"][setting]  # type: ignore[index]
    assert manifests.security_problems(pod)


def test_the_security_check_covers_init_containers_and_the_token() -> None:
    pod = _pod()
    pod["initContainers"] = [{"name": "init"}]
    assert manifests.security_problems(pod)
    pod = _pod()
    del pod["automountServiceAccountToken"]
    assert manifests.security_problems(pod)


DIGEST = "sha256:" + "a" * 64


@pytest.mark.parametrize(
    "container",
    [
        {"image": f"valkey/valkey:9.2.2@{DIGEST}"},
        {"image": "slm-ocr-worker:0123abc-dirty", "imagePullPolicy": "Never"},
    ],
)
def test_the_image_check_passes_pinned_images(container: dict[str, str]) -> None:
    assert manifests.image_problem({"name": "c", **container}) is None


@pytest.mark.parametrize(
    "container",
    [
        {"image": "valkey/valkey:9.2.2"},
        {"image": f"valkey/valkey:latest@{DIGEST}"},
        {"image": "slm-ocr-worker:latest", "imagePullPolicy": "Never"},
        {"image": "slm-ocr-worker", "imagePullPolicy": "Never"},
        {"image": "slm-ocr-worker:0123abc"},
    ],
)
def test_the_image_check_fails_unpinned_images(container: dict[str, str]) -> None:
    assert manifests.image_problem({"name": "c", **container})
