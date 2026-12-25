"""What ``just kind-measure`` reads out of ``valkey-benchmark``."""

import subprocess

import pytest

from slm_kube import cluster, measure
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


def test_the_workers_are_stopped_while_it_measures_and_put_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker would take the measurement's entries, which it counts and
    keeps."""
    asked: list[tuple[str, ...]] = []

    def kubectl(*arguments: str, **_: object) -> subprocess.CompletedProcess[str]:
        asked.append(arguments)
        out = "2" if arguments[0] == "get" else ""
        return subprocess.CompletedProcess(arguments, 0, out, "")

    monkeypatch.setattr(cluster, "kubectl", kubectl)

    def replicas() -> list[str]:
        return [a for call in asked for a in call if a.startswith("--replicas=")]

    with measure.workers_stopped():
        assert replicas() == ["--replicas=0"]
        # Gone, not only told to go.
        assert any(call[0] == "wait" and "--for=delete" in call for call in asked)

    assert replicas() == ["--replicas=0", "--replicas=2"]


def test_the_workers_are_put_back_when_they_are_not_gone_in_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, ...]] = []

    def kubectl(*arguments: str, **_: object) -> subprocess.CompletedProcess[str]:
        asked.append(arguments)
        if arguments[0] == "wait":
            raise RuntimeError("timed out waiting for the condition")
        out = "2" if arguments[0] == "get" else ""
        return subprocess.CompletedProcess(arguments, 0, out, "")

    monkeypatch.setattr(cluster, "kubectl", kubectl)
    with pytest.raises(RuntimeError, match="timed out"), measure.workers_stopped():
        pass
    assert asked[-1][-1] == "--replicas=2"
