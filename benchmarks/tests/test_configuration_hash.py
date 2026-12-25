"""What the configuration hash of a run covers, and what it leaves out (C118)."""

from pathlib import Path
from typing import Any

import pytest

from slm_ocr.pipeline.config import PipelineConfig
from slm_ocr_bench.results import Recogniser, configuration_hash

RECOGNISER = Recogniser(repository="example/recogniser", revision="a" * 40)


def config(**changes: Any) -> PipelineConfig:
    values: dict[str, Any] = {
        "engine": {"base_url": "https://one.example.test", "model": "glm-ocr"},
        "recognition": {"profile": "glm-ocr"},
    }
    for name, value in changes.items():
        values[name] = {**values.get(name, {}), **value}
    return PipelineConfig.model_validate(values)


def hash_of(**changes: Any) -> str:
    run: dict[str, Any] = {
        "config": config(),
        "commit": "b" * 40,
        "engine_image_digest": "sha256:" + "c" * 64,
        "recogniser": RECOGNISER,
        "layout_model_revision": "d" * 40,
        "max_document_bytes": 10485760,
    }
    run.update(changes)
    return configuration_hash(**run)


def test_the_same_run_has_the_same_hash() -> None:
    assert hash_of() == hash_of()
    assert len(hash_of()) == 64


@pytest.mark.parametrize(
    "change",
    [
        {"commit": "e" * 40},
        {"engine_image_digest": "sha256:" + "e" * 64},
        {"recogniser": Recogniser(repository="example/other", revision="a" * 40)},
        {"recogniser": Recogniser(repository="example/recogniser", revision="e" * 40)},
        {"layout_model_revision": "e" * 40},
        {"layout_model_revision": None},
        {"max_document_bytes": 33554432},
        {"config": config(documents={"dpi": 150.0})},
        {"config": config(recognition={"max_tokens": 1024})},
        {"config": config(engine={"model": "other"})},
        {"config": config(layout={"score_threshold": 0.4})},
    ],
)
def test_what_changes_what_is_computed_changes_the_hash(
    change: dict[str, Any],
) -> None:
    assert hash_of(**change) != hash_of()


@pytest.mark.parametrize(
    "engine",
    [
        # A session's engine has another address and may have other credentials.
        {"base_url": "https://two.example.test"},
        {"headers": {"Modal-Key": "made-up"}},
    ],
)
def test_the_engines_address_and_headers_do_not_change_the_hash(
    engine: dict[str, Any],
) -> None:
    assert hash_of(config=config(engine=engine)) == hash_of()


def test_where_the_weights_are_does_not_change_the_hash() -> None:
    # The same weights, by their revision, wherever a session keeps them.
    moved = config().model_copy(update={"models_dir": Path("/elsewhere/models")})

    assert hash_of(config=moved) == hash_of()


def test_the_order_labels_are_given_in_does_not_change_the_hash() -> None:
    # A mapping keeps the order it was given in, and says the same in any.
    one = config(layout={"label_score_thresholds": {"table": 0.4, "text": 0.5}})
    other = config(layout={"label_score_thresholds": {"text": 0.5, "table": 0.4}})

    assert hash_of(config=one) == hash_of(config=other)
