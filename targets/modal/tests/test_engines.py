"""The engine specifications: their command lines and context lengths (C54-C59)."""

import math
import re

import pytest

from slm_ocr.pipeline.documents import DocumentConfig
from slm_ocr.pipeline.profiles import RecogniserProfile, load_profile
from slm_ocr_modal import engines, weights
from slm_ocr_modal.engines import ENGINES, EngineSpec, command_line

EVERY = tuple(ENGINES.values())
GLM_PATH = "/weights/zai-org/GLM-OCR/2e85a62840ccac27daa451df36c736c4636b8628"
QWEN_PATH = "/weights/Qwen/Qwen3.5-4B/851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a"


def test_the_three_engines_of_the_milestone_are_specified() -> None:
    assert [(name, spec.name, spec.profile) for name, spec in ENGINES.items()] == [
        ("vllm-glm-ocr", "vllm-glm-ocr", "glm-ocr"),
        ("vllm-qwen3.5-4b", "vllm-qwen3.5-4b", "qwen3.5-4b"),
        ("sglang-glm-ocr", "sglang-glm-ocr", "glm-ocr"),
    ]
    assert [spec.weights for spec in EVERY] == [
        weights.GLM_OCR,
        weights.QWEN3_5_4B,
        weights.GLM_OCR,
    ]


# The address every engine listens on, as Modal's proxy reaches it.
EVERYWHERE = "0.0.0.0"  # noqa: S104

# Each command line whole, so that a flag that is added, dropped or changed fails.
COMMANDS = {
    "vllm-glm-ocr": [
        "vllm", "serve", GLM_PATH,
        "--served-model-name", "zai-org/GLM-OCR",
        "--host", EVERYWHERE,
        "--port", "8000",
        "--max-model-len", "16384",
        "--limit-mm-per-prompt", '{"image":1,"video":0}',
        "--mm-processor-cache-gb", "0",
        "--no-enable-prefix-caching",
        "--gpu-memory-utilization", "0.90",
    ],
    "vllm-qwen3.5-4b": [
        "vllm", "serve", QWEN_PATH,
        "--served-model-name", "Qwen/Qwen3.5-4B",
        "--host", EVERYWHERE,
        "--port", "8000",
        "--max-model-len", "20480",
        "--limit-mm-per-prompt", '{"image":1,"video":0}',
        "--mm-processor-cache-gb", "0",
        "--no-enable-prefix-caching",
        "--gpu-memory-utilization", "0.90",
        "--default-chat-template-kwargs", '{"enable_thinking":false}',
    ],
    "sglang-glm-ocr": [
        "python", "-m", "sglang.launch_server",
        "--model-path", GLM_PATH,
        "--served-model-name", "zai-org/GLM-OCR",
        "--host", EVERYWHERE,
        "--port", "8000",
        "--context-length", "16384",
        "--limit-mm-data-per-request", '{"image":1,"video":0}',
        "--mm-preprocess-cache-size-mb", "0",
        "--disable-radix-cache",
    ],
}  # fmt: skip


@pytest.mark.parametrize("name", list(COMMANDS))
def test_the_command_line_has_these_flags_and_no_other(name: str) -> None:
    assert command_line(ENGINES[name]) == COMMANDS[name]


@pytest.mark.parametrize("spec", EVERY, ids=lambda spec: spec.name)
def test_no_command_line_has_a_flag_the_breakdown_rules_out(spec: EngineSpec) -> None:
    flags = " ".join(command_line(spec))

    assert not re.search(r"trust.remote.code|spec|draft|mtp|reasoning", flags)


@pytest.mark.parametrize("spec", EVERY, ids=lambda spec: spec.name)
def test_thinking_is_off_where_the_profile_turns_it_off(spec: EngineSpec) -> None:
    template = load_profile(spec.profile).sampling.chat_template_kwargs

    assert spec.thinking_off == (template is not None and not template.enable_thinking)


def bound(profile: RecogniserProfile) -> int:
    """C59: the largest image a page can become at the cap of C19 after the
    profile's geometry, a prompt allowance of 256 tokens and ``max_tokens``."""
    geometry = profile.geometry
    token = geometry.multiple**2
    cap = DocumentConfig().max_long_side
    # A page's longer side is at most the cap; the client resizes every image to
    # at most ``max_pixels``.
    if cap * cap > geometry.max_pixels:
        image = geometry.max_pixels // token
    else:
        width, height = geometry.resized(cap, cap)
        image = width * height // token
    return image + 256 + profile.max_tokens


