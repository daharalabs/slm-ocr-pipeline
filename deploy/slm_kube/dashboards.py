"""The Grafana dashboards of ``deploy/dashboards/`` (C107), written from here by
``just dashboards``: jobs and scaling, the pipeline, the API and the engine.

Each chooses its Prometheus by a variable, so that no file names a data source,
and its namespace by another, ``slm-ocr`` unless chosen otherwise. A test on kind
runs every query over a load of jobs, so that no panel can name a metric that
nothing exports."""

import json
from dataclasses import dataclass
from typing import Any

from slm_kube import DASHBOARDS, NAMESPACE

# Every panel's and query's data source: the variable, never a UID of one.
DATA_SOURCE = {"type": "prometheus", "uid": "${datasource}"}
_IN = 'namespace="$namespace"'
_RATE = "[$__rate_interval]"


@dataclass(frozen=True)
class Panel:
    title: str
    description: str
    queries: tuple[tuple[str, str], ...]
    """Each query and its legend."""
    unit: str = "short"


@dataclass(frozen=True)
class Query:
    panel: str
    expr: str


def _of(metric: str, selector: str = "") -> str:
    """``metric`` of the chosen namespace, with ``selector``'s labels too."""
    labels = f"{_IN},{selector}" if selector else _IN
    return f"{metric}{{{labels}}}"


def _rate(metric: str, by: str = "") -> str:
    grouped = f"sum by ({by}) " if by else "sum"
    return f"{grouped}(rate({_of(metric)}{_RATE}))"


def _p95(metric: str, by: str) -> str:
    buckets = _rate(f"{metric}_bucket", f"{by}, le" if by else "le")
    return f"histogram_quantile(0.95, {buckets})"


def _up(job: str) -> str:
    selector = f'job="{job}"'
    # No pod is no series, which a panel is to show as none.
    return f"sum({_of('up', selector)}) or vector(0)"


def _latest(metric: str) -> str:
    """The API's gauges of the job store: every replica reads the same one."""
    return f"max({_of(metric)})"


_MAX_MEMORY = "slm_ocr_api_job_store_max_memory_bytes"


JOBS = (
    "slm-ocr-jobs",
    "slm-ocr / Jobs and scaling",
    (
        Panel(
            "Jobs in the job stream",
            "Unfinished jobs: those waiting and those a worker holds (the API reads "
            "them from the job store).",
            (
                (_latest("slm_ocr_api_jobs_unfinished"), "unfinished"),
                (_latest("slm_ocr_api_jobs_waiting"), "waiting"),
                (_latest("slm_ocr_api_jobs_pending"), "pending"),
            ),
        ),
        Panel(
            "Dead-lettered jobs",
            "Jobs given up on, in the dead-letter stream.",
            ((_latest("slm_ocr_api_dead_letter_entries"), "dead-lettered"),),
        ),
        Panel(
            "Pods that Prometheus reaches",
            "The replicas of each program that answer a scrape.",
            (
                (_up("worker"), "workers"),
                (_up("engine"), "engines"),
                (_up("api"), "API"),
            ),
        ),
        Panel(
            "What KEDA's triggers read",
            "For the engine, composite-metric is the formula's value: the engines "
            "wanted.",
            ((_of("keda_scaler_metrics_value"), "{{scaledObject}} {{metric}}"),),
        ),
        Panel(
            "Active triggers",
            "1 while a trigger asks for at least one replica.",
            ((_of("keda_scaler_active"), "{{scaledObject}} {{metric}}"),),
        ),
        Panel(
            "Errors of KEDA's ScaledObjects",
            "Polls and reads that failed, per second.",
            (
                (
                    _rate("keda_scaled_object_errors_total", "scaledObject"),
                    "{{scaledObject}}",
                ),
            ),
        ),
    ),
)

