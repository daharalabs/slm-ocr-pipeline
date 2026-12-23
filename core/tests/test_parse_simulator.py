"""``slm-ocr parse`` as a process of its own, against the **simulator** and, in
two stages, with the real layout model: the milestone's exit evidence.

The simulator answers with what it was sent, so each element's text holds the
image its region was sent as. An image is long to echo, so the token limit is
raised well above what the largest answer takes (``MAX_TOKENS``).
"""

import base64
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from io import BytesIO
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from PIL import Image

from engine_server_support import (
    Answer,
    Asked,
    closed_port_url,
    engine_server,
)
from simulator_support import MODEL, Simulator, send
from slm_ocr.pipeline import cli, models
from slm_ocr.pipeline.documents import open_document
from slm_ocr.pipeline.profiles import load_profile
from slm_ocr.pipeline.recognition import crop_region
from slm_ocr.result import Element, ElementStatus, ElementType, Result

ROOT = Path(__file__).resolve().parents[2]
DOCUMENTS = Path(__file__).resolve().parent / "documents"
TEXT_PDF = DOCUMENTS / "text-page.pdf"
TEXT_PNG = DOCUMENTS / "text-page.png"

# The console script, beside the interpreter that runs the tests.
SLM_OCR = Path(sys.executable).with_name("slm-ocr")

# Far above the echo of the largest image the fixtures give, and well under the
# simulator's context window (`max-model-len` in simulator/config.yaml).
MAX_TOKENS = 1_000_000

_IMAGE = re.compile(r"data:image/png;base64,([A-Za-z0-9+/]+={0,2})")

_SCHEMA: Validator = Draft202012Validator(
    json.loads((ROOT / "contracts" / "result.v1.schema.json").read_text("utf-8"))
)


