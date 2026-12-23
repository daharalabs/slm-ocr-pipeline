"""The configuration of a ``Pipeline``: ``slm_ocr.pipeline.config`` (P2)."""

from pathlib import Path

import pytest
from pydantic import BaseModel, SecretStr, ValidationError

from slm_ocr.pipeline.config import EngineConfig, PipelineConfig, Shape
from slm_ocr.pipeline.documents import DocumentConfig
from slm_ocr.pipeline.layout import LayoutConfig
from slm_ocr.pipeline.recognition import RecognitionConfig

ENGINE = {"base_url": "http://engine", "model": "test/recogniser"}
RECOGNITION = {"profile": "glm-ocr"}
MINIMAL: dict[str, object] = {"engine": ENGINE, "recognition": RECOGNITION}


def test_the_defaults() -> None:
    config = PipelineConfig.model_validate(MINIMAL)

    assert config.shape is Shape.TWO_STAGE
    assert config.concurrency == 32
    assert config.page_images == 2
    assert config.models_dir is None
    assert config.engine.headers == {}
    assert config.documents == DocumentConfig(
        max_pages=500, dpi=200, max_long_side=3500
    )
    assert config.layout == LayoutConfig()
    assert config.recognition.crop_margin == 0
    assert config.recognition.max_tokens is None


def test_the_shape_and_models_directory_can_be_given_as_strings() -> None:
    single_stage = PipelineConfig.model_validate(MINIMAL | {"shape": "single-stage"})
    elsewhere = PipelineConfig.model_validate(MINIMAL | {"models_dir": "/models"})

    assert single_stage.shape is Shape.SINGLE_STAGE
    assert elsewhere.models_dir == Path("/models")


def test_a_single_stage_pipeline_takes_the_defaults_written_out() -> None:
    written_out = {
        "shape": "single-stage",
        "layout": LayoutConfig().model_dump(),
        "recognition": RECOGNITION | {"crop_margin": 0},
        "models_dir": None,
    }

    assert PipelineConfig.model_validate(MINIMAL | written_out)


@pytest.mark.parametrize(
    ("model", "valid"),
    [
        (PipelineConfig, MINIMAL),
        (EngineConfig, ENGINE),
        (DocumentConfig, {}),
        (LayoutConfig, {}),
        (RecognitionConfig, RECOGNITION),
    ],
    ids=lambda value: value.__name__ if isinstance(value, type) else "",
)
def test_an_unknown_key_is_refused_by_name(
    model: type[BaseModel], valid: dict[str, object]
) -> None:
    assert model.model_validate(valid)

    with pytest.raises(ValidationError, match="concurency\n  Extra inputs"):
        model.model_validate(valid | {"concurency": 1})


@pytest.mark.parametrize(
    "setting",
    [
        {"concurrency": 0},
        {"concurrency": "32"},
        {"page_images": 0},
        {"documents": {"max_pages": 0}},
        {"documents": {"dpi": 0}},
        {"documents": {"max_long_side": 0}},
        {"layout": {"score_threshold": 1.5}},
        {"layout": {"threads": 0}},
        {"recognition": {"profile": ""}},
        {"recognition": {"profile": "glm-ocr", "crop_margin": -1}},
        {"recognition": {"profile": "glm-ocr", "max_tokens": 0}},
        {"engine": {"base_url": "", "model": "test/recogniser"}},
    ],
    ids=str,
)
def test_a_value_out_of_range_or_of_another_type_is_refused(
    setting: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        PipelineConfig.model_validate(MINIMAL | setting)


def test_a_header_value_is_in_no_representation_or_error() -> None:
    engine = ENGINE | {"headers": {"Authorization": "Bearer secret"}}

    config = PipelineConfig.model_validate(MINIMAL | {"engine": engine})

    assert config.engine.headers["Authorization"] == SecretStr("Bearer secret")
    assert "secret" not in repr(config) + config.model_dump_json()
    with pytest.raises(ValidationError) as raised:
        PipelineConfig.model_validate(MINIMAL | {"engine": engine | {"modle": 1}})
    assert "secret" not in str(raised.value)
