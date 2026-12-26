"""Run OmniDocBench's official scorer and write what it measured as JSON (C113).

It runs only inside the scorer's environment: the uv project it lies in, or the
image of C115 with the scorer's code and this file mounted. It imports nothing of
the repository, and the repository imports nothing of the scorer.

    driver.py score --ground-truth F --predictions DIR --work DIR --output F
    driver.py stage DIR --output F
                            copy the installed scorer and this file into DIR,
                            and write the scorer's commit to F

``score`` writes the configuration, runs the scorer's own entry point (what
``pdf_validation.py`` calls) in ``--work``, and reads what it wrote. With
``--cdm`` it also counts the formulas the scorer could not render (C115).
"""

import argparse
import importlib
import json
import logging
import math
import multiprocessing
import os
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from importlib import metadata
from pathlib import Path
from typing import Any, cast

# The scorer's figures, by element and the scorer's name for the metric: the name
# a result file gives each, and what turns it into the leaderboard's unit.
METRICS = {
    "text_block": {"Edit_dist": ("text_edit_distance", 1)},
    "display_formula": {"CDM": ("formula_cdm", 100)},
    "table": {
        "TEDS": ("table_teds", 100),
        "TEDS_structure_only": ("table_teds_s", 100),
    },
    "reading_order": {"Edit_dist": ("reading_order_edit_distance", 1)},
}

# The same figures as the scorer's notebook summary names them.
NOTEBOOK = {
    "text_block_Edit_dist": "text_edit_distance",
    "display_formula_CDM": "formula_cdm",
    "table_TEDS": "table_teds",
    "table_TEDS_structure_only": "table_teds_s",
    "reading_order_Edit_dist": "reading_order_edit_distance",
}

# What the scorer's requirements pin, so that a result says what scored it.
PINNED = (
    "apted",
    "beautifulsoup4",
    "evaluate",
    "func-timeout",
    "Levenshtein",
    "lxml",
    "numpy",
    "pandas",
    "Pillow",
    "pylatexenc",
    "PyYAML",
    "scipy",
)


def configuration(
    ground_truth: Path, predictions: Path, *, cdm: bool, workers: int
) -> dict[str, Any]:
    """The scorer's configuration: its ``configs/end2end.yaml``, with its paths,
    worker counts and, without CDM, no formula metric but edit distance."""
    formula: dict[str, Any] = {"metric": ["Edit_dist"]}
    if cdm:
        formula = {"metric": ["Edit_dist", "CDM"], "cdm_workers": workers}
    return {
        "end2end_eval": {
            "metrics": {
                "text_block": {"metric": ["Edit_dist"]},
                "display_formula": formula,
                "table": {"metric": ["TEDS", "Edit_dist"], "teds_workers": workers},
                "reading_order": {"metric": ["Edit_dist"]},
            },
            "dataset": {
                "dataset_name": "end2end_dataset",
                "ground_truth": {"data_path": str(ground_truth)},
                "prediction": {"data_path": str(predictions)},
                "match_method": "quick_match",
                "match_workers": workers,
                "quick_match_truncated_timeout_sec": 300,
                "match_timeout_sec": 420,
                "timeout_fallback_max_chunk_span": 10,
                "timeout_fallback_order_penalty": 0.10,
            },
        }
    }


