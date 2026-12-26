"""The structure of the Grafana dashboards in ``deploy/dashboards/`` (C107 of
``plans/milestone-09-kubernetes.md``). No cluster: CI's Python job runs these.
``test_kind_monitoring.py`` runs every query on kind."""

import json
from pathlib import Path
from typing import Any, cast

import pytest

from slm_kube import DASHBOARDS, dashboards

FILES = sorted(DASHBOARDS.glob("*.json"))
# The variable that chooses the data source, as each panel and query names it.
DATA_SOURCE = {"type": "prometheus", "uid": "${datasource}"}


def read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_four_dashboards_of_c107_are_there() -> None:
    assert [path.stem for path in FILES] == ["api", "engine", "jobs", "pipeline"]
    assert len({read(path)["uid"] for path in FILES}) == len(FILES)
    assert len({read(path)["title"] for path in FILES}) == len(FILES)


def test_the_committed_files_are_what_the_generator_writes() -> None:
    # `just dashboards` writes them again after a change to their source.
    assert {path.name for path in FILES} == set(dashboards.rendered())
    for name, text in dashboards.rendered().items():
        assert (DASHBOARDS / name).read_text(encoding="utf-8") == text, name


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_it_has_a_uid_a_title_and_a_data_source_variable(path: Path) -> None:
    dashboard = read(path)
    assert dashboard["uid"].startswith("slm-ocr-")
    assert dashboard["title"]
    variables = {v["name"]: v for v in dashboard["templating"]["list"]}
    assert variables["datasource"]["type"] == "datasource"
    assert variables["datasource"]["query"] == "prometheus"
    assert variables["namespace"]["current"]["value"] == "slm-ocr"


def data_sources(value: Any) -> list[Any]:
    """Every ``datasource`` anywhere in ``value``."""
    found: list[Any] = []
    if isinstance(value, dict):
        for key, one in cast("dict[str, Any]", value).items():
            found += [one] if key == "datasource" else data_sources(one)
    elif isinstance(value, list):
        for one in cast("list[Any]", value):
            found += data_sources(one)
    return found


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_no_data_source_is_fixed(path: Path) -> None:
    dashboard = read(path)
    found = data_sources(dashboard)
    assert found
    assert [d for d in found if d != DATA_SOURCE] == []
    for panel in dashboard["panels"]:
        assert panel["datasource"] == DATA_SOURCE, panel["title"]


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_every_query_is_of_the_chosen_namespace(path: Path) -> None:
    queries = dashboards.queries(read(path))
    assert queries
    for query in queries:
        assert 'namespace="$namespace"' in query.expr, query


def test_a_querys_variables_are_given_their_current_values() -> None:
    dashboard = read(DASHBOARDS / "api.json")
    for query in dashboards.queries(dashboard):
        expr = dashboards.interpolate(query.expr, dashboard, rate_interval="1m")
        assert "$" not in expr, expr
    assert dashboards.interpolate(
        'x{namespace="$namespace"}[$__rate_interval] * $high_water',
        dashboard,
        rate_interval="1m",
    ) == ('x{namespace="slm-ocr"}[1m] * 0.8')
