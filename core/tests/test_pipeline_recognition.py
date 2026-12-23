"""Cropping, and the engine-backed recogniser: what it sends and what comes back,
against ``httpx.MockTransport`` and against the **simulator**."""

import asyncio
import base64
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, get_args

import httpx
import pytest
from PIL import Image
from pydantic import BaseModel

from simulator_support import MODEL, Simulator
from slm_ocr.engine import EngineClient, RetryPolicy, Timeouts
from slm_ocr.pipeline.documents import open_document
from slm_ocr.pipeline.engine_recogniser import EngineRecogniser
from slm_ocr.pipeline.profiles import (
    RecogniserProfile,
    load_profile,
    parse_profile,
)
from slm_ocr.pipeline.recognition import (
    RecognisedText,
    Recogniser,
    Recognition,
    RecognitionFailure,
    RecognitionKind,
    RegionRef,
    crop_region,
)
from slm_ocr.result import ElementType, TextFormat

pytestmark = pytest.mark.anyio

DOCUMENTS = Path(__file__).resolve().parent / "documents"
PROFILES = ["glm-ocr", "qwen3.5-4b"]


@pytest.fixture(scope="module")
def page() -> Image.Image:
    data = (DOCUMENTS / "text-page.pdf").read_bytes()
    return open_document(data).render(1).image


def test_a_crop_holds_the_pixels_of_its_box(page: Image.Image) -> None:
    # A box that covers part of a pixel takes the whole of it.
    crop = crop_region(page, (100.4, 200.6, 500.2, 260.9))

    assert crop.size == (401, 61)
    assert crop.mode == "RGB"
    assert crop.tobytes() == page.crop((100, 200, 501, 261)).tobytes()


def test_the_margin_is_added_around_the_box(page: Image.Image) -> None:
    assert crop_region(page, (100, 200, 500, 260), margin=10).size == (420, 80)


# The page is 1,653 x 2,339 px: A4 at 200 DPI.
@pytest.mark.parametrize(
    ("box", "margin", "inside"),
    [
        ((-20, -5, 300, 40.5), 0, (0, 0, 300, 41)),
        ((0, 0, 300, 40), 12, (0, 0, 312, 52)),
        ((1600, 2300, 9999, 9999), 0, (1600, 2300, 1653, 2339)),
        ((1600, 2300, 1653, 2339), 50, (1550, 2250, 1653, 2339)),
    ],
    ids=["past the top left", "margin at a corner", "past the far edges", "margin"],
)
def test_a_crop_stays_inside_the_page(
    page: Image.Image,
    box: tuple[float, float, float, float],
    margin: int,
    inside: tuple[int, int, int, int],
) -> None:
    assert page.size == (1653, 2339)

    crop = crop_region(page, box, margin=margin)

    assert crop.size == (inside[2] - inside[0], inside[3] - inside[1])
    assert crop.tobytes() == page.crop(inside).tobytes()


# Empty, inverted, left of the page and right of it. A margin around any of
# them would hold pixels of the page; the box still holds none.
@pytest.mark.parametrize("margin", [0, 10, 60])
@pytest.mark.parametrize(
    "box",
    [(10, 10, 10, 20), (20, 10, 10, 20), (-20, 10, -10, 20), (1660, 10, 1700, 20)],
)
def test_a_box_that_covers_no_pixel_is_a_bug(
    page: Image.Image, box: tuple[float, float, float, float], margin: int
) -> None:
    with pytest.raises(ValueError, match="covers no pixel"):
        crop_region(page, box, margin=margin)


@dataclass
class Sent:
    """One request, as the engine gets it."""

    body: dict[str, Any]
    media_type: str
    image: Image.Image

    @property
    def fields(self) -> dict[str, Any]:
        return {k: v for k, v in self.body.items() if k not in ("model", "messages")}

    @property
    def prompt(self) -> str:
        return self.body["messages"][0]["content"][1]["text"]


def read(request: httpx.Request) -> Sent:
    body = json.loads(request.content)
    url = body["messages"][0]["content"][0]["image_url"]["url"]
    header, encoded = url.split(",", 1)
    image = Image.open(BytesIO(base64.b64decode(encoded)))
    image.load()
    return Sent(body, header.removeprefix("data:").removesuffix(";base64"), image)


