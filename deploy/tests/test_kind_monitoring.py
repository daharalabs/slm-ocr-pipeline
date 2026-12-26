"""Scraping and dashboards on kind (task 9.6 of
``plans/milestone-09-kubernetes.md``). Run with ``just kind-test``, after
``just kind-up``, ``just kind-secrets`` and ``just kind-deploy``.

Every test ends by checking that the job store refused no program's user (C98).
"""

import json
import math
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from kind_jobs import api_client, drained, finished_job, four_pages, submit
from kind_support import (
    IN,
    Prometheus,
    assert_no_program_was_refused,
    kubectl,
    pods,
    port_forward,
    prometheus,
    reset_refusals,
    scale,
    wait_until,
)
from slm_kube import DASHBOARDS, dashboards, scaling

pytestmark = pytest.mark.kubernetes

NAMES = ("jobs", "pipeline", "api", "engine")
# The data source that Grafana is given (platform/kind/monitoring/grafana.yaml).
DATA_SOURCE = {"type": "prometheus", "uid": "prometheus"}


@pytest.fixture(autouse=True)
def refused_nothing() -> Iterator[None]:
    """No job is left over from the test before, and the job store refuses no
    program during this one."""
    wait_until("the job stream to be empty", drained, 600)
    reset_refusals()
    yield
    assert_no_program_was_refused()


@pytest.fixture(scope="module")
def metrics() -> Iterator[Prometheus]:
    with prometheus() as server:
        yield server


def dashboard(name: str) -> dict[str, Any]:
    return json.loads((DASHBOARDS / f"{name}.json").read_text(encoding="utf-8"))


def test_prometheus_scrapes_every_pod_of_the_stack_and_kedas_operator(
    metrics: Prometheus,
) -> None:
    programs = ("api", "worker", "engine")
    # Two workers and two engines, so that every pod of a Deployment is asked.
    with scaling.paused():
        scale("deployment/engine", 2)
        scale("deployment/worker", 2)
        expected = {
            (app, found["metadata"]["name"]) for app in programs for found in pods(app)
        }
        assert sorted(app for app, _ in expected) == [
            "api",
            "engine",
            "engine",
            "worker",
            "worker",
        ]

        def all_up() -> bool | None:
            up = {
                (s["metric"]["job"], s["metric"]["pod"]): s["value"][1]
                for s in metrics.query('up{namespace="slm-ocr"}')
            }
            if set(up) != expected or set(up.values()) != {"1"}:
                print(f"up: {up}")
                return None
            return True

        wait_until("every pod of the stack to be a target that is up", all_up, 90, 5)

    [operator] = metrics.query('up{job="keda-operator"}')
    assert operator["metric"]["namespace"] == "keda"
    assert operator["value"][1] == "1"
    # And KEDA's own series name the stack's namespace, not KEDA's. A pause
    # deletes them, so they come back with the next poll after it.
    wait_until(
        "KEDA's series of the stack",
        lambda: metrics.query('keda_scaler_active{namespace="slm-ocr"}') or None,
        60,
    )


@dataclass(frozen=True)
class Load:
    """When jobs ran on a cluster that started from idle: from ``start`` to
    ``end``, in seconds since the epoch."""

    start: float
    end: float


@pytest.fixture(scope="module")
def load() -> Load:
    """Four jobs, which take the workers to two and the engines to two, scaled
    by KEDA as in use; the dashboards' queries are asked over it."""
    wait_until("the job stream to be empty", drained, 600)
    start = time.time()
    with api_client() as client:
        jobs = [submit(client, four_pages()) for _ in range(4)]
        ended = [finished_job(client, job_id, 400) for job_id in jobs]
    assert [job["status"] for job in ended] == ["succeeded"] * len(jobs), ended
    # A scrape or two more, so that the last counts are in.
    time.sleep(12)
    return Load(start, time.time())


@pytest.mark.parametrize("name", NAMES)
def test_every_query_of_the_dashboard_returns_series_over_a_load(
    metrics: Prometheus, load: Load, name: str
) -> None:
    shown = dashboard(name)
    empty: list[str] = []
    for query in dashboards.queries(shown):
        expr = dashboards.interpolate(query.expr, shown, rate_interval="1m")
        # `or vector(0)` answers for a series that is not there: ask without it.
        expr = expr.removesuffix(" or vector(0)")
        series = metrics.query_range(expr, load.start, load.end)
        finite = [
            float(value)
            for one in series
            for _, value in one["values"]
            if math.isfinite(float(value))
        ]
        print(f"{query.panel}: {len(series)} series, {len(finite)} points: {expr}")
        if not finite:
            empty.append(f"{query.panel}: {expr}")
    assert not empty


@pytest.fixture(scope="module")
def grafana() -> Iterator[httpx.Client]:
    with (
        port_forward("service/grafana", 3000, "monitoring") as url,
        httpx.Client(base_url=url, timeout=60) as client,
    ):
        yield client


@pytest.mark.parametrize("name", NAMES)
def test_grafana_loads_the_dashboard_and_answers_its_queries(
    grafana: httpx.Client, load: Load, name: str
) -> None:
    committed = dashboard(name)

    # The ConfigMap is read a while after Grafana starts.
    def loaded() -> Any:
        response = grafana.get(f"/api/dashboards/uid/{committed['uid']}")
        return response.json() if response.status_code == 200 else None

    shown = wait_until(f"Grafana to load {name}", loaded, 120)
    assert shown["meta"]["provisioned"]
    assert shown["dashboard"]["title"] == committed["title"]
    assert len(shown["dashboard"]["panels"]) == len(committed["panels"])

    # Each panel's queries through Grafana's data source, as its panel asks,
    # with $__rate_interval left to Grafana.
    for panel in committed["panels"]:
        queries = [
            {
                "refId": target["refId"],
                "datasource": DATA_SOURCE,
                "expr": dashboards.interpolate(
                    target["expr"], committed, rate_interval="$__rate_interval"
                ),
                "range": True,
                "intervalMs": 5000,
                "maxDataPoints": 500,
            }
            for target in panel["targets"]
        ]
        response = grafana.post(
            "/api/ds/query",
            json={
                "queries": queries,
                "from": str(int(load.start * 1000)),
                "to": str(int(load.end * 1000)),
            },
        )
        assert response.status_code == 200, (panel["title"], response.text)
        results = response.json()["results"]
        for target in panel["targets"]:
            result = results[target["refId"]]
            assert not result.get("error"), (panel["title"], result["error"])
            assert result["frames"], (panel["title"], target["expr"])


def test_grafana_provisions_without_an_error(grafana: httpx.Client) -> None:
    assert grafana.get("/api/health").json()["database"] == "ok"
    logs = kubectl("logs", "deployment/grafana", "--namespace=monitoring").stdout
    errors = [
        line
        for line in logs.splitlines()
        if "level=error" in line and "provisioning" in line
    ]
    assert errors == []
    # The stack's namespace holds no part of it.
    found = kubectl("get", "pods", IN, "--output=name").stdout
    assert "grafana" not in found
