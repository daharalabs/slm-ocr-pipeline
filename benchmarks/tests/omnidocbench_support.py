"""The OmniDocBench-format fixture (C125), and predictions written from its
ground truth."""

import json
from pathlib import Path
from typing import Any

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "omnidocbench"

# Page furniture (C22), which the pipeline's Markdown leaves out.
_FURNITURE = frozenset({"page_number", "header", "footer", "page_footnote"})


def ground_truth(dataset: Path = FIXTURE) -> list[dict[str, Any]]:
    return json.loads((dataset / "OmniDocBench.json").read_text("utf-8"))


def page_names(dataset: Path = FIXTURE) -> list[str]:
    return [page["page_info"]["image_path"] for page in ground_truth(dataset)]


def _markdown(annotation: dict[str, Any]) -> str:
    match annotation["category_type"]:
        case "title":
            return f"# {annotation['text']}"
        case "equation_isolated":
            return annotation["latex"]
        case "table":
            return annotation["html"]
        case _:
            return annotation["text"]


def perfect_predictions(directory: Path, dataset: Path = FIXTURE) -> None:
    """A prediction for each page that says what its ground truth says, in
    reading order, as ``<image name without extension>.md``."""
    directory.mkdir(parents=True, exist_ok=True)
    for page in ground_truth(dataset):
        written = [
            _markdown(annotation)
            for annotation in sorted(page["layout_dets"], key=lambda a: a["order"])
            if annotation["category_type"] not in _FURNITURE
        ]
        name = page["page_info"]["image_path"]
        (directory / f"{name[:-4]}.md").write_text(
            "\n\n".join(written) + "\n", encoding="utf-8"
        )
