"""The scorer's driver where it needs no scorer: the configuration it writes and
its count of the formulas that could not be rendered (C115)."""

import importlib.util
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

_DRIVER = Path(__file__).resolve().parents[1] / "envs" / "omnidocbench" / "driver.py"


def _driver() -> Any:
    spec = importlib.util.spec_from_file_location("omnidocbench_driver", _DRIVER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


driver = _driver()


def test_the_formula_metric_is_asked_for_only_with_cdm() -> None:
    paths = (Path("gt.json"), Path("predictions"))
    with_it = driver.configuration(*paths, cdm=True, workers=3)["end2end_eval"]
    without = driver.configuration(*paths, cdm=False, workers=3)["end2end_eval"]

    assert with_it["metrics"]["display_formula"] == {
        "metric": ["Edit_dist", "CDM"],
        "cdm_workers": 3,
    }
    assert without["metrics"]["display_formula"] == {"metric": ["Edit_dist"]}
    assert without["dataset"]["match_method"] == "quick_match"
    assert without["dataset"]["match_workers"] == 3


def _rendering(how: str) -> Callable[[tuple[Any, ...]], str]:
    """A stand-in for the scorer's render, which leaves boxes or does not."""

    def render(arguments: tuple[Any, ...]) -> str:
        _, name, output = arguments[:3]
        if how == "rendered":
            boxes = Path(output) / "bbox" / f"{name}.jsonl"
            boxes.parent.mkdir(parents=True, exist_ok=True)
            boxes.write_text('{"bbox": [0, 0, 1, 1]}\n')
        if how == "timed out":
            logging.info("ERROR, cmd timeout after %ss: pdflatex", 30)
        if how == "raised":
            raise ValueError("a fault")
        return how

    return render


def test_each_render_without_boxes_is_counted_for_its_side(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    log = tmp_path / "renders.jsonl"
    renders = [
        ("rendered", "gt"),
        ("timed out", "gt"),
        ("failed", "gt"),
        ("failed", "pred"),
        ("failed", "pred"),
        ("timed out", "pred"),
    ]

    for number, (how, side) in enumerate(renders):
        counted = driver.counted(_rendering(how), log)
        output = tmp_path / str(number) / side
        assert counted(("x^2", "sample_0", output, tmp_path, [])) == how

    assert driver.render_counts(log) == {
        "ground_truth": {"failed": 1, "timed_out": 1},
        "predictions": {"failed": 2, "timed_out": 1},
    }


def test_an_empty_formula_is_not_a_failed_render(tmp_path: Path) -> None:
    log = tmp_path / "renders.jsonl"

    driver.counted(_rendering("failed"), log)((" ", "sample_0", tmp_path / "pred"))

    assert driver.render_counts(log) == {
        "ground_truth": {"failed": 0, "timed_out": 0},
        "predictions": {"failed": 0, "timed_out": 0},
    }


def test_a_render_that_raises_is_counted_and_raises(tmp_path: Path) -> None:
    log = tmp_path / "renders.jsonl"

    with pytest.raises(ValueError, match="a fault"):
        driver.counted(_rendering("raised"), log)(("x", "sample_0", tmp_path / "gt"))

    assert [json.loads(line) for line in log.read_text().splitlines()] == [
        {"side": "ground_truth", "rendered": False, "timed_out": False}
    ]
