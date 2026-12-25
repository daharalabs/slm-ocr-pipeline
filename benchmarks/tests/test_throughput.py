"""Tests of the throughput runner (5.6, C122), with this project's pipeline in a
single stage against the engine simulator or a stand-in engine, over made-up
pages.

Every figure here is a test's own and says nothing of any engine's speed or
cost.
"""

import json
import re
import statistics
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator

from conftest import SCHEMA_PATH
from engine_server_support import Answer, Asked, engine_server, reads
from runner_support import MODAL_ENGINE, SIMULATOR_ENGINE, engine_file, variables
from simulator_support import Simulator, running_simulator, send
from slm_ocr.pipeline.config import PipelineConfig
from slm_ocr.pipeline.documents import PageImage
from slm_ocr.pipeline.layout import LayoutDetector, Region
from slm_ocr_bench import throughput
from slm_ocr_bench.results import ResultFile
from slm_ocr_modal.budget import CostSummary
from throughput_support import image_dataset, nearest_rank, the_one_result

METRICS = (
    'vllm:num_requests_running{{model_name="m"}} {running}\n'
    'vllm:num_requests_waiting{{model_name="m"}} {waiting}\n'
)
_SCHEMA: Validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text("utf-8")))


@pytest.fixture
def own_simulator(docker: None) -> Iterator[Simulator]:
    """A simulator of the test's own: its running gauge can drift after many
    requests at once (docs/simulator.md), which would reach a later test."""
    with running_simulator() as running:
        yield running


@dataclass(frozen=True)
class Summary:
    metered_cost: Decimal
    billed_cost: Decimal = Decimal(0)


def no_billing(cycle: datetime) -> CostSummary:
    raise AssertionError("no billing summary is read")


def billing(metered: str) -> Callable[[datetime], CostSummary]:
    """A billing summary that holds ``metered`` dollars."""
    return lambda cycle: Summary(Decimal(metered))


@dataclass
class Ran:
    code: int
    said: list[str] = field(default_factory=list[str])

    @property
    def says(self) -> str:
        return "\n".join(self.said)


def run_throughput(
    tmp_path: Path,
    repository: Path,
    url: str,
    *,
    pages: int,
    concurrency: int | None,
    engine: dict[str, Any] = SIMULATOR_ENGINE,
    max_num_seqs: int = 2,
    run_id: str = "steady",
    system: str = "slm-ocr",
    environ: dict[str, str] | None = None,
    named_results: Path | None = None,
    **more: Any,
) -> Ran:
    dataset = tmp_path / f"dataset-{pages}"
    if not dataset.is_dir():
        image_dataset(dataset, pages)
    arguments = throughput.Arguments(
        engine=engine_file(tmp_path, engine),
        command="slm-ocr-bench throughput",
        max_num_seqs=max_num_seqs,
        system=system,
        concurrency=concurrency,
        dataset=dataset,
        run_id=run_id,
        runs=tmp_path / "runs",
        gone_timeout=1,
        wait_ready=10,
        results=named_results,
    )
    said: list[str] = []
    more.setdefault("sample_seconds", 0.05)
    more.setdefault("summary", no_billing)
    code = throughput.run(
        arguments,
        environ=environ or variables(url),
        repository=repository,
        say=said.append,
        **more,
    )
    return Ran(code, said)


def results(tmp_path: Path, run_id: str = "steady") -> Path:
    """Where a run that may not be committed writes its result file."""
    return tmp_path / "runs" / run_id / "results"


