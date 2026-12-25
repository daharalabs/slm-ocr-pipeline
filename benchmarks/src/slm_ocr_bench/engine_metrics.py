"""What the engine says of its requests, read from its ``/metrics`` once a
second while a throughput run sends pages (C122): vLLM's
``vllm:num_requests_running`` and ``vllm:num_requests_waiting``.

It is read from a thread of its own, so that it goes on while the event loop or
a subprocess does the work. A redirect is not followed, so that the engine's
headers, the proxy's token among them, go nowhere else.
"""

import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Self

import httpx

from slm_ocr_bench.measures import Sample

_RUNNING = "vllm:num_requests_running"
_WAITING = "vllm:num_requests_waiting"
# A sample that cannot be read is tried this often before it counts as missed,
# this far apart, so that a blip of the network's misses none.
_ATTEMPTS = 3
_RETRY_SECONDS = 0.2


class MetricsError(Exception):
    """The engine's metrics could not be read. The message does not say where
    the engine is."""


def _gauge(text: str, name: str) -> float:
    """The gauge ``name``, summed over its series: one for each engine core."""
    values = [
        float(found)
        for found in re.findall(
            rf"^{re.escape(name)}(?:\{{[^}}]*\}})? (\S+)", text, re.MULTILINE
        )
    ]
    if not values:
        raise MetricsError(f"the engine's metrics have no {name}")
    # A count is never below zero, though the simulator can lose an update and
    # say so (docs/simulator.md).
    return max(0.0, sum(values))


class EngineMetrics:
    """The metrics of one engine."""

    def __init__(self, base_url: str, headers: Mapping[str, str]) -> None:
        self._url = f"{base_url.rstrip('/')}/metrics"
        # As the pipeline's client: no proxy of the environment's.
        self._http = httpx.Client(headers=dict(headers), timeout=10, trust_env=False)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._http.close()

    def read(self) -> tuple[float, float]:
        """The requests running and waiting now."""
        try:
            answered = self._http.get(self._url)
        except httpx.HTTPError as error:
            raise MetricsError(
                f"the engine's metrics could not be read: {type(error).__name__}"
            ) from error
        if answered.status_code != 200:
            raise MetricsError(
                f"the engine's /metrics answered with status {answered.status_code}"
            )
        return _gauge(answered.text, _RUNNING), _gauge(answered.text, _WAITING)


@dataclass(frozen=True)
class Missed:
    """A sample that could not be read."""

    at: float
    why: str


class Sampler:
    """Takes a sample every ``interval`` seconds while it is entered. A time is
    ``time.perf_counter``'s."""

    def __init__(
        self,
        metrics: EngineMetrics,
        *,
        interval: float,
        retry_after: float = _RETRY_SECONDS,
    ) -> None:
        self._metrics = metrics
        self.interval = interval
        self._retry_after = retry_after
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)
        self.samples: list[Sample] = []
        self.failures: list[Missed] = []
        self.stopped_on: str | None = None
        """The kind of error that ended the sampling early, if one did."""

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._stop.set()
        self._thread.join()

    def _sample(self) -> None:
        try:
            self._sample_until_stopped()
        except Exception as error:
            # It would end this thread and nothing else. Its kind only: a message
            # could say where the engine is.
            self.stopped_on = type(error).__name__

    def _sample_until_stopped(self) -> None:
        due = time.perf_counter()
        while not self._stop.is_set():
            at = time.perf_counter()
            why = ""
            for attempt in range(_ATTEMPTS):
                if attempt:
                    self._stop.wait(self._retry_after)
                try:
                    running, waiting = self._metrics.read()
                except MetricsError as error:
                    why = str(error)
                else:
                    self.samples.append(Sample(at, running, waiting))
                    break
            else:
                self.failures.append(Missed(at, why))
            # The next on the beat, not one interval after this one was read,
            # and none made up for one that took longer.
            due = max(due + self.interval, time.perf_counter())
            self._stop.wait(due - time.perf_counter())