def completion(content: str = "Total", finish_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {"finish_reason": finish_reason, "message": {"content": content}}
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        },
    )


async def _no_wait(seconds: float) -> None:
    pass


def client(
    engine: Callable[[httpx.Request], httpx.Response], **options: Any
) -> EngineClient:
    return EngineClient(
        "http://engine",
        "test/recogniser",
        transport=httpx.MockTransport(engine),
        sleep=_no_wait,
        **options,
    )


async def recognise(
    recogniser: Recogniser,
    image: Image.Image,
    kind: RecognitionKind = RecognitionKind.TEXT,
    element_type: ElementType = ElementType.PARAGRAPH,
) -> Recognition:
    return await recogniser.recognise(
        recogniser.prepare(image),
        kind=kind,
        element_type=element_type,
        ref=RegionRef(1, 0),
    )


async def ask(
    profile: RecogniserProfile,
    image: Image.Image,
    kind: RecognitionKind = RecognitionKind.TEXT,
    element_type: ElementType = ElementType.PARAGRAPH,
    *,
    answer: str = "Total",
    max_tokens: int | None = None,
) -> tuple[Sent, Recognition]:
    """What a recogniser with ``profile`` sends for ``image``, and what it
    makes of ``answer``."""
    sent: list[Sent] = []

    def engine(request: httpx.Request) -> httpx.Response:
        sent.append(read(request))
        return completion(answer)

    async with client(engine) as to_engine:
        recogniser = EngineRecogniser(to_engine, profile, max_tokens=max_tokens)
        found = await recognise(recogniser, image, kind, element_type)
    [request] = sent
    return request, found


KINDS = [
    (RecognitionKind.TEXT, ElementType.PARAGRAPH),
    (RecognitionKind.TABLE, ElementType.TABLE),
    (RecognitionKind.FORMULA, ElementType.FORMULA),
    (RecognitionKind.PAGE, ElementType.OTHER),
]

# What each profile sends besides the model, the image and the prompt.
FIELDS: dict[str, dict[str, object]] = {
    "glm-ocr": {"temperature": 0.0, "max_tokens": 8192},
    "qwen3.5-4b": {
        "temperature": 0.0,
        "presence_penalty": 0.0,
        "repetition_penalty": 1.0,
        "chat_template_kwargs": {"enable_thinking": False},
        "max_tokens": 8192,
    },
}

PROMPTS = {
    "glm-ocr": {
        "text": "Text Recognition:",
        "table": "Table Recognition:",
        "formula": "Formula Recognition:",
        "page": "Text Recognition:",
    },
    "qwen3.5-4b": {
        "text": "Read the text in this image. Output only the text, exactly as "
        "printed.",
        "table": "Convert the table in this image to HTML, with colspan and rowspan "
        "for merged cells. Output only the HTML.",
        "formula": "Transcribe the formula in this image as LaTeX. Output only the "
        "LaTeX, without math delimiters.",
        "page": "Convert this page to Markdown, in reading order, with tables as "
        "Markdown tables and displayed formulas in LaTeX between $$ lines. Output "
        "only the Markdown.",
    },
}


@pytest.mark.parametrize(("kind", "element_type"), KINDS)
@pytest.mark.parametrize("name", PROFILES)
async def test_a_request_carries_what_its_profile_says(
    name: str, kind: RecognitionKind, element_type: ElementType, page: Image.Image
) -> None:
    crop = crop_region(page, (0, 0, 560, 280))

    sent, _ = await ask(load_profile(name), crop, kind, element_type)

    assert sent.body["model"] == "test/recogniser"
    assert sent.prompt == PROMPTS[name][kind]
    assert sent.fields == FIELDS[name]
    assert sent.media_type == "image/png"
    assert sent.image.format == "PNG"


@pytest.mark.parametrize(
    ("name", "size"), [("glm-ocr", (392, 56)), ("qwen3.5-4b", (672, 128))]
)
async def test_a_crop_is_sent_at_the_size_of_the_profiles_geometry(
    name: str, size: tuple[int, int], page: Image.Image
) -> None:
    crop = crop_region(page, (100.4, 200.6, 500.2, 260.9))
    assert crop.size == (401, 61)

    sent, _ = await ask(load_profile(name), crop)

    assert sent.image.size == size
    assert sent.image.mode == "RGB"


