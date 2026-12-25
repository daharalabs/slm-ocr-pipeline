"""Result files written out by hand, for the tests of the format, and what the
runners' tests run against: the engine **simulator**, the layout model's weights
and the scorers' environments.

Every figure in the result files is made up, and plainly so: they are not
results. Without Docker, the weights or a scorer's environment, the tests that
need one are skipped. With ``SLM_OCR_REQUIRE_SIMULATOR=1``,
``SLM_OCR_REQUIRE_LAYOUT_MODEL=1`` and ``SLM_OCR_REQUIRE_SCORERS=1``, as in CI,
they fail instead. The baseline's tests take the SDK's environment and layout
model the same way.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from layout_model_support import REQUIRE_LAYOUT_MODEL_VARIABLE
from runner_support import committed_tree
from simulator_support import (
    REQUIRE_VARIABLE,
    Simulator,
    running_simulator,
    why_docker_is_unavailable,
)
from slm_ocr.pipeline import models
from slm_ocr_bench import glmocr_sdk

REQUIRE_SCORERS_VARIABLE = "SLM_OCR_REQUIRE_SCORERS"

_REPOSITORY = Path(__file__).resolve().parents[2]


# The names are those of the core's tests, whose hook marks by them the tests
# that need Docker or the layout model.


@pytest.fixture(scope="session")
def docker() -> None:
    """Docker, to run the simulator with."""
    reason = why_docker_is_unavailable()
    if reason is not None:
        message = f"Docker is not available, so the simulator cannot start: {reason}"
        if os.environ.get(REQUIRE_VARIABLE) == "1":
            pytest.fail(f"{message} ({REQUIRE_VARIABLE}=1)", pytrace=False)
        pytest.skip(message)


@pytest.fixture(scope="session")
def simulator(docker: None) -> Iterator[Simulator]:
    """The running simulator, started once for the session."""
    with running_simulator() as running:
        yield running


@pytest.fixture(scope="session")
def layout_weights() -> Path:
    """The directory of the layout model's weights (``just fetch-models``)."""
    try:
        return models.check_layout_model()
    except models.MissingWeightsError as error:
        if os.environ.get(REQUIRE_LAYOUT_MODEL_VARIABLE) == "1":
            pytest.fail(f"{error} ({REQUIRE_LAYOUT_MODEL_VARIABLE}=1)", pytrace=False)
        pytest.skip(str(error))


@pytest.fixture(scope="session")
def glmocr_layout_weights() -> Path:
    """The directory of the SDK's layout model
    (``just bench-fetch glmocr-layout``)."""
    try:
        return glmocr_sdk.check_layout()
    except glmocr_sdk.SdkError as error:
        if os.environ.get(REQUIRE_LAYOUT_MODEL_VARIABLE) == "1":
            pytest.fail(f"{error} ({REQUIRE_LAYOUT_MODEL_VARIABLE}=1)", pytrace=False)
        pytest.skip(str(error))


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Before `-m` selects, mark every test that runs a scorer.
    for item in items:
        if isinstance(item, pytest.Function) and any(
            name.endswith("bench_environment") for name in item.fixturenames
        ):
            item.add_marker(pytest.mark.scorer)


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A committed tree standing in for this repository's."""
    return committed_tree(tmp_path / "repository")


def _environment(name: str) -> Path:
    """A tool's environment under benchmarks/envs/, installed (``just
    bench-envs``).

    Installing it downloads its dependencies, so a test run does not do that
    unless the scorers are required.
    """
    project = _REPOSITORY / "benchmarks" / "envs" / name
    if not (project / ".venv").is_dir():
        message = f"the environment of {name} is not installed in {project}"
        if os.environ.get(REQUIRE_SCORERS_VARIABLE) == "1":
            return project  # `uv run --locked` installs it.
        pytest.skip(f"{message}: `just bench-envs` installs it")
    return project


@pytest.fixture(scope="session")
def omnidocbench_environment() -> Path:
    """OmniDocBench's scorer's environment."""
    return _environment("omnidocbench")


@pytest.fixture(scope="session")
def olmocrbench_environment() -> Path:
    """olmOCR-bench's scorer's environment."""
    return _environment("olmocrbench")


@pytest.fixture(scope="session")
def glmocr_bench_environment() -> Path:
    """The GLM-OCR SDK's environment."""
    return _environment("glmocr")


SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "results" / "schema" / "result.v1.schema.json"
)

_DIGEST = "sha256:" + "1" * 64
_COMMIT = "2" * 40
_SHA256 = "3" * 64


def _run(kind: str) -> dict[str, Any]:
    return {
        "id": "0a1b2c3d",
        "kind": kind,
        "commands": ["slm-ocr-bench omnidocbench"],
        "harness_commit": _COMMIT,
        "started_at": "2027-01-05T10:00:00Z",
        "ended_at": "2027-01-05T11:00:00Z",
    }