@dataclass
class Recording:
    """The simulator behind a proxy that keeps each answer of ``/metrics`` it
    passes on."""

    url: str
    given: list[tuple[float, float]] = field(default_factory=list[tuple[float, float]])
    """The running and waiting requests of each, in order."""

    def get(self, asked: Asked) -> Answer:
        answered = send(f"{self.url}{asked.path}")
        body = answered.body.decode()
        if asked.path == "/metrics":
            read: dict[str, float] = {}
            for name in ("running", "waiting"):
                found = re.search(
                    rf"^vllm:num_requests_{name}\{{[^}}]*\}} (\S+)$", body, re.M
                )
                assert found, body
                read[name] = max(0.0, float(found[1]))
            self.given.append((read["running"], read["waiting"]))
        return (answered.status, {}, body)

    def post(self, number: int, asked: Asked) -> Answer:
        answered = send(f"{self.url}{asked.path}", asked.json())
        return (answered.status, {}, answered.body.decode())


def test_the_figures_are_those_of_the_per_page_records_of_the_run(
    tmp_path: Path, repository: Path, own_simulator: Simulator
) -> None:
    # 134 pages, 10 in flight, an engine that serves 2 at a time and takes 0.15 s
    # for each: so up to 8 requests wait, and some always do.
    admin = send(f"{own_simulator.url}/admin/config").json()
    assert admin["max-num-seqs"] == 2
    engine = Recording(own_simulator.url)
    with (
        own_simulator.time_to_first_token("150ms"),
        engine_server(engine.post, get=engine.get) as proxy,
    ):
        ran = run_throughput(
            tmp_path, repository, proxy.base_url, pages=134, concurrency=10
        )

    assert ran.code == 0, ran.says
    result = the_one_result(results(tmp_path))
    measured = result["throughput"]

    # By hand, from the per-page records.
    records = sorted(result["pages"], key=lambda page: page["completed_seconds"])
    assert len(records) == 134
    opens = records[20 - 1]["completed_seconds"]
    closes = records[134 - 10 - 1]["completed_seconds"]
    inside = records[20 : 134 - 10]
    assert measured["warm_up_pages"] == 20
    assert measured["window"] == {
        "first_completion": 20,
        "last_completion": 124,
        "pages": 104,
        "seconds": pytest.approx(closes - opens, abs=1e-6),
    }
    assert measured["pages_per_second"] == pytest.approx(
        104 / (closes - opens), rel=1e-6
    )
    latencies = [page["seconds"] for page in inside]
    assert measured["latency_seconds"] == {
        f"p{percent}": nearest_rank(latencies, percent) for percent in (50, 90, 99)
    }
    # And what the engine's delay allows: no more than 2 pages in 0.15 s, and a
    # page waits for those before it.
    assert measured["pages_per_second"] <= 2 / 0.15
    assert measured["latency_seconds"]["p50"] >= 2 * 0.15

    # The engine's metrics, as the test saw them given: every sample but the
    # read before the first page, and those of the window worked out again.
    kept = json.loads((tmp_path / "runs/steady/throughput.json").read_text("utf-8"))
    sampled = [(running, waiting) for _, running, waiting in kept["samples"]]
    assert sampled == engine.given[1:]
    window = [
        (running, waiting)
        for at, running, waiting in kept["samples"]
        if opens - 1e-6 <= at <= closes + 1e-6
    ]
    full = sum(waiting > 0 or running >= 2 for running, waiting in window)
    saturation = measured["saturation"]
    assert saturation["samples"] == len(window) >= 20
    assert saturation["max_num_seqs"] == 2
    at_concurrency = sum(running + waiting >= 10 for running, waiting in window)
    assert saturation["share_at_stated_concurrency"] == at_concurrency / len(window)
    assert saturation["expected_samples"] == int((closes - opens) / 0.05)
    assert saturation["share_saturated"] == full / len(window)
    assert saturation["saturated"] is True
    for name, index in (("running", 0), ("waiting", 1)):
        values = [pair[index] for pair in window]
        assert saturation[name] == {
            "min": min(values),
            "mean": pytest.approx(statistics.mean(values)),
            "p50": nearest_rank(values, 50),
            "p90": nearest_rank(values, 90),
            "max": max(values),
        }
    assert saturation["waiting"]["max"] == 8

    # What the file states of the run.
    assert result["run"]["kind"] == "throughput"
    assert result["system"]["name"] == "slm-ocr"
    assert result["system"]["configuration"]["concurrency"] == 10
    assert measured["concurrency"] == 10
    assert "max_workers" not in measured
    assert measured["layout_seconds"] == 0
    assert result["client"]["architecture"]
    assert result["benchmark"]["page_set"]["pages"] == 134
    assert "scorer" not in result["benchmark"]
    assert "scores" not in result
    # No price is made up for a simulator.
    assert "engine_cost" not in result
    ResultFile.model_validate_json(json.dumps(result))
    _SCHEMA.validate(result)