async def test_a_crop_on_the_grid_is_sent_pixel_for_pixel(page: Image.Image) -> None:
    crop = crop_region(page, (112, 196, 672, 476))

    sent, _ = await ask(load_profile("glm-ocr"), crop)

    assert sent.image.tobytes() == crop.tobytes()


async def test_the_configured_token_limit_replaces_the_profiles(
    page: Image.Image,
) -> None:
    sent, _ = await ask(load_profile("glm-ocr"), page, max_tokens=64)

    assert sent.fields["max_tokens"] == 64


# For each key of a profile: another value, and what to ask to see its effect.
@dataclass(frozen=True)
class Case:
    value: object
    kind: RecognitionKind = RecognitionKind.TEXT
    element_type: ElementType = ElementType.PARAGRAPH
    size: tuple[int, int] = (1000, 1000)
    answer: str = "Total"


CASES = {
    "max_tokens": Case(64),
    "table_format": Case("markdown", RecognitionKind.TABLE, ElementType.TABLE),
    "image_format": Case("jpeg"),
    "geometry.multiple": Case(64),
    "geometry.min_pixels": Case(100_000, size=(40, 40)),
    "geometry.max_pixels": Case(500_000),
    "sampling.temperature": Case(0.1),
    "sampling.top_p": Case(0.5),
    "sampling.top_k": Case(1),
    "sampling.min_p": Case(0.1),
    "sampling.presence_penalty": Case(0.5),
    "sampling.repetition_penalty": Case(1.1),
    "sampling.chat_template_kwargs.enable_thinking": Case(True),
    "prompts.text": Case("Read."),
    "prompts.table": Case("Read.", RecognitionKind.TABLE, ElementType.TABLE),
    "prompts.formula": Case("Read.", RecognitionKind.FORMULA, ElementType.FORMULA),
    "prompts.page": Case("Read.", RecognitionKind.PAGE, ElementType.OTHER),
}


def keys_of(model: type[BaseModel], prefix: str = "") -> Iterator[str]:
    """The dotted name of every setting of ``model``."""
    for name, field in model.model_fields.items():
        inner = [
            part
            for part in get_args(field.annotation) or (field.annotation,)
            if isinstance(part, type) and issubclass(part, BaseModel)
        ]
        if inner:
            yield from keys_of(inner[0], f"{prefix}{name}.")
        else:
            yield prefix + name


def test_every_key_of_a_profile_has_a_case() -> None:
    assert sorted(keys_of(RecogniserProfile)) == sorted(CASES)


@pytest.mark.parametrize("key", list(keys_of(RecogniserProfile)))
async def test_changing_a_key_of_a_profile_changes_what_it_does(key: str) -> None:
    case = CASES[key]
    keys = load_profile("qwen3.5-4b").model_dump()
    *tables, name = key.split(".")
    inner = keys
    for table in tables:
        inner = inner[table]
    assert inner[name] != case.value
    inner[name] = case.value
    image = Image.effect_noise(case.size, 50).convert("RGB")

    async def outcome(profile: RecogniserProfile) -> tuple[object, ...]:
        sent, found = await ask(
            profile,
            image,
            case.kind,
            case.element_type,
            answer=case.answer,
        )
        return sent.fields, sent.prompt, sent.media_type, sent.image.size, found

    before = await outcome(load_profile("qwen3.5-4b"))

    assert await outcome(parse_profile(keys, "changed")) != before


async def test_the_answer_is_normalised_for_the_element(page: Image.Image) -> None:
    profile = load_profile("glm-ocr")

    _, heading = await ask(
        profile,
        page,
        element_type=ElementType.SECTION_HEADING,
        answer="## **Methods**",
    )
    _, table = await ask(
        profile,
        page,
        RecognitionKind.TABLE,
        ElementType.TABLE,
        answer='```html\n<table onclick="x"><tr><td>1</td></tr></table>\n```',
    )

    assert heading == RecognisedText(text="Methods", attempts=1)
    assert table == RecognisedText(
        text="<table><tr><td>1</td></tr></table>",
        text_format=TextFormat.HTML,
        attempts=1,
    )


