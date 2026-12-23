"""The PP-DocLayoutV3 adapter, without the weights: what goes into the model and
how its output is read.

``test_pipeline_layout_model.py`` runs the adapter with the weights.
"""

import importlib
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray
from PIL import Image

from layout_model_support import environment_of_a_user
from slm_ocr.pipeline import layout_onnx, models
from slm_ocr.pipeline.layout import LayoutConfig, Region, postprocess


def test_a_page_image_goes_in_at_800_by_800_scaled_to_0_and_1() -> None:
    image = Image.new("RGB", (400, 200), (255, 0, 0))
    image.paste((0, 0, 255), (200, 0, 400, 200))

    feeds = layout_onnx.preprocess(image)

    assert sorted(feeds) == ["im_shape", "image", "scale_factor"]
    assert {value.dtype for value in feeds.values()} == {np.dtype(np.float32)}
    pixels = feeds["image"]
    assert pixels.shape == (1, 3, 800, 800)
    # Red on the left, blue on the right, the channels in red, green, blue order.
    assert pixels[0, :, 400, 100].tolist() == [1.0, 0.0, 0.0]
    assert pixels[0, :, 400, 700].tolist() == [0.0, 0.0, 1.0]
    # Just left of the edge, bicubic resampling mixes in 0.80 of the red and 0.20
    # of the blue; bilinear would mix 0.75 and 0.25 (191 and 64 of 255).
    assert (pixels[0, :, 400, 399] * 255).round().tolist() == [203.0, 0.0, 52.0]
    assert feeds["im_shape"].tolist() == [[800.0, 800.0]]
    # The height's factor, then the width's.
    assert feeds["scale_factor"].tolist() == [[4.0, 2.0]]


def test_the_labels_are_those_listed_under_label_list() -> None:
    text = (
        "draw_threshold: 0.5\n"
        "label_list:\n"
        "- abstract\n"
        "- chart\n"
        "Hpi:\n"
        "  backend_configs:\n"
        "- not a label\n"
    )

    assert layout_onnx.read_labels(text) == ("abstract", "chart")


@pytest.mark.parametrize("text", ["", "label_list:\nHpi:\n"])
def test_a_configuration_that_lists_no_label_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="label_list"):
        layout_onnx.read_labels(text)


def _rows(*rows: tuple[float, ...]) -> NDArray[np.float32]:
    """Rows of ``[label, score, x0, y0, x1, y1, order]``."""
    return np.array(rows, dtype=np.float32)


LABELS = ("text", "table", "header", "header_image")


def test_a_row_becomes_a_region_with_its_label_box_and_score() -> None:
    regions = layout_onnx.read_regions(_rows((1, 0.75, 1, 2, 3, 4, 7)), LABELS)

    assert regions == [Region(label="table", box=(1, 2, 3, 4), score=0.75, order=0)]


def test_regions_are_in_the_order_the_model_predicts() -> None:
    rows = _rows(
        (0, 0.9, 0, 0, 1, 1, 20),
        (1, 0.8, 0, 0, 2, 2, 5),
        (0, 0.7, 0, 0, 3, 3, 12),
    )

    regions = layout_onnx.read_regions(rows, LABELS)

    assert [region.box[2] for region in regions] == [2, 3, 1]
    assert [region.order for region in regions] == [0, 1, 2]


def test_rows_of_one_place_in_the_order_get_places_of_their_own() -> None:
    # One query of the model, scored for two labels.
    rows = _rows(
        (3, 0.4, 0, 0, 1, 1, 9),
        (2, 0.5, 0, 0, 1, 1, 9),
    )

    regions = layout_onnx.read_regions(rows, LABELS)

    assert [region.label for region in regions] == ["header", "header_image"]
    assert [region.order for region in regions] == [0, 1]


def test_the_models_rows_read_and_post_processed_give_what_is_kept() -> None:
    rows = _rows(
        # A header the model scores under two labels, as one guess.
        (2, 0.49, 100, 10, 500, 60, 3),
        (3, 0.51, 100, 10, 500, 60, 3),
        (1, 0.90, -5, 400, 900, 700, 9),
        (0, 0.95, 100, 100, 800, 300, 5),
        # Under the threshold.
        (0, 0.20, 100, 800, 800, 900, 12),
    )

    regions = postprocess(
        layout_onnx.read_regions(rows, LABELS), (1000, 1000), LayoutConfig()
    )

    assert [(region.label, region.box) for region in regions] == [
        ("header_image", (100, 10, 500, 60)),
        ("text", (100, 100, 800, 300)),
        ("table", (0, 400, 900, 700)),
    ]


@pytest.mark.parametrize("set_to", [None, "0"], ids=["not set", "set to 0"])
def test_importing_the_adapter_starts_no_onnx_runtime_telemetry(
    tmp_path: Path, set_to: str | None
) -> None:
    # ONNX Runtime's official builds send telemetry over HTTPS unless told not
    # to, starting at import, and keep a device identifier and a queue of events
    # in the home directory when they do.
    environment = environment_of_a_user(tmp_path)
    if set_to is not None:
        environment["ORT_DISABLE_TELEMETRY"] = set_to

    run = subprocess.run(
        [sys.executable, "-c", "import slm_ocr.pipeline.layout_onnx"],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )

    assert [path.name for path in tmp_path.rglob("*") if path.is_file()] == []
    assert "ORT_DISABLE_TELEMETRY" not in run.stderr


@pytest.mark.parametrize(
    ("set_to", "warned"),
    [(None, True), ("0", True), ("1", False), (" True ", False)],
    ids=["not set", "set to 0", "set to 1", "set to True"],
)
def test_a_process_that_imported_onnx_runtime_first_is_told(
    tmp_path: Path, set_to: str | None, warned: bool
) -> None:
    environment = environment_of_a_user(tmp_path)
    # ONNX Runtime sends nothing when it detects a CI system, so importing it
    # before the adapter, as here, contacts no one.
    environment["CI"] = "1"
    if set_to is not None:
        environment["ORT_DISABLE_TELEMETRY"] = set_to

    run = subprocess.run(
        [
            sys.executable,
            "-c",
            "import onnxruntime; import slm_ocr.pipeline.layout_onnx",
        ],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )

    told = "Set ORT_DISABLE_TELEMETRY=1 before the process starts" in run.stderr
    assert told is warned, run.stderr


def test_the_warning_is_the_adapters_own_and_the_variable_is_set_all_the_same(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The adapter run again in this process, which has ONNX Runtime loaded, with
    # its telemetry off since the first import.
    monkeypatch.delenv("ORT_DISABLE_TELEMETRY", raising=False)

    with pytest.warns(RuntimeWarning, match="before the process starts"):
        importlib.reload(layout_onnx)

    assert os.environ["ORT_DISABLE_TELEMETRY"] == "1"


def test_without_the_weights_the_detector_names_the_fetch_command(
    tmp_path: Path,
) -> None:
    with pytest.raises(models.MissingWeightsError, match="slm-ocr models fetch"):
        layout_onnx.OnnxLayoutDetector(tmp_path)
