"""Recogniser profiles: what depends on the recogniser (C23)."""

import tomllib
from importlib import resources

import pytest
from pydantic import ValidationError

from slm_ocr.pipeline.profiles import load_profile, parse_profile, profile_names
from slm_ocr.pipeline.recognition import RecognitionConfig

SHIPPED = resources.files("slm_ocr.pipeline") / "recogniser_profiles"


def toml_of(name: str) -> str:
    return (SHIPPED / f"{name}.toml").read_text(encoding="utf-8")


def test_the_shipped_profiles() -> None:
    assert profile_names() == ["glm-ocr", "qwen3.5-4b"]


def test_glm_ocr_is_written_from_its_model_card() -> None:
    profile = load_profile("glm-ocr")

    # The prompts the card lists.
    assert profile.prompts.text == "Text Recognition:"
    assert profile.prompts.table == "Table Recognition:"
    assert profile.prompts.formula == "Formula Recognition:"
    assert profile.prompts.page == "Text Recognition:"
    # Its generation config: no sampling.
    assert profile.sampling.model_dump(exclude_none=True) == {"temperature": 0.0}
    # Its processor: patches of 14 merged in twos, and the size limits. It counts
    # them over the two frames it makes of an image, so one image has half.
    geometry = profile.geometry
    assert (geometry.multiple, geometry.min_pixels, geometry.max_pixels) == (
        28,
        12_544,
        4_816_896,
    )


def test_qwen_decodes_greedily_with_thinking_off() -> None:
    profile = load_profile("qwen3.5-4b")

    # Not the card's sampling for general tasks: a transcription is to be
    # repeatable (C16), and a presence penalty acts on markup, digits and words
    # that a page repeats.
    assert profile.sampling.model_dump(exclude_none=True) == {
        "temperature": 0.0,
        "presence_penalty": 0.0,
        "repetition_penalty": 1.0,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    # Its processor, as its model card has it.
    geometry = profile.geometry
    assert (geometry.multiple, geometry.min_pixels, geometry.max_pixels) == (
        32,
        65_536,
        16_777_216,
    )


@pytest.mark.parametrize("name", ["glm-ocr", "qwen3.5-4b"])
def test_each_profile_names_the_model_card_it_was_written_from(name: str) -> None:
    first_line = toml_of(name).splitlines()[0]

    assert first_line.startswith("# Model card: https://huggingface.co/")
    # Pinned to a revision.
    assert len(first_line.rsplit("/", 2)[1]) == 40


@pytest.mark.parametrize(
    ("table", "key"),
    [
        (None, "temprature"),
        ("geometry", "multipel"),
        ("sampling", "temprature"),
        ("sampling.chat_template_kwargs", "enable_thinknig"),
        ("prompts", "chart"),
    ],
)
def test_an_unknown_key_of_a_profile_is_refused_by_name(
    table: str | None, key: str
) -> None:
    profile = tomllib.loads(toml_of("qwen3.5-4b"))
    inner = profile
    for part in table.split(".") if table else []:
        inner = inner[part]
    inner[key] = 1
    path = f"{table}.{key}" if table else key

    with pytest.raises(ValueError, match=f"profile 'mine': {path}: Extra inputs"):
        parse_profile(profile, "mine")


def test_a_geometry_whose_limits_cross_is_refused() -> None:
    profile = tomllib.loads(toml_of("glm-ocr"))
    profile["geometry"]["min_pixels"] = profile["geometry"]["max_pixels"] + 1

    with pytest.raises(ValueError, match=r"geometry: .*min_pixels"):
        parse_profile(profile, "mine")


@pytest.mark.parametrize("name", ["llama", "../recogniser_profiles/glm-ocr", "GLM-OCR"])
def test_a_configuration_naming_no_profile_is_refused(name: str) -> None:
    with pytest.raises(ValidationError) as raised:
        RecognitionConfig(profile=name)

    [error] = raised.value.errors()
    assert error["loc"] == ("profile",)
    assert "no recogniser profile has that name" in error["msg"]
    assert "glm-ocr, qwen3.5-4b" in error["msg"]
    # As ``ConfigModel`` has it: an error does not quote its input.
    assert f"'{name}'" not in error["msg"]
    assert name not in str(raised.value)


@pytest.mark.parametrize("name", ["glm-ocr", "qwen3.5-4b"])
def test_a_configuration_can_name_each_shipped_profile(name: str) -> None:
    assert RecognitionConfig(profile=name).profile == name


@pytest.mark.parametrize("name", ["glm-ocr", "qwen3.5-4b"])
@pytest.mark.parametrize(
    "width",
    [1, 3, 27, 28, 29, 64, 100, 255, 401, 1000, 2471, 3500, 8000, 100_000],
)
@pytest.mark.parametrize(
    "height", [1, 3, 14, 31, 45, 61, 112, 256, 999, 2339, 3500, 5000, 8000]
)
def test_a_resized_crop_is_within_the_geometry(
    name: str, width: int, height: int
) -> None:
    geometry = load_profile(name).geometry

    new_width, new_height = geometry.resized(width, height)

    assert new_width % geometry.multiple == 0
    assert new_height % geometry.multiple == 0
    assert geometry.min_pixels <= new_width * new_height <= geometry.max_pixels


@pytest.mark.parametrize(
    ("name", "size", "resized"),
    [
        # Each side to the nearest multiple of 28.
        ("glm-ocr", (401, 61), (392, 56)),
        # The same, under Qwen's minimum of 65,536 pixels: scaled up, sides
        # rounded up to multiples of 32.
        ("qwen3.5-4b", (401, 61), (672, 128)),
        # Over the maximum: scaled down, sides rounded down.
        ("glm-ocr", (4000, 4000), (2184, 2184)),
        ("qwen3.5-4b", (6000, 4500), (4704, 3520)),
        # Within the limits and on the grid already.
        ("glm-ocr", (560, 280), (560, 280)),
        ("qwen3.5-4b", (640, 320), (640, 320)),
    ],
)
def test_the_size_a_crop_is_resized_to(
    name: str, size: tuple[int, int], resized: tuple[int, int]
) -> None:
    assert load_profile(name).geometry.resized(*size) == resized