def test_an_engine_held_below_its_capacity_is_not_saturated(
    tmp_path: Path, repository: Path, own_simulator: Simulator
) -> None:
    # One page in flight, and the engine takes two at a time.
    with own_simulator.time_to_first_token("10ms"):
        ran = run_throughput(
            tmp_path, repository, own_simulator.url, pages=121, concurrency=1
        )

    assert ran.code == 0, ran.says
    saturation = the_one_result(results(tmp_path))["throughput"]["saturation"]
    assert (saturation["saturated"], saturation["share_saturated"]) == (False, 0)
    assert saturation["waiting"]["max"] == 0
    assert saturation["running"]["max"] <= 1
    assert "not saturated" in ran.says
    assert (
        "the stated concurrency, 1, is below the engine's max_num_seqs, 2" in ran.says
    )


@dataclass
class StandInEngine:
    """An engine that reads every page at once and says what its test tells it
    to of its requests."""

    metrics_status: list[int] = field(default_factory=list[int])
    """The status of each read of ``/metrics``, then 200."""
    answer: Any = None
    completions: int = 0
    running: str = "2.0"
    """What it says of its running requests."""
    metrics_delay: float = 0
    """How long it takes over each read of ``/metrics``."""

    def get(self, asked: Asked) -> Answer:
        if asked.path != "/metrics":
            return (200, {}, "")
        time.sleep(self.metrics_delay)
        status = self.metrics_status.pop(0) if self.metrics_status else 200
        return (status, {}, METRICS.format(running=self.running, waiting=1.0))

    def post(self, number: int, asked: Asked) -> Answer:
        self.completions += 1
        if self.answer is not None:
            return self.answer(number)
        return reads("What the page says.")


def test_a_run_whose_metrics_cannot_be_read_sends_no_page(
    tmp_path: Path, repository: Path
) -> None:
    engine = StandInEngine(metrics_status=[404] * 100)
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path, repository, server.base_url, pages=121, concurrency=1
        )

    assert ran.code == 1
    assert "/metrics answered with status 404" in ran.says
    assert engine.completions == 0
    assert not results(tmp_path).exists()


def test_a_run_whose_metrics_are_missed_for_a_stretch_of_the_window_is_refused(
    tmp_path: Path, repository: Path
) -> None:
    engine = StandInEngine()

    def answer(number: int) -> Answer:
        # The 60th page is held until six reads have failed: two samples of three
        # tries each, both after the 20th completion and before the 120th.
        if number == 60:
            engine.metrics_status = [500] * 6
            deadline = time.monotonic() + 30
            while engine.metrics_status and time.monotonic() < deadline:
                time.sleep(0.005)
        return reads("Text.")

    engine.answer = answer
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            sample_seconds=0.005,
        )

    assert ran.code == 1, ran.says
    assert "could not be read 2 times in the window" in ran.says
    assert not results(tmp_path).exists()
    # What was measured is kept beside the records.
    kept = json.loads((tmp_path / "runs/steady/throughput.json").read_text("utf-8"))
    assert len(kept["completed"]) == 121
    assert len(kept["missed"]) == 2
    assert kept["samples"]