class _Timeouts(logging.Handler):
    """Notes the scorer's message for a command that ran out of time."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.seen = False

    def emit(self, record: logging.LogRecord) -> None:
        if "cmd timeout after" in record.getMessage():
            self.seen = True


def counted(
    render: Callable[[tuple[Any, ...]], object], log: Path
) -> Callable[[tuple[Any, ...]], object]:
    """The scorer's ``latex2bbox_color``, noting in ``log`` whether each formula
    it was given left boxes. It changes nothing of what is rendered."""

    def counting(arguments: tuple[Any, ...]) -> object:
        latex, name, output = str(arguments[0]), str(arguments[1]), Path(arguments[2])
        timeouts = _Timeouts()
        root = logging.getLogger()
        root.addHandler(timeouts)
        try:
            return render(arguments)
        finally:
            root.removeHandler(timeouts)
            # An empty formula, such as the prediction for one that was missed,
            # is not a render that failed.
            if latex.strip():
                boxes = output / "bbox" / f"{name}.jsonl"
                entry = {
                    "side": "ground_truth" if output.name == "gt" else "predictions",
                    "rendered": boxes.is_file() and boxes.stat().st_size > 0,
                    "timed_out": timeouts.seen,
                }
                # One short line, appended whole, as workers share the file.
                with log.open("a", encoding="utf-8") as written:
                    written.write(json.dumps(entry) + "\n")

    return counting


def render_counts(log: Path) -> dict[str, dict[str, int]]:
    """The renders that left no boxes: those that ran out of time, and those that
    failed otherwise, for the ground truth and for the predictions apart."""
    counts = {
        side: {"failed": 0, "timed_out": 0} for side in ("ground_truth", "predictions")
    }
    lines = log.read_text("utf-8").splitlines() if log.is_file() else []
    for entry in map(json.loads, lines):
        if not entry["rendered"]:
            kind = "timed_out" if entry["timed_out"] else "failed"
            counts[entry["side"]][kind] += 1
    return counts


def _count_renders(log: Path) -> None:
    # Workers that are forked inherit the counting; a spawned one would not.
    multiprocessing.set_start_method("fork", force=True)
    # The scorer reports a failed or slow command at INFO.
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    cdm: Any = importlib.import_module("src.metrics.cdm.cdm")
    cdm.latex2bbox_color = counted(cdm.latex2bbox_color, log)


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _image_of(sample_id: str) -> str:
    """The page of a sample, as the scorer reads its identifier."""
    if sample_id.endswith((".jpg", ".png")):
        return sample_id
    return "_".join(sample_id.split("_")[:-1])


def _read(path: Path) -> Any:
    return json.loads(path.read_text("utf-8"))


def _attributes(metric_result: Mapping[str, Any]) -> dict[str, Any]:
    """The scorer's per-attribute figures, ``{kind: {value: {metric: figure}}}``."""
    attributes: dict[str, dict[str, dict[str, float]]] = {}
    for element, names in METRICS.items():
        found = cast("dict[str, Any]", metric_result.get(element, {}))
        page: dict[str, Any] = found.get("page") or {}
        for theirs, (name, unit) in names.items():
            for label, figure in cast("dict[str, Any]", page.get(theirs, {})).items():
                value = _finite(figure)
                if label == "ALL" or value is None:
                    continue
                kind, colon, rest = label.partition(": ")
                # A label without a kind is one of the page's special issues.
                kind, rest = (kind, rest) if colon else ("special_issue", label)
                values = attributes.setdefault(kind, {}).setdefault(rest, {})
                values[name] = value * unit
    return attributes


def _pages_with(ground_truth: Sequence[Any], category: str) -> set[str]:
    return {
        Path(page["page_info"]["image_path"]).name
        for page in ground_truth
        for item in page.get("layout_dets", [])
        if item.get("category_type") == category and not item.get("ignore", False)
    }


def _pages(
    result: Path, save_name: str, ground_truth: Sequence[Any], cdm: bool
) -> dict[str, dict[str, float]]:
    """Each page's figures, as the scorer averages them over a page: edit
    distance weighted by length, tables and formulas by their mean, a page whose
    tables or formulas were all missed counting 0."""
    pages: dict[str, dict[str, float]] = {
        Path(page["page_info"]["image_path"]).name: {} for page in ground_truth
    }
    for element in ("text_block", "reading_order"):
        name, _ = METRICS[element]["Edit_dist"]
        file = result / f"{save_name}_{element}_per_page_edit.json"
        if file.is_file():
            for image, figure in _read(file).items():
                if (value := _finite(figure)) is not None and image in pages:
                    pages[image][name] = value
    wanted = [("table", "table", METRICS["table"])]
    if cdm:
        wanted.append(
            ("display_formula", "equation_isolated", METRICS["display_formula"])
        )
    for element, category, names in wanted:
        samples = _read(result / f"{save_name}_{element}_result.json")
        for theirs, (name, unit) in names.items():
            found: dict[str, list[float]] = {
                image: [] for image in _pages_with(ground_truth, category)
            }
            for sample in samples:
                value = _finite(sample.get("metric", {}).get(theirs))
                if value is not None:
                    found.setdefault(_image_of(sample["img_id"]), []).append(value)
            for image, values in found.items():
                if image in pages:
                    mean = sum(values) / len(values) if values else 0.0
                    pages[image][name] = mean * unit
    return pages


def _fallbacks(stage_execution: Mapping[str, Any]) -> dict[str, int]:
    """The run summary's fallback, timeout and error counts."""
    match = cast("dict[str, Any]", stage_execution.get("page_match", {}))
    counts = {
        f"page_match_{reason}": int(found["count"])
        for reason, found in match.get("fallbacks", {}).items()
    }
    metrics = cast("dict[str, Any]", stage_execution.get("metrics", {}))
    for element in metrics.values():
        for metric, debug in element.items():
            for kind in ("timeout", "error", "exception"):
                key = f"{metric.lower()}_{kind}"
                counts[key] = counts.get(key, 0) + int(debug[f"{kind}_case_count"])
    return counts