async def test_a_retried_request_counts_its_attempts(page: Image.Image) -> None:
    answers = iter([httpx.Response(503), httpx.Response(503), completion()])

    async with client(lambda request: next(answers)) as to_engine:
        found = await recognise(
            EngineRecogniser(to_engine, load_profile("glm-ocr")), page
        )

    assert found == RecognisedText(text="Total", attempts=3)


def answering(status: int, text: str = "") -> Callable[[httpx.Request], httpx.Response]:
    def engine(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=text)

    return engine


def raising(error: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def engine(request: httpx.Request) -> httpx.Response:
        raise error

    return engine


@pytest.mark.parametrize(
    ("engine", "cause", "attempts"),
    [
        (raising(httpx.ReadTimeout("slow")), "did not answer in time", 1),
        (answering(503), "unavailable: status 503", 4),
        (raising(httpx.ConnectError("refused")), "unavailable: ConnectError", 4),
        (answering(400, "SECRET"), "status 400", 1),
        (answering(200, "SECRET"), "not a chat", 1),
    ],
    ids=["timeout", "unavailable", "unreachable", "rejected", "malformed"],
)
async def test_an_engine_error_is_a_failure_that_names_its_cause(
    engine: Callable[[httpx.Request], httpx.Response],
    cause: str,
    attempts: int,
    page: Image.Image,
) -> None:
    async with client(engine) as to_engine:
        found = await recognise(
            EngineRecogniser(to_engine, load_profile("glm-ocr")), page
        )

    assert isinstance(found, RecognitionFailure)
    assert cause in found.message
    assert "SECRET" not in found.message
    assert found.attempts == attempts
    assert not found.cut_off


async def test_the_overall_timeout_is_a_failure(page: Image.Image) -> None:
    async def engine(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        raise AssertionError("the client should have given up")

    async with EngineClient(
        "http://engine",
        "test/recogniser",
        transport=httpx.MockTransport(engine),
        timeouts=Timeouts(overall=0.05),
        retry=RetryPolicy(max_attempts=1),
    ) as to_engine:
        found = await recognise(
            EngineRecogniser(to_engine, load_profile("glm-ocr")), page
        )

    assert isinstance(found, RecognitionFailure)
    assert "overall timeout" in found.message
    assert found.attempts == 1


async def test_a_cut_off_answer_is_a_failure_and_no_text(page: Image.Image) -> None:
    async with client(lambda request: completion("Tot", "length")) as to_engine:
        found = await recognise(
            EngineRecogniser(to_engine, load_profile("glm-ocr")), page
        )

    assert found == RecognitionFailure(
        message="the token limit cut off the recogniser's answer",
        cut_off=True,
        attempts=1,
    )


async def test_an_exception_that_is_no_engine_error_propagates(
    page: Image.Image,
) -> None:
    async with client(raising(RuntimeError("a bug"))) as to_engine:
        recogniser = EngineRecogniser(to_engine, load_profile("glm-ocr"))
        with pytest.raises(RuntimeError, match="a bug"):
            await recognise(recogniser, page)


@pytest.mark.parametrize(("kind", "element_type"), KINDS)
@pytest.mark.parametrize("name", PROFILES)
async def test_the_strict_simulator_accepts_each_profiles_requests(
    name: str,
    kind: RecognitionKind,
    element_type: ElementType,
    page: Image.Image,
    simulator: Simulator,
) -> None:
    crop = crop_region(page, (100, 200, 500, 260))

    # It refuses a body that breaks vLLM's request schema.
    async with EngineClient(simulator.strict_url, MODEL) as to_engine:
        found = await recognise(
            EngineRecogniser(to_engine, load_profile(name)), crop, kind, element_type
        )

    assert isinstance(found, RecognisedText)
    # Echo answers with what it was sent.
    assert "data:image/png;base64," in found.text
    assert PROMPTS[name][kind] in found.text


async def test_an_answer_the_simulator_cuts_off_is_a_failure(
    page: Image.Image, simulator: Simulator
) -> None:
    crop = crop_region(page, (100, 200, 500, 260))

    async with EngineClient(simulator.url, MODEL) as to_engine:
        found = await recognise(
            EngineRecogniser(to_engine, load_profile("glm-ocr"), max_tokens=4), crop
        )

    assert isinstance(found, RecognitionFailure)
    assert found.cut_off
