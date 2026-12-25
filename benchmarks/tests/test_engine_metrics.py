"""Tests of reading the engine's requests from its ``/metrics`` (C122), from a
stand-in engine and from the simulator."""

import time

import pytest

from engine_server_support import Answer, Asked, closed_port_url, engine_server
from simulator_support import Simulator
from slm_ocr_bench import engine_metrics

# As vLLM writes them: a series for each engine, and gauges whose names start
# like the two that are read.
METRICS = """\
# HELP vllm:num_requests_running Number of requests in model execution batches.
# TYPE vllm:num_requests_running gauge
vllm:num_requests_running{engine="0",model_name="m"} 5.0
vllm:num_requests_running{engine="1",model_name="m"} 2.0
vllm:num_requests_waiting{engine="0",model_name="m"} 3.0
vllm:num_requests_waiting_by_reason{engine="0",reason="capacity"} 99.0
"""


def answering(status: int, body: str, asked: list[Asked] | None = None):
    def get(request: Asked) -> Answer:
        if asked is not None:
            asked.append(request)
        return (status, {"Location": "http://elsewhere.invalid/metrics"}, body)

    return engine_server(lambda number, request: (500, {}, ""), get=get)


def test_the_two_gauges_are_read_and_summed_over_their_series() -> None:
    asked: list[Asked] = []
    with (
        answering(200, METRICS, asked) as engine,
        engine_metrics.EngineMetrics(
            f"{engine.base_url}/", {"Modal-Key": "wk-1"}
        ) as metrics,
    ):
        assert metrics.read() == (7.0, 3.0)

    (request,) = asked
    assert request.path == "/metrics"
    assert request.headers["modal-key"] == "wk-1"


@pytest.mark.parametrize(
    ("status", "body", "why"),
    [
        (500, METRICS, "status 500"),
        # Not followed, so that no header is sent anywhere else.
        (303, "", "status 303"),
        (200, "vllm:num_requests_running 1.0\n", "no vllm:num_requests_waiting"),
    ],
)
def test_metrics_that_cannot_be_read_say_why(status: int, body: str, why: str) -> None:
    with (
        answering(status, body) as engine,
        engine_metrics.EngineMetrics(engine.base_url, {}) as metrics,
        pytest.raises(engine_metrics.MetricsError, match=why),
    ):
        metrics.read()


def test_an_engine_that_is_gone_is_named_without_its_address() -> None:
    url = closed_port_url()

    with (
        engine_metrics.EngineMetrics(url, {}) as metrics,
        pytest.raises(engine_metrics.MetricsError) as refused,
    ):
        metrics.read()

    assert "ConnectError" in str(refused.value)
    assert url.rpartition(":")[2] not in str(refused.value)


def test_the_samples_are_taken_at_an_interval_until_stopped() -> None:
    answers = iter([200, 500, 500, 500, 200])

    def get(request: Asked) -> Answer:
        return (next(answers, 200), {}, METRICS)

    with (
        engine_server(lambda number, request: (500, {}, ""), get=get) as engine,
        engine_metrics.EngineMetrics(engine.base_url, {}) as metrics,
    ):
        sampler = engine_metrics.Sampler(metrics, interval=0.02, retry_after=0.001)
        with sampler:
            time.sleep(0.2)

    # The second sample was tried three times and failed; the others were read.
    assert len(sampler.failures) == 1
    assert "status 500" in sampler.failures[0].why
    assert len(sampler.samples) >= 3
    times = [sample.at for sample in sampler.samples]
    assert times == sorted(times)
    assert {(s.running, s.waiting) for s in sampler.samples} == {(7.0, 3.0)}


def test_the_tries_of_a_sample_are_apart_in_time() -> None:
    asked_at: list[float] = []

    def get(request: Asked) -> Answer:
        asked_at.append(time.perf_counter())
        return (500 if len(asked_at) < 3 else 200, {}, METRICS)

    with (
        engine_server(lambda number, request: (500, {}, ""), get=get) as engine,
        engine_metrics.EngineMetrics(engine.base_url, {}) as metrics,
        engine_metrics.Sampler(metrics, interval=60) as sampler,
    ):
        deadline = time.monotonic() + 30
        while not sampler.samples and time.monotonic() < deadline:
            time.sleep(0.01)

    # Read at the third try, so that a blip does not miss the sample.
    assert (len(sampler.samples), sampler.failures) == (1, [])
    first, second, third = asked_at
    assert min(second - first, third - second) >= 0.15


def test_any_error_of_a_read_is_kept_and_ends_the_sampling() -> None:
    class Broken(engine_metrics.EngineMetrics):
        def read(self) -> tuple[float, float]:
            raise RuntimeError("made up")

    with (
        Broken("http://engine.invalid", {}) as metrics,
        engine_metrics.Sampler(metrics, interval=0.01) as sampler,
    ):
        pass

    assert sampler.stopped_on == "RuntimeError"
    assert (sampler.samples, sampler.failures) == ([], [])


def test_the_simulator_s_gauges_are_read_as_it_gives_them(
    simulator: Simulator,
) -> None:
    with engine_metrics.EngineMetrics(simulator.url, {}) as metrics:
        running, waiting = metrics.read()

    assert waiting == simulator.gauge("num_requests_waiting")
    assert running == max(0.0, simulator.gauge("num_requests_running"))