def test_a_window_with_fewer_samples_than_the_beat_gives_warns_and_records_it(
    tmp_path: Path, repository: Path
) -> None:
    # Each read takes three beats.
    engine = StandInEngine(metrics_delay=0.03)
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            sample_seconds=0.01,
        )

    assert ran.code == 0, ran.says
    saturation = the_one_result(results(tmp_path))["throughput"]["saturation"]
    assert saturation["samples"] < saturation["expected_samples"]
    assert f"warning: {saturation['samples']} samples" in ran.says
    assert f"would give {saturation['expected_samples']}" in ran.says


def test_a_run_whose_sampling_stops_on_an_error_is_refused(
    tmp_path: Path, repository: Path
) -> None:
    engine = StandInEngine()

    def answer(number: int) -> Answer:
        if number == 60:
            engine.running = "many"
            time.sleep(0.1)
        return reads("Text.")

    engine.answer = answer
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            sample_seconds=0.005,
        )

    assert ran.code == 1, ran.says
    assert "stopped on ValueError" in ran.says
    assert not results(tmp_path).exists()
    kept = json.loads((tmp_path / "runs/steady/throughput.json").read_text("utf-8"))
    assert kept["sampling_stopped_on"] == "ValueError"


def test_a_window_of_fewer_than_100_pages_is_refused_before_any_page(
    tmp_path: Path, repository: Path
) -> None:
    engine = StandInEngine()
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path, repository, server.base_url, pages=121, concurrency=2
        )

    assert ran.code == 1
    assert "holds 99 pages" in ran.says
    assert "at least 100" in ran.says
    assert server.asked == []


def test_a_run_with_a_failed_page_is_no_result(
    tmp_path: Path, repository: Path
) -> None:
    def answer(number: int) -> Answer:
        return (500, {}, "") if number == 40 else reads("Text.")

    engine = StandInEngine(answer=answer)
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            engine=MODAL_ENGINE,
            sample_seconds=0.005,
            summary=billing("1"),
            named_results=tmp_path / "elsewhere",
        )

    assert ran.code == 1, ran.says
    assert "1 page failed" in ran.says
    # Kept in the run directory, to be looked at, and not where results go.
    result = the_one_result(results(tmp_path))
    assert result["failures"]["retried"] == {"engine": 1}
    assert not (tmp_path / "elsewhere").exists()


def test_a_run_with_a_refused_page_is_no_result(
    tmp_path: Path, repository: Path
) -> None:
    dataset = image_dataset(tmp_path / "dataset-121", 121)
    (dataset / "images" / "page040.png").write_bytes(b"not an image")
    engine = StandInEngine()
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            sample_seconds=0.005,
            named_results=tmp_path / "elsewhere",
        )

    assert ran.code == 1, ran.says
    assert "1 page failed" in ran.says
    result = the_one_result(results(tmp_path))
    assert [page["outcome"] for page in result["pages"]].count("refused") == 1
    assert not (tmp_path / "elsewhere").exists()


def test_a_run_that_stops_is_refused_and_not_resumed(
    tmp_path: Path, repository: Path
) -> None:
    def answer(number: int) -> Answer:
        return (500, {}, "") if number >= 30 else reads("Text.")

    engine = StandInEngine(answer=answer)
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path, repository, server.base_url, pages=121, concurrency=1
        )
        asked = engine.completions
        again = run_throughput(
            tmp_path, repository, server.base_url, pages=121, concurrency=1
        )

    assert ran.code == 1
    assert "stopped" in ran.says
    assert "is not resumed" in ran.says
    assert not results(tmp_path).exists()
    # What was measured until it stopped is kept beside the pages' records.
    kept = json.loads((tmp_path / "runs/steady/throughput.json").read_text("utf-8"))
    assert 29 <= len(kept["completed"]) < 121
    assert all(at >= 0 for at in kept["completed"].values())
    assert kept["samples"] or kept["missed"]
    assert again.code == 1
    assert "is not resumed" in again.says
    assert engine.completions == asked