def slm_ocr_parse(
    *arguments: str, variables: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """``slm-ocr parse`` with ``arguments``, and with ``variables`` and no other
    variable that configures it, but for where the weights are."""
    environment = {
        name: value
        for name, value in os.environ.items()
        if name not in cli.VARIABLES or name == models.MODELS_DIR_VARIABLE
    }
    return subprocess.run(  # noqa: S603 - the project's own script
        [str(SLM_OCR), "parse", *arguments],
        env=environment | dict(variables or {}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=180,
    )


def engine_options(base_url: str, shape: str = "two-stage") -> list[str]:
    return [
        "--engine-url",
        base_url,
        "--model",
        MODEL,
        "--profile",
        "glm-ocr",
        "--shape",
        shape,
        "--max-tokens",
        str(MAX_TOKENS),
    ]


def checked(output: str) -> Result:
    """The result in ``output``, held to the schema and the semantic check."""
    _SCHEMA.validate(json.loads(output))
    return Result.model_validate_json(output)


def images_of(elements: Sequence[Element]) -> list[str]:
    """The image each element's text holds, as the simulator echoed it."""
    images: list[str] = []
    for element in elements:
        assert element.text is not None
        [image] = _IMAGE.findall(element.text)
        images.append(image)
    return images


def expected_size(element: Element, page: Image.Image) -> tuple[int, int]:
    """The size the region of ``element`` is sent at: cut out of ``page`` and
    resized as the profile says."""
    width, height = page.size
    x0, y0, x1, y1 = element.bounding_box
    # Rounded, so that a whole pixel that became a fraction and back stays whole.
    box = (
        round(x0 * width, 6),
        round(y0 * height, 6),
        round(x1 * width, 6),
        round(y1 * height, 6),
    )
    geometry = load_profile("glm-ocr").geometry
    return geometry.resized(*crop_region(page, box).size)


@pytest.mark.parametrize("shape", ["two-stage", "single-stage"])
@pytest.mark.parametrize("document", [TEXT_PDF, TEXT_PNG], ids=["pdf", "png"])
def test_a_parse_gives_a_result_in_which_each_element_has_its_own_image(
    document: Path, shape: str, layout_weights: Path, simulator: Simulator
) -> None:
    run = slm_ocr_parse(
        *engine_options(simulator.url, shape), "--report", str(document)
    )

    assert run.returncode == 0, run.stderr
    result = checked(run.stdout)
    elements = result.elements
    assert [e.status for e in elements] == [ElementStatus.SUCCEEDED] * len(elements)
    if shape == "single-stage":
        assert [e.bounding_box for e in elements] == [(0.0, 0.0, 1.0, 1.0)]
    else:
        assert {
            ElementType.TITLE,
            ElementType.SECTION_HEADING,
            ElementType.PARAGRAPH,
            ElementType.TABLE,
            ElementType.FORMULA,
        } <= {e.type for e in elements}

    page = open_document(document.read_bytes()).render(1).image
    images = images_of(elements)
    for element, image in zip(elements, images, strict=True):
        sent = Image.open(BytesIO(base64.b64decode(image)))
        assert sent.size == expected_size(element, page), element.id
    assert len(set(images)) == len(images)

    # The report is all that is written to standard error.
    [line] = run.stderr.splitlines()
    report = json.loads(line)
    assert report["profile"] == "glm-ocr"
    revision = models.LAYOUT_REVISION if shape == "two-stage" else None
    assert report["layout_model_revision"] == revision
    assert set(report["seconds"]) >= {"rasterise", "layout", "recognise", "total"}
    assert report["recognition_requests"] == len(elements)


@pytest.mark.parametrize(
    ("arguments", "variables"),
    [
        (["--engine-header", "X-Return-Error: 503"], {}),
        ([], {"SLM_OCR_ENGINE_HEADERS": "X-Return-Error: 503"}),
    ],
    ids=["header by flag", "header by variable"],
)
def test_a_parse_whose_every_request_fails_exits_1_with_no_result(
    arguments: list[str],
    variables: dict[str, str],
    layout_weights: Path,
    simulator: Simulator,
) -> None:
    run = slm_ocr_parse(
        *engine_options(simulator.url),
        *arguments,
        str(TEXT_PDF),
        variables=variables,
    )

    assert (run.returncode, run.stdout) == (1, ""), run.stderr
    assert run.stderr.startswith("slm-ocr: processing_failed: ")
    assert "status 503" in run.stderr


def test_a_parse_with_one_region_refused_exits_3_with_that_element_failed(
    layout_weights: Path, simulator: Simulator
) -> None:
    def forwarded_but_for_the_first(number: int, asked: Asked) -> Answer:
        if number == 0:
            return (400, {}, "")
        got = send(f"{simulator.url}{asked.path}", asked.json(), timeout=60)
        return (got.status, {"Content-Type": "application/json"}, got.body.decode())

    with engine_server(forwarded_but_for_the_first) as engine:
        run = slm_ocr_parse(*engine_options(engine.base_url), str(TEXT_PDF))

    assert run.returncode == 3, run.stderr
    elements = checked(run.stdout).elements
    [failed] = [e for e in elements if e.status is ElementStatus.FAILED]
    assert failed.error is not None
    assert failed.error.message == "the engine rejected the request with status 400"
    assert failed.text is None
    read = [e for e in elements if e is not failed]
    assert [e.status for e in read] == [ElementStatus.SUCCEEDED] * len(read)
    assert len(images_of(read)) == len(read) == engine.served - 1


def test_waiting_for_a_ready_engine_goes_on_to_the_parse(
    layout_weights: Path, simulator: Simulator
) -> None:
    run = slm_ocr_parse(
        *engine_options(simulator.url), "--wait-ready", "5", str(TEXT_PDF)
    )

    assert run.returncode == 0, run.stderr
    assert checked(run.stdout).elements


def test_waiting_for_an_engine_that_is_not_there_exits_1_after_the_wait(
    layout_weights: Path,
) -> None:
    started = time.monotonic()

    run = slm_ocr_parse(
        *engine_options(closed_port_url()), "--wait-ready", "5", str(TEXT_PDF)
    )

    # The client asks each second, and gives up when the next would be too late.
    assert time.monotonic() - started >= 4
    assert (run.returncode, run.stdout) == (1, ""), run.stderr
    assert run.stderr.startswith("slm-ocr: the engine was not ready within 5 s: ")