def _benchmark(scorer: bool) -> dict[str, Any]:
    benchmark: dict[str, Any] = {
        "name": "omnidocbench",
        "version": "v1.6",
        "dataset": {"repository": "example/dataset", "revision": _COMMIT},
        "page_set": {"sha256": _SHA256, "pages": 2, "subset": False},
    }
    if scorer:
        benchmark["scorer"] = {
            "repository": "https://example.test/scorer",
            "commit": _COMMIT,
            "environment": "benchmarks/envs/omnidocbench",
            "image_digest": _DIGEST,
            "pins": {"chromium": "1"},
            "configuration": {"quick_match": True},
        }
    return benchmark


def _engine() -> dict[str, Any]:
    return {
        "kind": "modal",
        "engine": "vllm",
        "version": "0.0.0",
        "image_digest": _DIGEST,
        "recogniser": {"repository": "example/recogniser", "revision": _COMMIT},
        "served_name": "glm-ocr",
        "app": "example-app",
        "function": "serve",
        "gpu": "L4",
        "max_containers": 1,
    }


def _client() -> dict[str, Any]:
    return {
        "architecture": "arm64",
        "processor": "Apple M6",
        "operating_system": "macOS 27.2",
    }


def _failures() -> dict[str, Any]:
    return {"terminal": {"cut_off": 1}, "retried": {}}


@pytest.fixture
def accuracy_run() -> dict[str, Any]:
    """An accuracy run of the pipeline, with every part such a run has."""
    return {
        "schema_version": "1.1.0",
        "run": {**_run("accuracy"), "diagnostic": "made up"},
        "benchmark": _benchmark(scorer=True),
        "system": {
            "kind": "pipeline",
            "name": "slm-ocr",
            "version": "0.5.0",
            "commit": _COMMIT,
            "shape": "two-stage",
            "profile": "glm-ocr",
            "layout_model_revision": _COMMIT,
            "max_document_bytes": 33554432,
            "configuration": {"concurrency": 32},
            "configuration_sha256": _SHA256,
        },
        "engine": _engine(),
        "client": _client(),
        "scores": {
            "overall": {
                "value": 1.0,
                "interval": {
                    "low": 0.5,
                    "high": 1.5,
                    "level": 0.95,
                    "resamples": 1000,
                    "seed": 7,
                },
            },
            "metrics": {"table_teds": {"value": 2.0}},
            "categories": {"tables": {"value": 3.0}},
            "attributes": {"language": {"en": {"table_teds": 4.0}}},
        },
        "elapsed": {"seconds": 5.0, "pages_per_second": 0.4},
        "pages": [
            {
                "name": "one.png",
                "outcome": "succeeded",
                "seconds": 1.0,
                "metrics": {"table_teds": 4.0},
            },
            {"name": "two.png", "outcome": "cut_off", "metrics": {}},
        ],
        "failures": {
            **_failures(),
            "formula_renders": {
                "ground_truth": {"failed": 0, "timed_out": 0},
                "predictions": {"failed": 1, "timed_out": 0},
            },
            "scorer_fallbacks": {"timeout": 0},
        },
        "pages_over_10_mib": [{"name": "large.png", "bytes": 11000000}],
        "predictions_sha256": _SHA256,
    }


@pytest.fixture
def throughput_run() -> dict[str, Any]:
    """A throughput run of a baseline, with every part such a run has."""
    distribution = {"min": 0.0, "mean": 1.0, "p50": 1.0, "p90": 2.0, "max": 3.0}
    return {
        "schema_version": "1.1.0",
        "run": _run("throughput"),
        "benchmark": _benchmark(scorer=False),
        "system": {
            "kind": "baseline",
            "name": "glmocr",
            "version": "0.1.5",
            "layout_model_revision": _COMMIT,
            "configuration": {"pipeline": {"max_workers": 32}},
        },
        "engine": _engine(),
        "client": _client(),
        "pages": [],
        "failures": {
            **_failures(),
            "failed_requests": 0,
            "unfinished_pages": 0,
        },
        "pages_over_10_mib": [],
        "throughput": {
            "pages_per_second": 1.0,
            "warm_up_pages": 20,
            "window": {
                "first_completion": 20,
                "last_completion": 268,
                "pages": 248,
                "seconds": 248.0,
            },
            "max_workers": 32,
            "latency_seconds": {"p50": 1.0, "p90": 2.0, "p99": 3.0},
            "layout_seconds": 4.0,
            "saturation": {
                "samples": 248,
                "expected_samples": 248,
                "share_at_stated_concurrency": 1.0,
                "max_num_seqs": 64,
                "share_saturated": 1.0,
                "saturated": True,
                "running": distribution,
                "waiting": distribution,
            },
        },
        "engine_cost": {
            "gpu": "L4",
            "prices_source": "https://example.test/pricing",
            "prices_checked": "2026-12-23",
            "usd_per_second_at_requests": 1.0,
            "usd_per_second_at_limits": 2.0,
            "usd_per_1000_pages_at_requests": 1000.0,
            "usd_per_1000_pages_at_limits": 2000.0,
            "layout_priced": False,
            "session_metered_usd": 3.0,
        },
    }