PIPELINE = (
    "slm-ocr-pipeline",
    "slm-ocr / Pipeline",
    (
        Panel(
            "Attempts ended",
            "Entries the workers let go of, by how, per second.",
            (
                (
                    _rate("slm_ocr_worker_attempts_ended_total", "ending"),
                    "{{ending}}",
                ),
            ),
        ),
        Panel(
            "Seconds per parse in each stage",
            "A stage is summed over pages and requests, which run side by side.",
            (
                (
                    _rate("slm_ocr_worker_stage_seconds_sum", "stage")
                    + " / "
                    + _rate("slm_ocr_worker_stage_seconds_count", "stage"),
                    "{{stage}}",
                ),
            ),
            unit="s",
        ),
        Panel(
            "Pages parsed",
            "Pages per second.",
            ((_rate("slm_ocr_worker_pages_total"), "pages"),),
        ),
        Panel(
            "Recognition requests",
            "Requests to the engine, and those sent again, per second.",
            (
                (_rate("slm_ocr_worker_recognition_requests_total"), "requests"),
                (_rate("slm_ocr_worker_recognition_retries_total"), "sent again"),
            ),
            unit="reqps",
        ),
        Panel(
            "Entries taken back or lost",
            "Entries taken back from a worker that stopped touching them, and "
            "heartbeats that found the entry gone.",
            (
                (_rate("slm_ocr_worker_entries_taken_back_total"), "taken back"),
                (_rate("slm_ocr_worker_heartbeats_entry_gone_total"), "gone"),
            ),
        ),
        Panel(
            "Workers",
            "Attempts in hand, and whether every worker's engine is ready.",
            (
                (f"sum({_of('slm_ocr_worker_attempts_running')})", "attempts"),
                (f"min({_of('slm_ocr_worker_engine_ready')})", "engine ready"),
            ),
        ),
    ),
)

API = (
    "slm-ocr-api",
    "slm-ocr / API",
    (
        Panel(
            "Requests",
            "By operation and status, per second.",
            (
                (
                    _rate("slm_ocr_api_request_seconds_count", "operation, status"),
                    "{{operation}} {{status}}",
                ),
            ),
            unit="reqps",
        ),
        Panel(
            "Request duration, 95th percentile",
            "From a request's head arriving to its answer.",
            ((_p95("slm_ocr_api_request_seconds", "operation"), "{{operation}}"),),
            unit="s",
        ),
        Panel(
            "Submissions refused",
            "By reason, per second.",
            (
                (
                    _rate("slm_ocr_api_submissions_refused_total", "reason"),
                    "{{reason}}",
                ),
            ),
        ),
        Panel(
            "Document check duration, 95th percentile",
            "From a check starting its checker to its verdict.",
            ((_p95("slm_ocr_api_check_seconds", ""), "check"),),
            unit="s",
        ),
        Panel(
            "In progress",
            "Submissions holding a turn and checkers running.",
            (
                (
                    f"sum({_of('slm_ocr_api_submissions_in_progress')})",
                    "submissions",
                ),
                (f"sum({_of('slm_ocr_api_checks_in_progress')})", "checks"),
            ),
        ),
        Panel(
            "Job store memory",
            "New documents are refused above the high-water mark, "
            "API_REDIS_HIGH_WATER of maxmemory.",
            (
                (_latest("slm_ocr_api_job_store_used_memory_bytes"), "used"),
                (_latest(_MAX_MEMORY), "maxmemory"),
                (f"$high_water * {_latest(_MAX_MEMORY)}", "high water"),
            ),
            unit="bytes",
        ),
        Panel(
            "Job store errors",
            "Errors met answering requests, by kind, per second, and whether the "
            "last scrape could read the store.",
            (
                (
                    _rate("slm_ocr_api_job_store_errors_total", "kind"),
                    "{{kind}}",
                ),
                (f"min({_of('slm_ocr_api_job_store_up')})", "up"),
            ),
        ),
    ),
)

