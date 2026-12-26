"""What Prometheus scrapes, and what the kind platform runs to do it (C106 and
C107 of ``plans/milestone-09-kubernetes.md``). No cluster: CI's Python job runs
these. ``test_kind_monitoring.py`` checks the same on kind."""

from typing import Any

import pytest
import yaml

from slm_kube import PLATFORM, manifests
from slm_kube.manifests import Manifests

OVERLAYS = ("kind", "production")
# The port each program serves its metrics on, by the container port's name and
# number, which the network policies of task 9.7 admit Prometheus to.
SCRAPED = {
    "api": ("ServiceMonitor", "metrics", 8082),
    "worker": ("PodMonitor", "http", 8081),
    "engine": ("PodMonitor", "http", 8000),
}


@pytest.fixture(params=OVERLAYS)
def overlay(
    request: pytest.FixtureRequest, rendered: dict[str, Manifests]
) -> Manifests:
    return rendered[request.param]


def pod_labels(overlay: Manifests, name: str) -> dict[str, str]:
    template = overlay.one("Deployment", name)["spec"]["template"]
    return template["metadata"]["labels"]


def container_port(overlay: Manifests, name: str, port: str) -> int:
    [container] = overlay.one("Deployment", name)["spec"]["template"]["spec"][
        "containers"
    ]
    [found] = [p for p in container["ports"] if p["name"] == port]
    return found["containerPort"]


def selected(objects: list[Any], selector: dict[str, Any]) -> list[Any]:
    wanted = selector["matchLabels"].items()
    return [o for o in objects if wanted <= o["metadata"].get("labels", {}).items()]


def test_the_apis_metrics_are_scraped_from_every_pod_behind_their_service(
    overlay: Manifests,
) -> None:
    monitor = overlay.one("ServiceMonitor", "api")["spec"]
    services = [o for o in overlay.objects if o["kind"] == "Service"]
    # The metrics Service and no other: the API's own port serves no metrics.
    [service] = selected(services, monitor["selector"])
    assert service["metadata"]["name"] == "api-metrics"
    [endpoint] = monitor["endpoints"]
    [port] = service["spec"]["ports"]
    assert endpoint["port"] == port["name"]
    assert service["spec"]["selector"].items() <= pod_labels(overlay, "api").items()
    assert container_port(overlay, "api", port["targetPort"]) == 8082
    # The series' job label is the Service's name label.
    assert service["metadata"]["labels"][monitor["jobLabel"]] == "api"


@pytest.mark.parametrize("name", ["worker", "engine"])
def test_each_pod_is_scraped_on_its_port(overlay: Manifests, name: str) -> None:
    monitor = overlay.one("PodMonitor", name)["spec"]
    deployments = [o for o in overlay.objects if o["kind"] == "Deployment"]
    templates = [o["spec"]["template"] for o in deployments]
    [template] = selected(templates, monitor["selector"])
    assert template["metadata"]["labels"] == pod_labels(overlay, name)
    [endpoint] = monitor["podMetricsEndpoints"]
    _, port, number = SCRAPED[name]
    assert endpoint["port"] == port
    assert container_port(overlay, name, port) == number
    assert pod_labels(overlay, name)[monitor["jobLabel"]] == name


def test_no_monitor_sets_an_interval(overlay: Manifests) -> None:
    # The cluster's Prometheus sets how often, and no monitor overrides it.
    for object_ in overlay.objects:
        if object_["kind"] in ("ServiceMonitor", "PodMonitor"):
            spec = object_["spec"]
            for endpoint in spec.get("endpoints", spec.get("podMetricsEndpoints", [])):
                assert "interval" not in endpoint


# The kind platform, read from its files: rendering it needs its downloads.


def platform_object(kind: str, name: str) -> dict[str, Any]:
    found = [
        document
        for path in sorted((PLATFORM / "monitoring").glob("*.yaml"))
        for document in yaml.safe_load_all(path.read_text(encoding="utf-8"))
        if document
        and document["kind"] == kind
        and document["metadata"]["name"] == name
    ]
    [one] = found
    return one


def test_kedas_operator_is_scraped_and_its_metrics_keep_their_namespace() -> None:
    monitor = platform_object("ServiceMonitor", "keda-operator")["spec"]
    assert monitor["namespaceSelector"] == {"matchNames": ["keda"]}
    assert monitor["selector"] == {
        "matchLabels": {"app.kubernetes.io/name": "keda-operator"}
    }
    [endpoint] = monitor["endpoints"]
    assert endpoint["port"] == "metrics"
    # KEDA's series name the namespace of what they scale in the same label as a
    # target's own: with this, keda_scaler_*{namespace="slm-ocr"} is that.
    assert endpoint["honorLabels"] is True


def test_prometheus_takes_every_monitor_and_scrapes_every_5_s() -> None:
    spec = platform_object("Prometheus", "slm-ocr")["spec"]
    for selector in (
        "serviceMonitorSelector",
        "serviceMonitorNamespaceSelector",
        "podMonitorSelector",
        "podMonitorNamespaceSelector",
    ):
        assert spec[selector] == {}
    assert spec["scrapeInterval"] == "5s"


def test_grafana_is_pinned_restricted_and_has_no_account() -> None:
    deployment = platform_object("Deployment", "grafana")
    spec = deployment["spec"]["template"]["spec"]
    assert manifests.security_problems(spec) == []
    [container] = spec["containers"]
    assert manifests.image_problem(container) is None
    environment = {e["name"]: e["value"] for e in container["env"]}
    # Whoever reaches it reads, and there is no account with a default password.
    assert environment["GF_AUTH_ANONYMOUS_ENABLED"] == "true"
    assert environment["GF_AUTH_ANONYMOUS_ORG_ROLE"] == "Viewer"
    assert environment["GF_SECURITY_DISABLE_INITIAL_ADMIN_CREATION"] == "true"
    # And it asks nothing of anywhere else.
    for variable in (
        "GF_ANALYTICS_REPORTING_ENABLED",
        "GF_ANALYTICS_CHECK_FOR_UPDATES",
        "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES",
        "GF_NEWS_NEWS_FEED_ENABLED",
    ):
        assert environment[variable] == "false", variable
    assert environment["GF_PLUGINS_PREINSTALL_DISABLED"] == "true"


def test_grafana_is_in_the_kind_platform_only(
    rendered: dict[str, Manifests],
) -> None:
    for overlay in rendered.values():
        assert not overlay.find("Deployment", "grafana")
        images = [c["image"] for c in overlay.containers()]
        assert not [i for i in images if "grafana" in i]