def test_a_modal_engine_s_cost_is_that_of_the_window_at_the_table_s_prices(
    tmp_path: Path, repository: Path
) -> None:
    engine = StandInEngine()
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            engine=MODAL_ENGINE,
            sample_seconds=0.005,
            summary=billing("12.34"),
        )

    assert ran.code == 0, ran.says
    result = the_one_result(results(tmp_path))
    measured = result["throughput"]
    priced = result["engine_cost"]
    # $0.00029392 and $0.00031168 a second (C54, C122), over the window.
    per_page = measured["window"]["seconds"] / measured["window"]["pages"] * 1000
    assert priced["usd_per_1000_pages_at_requests"] == pytest.approx(
        0.00029392 * per_page, rel=1e-9
    )
    assert priced["usd_per_1000_pages_at_limits"] == pytest.approx(
        0.00031168 * per_page, rel=1e-9
    )
    assert priced["layout_priced"] is False
    assert priced["prices_checked"] == "2026-12-23"
    assert "session_metered_usd" not in priced
    assert "engine cost $" in ran.says
    assert "layout detection on the client is not priced" in ran.says
    # What the month had cost before, for `cost` to set the session beside.
    read = json.loads((tmp_path / "runs/steady/billing.json").read_text("utf-8"))
    assert read["metered_usd"] == "12.34"
    assert not (repository / "results").exists()


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        ({"gpu": "A100-80GB"}, "has no price in the table"),
        ({"max_containers": 2}, "one engine container"),
    ],
)
def test_an_engine_without_a_price_is_refused_before_any_page(
    tmp_path: Path, repository: Path, changed: dict[str, Any], why: str
) -> None:
    engine = StandInEngine()
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            engine={**MODAL_ENGINE, **changed},
        )

    assert ran.code == 1
    assert why in ran.says
    assert server.asked == []


def test_a_billing_summary_that_cannot_be_read_does_not_stop_the_run(
    tmp_path: Path, repository: Path
) -> None:
    def unreadable(cycle: datetime) -> CostSummary:
        raise ConnectionError("no network")

    engine = StandInEngine()
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            engine=MODAL_ENGINE,
            sample_seconds=0.005,
            summary=unreadable,
        )

    assert ran.code == 0, ran.says
    assert "billing summary could not be read" in ran.says
    assert "--metered-before" in ran.says
    assert not (tmp_path / "runs/steady/billing.json").exists()


def making(detector: LayoutDetector) -> throughput.MakeDetector:
    """A run's maker of its layout detector, which gives ``detector``."""

    def make(config: PipelineConfig) -> LayoutDetector:
        return detector

    return make


class OneRegion:
    """A layout detector that finds one region, and takes 0.2 s over each of the
    first ten pages and 2 ms over each of the others."""

    def __init__(self) -> None:
        self.asked = 0

    def detect(self, page_image: PageImage) -> list[Region]:
        self.asked += 1
        time.sleep(0.2 if self.asked <= 10 else 0.002)
        return [Region(label="text", box=(0, 0, 32, 32), score=0.9, order=0)]


def test_layout_detection_is_timed_over_the_window_and_not_priced(
    tmp_path: Path, repository: Path
) -> None:
    engine = StandInEngine()
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            environ=variables(server.base_url, SLM_OCR_SHAPE="two-stage"),
            sample_seconds=0.005,
            make_detector=making(OneRegion()),
        )

    assert ran.code == 0, ran.says
    measured = the_one_result(results(tmp_path))["throughput"]
    # 100 pages in the window, each at least 2 ms in the detector. The ten slow
    # ones, 2 s in all, completed before the window opened.
    assert 100 * 0.002 <= measured["layout_seconds"] < 2