ENGINE = (
    "slm-ocr-engine",
    "slm-ocr / Engine",
    (
        Panel(
            "Requests waiting",
            "At each engine, for a place; the scaler's `queue` trigger reads their "
            "sum.",
            ((f"sum by (pod) ({_of('vllm:num_requests_waiting')})", "{{pod}}"),),
        ),
        Panel(
            "Requests running",
            "At each engine. The simulator's gauge can drift after many requests "
            "at once (docs/simulator.md).",
            ((f"sum by (pod) ({_of('vllm:num_requests_running')})", "{{pod}}"),),
        ),
        Panel(
            "Engines",
            "The engine pods that answer a scrape.",
            ((_up("engine"), "engines"),),
        ),
        Panel(
            "What KEDA reads for the engine",
            "composite-metric is the formula's value: the engines wanted.",
            (
                (
                    _of("keda_scaler_metrics_value", 'scaledObject="engine"'),
                    "{{metric}}",
                ),
            ),
        ),
    ),
)

_DASHBOARDS = {"jobs": JOBS, "pipeline": PIPELINE, "api": API, "engine": ENGINE}


def _variables() -> list[dict[str, Any]]:
    return [
        {
            "name": "datasource",
            "label": "Data source",
            "type": "datasource",
            "query": "prometheus",
            "current": {},
        },
        {
            "name": "namespace",
            "label": "Namespace",
            "type": "query",
            "datasource": DATA_SOURCE,
            "definition": "label_values(up, namespace)",
            "query": "label_values(up, namespace)",
            "current": {"text": NAMESPACE, "value": NAMESPACE},
            "refresh": 2,
        },
    ]


def _high_water() -> dict[str, Any]:
    return {
        "name": "high_water",
        "label": "High-water mark",
        "description": "The API's API_REDIS_HIGH_WATER.",
        "type": "textbox",
        "query": "0.8",
        "current": {"text": "0.8", "value": "0.8"},
    }


def _panel(number: int, panel: Panel) -> dict[str, Any]:
    targets = [
        {
            "datasource": DATA_SOURCE,
            "expr": expr,
            "legendFormat": legend,
            "refId": chr(ord("A") + at),
        }
        for at, (expr, legend) in enumerate(panel.queries)
    ]
    # Two to a row.
    row, column = divmod(number, 2)
    return {
        "id": number + 1,
        "type": "timeseries",
        "title": panel.title,
        "description": panel.description,
        "datasource": DATA_SOURCE,
        "gridPos": {"h": 8, "w": 12, "x": 12 * column, "y": 8 * row},
        "fieldConfig": {"defaults": {"unit": panel.unit}, "overrides": []},
        "targets": targets,
    }


def _dashboard(uid: str, title: str, panels: tuple[Panel, ...]) -> dict[str, Any]:
    variables = _variables()
    if any("$high_water" in expr for p in panels for expr, _ in p.queries):
        variables.append(_high_water())
    return {
        "uid": uid,
        "title": title,
        "tags": ["slm-ocr"],
        "schemaVersion": 41,
        "editable": False,
        "refresh": "10s",
        "time": {"from": "now-1h", "to": "now"},
        "templating": {"list": variables},
        "panels": [_panel(number, panel) for number, panel in enumerate(panels)],
    }


def rendered() -> dict[str, str]:
    """Each dashboard's file name and text."""
    return {
        f"{name}.json": json.dumps(_dashboard(*spec), indent=2) + "\n"
        for name, spec in _DASHBOARDS.items()
    }


def write() -> None:
    DASHBOARDS.mkdir(exist_ok=True)
    for name, text in rendered().items():
        (DASHBOARDS / name).write_text(text, encoding="utf-8")
        print(f"wrote {DASHBOARDS / name}")


def queries(dashboard: dict[str, Any]) -> list[Query]:
    """Every query of every panel of ``dashboard``."""
    return [
        Query(panel["title"], target["expr"])
        for panel in dashboard["panels"]
        for target in panel["targets"]
    ]


def interpolate(expr: str, dashboard: dict[str, Any], *, rate_interval: str) -> str:
    """``expr`` as Grafana would send it: with each variable's current value."""
    values = {
        variable["name"]: variable["current"]["value"]
        for variable in dashboard["templating"]["list"]
        if "value" in variable["current"]
    }
    values["__rate_interval"] = rate_interval
    # The longest name first, so that none is replaced inside another.
    for name in sorted(values, key=len, reverse=True):
        expr = expr.replace(f"${name}", values[name])
    return expr
