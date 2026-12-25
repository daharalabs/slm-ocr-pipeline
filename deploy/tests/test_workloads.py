"""The API, the worker and the engine as ``kubectl kustomize`` renders them
(C95, C96, C102, C103 and C104 of ``plans/milestone-09-kubernetes.md``). No
cluster: CI's Python job runs these."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from slm_kube import manifests
from slm_kube.manifests import Manifests

OVERLAYS = ("kind", "production")
ROOT = Path(__file__).resolve().parents[2]
# What a check of an image near the limit holds (C36), and what a submission
# holds beside its check: 803 MiB for 32 of them (docs/api.md).
CHECK_MEMORY = int(1.75 * 1024**3)
SUBMISSION_MEMORY = 803 * 1024**2 // 32
# The largest resident peak of a parse (docs/worker.md, "What a parse takes").
PARSE_MEMORY = 2050 * 1024**2


@pytest.fixture(params=OVERLAYS)
def overlay(
    request: pytest.FixtureRequest, rendered: dict[str, Manifests]
) -> Manifests:
    return rendered[request.param]


def pod_spec(overlay: Manifests, name: str) -> dict[str, Any]:
    return overlay.one("Deployment", name)["spec"]["template"]["spec"]


def container(overlay: Manifests, name: str) -> dict[str, Any]:
    [found] = pod_spec(overlay, name)["containers"]
    return found


def environment(overlay: Manifests, name: str) -> dict[str, str]:
    return overlay.environment(container(overlay, name))


@pytest.mark.parametrize(("name", "replicas"), [("kind", 1), ("production", 2)])
def test_the_api_has_the_overlays_fixed_replicas(
    rendered: dict[str, Manifests], name: str, replicas: int
) -> None:
    assert rendered[name].one("Deployment", "api")["spec"]["replicas"] == replicas


@pytest.mark.parametrize("name", ["worker", "engine"])
def test_the_autoscaled_deployments_have_no_replicas(
    overlay: Manifests, name: str
) -> None:
    # So that applying the manifests again leaves the replicas as they are (A4).
    assert "replicas" not in overlay.one("Deployment", name)["spec"]


@pytest.mark.parametrize(
    ("service", "deployment", "port", "target"),
    [
        ("api", "api", 8080, 8080),
        ("api-metrics", "api", 8082, 8082),
        ("engine", "engine", 8000, 8000),
    ],
)
def test_a_service_reaches_each_port(
    overlay: Manifests, service: str, deployment: str, port: int, target: int
) -> None:
    spec = overlay.one("Service", service)["spec"]
    labels = overlay.one("Deployment", deployment)["spec"]["template"]["metadata"][
        "labels"
    ]
    assert spec["selector"].items() <= labels.items()
    [served] = spec["ports"]
    assert served["port"] == port
    named = {
        p["name"]: p["containerPort"] for p in container(overlay, deployment)["ports"]
    }
    assert named[served["targetPort"]] == target


def test_no_service_routes_to_the_workers(overlay: Manifests) -> None:
    labels = overlay.one("Deployment", "worker")["spec"]["template"]["metadata"][
        "labels"
    ]
    assert not [
        service
        for service in overlay.objects
        if service["kind"] == "Service"
        and service["spec"]["selector"].items() <= labels.items()
    ]


def test_the_programs_listen_where_the_cluster_reaches_them(
    overlay: Manifests,
) -> None:
    api = environment(overlay, "api")
    assert api["API_LISTEN_ADDR"] == "0.0.0.0:8080"
    assert api["API_METRICS_ADDR"] == "0.0.0.0:8082"
    worker = environment(overlay, "worker")
    assert worker["WORKER_LISTEN_ADDR"] == "0.0.0.0:8081"
    assert worker["SLM_OCR_ENGINE_URL"] == "http://engine:8000"
    assert worker["SLM_OCR_MODEL"] == "test/recogniser"
    assert worker["SLM_OCR_PROFILE"] == "glm-ocr"


@pytest.mark.parametrize(
    ("name", "variable", "secret"),
    [
        ("api", "API_REDIS_URL", "api-redis"),
        ("worker", "WORKER_REDIS_URL", "worker-redis"),
    ],
)
def test_the_job_stores_url_comes_from_the_programs_secret(
    overlay: Manifests, name: str, variable: str, secret: str
) -> None:
    [found] = [e for e in container(overlay, name)["env"] if e["name"] == variable]
    reference = found["valueFrom"]["secretKeyRef"]
    assert reference["key"] == "url"
    # The generator's, on kind, adds a hash to the name.
    assert reference["name"].startswith(secret)


def test_the_kind_workers_refuse_a_long_pdf_and_hand_jobs_back_soon(
    rendered: dict[str, Manifests],
) -> None:
    kind = environment(rendered["kind"], "worker")
    assert kind["SLM_OCR_MAX_PAGES"] == "10"
    assert kind["WORKER_SHUTDOWN_TIMEOUT"] == "5"
    production = environment(rendered["production"], "worker")
    assert "SLM_OCR_MAX_PAGES" not in production
    assert production["WORKER_SHUTDOWN_TIMEOUT"] == "25"


def test_the_apis_probes_and_shutdown(overlay: Manifests) -> None:
    spec = pod_spec(overlay, "api")
    api = container(overlay, "api")
    assert api["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert api["readinessProbe"]["httpGet"]["path"] == "/readyz"
    startup = api["startupProbe"]
    assert startup["httpGet"]["path"] == "/healthz"
    # The check at startup is bounded by API_CHECK_TIMEOUT, 10 s by default.
    assert startup["periodSeconds"] * startup["failureThreshold"] >= 30
    assert api["lifecycle"]["preStop"] == {"sleep": {"seconds": 5}}
    assert environment(overlay, "api")["API_SHUTDOWN_TIMEOUT"] == "25"
    assert spec["terminationGracePeriodSeconds"] == 40


def test_the_workers_probes_and_shutdown(overlay: Manifests) -> None:
    spec = pod_spec(overlay, "worker")
    worker = container(overlay, "worker")
    assert worker["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert worker["readinessProbe"]["httpGet"]["path"] == "/readyz"
    startup = worker["startupProbe"]
    # C102 allows the check's 120 s. /healthz answers before the check, so it
    # is readiness, not this probe, that waits for it.
    assert startup["periodSeconds"] * startup["failureThreshold"] >= 120
    # The attempts, then 3 s for the hand-backs, all within the grace period.
    stopping = int(environment(overlay, "worker")["WORKER_SHUTDOWN_TIMEOUT"]) + 3
    assert spec["terminationGracePeriodSeconds"] == 40
    assert stopping < 40
    assert "lifecycle" not in worker


def test_the_engines_probes_and_shutdown(overlay: Manifests) -> None:
    spec = pod_spec(overlay, "engine")
    engine = container(overlay, "engine")
    assert engine["startupProbe"]["httpGet"]["path"] == "/health"
    assert engine["readinessProbe"]["httpGet"]["path"] == "/health"
    # Endpoints drop it first, then the simulator drains for up to 30 s and takes
    # up to 5 s to close its server (C101).
    assert engine["lifecycle"]["preStop"] == {"sleep": {"seconds": 5}}
    assert spec["terminationGracePeriodSeconds"] == 45


def test_a_rollout_of_the_engine_needs_no_spare_gpu(overlay: Manifests) -> None:
    strategy = overlay.one("Deployment", "engine")["spec"]["strategy"]
    assert strategy["rollingUpdate"] == {"maxSurge": 0, "maxUnavailable": 1}


def test_only_the_engine_runs_on_the_gpu_node_with_a_gpu(overlay: Manifests) -> None:
    engine = pod_spec(overlay, "engine")
    assert engine["nodeSelector"] == {"slm-ocr.dev/pool": "gpu"}
    assert engine["tolerations"] == [
        {"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"}
    ]
    resources = container(overlay, "engine")["resources"]
    assert resources["limits"]["nvidia.com/gpu"] == 1
    for name in ("api", "worker"):
        spec = pod_spec(overlay, name)
        assert spec["nodeSelector"] == {"slm-ocr.dev/pool": "cpu"}
        assert "tolerations" not in spec
        assert "nvidia.com/gpu" not in container(overlay, name)["resources"]["limits"]


@pytest.mark.parametrize(
    ("name", "uid"), [("api", 10001), ("worker", 10001), ("engine", 65532)]
)
def test_each_program_runs_as_its_images_user(
    overlay: Manifests, name: str, uid: int
) -> None:
    security = container(overlay, name)["securityContext"]
    assert (security["runAsUser"], security["runAsGroup"]) == (uid, uid)


@pytest.mark.parametrize("name", ["api", "worker", "engine"])
def test_no_cpu_is_limited(overlay: Manifests, name: str) -> None:
    resources = container(overlay, name)["resources"]
    assert "cpu" not in resources["limits"]
    assert "cpu" in resources["requests"]


def test_the_workers_memory_limit_holds_a_parse(overlay: Manifests) -> None:
    resources = container(overlay, "worker")["resources"]
    limit = manifests.quantity_bytes(resources["limits"]["memory"])
    assert limit == 3 * 1024**3
    assert limit > PARSE_MEMORY * environment_jobs(overlay)
    assert manifests.quantity_bytes(resources["requests"]["memory"]) <= limit


def environment_jobs(overlay: Manifests) -> int:
    # WORKER_MAX_JOBS, 1 unless an overlay sets another.
    return int(environment(overlay, "worker").get("WORKER_MAX_JOBS", "1"))


@pytest.mark.parametrize(("name", "checks"), [("kind", 2), ("production", 4)])
def test_the_apis_memory_limit_holds_its_checks_and_submissions(
    rendered: dict[str, Manifests], name: str, checks: int
) -> None:
    overlay = rendered[name]
    api = environment(overlay, "api")
    # Never left to the node's CPUs (C103).
    assert int(api["API_MAX_CHECKS"]) == checks
    limit = manifests.quantity_bytes(
        container(overlay, "api")["resources"]["limits"]["memory"]
    )
    held = checks * CHECK_MEMORY + int(api["API_MAX_SUBMISSIONS"]) * SUBMISSION_MEMORY
    assert limit > held


def engine_settings(overlay: Manifests) -> dict[str, str]:
    arguments = container(overlay, "engine")["args"]
    pairs = [argument.removeprefix("--").split("=", 1) for argument in arguments]
    settings = dict(pairs)
    assert len(settings) == len(arguments), "a setting is given twice"
    return settings


def simulator_config() -> dict[str, str]:
    text = (ROOT / "simulator" / "config.yaml").read_text(encoding="utf-8")
    return {name: str(value) for name, value in yaml.safe_load(text).items()}


def test_the_engines_settings_are_the_simulators(
    rendered: dict[str, Manifests],
) -> None:
    assert engine_settings(rendered["production"]) == simulator_config()


def test_the_kind_engine_is_slowed_and_otherwise_the_same(
    rendered: dict[str, Manifests],
) -> None:
    slowed = simulator_config() | {"time-to-first-token": "1500ms"}
    assert engine_settings(rendered["kind"]) == slowed


def test_the_engines_image_is_composes(overlay: Manifests) -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    image = compose["services"]["simulator"]["image"]
    assert container(overlay, "engine")["image"] == image


@pytest.mark.parametrize("name", ["api", "worker"])
def test_the_kind_overlay_never_pulls_the_projects_images(
    rendered: dict[str, Manifests], name: str
) -> None:
    found = container(rendered["kind"], name)
    repository, _, tag = found["image"].partition(":")
    assert repository == f"slm-ocr-{name}"
    assert tag not in ("", "latest")
    assert found["imagePullPolicy"] == "Never"


@pytest.mark.parametrize("name", ["api", "worker"])
def test_the_production_overlay_names_the_projects_images_by_digest(
    rendered: dict[str, Manifests], name: str
) -> None:
    image = container(rendered["production"], name)["image"]
    repository, _, digest = image.partition("@")
    # A placeholder for the operator to set: nothing is published (C93).
    assert repository.startswith("registry.example.invalid/")
    assert digest.startswith("sha256:")


@pytest.mark.parametrize("name", ["api", "worker", "engine"])
def test_no_program_is_given_the_services_variables(
    overlay: Manifests, name: str
) -> None:
    # Such as ENGINE_PORT, which shares the style of the programs' own settings.
    assert pod_spec(overlay, name)["enableServiceLinks"] is False


def test_each_overlay_sets_the_engines_memory_itself(overlay: Manifests) -> None:
    base = yaml.safe_load(
        (ROOT / "deploy/kubernetes/base/engine.yaml").read_text(encoding="utf-8")
    )
    [written] = base["spec"]["template"]["spec"]["containers"]
    # What the engine holds differs by cluster and by engine.
    assert "memory" not in written["resources"]["limits"]
    assert "memory" not in written["resources"]["requests"]
    resources = container(overlay, "engine")["resources"]
    limit = manifests.quantity_bytes(resources["limits"]["memory"])
    assert manifests.quantity_bytes(resources["requests"]["memory"]) <= limit


def test_the_simulators_garbage_is_collected_before_its_limit(
    overlay: Manifests,
) -> None:
    engine = container(overlay, "engine")
    limit = manifests.quantity_bytes(engine["resources"]["limits"]["memory"])
    # Go's soft limit on what its runtime manages, about 80% of the container's.
    soft = environment(overlay, "engine")["GOMEMLIMIT"]
    assert soft.endswith("MiB")
    assert 0.75 <= int(soft.removesuffix("MiB")) * 1024**2 / limit <= 0.85
