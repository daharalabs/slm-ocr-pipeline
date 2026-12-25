"""Every field of the configuration changes what a parse does, or is refused
(P2).

What is compared is what the pipeline did: what reached the layout model and how
it was built, what was sent and what came back. Never the report's copy of the
configuration, which every field changes whether or not anything reads it.
"""

import asyncio
import base64
import json
import time
import weakref
from collections.abc import Iterator, Mapping
from io import BytesIO
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from PIL import Image
from pydantic import BaseModel, SecretStr, ValidationError

from pipeline_support import StandInLayout, completion
from slm_ocr.pipeline import layout_onnx
from slm_ocr.pipeline.config import PipelineConfig
from slm_ocr.pipeline.documents import Document, PageImage
from slm_ocr.pipeline.layout import Region
from slm_ocr.pipeline.parsing import Pipeline

pytestmark = pytest.mark.anyio

# The real one: each observation wraps it, and not the wrapper before it.
RENDER = Document.render

# An A4 page upright, then a Letter page on its side: at 72 DPI, 595 x 842 and
# 792 x 612 pixels.
TWO_SIZES = (Path(__file__).parent / "documents" / "two-sizes.pdf").read_bytes()


def region(
    label: str, box: tuple[float, float, float, float], order: int, score: float = 0.9
) -> Region:
    return Region(label=label, box=box, score=score, order=order)


# Each pair or region is there for one threshold to tell apart.
REGIONS = {
    1: [
        # Two boxes of one label, with an intersection over union of 0.5.
        region("text", (10, 10, 110, 60), 0),
        region("text", (43, 10, 143, 60), 1),
        # Two of two labels, likewise.
        region("text", (10, 100, 110, 150), 2),
        region("table", (43, 100, 143, 150), 3),
        # One that lies 70 % inside another.
        region("text", (10, 200, 210, 300), 4),
        region("text", (140, 250, 240, 290), 5),
        # A list of references that holds 70 % of an entry.
        region("reference", (10, 350, 210, 450), 6),
        region("reference_content", (140, 360, 240, 440), 7),
        region("text", (10, 500, 110, 540), 8, score=0.4),
        # A picture over 35 % of a portrait page.
        region("image", (0, 545, 595, 842), 9),
    ],
    2: [
        region("text", (10, 10, 200, 60), 0),
        # A picture over 68 % of a landscape page.
        region("image", (250, 0, 792, 612), 1),
    ],
}

BASE: dict[str, Any] = {
    "engine": {"base_url": "http://engine:8000", "model": "test/recogniser"},
    "recognition": {"profile": "glm-ocr"},
    "documents": {"dpi": 72},
}

# For each field, what is changed to and which part of what was seen has to
# change with it.
CASES: dict[str, tuple[object, str]] = {
    "engine.base_url": ("http://elsewhere:8000", "requests"),
    "engine.model": ("another/recogniser", "requests"),
    "engine.headers": ({"X-Tag": SecretStr("tag")}, "requests"),
    "engine.read_timeout": (30, "requests"),
    "engine.overall_timeout": (0.05, "outcome"),  # The engine takes 0.1 s.
    "recognition.profile": ("qwen3.5-4b", "requests"),
    "recognition.crop_margin": (5, "requests"),
    "recognition.max_tokens": (99, "requests"),
    "documents.max_document_bytes": (100, "outcome"),  # TWO_SIZES is larger.
    "documents.max_pages": (1, "outcome"),
    "documents.dpi": (100, "page_sizes"),
    "documents.max_long_side": (400, "page_sizes"),
    "layout.label_mappings": (
        {"reference": {"element_type": "formula", "kind": "formula"}},
        "result",
    ),
    "layout.score_threshold": (0.5, "result"),
    "layout.label_score_thresholds": ({"text": 0.95}, "result"),
    "layout.duplicate_iou_same_label": (0.4, "result"),
    "layout.duplicate_iou_other_label": (0.4, "result"),
    "layout.reference_containment": (0.6, "result"),
    "layout.containment": (0.6, "result"),
    "layout.max_image_area_landscape": (0.5, "result"),
    "layout.max_image_area_portrait": (0.3, "result"),
    "layout.threads": (3, "detector"),
    "shape": ("single-stage", "requests"),
    "concurrency": (2, "peak"),
    "page_images": (1, "page_images"),
    "models_dir": (Path("/elsewhere"), "detector"),
}


def fields(model: type[BaseModel], prefix: str = "") -> Iterator[str]:
    """Every field under ``model``, by its path."""
    for name, info in model.model_fields.items():
        inner = info.annotation
        if isinstance(inner, type) and issubclass(inner, BaseModel):
            yield from fields(inner, f"{prefix}{name}.")
        else:
            yield prefix + name


SINGLE_STAGE_BASE: dict[str, Any] = BASE | {"shape": "single-stage"}

