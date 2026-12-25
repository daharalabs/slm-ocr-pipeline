"""What the throughput runner's tests share: a dataset of made-up pages, and the
figures of a result file worked out again from its per-page records."""

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PIL import Image

from omnidocbench_support import FIXTURE


def image_dataset(directory: Path, count: int) -> Path:
    """A dataset of ``count`` small images, each unlike the others, in
    OmniDocBench's format."""
    images = directory / "images"
    images.mkdir(parents=True)
    names = [f"page{number:03d}.png" for number in range(count)]
    for number, name in enumerate(names):
        Image.new("RGB", (32, 32), (number % 256, number // 256, 128)).save(
            images / name
        )
    ground_truth = [{"page_info": {"image_path": name}} for name in names]
    (directory / "OmniDocBench.json").write_text(json.dumps(ground_truth))
    (directory / "dataset.json").write_bytes((FIXTURE / "dataset.json").read_bytes())
    return directory


def the_one_result(directory: Path) -> dict[str, Any]:
    (path,) = directory.glob("*/*/*.json")
    return json.loads(path.read_text("utf-8"))


def nearest_rank(values: Sequence[float], percent: int) -> float:
    return sorted(values)[math.ceil(percent * len(values) / 100) - 1]
