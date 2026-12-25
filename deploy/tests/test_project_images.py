"""The project's images on kind: the tags ``just kind-deploy`` writes for the
kind overlay (C93)."""

from pathlib import Path

import yaml

import images
from slm_kube import project_images


def test_the_tags_are_written_as_a_component_that_retags_both_images(
    tmp_path: Path,
) -> None:
    project_images.write_tag("0123abc45678-dirty", tmp_path)

    component = yaml.safe_load((tmp_path / "kustomization.yaml").read_text())
    assert component["kind"] == "Component"
    assert component["images"] == [
        {"name": "slm-ocr-api", "newTag": "0123abc45678-dirty"},
        {"name": "slm-ocr-worker", "newTag": "0123abc45678-dirty"},
    ]


def test_a_tag_of_digits_alone_stays_text(tmp_path: Path) -> None:
    project_images.write_tag("123456789012", tmp_path)

    component = yaml.safe_load((tmp_path / "kustomization.yaml").read_text())
    assert component["images"][0]["newTag"] == "123456789012"


def test_the_tag_is_the_one_the_images_are_built_under() -> None:
    assert project_images.tag() == images.tag()