def read_results(
    work: Path, save_name: str, ground_truth: Path, *, cdm: bool
) -> dict[str, Any]:
    """What the scorer wrote under ``work``."""
    result = work / "result"
    summary_file = result / f"{save_name}_run_summary.json"
    if not summary_file.is_file():
        # The scorer goes on, and exits 0, if it cannot build its summary.
        raise SystemExit("the scorer wrote no run summary; its output says why")
    summary = _read(summary_file)
    notebook = summary["notebook_metric_summary"]
    metrics = {
        name: value
        for theirs, name in NOTEBOOK.items()
        if (value := _finite(notebook["metrics"][theirs]["notebook_value"])) is not None
    }
    pages: Sequence[Any] = _read(ground_truth)
    return {
        "overall": _finite(notebook["overall_notebook"]),
        "metrics": metrics,
        "attributes": _attributes(_read(result / f"{save_name}_metric_result.json")),
        "pages": _pages(result, save_name, pages, cdm),
        "fallbacks": _fallbacks(summary["stage_execution"]),
    }


def _commit() -> str | None:
    """The commit the installed scorer was built from, if it was installed."""
    try:
        written = metadata.distribution("omnidocbench-eval").read_text(
            "direct_url.json"
        )
    except metadata.PackageNotFoundError:
        return None
    if written is None:
        return None
    return json.loads(written).get("vcs_info", {}).get("commit_id")


def _pins() -> dict[str, str]:
    pins = {"python": ".".join(map(str, sys.version_info[:3]))}
    for name in PINNED:
        try:
            pins[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            pins[name] = "absent"
    return pins


def score(arguments: argparse.Namespace) -> None:
    if arguments.scorer is not None:
        sys.path.insert(0, str(arguments.scorer))
    scorer: Any = importlib.import_module("src")
    if arguments.scorer and not Path(scorer.__file__).is_relative_to(arguments.scorer):
        raise SystemExit(f"the scorer was not imported from {arguments.scorer}")
    ground_truth: Path = arguments.ground_truth.resolve()
    predictions: Path = arguments.predictions.resolve()
    work: Path = arguments.work.resolve()
    output: Path = arguments.output.resolve()
    work.mkdir(parents=True, exist_ok=True)
    config = configuration(
        ground_truth, predictions, cdm=arguments.cdm, workers=arguments.workers
    )
    # JSON is YAML, which is what the scorer reads.
    config_file = work / "config.yaml"
    config_file.write_text(json.dumps(config, indent=2), encoding="utf-8")
    renders = work / "renders.jsonl"
    if arguments.cdm:
        _count_renders(renders)
    os.chdir(work)
    importlib.import_module("src.cli").main(["--config", str(config_file)])

    answer = read_results(
        work, f"{predictions.name}_quick_match", ground_truth, cdm=arguments.cdm
    )
    recorded = config["end2end_eval"]
    del recorded["dataset"]["ground_truth"], recorded["dataset"]["prediction"]
    answer |= {
        "commit": _commit(),
        "cdm": arguments.cdm,
        "configuration": {**recorded, "cdm": arguments.cdm},
        "pins": _pins(),
        "formula_renders": render_counts(renders) if arguments.cdm else None,
    }
    output.write_text(json.dumps(answer, allow_nan=False), encoding="utf-8")


def stage(arguments: argparse.Namespace) -> None:
    """Copy the installed scorer's package and this file into ``directory``, to
    mount into the image of C115, and write the scorer's commit to a file, so
    that nothing the scorer prints is taken for it."""
    directory: Path = arguments.directory
    scorer: Any = importlib.import_module("src")
    shutil.copytree(
        Path(scorer.__file__).parent,
        directory / "src",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copyfile(__file__, directory / "driver.py")
    arguments.output.write_text(f"{_commit()}\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    staged = commands.add_parser("stage")
    staged.add_argument("directory", type=Path)
    staged.add_argument("--output", type=Path, required=True)
    staged.set_defaults(run=stage)
    scored = commands.add_parser("score")
    scored.add_argument("--ground-truth", type=Path, required=True)
    scored.add_argument("--predictions", type=Path, required=True)
    scored.add_argument("--work", type=Path, required=True)
    scored.add_argument("--output", type=Path, required=True)
    scored.add_argument("--scorer", type=Path, help="import the scorer from here")
    scored.add_argument("--cdm", action="store_true")
    scored.add_argument("--workers", type=int, default=1)
    scored.set_defaults(run=score)
    arguments = parser.parse_args(argv)
    arguments.run(arguments)


if __name__ == "__main__":
    main()
