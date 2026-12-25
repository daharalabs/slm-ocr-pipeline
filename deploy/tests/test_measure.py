"""What ``just kind-measure`` reads out of ``valkey-benchmark``."""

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