class OneAtATime:
    """A layout detector that works on one page at a time, for 10 ms, whoever
    else waits for it."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.worked = 0.0
        """The seconds it has spent on pages."""

    def detect(self, page_image: PageImage) -> list[Region]:
        with self.lock:
            started = time.perf_counter()
            time.sleep(0.01)
            self.worked += time.perf_counter() - started
        return [Region(label="text", box=(0, 0, 32, 32), score=0.9, order=0)]


def test_layout_seconds_are_the_detector_s_busy_time_not_the_pages_waits(
    tmp_path: Path, repository: Path
) -> None:
    # 32 pages in flight, all waiting for a detector that takes one at a time:
    # their waits add up to many windows.
    detector = OneAtATime()
    engine = StandInEngine()
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=152,
            concurrency=32,
            environ=variables(server.base_url, SLM_OCR_SHAPE="two-stage"),
            sample_seconds=0.005,
            make_detector=making(detector),
        )

    assert ran.code == 0, ran.says
    measured = the_one_result(results(tmp_path))["throughput"]
    window = measured["window"]
    assert window["pages"] == 100
    # It cannot exceed the window, and is near the work on the window's 100
    # pages, 10 ms each, not the sum of the calls.
    assert 0.5 <= measured["layout_seconds"] <= window["seconds"] + 1e-6
    assert measured["layout_seconds"] <= 1.5 * detector.worked
    kept = json.loads((tmp_path / "runs/steady/throughput.json").read_text("utf-8"))
    assert len(kept["layout_busy"]) == 152


def test_a_two_stage_run_without_its_layout_model_sends_no_page(
    tmp_path: Path, repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Where the layout model is looked for, which has none: none is loaded here.
    monkeypatch.setenv("SLM_OCR_MODELS_DIR", str(tmp_path / "no-models"))
    engine = StandInEngine()
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            environ=variables(server.base_url, SLM_OCR_SHAPE="two-stage"),
        )

    assert ran.code == 1, ran.says
    assert "PP-DocLayoutV3" in ran.says
    assert server.asked == []


class FaultsOnce:
    """A layout detector that faults on one page it is asked about."""

    def __init__(self) -> None:
        self.asked = 0

    def detect(self, page_image: PageImage) -> list[Region]:
        self.asked += 1
        if self.asked == 40:
            raise RuntimeError("made up")
        return [Region(label="text", box=(0, 0, 32, 32), score=0.9, order=0)]


def test_a_page_the_pipeline_faults_on_makes_the_run_no_figure(
    tmp_path: Path, repository: Path
) -> None:
    engine = StandInEngine()
    with engine_server(engine.post, get=engine.get) as server:
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            environ=variables(server.base_url, SLM_OCR_SHAPE="two-stage"),
            sample_seconds=0.005,
            make_detector=making(FaultsOnce()),
        )

    assert ran.code == 1, ran.says
    assert "1 page failed" in ran.says
    assert the_one_result(results(tmp_path))["failures"]["retried"] == {"fault": 1}


def test_a_run_whose_window_holds_no_sample_is_refused(
    tmp_path: Path, repository: Path
) -> None:
    engine = StandInEngine()
    with engine_server(engine.post, get=engine.get) as server:
        # One sample as the pages start, and the next a minute later.
        ran = run_throughput(
            tmp_path,
            repository,
            server.base_url,
            pages=121,
            concurrency=1,
            sample_seconds=60,
        )

    assert ran.code == 1, ran.says
    assert "no sample fell in it" in ran.says
    assert not results(tmp_path).exists()


def test_an_engine_that_is_not_ready_is_sent_no_page(
    tmp_path: Path, repository: Path
) -> None:
    engine = StandInEngine()
    with engine_server(engine.post, health=401) as server:
        ran = run_throughput(
            tmp_path, repository, server.base_url, pages=121, concurrency=1
        )

    assert ran.code == 1
    assert "the engine was not ready" in ran.says
    assert engine.completions == 0
