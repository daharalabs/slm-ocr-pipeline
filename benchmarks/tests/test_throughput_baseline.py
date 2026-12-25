"""Tests of the throughput runner for the GLM-OCR SDK baseline (5.6, C122), with
a stand-in for the SDK's commands and a stand-in engine.

``test_baseline_glmocr_sdk.py`` runs the SDK itself.
"""

import json
import os
import time
from collections.abc import Generator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from engine_server_support import Answer, Asked, EngineServer, engine_server, reads
from glmocr_support import FakeSdk, Page, dataset_of, named
from runner_support import MODAL_ENGINE, MODEL, SIMULATOR_ENGINE, engine_file
from slm_ocr_bench import throughput
from slm_ocr_bench.glmocr_sdk import Completed
from test_throughput import billing, no_billing
from throughput_support import nearest_rank

PROXY_VALUE = "a-made-up-token-of-the-proxy"
METRICS = "vllm:num_requests_running 32.0\nvllm:num_requests_waiting 5.0\n"


@pytest.fixture
def engine() -> Generator[EngineServer]:
    def get(asked: Asked) -> Answer:
        return (200, {}, METRICS if asked.path == "/metrics" else "")

    with engine_server(lambda number, asked: reads("x"), get=get) as server:
        yield server


def one_page_at_a_time(name: str, attempt: int) -> Page:
    time.sleep(0.004)
    return Page()


@dataclass
class Ran:
    code: int
    said: str
    sdk: FakeSdk
    run: Path

    def result(self) -> dict[str, Any]:
        (path,) = self.run.glob("results/omnidocbench/glmocr/*.json")
        return json.loads(path.read_text("utf-8"))


@dataclass
class Harness:
    tmp_path: Path
    repository: Path
    engine: EngineServer
    sdk: FakeSdk = field(default_factory=lambda: FakeSdk(pages=one_page_at_a_time))

    def execute(
        self,
        command: Sequence[str],
        environment: Mapping[str, str],
        directory: Path,
        stdin: str | None,
    ) -> Completed:
        """The stand-in's commands. Of every other page it parses, the raw JSON
        is dated a minute before the page's last file."""
        done = self.sdk(command, environment, directory, stdin)
        if "parse" in command:
            output = Path(command[command.index("--output") + 1])
            for page in sorted(output.iterdir())[::2]:
                early = page.stat().st_mtime - 60
                os.utime(page / f"{page.name}_model.json", (early, early))
        return done

    def make(
        self,
        pages: int,
        engine: dict[str, Any] = SIMULATOR_ENGINE,
        concurrency: int | None = None,
        default_weights: bool = False,
    ) -> Ran:
        arguments = throughput.Arguments(
            engine=engine_file(self.tmp_path, engine),
            command="slm-ocr-bench throughput --system glmocr",
            max_num_seqs=64,
            system="glmocr",
            concurrency=concurrency,
            dataset=dataset_of(self.tmp_path / f"dataset-{pages}", named(pages)),
            run_id="steady",
            runs=self.tmp_path / "runs",
            wait_ready=10,
        )
        said: list[str] = []
        given: dict[str, Any] = {}
        if not default_weights:
            given["weights"] = lambda: self.tmp_path / "weights"
        code = throughput.run(
            arguments,
            environ={
                "PATH": os.environ["PATH"],
                "HOME": str(self.tmp_path / "home"),
                "SLM_OCR_ENGINE_URL": self.engine.base_url,
                "SLM_OCR_MODEL": MODEL,
                "SLM_OCR_ENGINE_HEADERS": f"Modal-Secret: {PROXY_VALUE}",
                "SLM_OCR_MODELS_DIR": str(self.tmp_path / "models"),
            },
            repository=self.repository,
            say=said.append,
            sample_seconds=0.01,
            summary=billing("1") if engine["kind"] == "modal" else no_billing,
            execute=self.execute,
            **given,
        )
        return Ran(code, "\n".join(said), self.sdk, self.tmp_path / "runs" / "steady")


@pytest.fixture
def harness(tmp_path: Path, repository: Path, engine: EngineServer) -> Harness:
    return Harness(tmp_path, repository, engine)


