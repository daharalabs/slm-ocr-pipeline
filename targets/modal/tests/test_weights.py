"""The manifests of the recognisers' weights, and the check of a marker (C57)."""

from importlib import resources
from pathlib import Path

import pytest

from slm_ocr_modal import weights
from slm_ocr_modal.weights import Manifest, WeightFile, WeightsError, check_marker

# SHA-256 of the canonical JSON of the manifest below with "a" for each digit of
# its file's hash, computed outside the package.
MARKER_OF_THE_EXAMPLE = (
    "0f4ecdea742c04d993f2f29a7e795e1c48263782ffb88bd10ac7063bc82610b6"
)


def manifest(sha256: str = "a" * 64) -> Manifest:
    return Manifest(
        repository="org/model",
        revision="0" * 40,
        files=(WeightFile("config.json", 2, sha256),),
    )


def test_a_marker_of_this_manifest_is_accepted(tmp_path: Path) -> None:
    (tmp_path / weights.MARKER).write_text(manifest().marker, encoding="ascii")

    check_marker(tmp_path, manifest())


def test_a_missing_marker_is_refused(tmp_path: Path) -> None:
    with pytest.raises(WeightsError, match="no marker"):
        check_marker(tmp_path, manifest())


def test_a_marker_of_another_manifest_is_refused(tmp_path: Path) -> None:
    (tmp_path / weights.MARKER).write_text(manifest("b" * 64).marker, encoding="ascii")

    with pytest.raises(WeightsError, match="another manifest"):
        check_marker(tmp_path, manifest())


def test_a_marker_is_the_hash_of_the_manifest() -> None:
    assert manifest().marker == MARKER_OF_THE_EXAMPLE + "\n"


# The total of every file of the repository at the pinned revision, from the
# Hugging Face API (milestone 4 breakdown, "The weights"), less the files no
# engine reads: the model card, .gitattributes, Qwen's LICENSE and GLM-OCR's two
# files under .eval_results/.
@pytest.mark.parametrize(
    ("found", "profile", "size"),
    [
        (weights.GLM_OCR, "glm-ocr", 2_657_442_283 - (6795 + 1519 + 4784 + 1765)),
        (weights.QWEN3_5_4B, "qwen3.5-4b", 9_342_907_469 - (77661 + 1570 + 11544)),
    ],
)
def test_a_manifest_holds_the_weights_at_the_profile_revision(
    found: Manifest, profile: str, size: int
) -> None:
    profiles = resources.files("slm_ocr.pipeline") / "recogniser_profiles"
    text = (profiles / f"{profile}.toml").read_text(encoding="utf-8")

    assert f"/{found.repository}/blob/{found.revision}/" in text
    names = [file.name for file in found.files]
    assert names == sorted(set(names))
    assert all(len(file.sha256) == 64 for file in found.files)
    assert sum(file.size for file in found.files) == size


# The size and SHA-256 of each weights file, as the milestone 4 breakdown records
# them.
@pytest.mark.parametrize(
    ("found", "name", "size", "sha256"),
    [
        (
            weights.GLM_OCR,
            "model.safetensors",
            2_650_579_464,
            "a16eb0de98d199293371c560f95f83130d2a2c9612449df16839f08ff9498815",
        ),
        (
            weights.QWEN3_5_4B,
            "model.safetensors-00001-of-00002.safetensors",
            5_329_398_688,
            "26a93f066e1916adb13453dae5a0c707c0fbc71299ed98779571a907b8e74c61",
        ),
        (
            weights.QWEN3_5_4B,
            "model.safetensors-00002-of-00002.safetensors",
            3_990_429_408,
            "cb544bd9bfae93dc59b0f22b292f5933573854a7f9b97835c67060d7d910e188",
        ),
    ],
)
def test_a_weights_file_is_the_one_recorded(
    found: Manifest, name: str, size: int, sha256: str
) -> None:
    assert WeightFile(name, size, sha256) in found.files