# A single-stage pipeline detects no layout and crops nothing, so it refuses
# what would configure that.
REFUSED_BY_SINGLE_STAGE = [
    path
    for path in CASES
    if path.startswith("layout.") or path in ("models_dir", "recognition.crop_margin")
]

# Every other field, from the single-stage base.
SINGLE_STAGE_CASES: dict[str, tuple[object, str]] = {
    path: case for path, case in CASES.items() if path not in REFUSED_BY_SINGLE_STAGE
} | {
    "shape": ("two-stage", "requests"),
    # The document's two pages are all there is to have in flight.
    "concurrency": (1, "peak"),
}


def changed(path: str, value: object, base: Mapping[str, Any] = BASE) -> dict[str, Any]:
    """``base`` with the field at ``path`` set to ``value``."""
    config: dict[str, Any] = {
        key: dict(cast("Mapping[str, Any]", part)) if isinstance(part, dict) else part
        for key, part in base.items()
    }
    *parents, name = path.split(".")
    part = config
    for parent in parents:
        part = part.setdefault(parent, {})
    part[name] = value
    return config


def image_size(data_url: str) -> tuple[int, int]:
    data = base64.b64decode(data_url.partition(",")[2])
    return Image.open(BytesIO(data)).size


async def observed(
    config: Mapping[str, Any], monkeypatch: pytest.MonkeyPatch
) -> dict[str, object]:
    """What a parse of ``TWO_SIZES`` under ``config`` did."""
    detectors: list[tuple[object, ...]] = []
    page_sizes: dict[int, tuple[int, int]] = {}

    class Detector(StandInLayout):
        def __init__(
            self, models_dir: Path | None = None, *, threads: int | None = None
        ) -> None:
            detectors.append((models_dir, threads))
            super().__init__(REGIONS)

        def detect(self, page_image: PageImage) -> list[Region]:
            time.sleep(0.1)  # So that the next page is rasterised meanwhile.
            return super().detect(page_image)

    monkeypatch.setattr(layout_onnx, "OnnxLayoutDetector", Detector)

    alive: set[int] = set()
    most_alive = 0

    def tracked(document: Document, number: int) -> PageImage:
        nonlocal most_alive
        page_image = RENDER(document, number)
        page_sizes[number] = page_image.image.size
        alive.add(number)
        most_alive = max(most_alive, len(alive))
        weakref.finalize(page_image.image, alive.discard, number)
        time.sleep(0.1)  # So that two pages are held at once, if they may be.
        return page_image

    monkeypatch.setattr(Document, "render", tracked)

    requests: list[str] = []
    in_flight = peak = 0

    async def engine(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak
        body = json.loads(request.content)
        [message] = body.pop("messages")
        image, prompt = message["content"]
        sent = {
            "url": str(request.url),
            "tag": request.headers.get("X-Tag"),
            "timeouts": request.extensions["timeout"],
            "image": image_size(image["image_url"]["url"]),
            "media": image["image_url"]["url"].partition(";")[0],
            "prompt": prompt["text"],
            "body": body,
        }
        requests.append(json.dumps(sent, sort_keys=True))
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.1)
        in_flight -= 1
        return httpx.Response(200, json=completion("read"))

    async with Pipeline(
        PipelineConfig.model_validate(config), transport=httpx.MockTransport(engine)
    ) as pipeline:
        parse = await pipeline.parse(TWO_SIZES)

    return {
        "detector": detectors,
        "page_sizes": page_sizes,
        "requests": sorted(requests),
        "outcome": (parse.outcome, parse.error),
        "result": parse.result,
        "peak": peak,
        "page_images": most_alive,
    }


def test_every_field_of_the_configuration_has_a_case() -> None:
    assert set(CASES) == set(fields(PipelineConfig))


@pytest.mark.parametrize("path", CASES)
async def test_changing_a_field_changes_what_a_parse_does(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    value, part = CASES[path]

    before = await observed(BASE, monkeypatch)
    after = await observed(changed(path, value), monkeypatch)

    assert before[part] != after[part]


@pytest.mark.parametrize("path", SINGLE_STAGE_CASES)
async def test_changing_a_field_of_a_single_stage_pipeline_changes_what_it_does(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    value, part = SINGLE_STAGE_CASES[path]

    before = await observed(SINGLE_STAGE_BASE, monkeypatch)
    after = await observed(changed(path, value, SINGLE_STAGE_BASE), monkeypatch)

    assert before[part] != after[part]


@pytest.mark.parametrize("path", REFUSED_BY_SINGLE_STAGE)
def test_a_single_stage_pipeline_refuses_what_it_would_not_use(path: str) -> None:
    value, _ = CASES[path]
    config = changed(path, value, SINGLE_STAGE_BASE)

    with pytest.raises(ValidationError, match=f"single-stage.*{path}"):
        PipelineConfig.model_validate(config)