def rounded(tokens: int) -> int:
    return math.ceil(tokens / 4096) * 4096


@pytest.mark.parametrize(
    ("profile", "expected"),
    # The figures of the breakdown's "The context-length check".
    [("glm-ocr", 14_592), ("qwen3.5-4b", 20_329)],
)
def test_the_bound_is_the_breakdowns(profile: str, expected: int) -> None:
    assert bound(load_profile(profile)) == expected


@pytest.mark.parametrize("spec", EVERY, ids=lambda spec: spec.name)
def test_the_context_length_holds_the_bound(spec: EngineSpec) -> None:
    assert spec.context_length >= rounded(bound(load_profile(spec.profile)))


@pytest.mark.parametrize("spec", EVERY, ids=lambda spec: spec.name)
def test_a_longer_response_limit_would_not_fit(spec: EngineSpec) -> None:
    profile = load_profile(spec.profile)
    longer = profile.model_copy(update={"max_tokens": profile.max_tokens + 2048})

    assert spec.context_length < rounded(bound(longer))


@pytest.mark.parametrize("spec", EVERY, ids=lambda spec: spec.name)
def test_the_served_name_is_the_repository(spec: EngineSpec) -> None:
    command = command_line(spec)

    assert command[command.index("--served-model-name") + 1] == spec.weights.repository


# The index digests in Docker Hub, read with `docker buildx imagetools inspect`
# on 2026-12-26.
@pytest.mark.parametrize(
    ("name", "reference"),
    [
        (
            "vllm-glm-ocr",
            "vllm/vllm-openai:v0.36.0@sha256:"
            "690e6f539ad5745f0637f6eb0aff180733778e80c3a15fbed66952b131456aa2",
        ),
        (
            "vllm-qwen3.5-4b",
            "vllm/vllm-openai:v0.36.0@sha256:"
            "690e6f539ad5745f0637f6eb0aff180733778e80c3a15fbed66952b131456aa2",
        ),
        (
            "sglang-glm-ocr",
            "lmsysorg/sglang:v1.0.1@sha256:"
            "a5e89fd879e37fe08dedf8f764c3a9af54a018350b5e316b73f4dea3942f1850",
        ),
    ],
)
def test_each_image_names_its_digest(name: str, reference: str) -> None:
    assert ENGINES[name].image.reference == reference


# C58's variables, and each engine's compile cache in a directory of its own.
C58 = {
    "VLLM_NO_USAGE_STATS": "1",
    "DO_NOT_TRACK": "1",
    "HF_HUB_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "ORT_DISABLE_TELEMETRY": "1",
}
ENVIRONMENTS = {
    "vllm-glm-ocr": {**C58, "VLLM_CACHE_ROOT": "/cache/vllm-glm-ocr"},
    "vllm-qwen3.5-4b": {**C58, "VLLM_CACHE_ROOT": "/cache/vllm-qwen3.5-4b"},
    "sglang-glm-ocr": {
        **C58,
        "SGLANG_CACHE_DIR": "/cache/sglang-glm-ocr",
        # The cache of image embeddings, which is SGLang's own.
        "SGLANG_VLM_CACHE_SIZE_MB": "0",
    },
}


@pytest.mark.parametrize("spec", EVERY, ids=lambda spec: spec.name)
def test_each_environment_is_these_variables(spec: EngineSpec) -> None:
    assert spec.environment == ENVIRONMENTS[spec.name]


@pytest.mark.parametrize("spec", EVERY, ids=lambda spec: spec.name)
def test_every_engine_runs_in_the_container_of_c54_to_c56(spec: EngineSpec) -> None:
    container = spec.container

    assert container == engines.CONTAINER
    assert container.gpu == "L4"
    assert container.cpu == (4, 4)
    assert container.memory_mib == (16_384, 24_576)
    assert container.min_containers is None
    assert container.buffer_containers == 0
    assert container.max_containers == 1
    assert container.scaledown_window == 60
    assert container.timeout == 3600
    assert container.startup_timeout == 20 * 60
    assert container.max_inputs == 64
    assert container.requires_proxy_auth