def written_at(run: Path, pages: int) -> list[float]:
    """When the last file of each page of the SDK's one chunk was written."""
    return [
        max(
            path.stat().st_mtime
            for path in (run / "sdk" / "output" / f"{index:04d}").iterdir()
        )
        for index in range(pages)
    ]


def test_the_sdk_runs_as_shipped_over_the_first_300_pages(harness: Harness) -> None:
    ran = harness.make(303, engine=MODAL_ENGINE)

    assert ran.code == 0, ran.said
    # One run of its own batch command, over the first 300 pages.
    (chunk,) = ran.sdk.chunks
    assert chunk == named(303)[:300]

    result = ran.result()
    measured = result["throughput"]
    # The window, from when the SDK wrote each page: the 20th to the 268th, as
    # its max_workers is 32.
    done = sorted(written_at(ran.run, 300))
    assert measured["window"] == {
        "first_completion": 20,
        "last_completion": 268,
        "pages": 248,
        "seconds": pytest.approx(done[268 - 1] - done[20 - 1], abs=0.01),
    }
    assert measured["pages_per_second"] == pytest.approx(
        248 / measured["window"]["seconds"]
    )
    assert measured["max_workers"] == 32
    # What the SDK does not show is absent, not estimated.
    assert "concurrency" not in measured
    assert "latency_seconds" not in measured
    assert "layout_seconds" not in measured
    assert all("seconds" not in page for page in result["pages"])
    completed = [page["completed_seconds"] for page in result["pages"]]
    assert nearest_rank(completed, 100) - nearest_rank(completed, 1) > 0
    assert measured["saturation"]["saturated"] is True
    assert measured["saturation"]["waiting"]["p50"] == 5
    assert result["system"]["name"] == "glmocr"
    assert result["system"]["version"] == "0.1.5"
    assert result["engine_cost"]["layout_priced"] is False
    assert result["failures"] == {
        "terminal": {},
        "retried": {},
        "failed_requests": 0,
        "unfinished_pages": 0,
    }
    assert PROXY_VALUE not in json.dumps(result)


def test_a_failed_request_makes_the_run_no_figure(harness: Harness) -> None:
    harness.sdk.pages = lambda name, attempt: (
        Page(failed_requests=2) if name == "page40.png" else one_page_at_a_time("", 1)
    )

    ran = harness.make(152)

    assert ran.code == 1, ran.said
    assert "1 page failed and 2 recognition requests failed" in ran.said
    result = ran.result()
    assert result["failures"]["failed_requests"] == 2
    assert result["failures"]["unfinished_pages"] == 1
    assert not (harness.repository / "results").exists()


def test_an_sdk_that_does_not_finish_is_refused(harness: Harness) -> None:
    # It parses 100 pages and exits.
    harness.sdk.stops_at = lambda index, name: index == 100

    ran = harness.make(152)

    assert ran.code == 1
    assert "the SDK exited 1" in ran.said
    assert "is not resumed" in ran.said
    assert not (ran.run / "results").exists()
    # What it did is kept: a record of each page, and the completions.
    assert len(list((ran.run / "pages" / "records").iterdir())) == 152
    kept = json.loads((ran.run / "throughput.json").read_text("utf-8"))
    assert len(kept["completed"]) == 100
    assert kept["samples"] or kept["missed"]


@pytest.mark.parametrize(
    ("pages", "concurrency", "why"),
    [(151, None, "holds 99 pages"), (152, 64, "--concurrency is the pipeline's")],
)
def test_the_sdk_is_not_run_when_the_run_is_refused(
    harness: Harness, pages: int, concurrency: int | None, why: str
) -> None:
    ran = harness.make(pages, concurrency=concurrency)

    assert ran.code == 1
    assert why in ran.said
    assert ran.sdk.chunks == []
    assert harness.engine.asked == []


def test_an_sdk_that_writes_nothing_gives_no_figure(harness: Harness) -> None:
    harness.sdk.parse_fails = lambda number: Completed(0, "", "")

    ran = harness.make(152)

    assert ran.code == 1
    assert "holds 0 pages" in ran.said
    assert not (ran.run / "results").exists()


def test_the_sdk_is_not_run_without_its_layout_model(harness: Harness) -> None:
    ran = harness.make(152, default_weights=True)

    assert ran.code == 1
    assert "the SDK's layout model is not ready" in ran.said
    assert ran.sdk.chunks == []
