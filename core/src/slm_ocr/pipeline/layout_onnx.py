"""**Layout detection** with PP-DocLayoutV3 on ONNX Runtime's CPU provider (C17).

The model is the official ONNX export. It takes a page image resized to 800 by
800 and returns one row for each of its 300 best guesses, ``[label, score, x0,
y0, x1, y1, order]``, with the box in the page image's pixels and ``order`` the
guess's place in the reading order. Thresholds and the removal of duplicate and
nested boxes are ``slm_ocr.pipeline.layout``'s.

ONNX Runtime is reached through this module only: it is the one place that
imports it, and what needs the module itself takes it from here.
"""

import os
import sys
import warnings
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from slm_ocr.pipeline import models
from slm_ocr.pipeline.documents import PageImage
from slm_ocr.pipeline.layout import Region

# ONNX Runtime's official builds send telemetry to Microsoft over HTTPS unless
# this is set before it starts. A parse contacts no host but the engine (C18),
# so it is set here, whatever it was, before the import. That is too late if the
# process has imported ONNX Runtime already without it: then it is told.
_started_with_telemetry = "onnxruntime" in sys.modules and os.environ.get(
    "ORT_DISABLE_TELEMETRY", ""
).strip().lower() not in {"1", "true", "yes", "on", "y"}  # What it takes as true.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

# Only once the variable is set. The alias exports it.
import onnxruntime as onnxruntime  # noqa: E402

if _started_with_telemetry:
    warnings.warn(
        "ONNX Runtime was imported before slm_ocr.pipeline.layout_onnx without "
        "ORT_DISABLE_TELEMETRY set, so its telemetry is already running in this "
        "process. Set ORT_DISABLE_TELEMETRY=1 before the process starts.",
        RuntimeWarning,
        stacklevel=2,
    )

INPUT_SIZE = 800
"""The side of the square the model reads a page at."""


def preprocess(image: Image.Image) -> dict[str, NDArray[np.float32]]:
    """What the model takes for an RGB ``image``: the image at 800 by 800 with
    its channels in [0, 1], and the factors by which it was scaled."""
    width, height = image.size
    resized = image.resize((INPUT_SIZE, INPUT_SIZE), Image.Resampling.BICUBIC)
    pixels = np.asarray(resized, dtype=np.float32).transpose(2, 0, 1) / np.float32(255)
    return {
        "image": pixels[np.newaxis],
        "im_shape": np.array([[INPUT_SIZE, INPUT_SIZE]], dtype=np.float32),
        "scale_factor": np.array(
            [[INPUT_SIZE / height, INPUT_SIZE / width]], dtype=np.float32
        ),
    }


def read_labels(configuration: str) -> tuple[str, ...]:
    """The names of the model's labels, in the order of their numbers, from the
    ``label_list`` of its ``inference.yml``."""
    lines = iter(configuration.splitlines())
    for line in lines:
        if line == "label_list:":
            break
    labels: list[str] = []
    for line in lines:
        if not line.startswith("- "):
            break
        labels.append(line.removeprefix("- ").strip())
    if not labels:
        raise ValueError("the model's configuration has no label_list")
    return tuple(labels)


def read_regions(rows: NDArray[np.float32], labels: Sequence[str]) -> list[Region]:
    """The regions in the model's output ``rows``, in the model's reading order.

    The model can give rows one place in the order: they are the same guess
    scored for several labels. The better score comes first, and each region
    gets a place of its own.
    """
    # The last key sorts first: the model's order, then the higher score.
    ranked = rows[np.lexsort((-rows[:, 1], rows[:, 6]))]
    return [
        Region(
            label=labels[int(label)],
            box=(float(x0), float(y0), float(x1), float(y1)),
            score=float(score),
            order=order,
        )
        for order, (label, score, x0, y0, x1, y1, _) in enumerate(ranked)
    ]


class OnnxLayoutDetector:
    """PP-DocLayoutV3, loaded once. It implements ``LayoutDetector``.

    It holds one ONNX Runtime session, which threads may share.
    """

    def __init__(
        self, models_dir: Path | None = None, *, threads: int | None = None
    ) -> None:
        """Load the model from ``models_dir`` (see ``models.models_dir``), on
        ``threads`` threads, or as many as ONNX Runtime chooses.

        Raises ``models.MissingWeightsError`` if the weights are not there.
        Nothing is downloaded.
        """
        directory = models.check_layout_model(models_dir)
        self._labels = read_labels(
            (directory / "inference.yml").read_text(encoding="utf-8")
        )
        # In a process that imported ONNX Runtime before this module set the
        # variable, this stops the non-essential events from here on, and no
        # more: the uploader, the device identifier and what it has already
        # queued stay. Only the variable, set before the import, prevents those.
        onnxruntime.disable_telemetry_events()
        options = onnxruntime.SessionOptions()
        if threads is not None:
            options.intra_op_num_threads = threads
        self._session = onnxruntime.InferenceSession(
            str(directory / "inference.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        # The rows; the masks and the count the model also returns are not read.
        self._rows = self._session.get_outputs()[0].name

    def detect(self, page_image: PageImage) -> list[Region]:
        [rows] = self._session.run([self._rows], preprocess(page_image.image))
        return read_regions(rows, self._labels)
