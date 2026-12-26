"""What ``just kind-measure`` reads out of ``valkey-benchmark``."""

import subprocess

import pytest

from slm_kube import cluster, measure, scaling
from slm_kube.measure import Latency

# As valkey-benchmark 9.2.2 ends a run.
SUMMARY = """Summary:
  throughput summary: 1420.45 requests per second
  latency summary (msec):
          avg       min       p50       p95       p99     p99.9       max
        0.701     0.160     0.471     1.383     1.599     2.815     2.915
"""


def test_the_latency_summary_is_read_by_its_column_names() -> None:
    assert Latency.parse(SUMMARY) == Latency(p50=0.471, p95=1.383, p99=1.599, max=2.915)


def _requests(arguments: tuple[str, ...]) -> int:
    return int(arguments[arguments.index("-n") + 1])


def _fake_server(
    monkeypatch: pytest.MonkeyPatch, entries: int
) -> list[tuple[str, ...]]:
    """``valkey-benchmark``'s calls, and a job stream that ends ``entries`` long."""
    asked: list[tuple[str, ...]] = []

    def benchmark(*arguments: str) -> str:
        asked.append(arguments)
        return SUMMARY

    def cli(user: str, *command: str) -> str:
        assert (user, *command) == ("inspect", "XLEN", "slm-ocr:jobs")
        return f"{entries}\n"

    monkeypatch.setattr(measure, "_benchmark", benchmark)
    monkeypatch.setattr(measure, "_cli", cli)
    return asked


def test_a_round_asks_for_every_command_of_each_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``valkey-benchmark -n`` counts commands, so a submission's transaction,
    five of them, takes five requests."""
    asked = _fake_server(monkeypatch, 500)
    measure.submission(1024)
    document, record = asked
    assert _requests(document) == 500
    transaction = record[record.index("MULTI") :]
    assert transaction.count(";") + 1 == 5
    assert _requests(record) == 500 * 5


def test_a_round_that_queued_fewer_jobs_than_the_table_states_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_server(monkeypatch, 100)
    with pytest.raises(RuntimeError, match="100 jobs, not 500"):
        measure.submission(1024)


def _fake_cluster(
    monkeypatch: pytest.MonkeyPatch, *, fails: str | None = None
) -> list[tuple[str, ...]]:
    """``kubectl``'s calls, where one that has the argument ``fails`` fails."""
    asked: list[tuple[str, ...]] = []

    def kubectl(*arguments: str, **_: object) -> subprocess.CompletedProcess[str]:
        asked.append(arguments)
        if fails in arguments:
            raise RuntimeError("timed out waiting for the condition")
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(cluster, "kubectl", kubectl)
    return asked


def _annotations(asked: list[tuple[str, ...]]) -> list[tuple[str, str]]:
    """The object and the annotation of each ``kubectl annotate``."""
    return [(call[1], call[-1]) for call in asked if call[0] == "annotate"]


PAUSED_AT_NONE = [
    ("scaledobject/worker", "autoscaling.keda.sh/paused-replicas=0"),
    ("scaledobject/engine", "autoscaling.keda.sh/paused-replicas=0"),
]
RESUMED = [
    ("scaledobject/worker", "autoscaling.keda.sh/paused-replicas-"),
    ("scaledobject/engine", "autoscaling.keda.sh/paused-replicas-"),
]


def test_the_scaling_is_paused_at_none_while_it_measures_and_resumed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker would take the measurement's entries, which it counts and keeps,
    and they would have KEDA start the workers again."""
    asked = _fake_cluster(monkeypatch)
    with measure.workers_stopped():
        assert _annotations(asked) == PAUSED_AT_NONE
        # Gone, not only told to go.
        [gone] = [call for call in asked if call[:2] == ("wait", "pod")]
        assert "--for=delete" in gone
        assert "app.kubernetes.io/name in (worker, engine)" in gone
    assert _annotations(asked) == PAUSED_AT_NONE + RESUMED


def test_the_scaling_is_resumed_when_the_workers_are_not_gone_in_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _fake_cluster(monkeypatch, fails="pod")
    with pytest.raises(RuntimeError, match="timed out"), measure.workers_stopped():
        pass
    assert _annotations(asked) == PAUSED_AT_NONE + RESUMED


def test_a_pause_waits_for_keda_to_remove_the_autoscaler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Until it has, the autoscaler would still set the replicas, so a test that
    scales by hand could be undone."""
    asked = _fake_cluster(monkeypatch)
    with scaling.paused():
        waits = [call for call in asked if call[0] == "wait"]
        assert any(
            {"hpa/keda-hpa-worker", "hpa/keda-hpa-engine", "--for=delete"} <= set(c)
            for c in waits
        )
    assert _annotations(asked) == [
        ("scaledobject/worker", "autoscaling.keda.sh/paused=true"),
        ("scaledobject/engine", "autoscaling.keda.sh/paused=true"),
        ("scaledobject/worker", "autoscaling.keda.sh/paused-"),
        ("scaledobject/engine", "autoscaling.keda.sh/paused-"),
    ]
