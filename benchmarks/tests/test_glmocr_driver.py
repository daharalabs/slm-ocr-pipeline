"""The SDK's driver where it needs no SDK: the changes it makes to the shipped
configuration."""

import importlib.util
from pathlib import Path
from typing import Any

import pytest

_DRIVER = Path(__file__).resolve().parents[1] / "envs" / "glmocr" / "driver.py"


def _driver() -> Any:
    spec = importlib.util.spec_from_file_location("glmocr_driver", _DRIVER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


driver = _driver()


def test_only_the_named_keys_change_and_number_keys_stay_numbers() -> None:
    shipped = {
        "pipeline": {
            "maas": {"enabled": True},
            "layout": {"id2label": {0: "abstract"}, "unclip": [1.0, 1.0]},
        }
    }

    made = driver.changed(shipped, {"pipeline.maas.enabled": False})

    assert made == {
        "pipeline": {
            "maas": {"enabled": False},
            "layout": {"id2label": {0: "abstract"}, "unclip": [1.0, 1.0]},
        }
    }
    assert shipped["pipeline"]["maas"] == {"enabled": True}


def test_a_key_of_a_section_the_sdk_does_not_have_is_refused() -> None:
    with pytest.raises(KeyError, match=r"pipeline\.cloud\.enabled"):
        driver.changed({"pipeline": {}}, {"pipeline.cloud.enabled": False})
