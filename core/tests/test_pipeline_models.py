"""Fetching and checking the layout model's weights, without the weights."""

import hashlib
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from slm_ocr.pipeline import models


def _served(content: bytes) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content)

    return answer


def _file(content: bytes, name: str = "weights.bin") -> models.ModelFile:
    return models.ModelFile(name, hashlib.sha256(content).hexdigest())


def _everything_under(directory: Path) -> list[Path]:
    return [path for path in directory.rglob("*") if path.is_file()]


def test_the_default_models_directory_is_in_the_home_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SLM_OCR_MODELS_DIR", raising=False)

    assert models.models_dir() == Path.home() / ".cache" / "slm-ocr" / "models"


def test_the_environment_names_the_models_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SLM_OCR_MODELS_DIR", str(tmp_path))

    assert models.models_dir() == tmp_path


def test_a_configured_models_directory_wins_over_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SLM_OCR_MODELS_DIR", str(tmp_path / "environment"))

    assert models.models_dir(tmp_path / "configured") == tmp_path / "configured"


def test_fetching_asks_for_each_file_at_the_pinned_revision(tmp_path: Path) -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, content=b"x")

    models.fetch_layout_model(
        tmp_path,
        files=[_file(b"x", "inference.onnx"), _file(b"x", "inference.yml")],
        transport=httpx.MockTransport(answer),
    )

    base = (
        "https://huggingface.co/PaddlePaddle/PP-DocLayoutV3_onnx/resolve/"
        "46bbdf188bb0a772c08aed74882ce7e51a8f1ea6"
    )
    assert asked == [f"{base}/inference.onnx", f"{base}/inference.yml"]


def test_the_checksums_are_those_of_the_pinned_revision() -> None:
    # As Hugging Face lists the files at that revision.
    assert [(file.name, file.sha256) for file in models.LAYOUT_FILES] == [
        (
            "inference.onnx",
            "45bf71750b00739a41fc209f132eb104a4d6b5bb29483c9078164d8b87cf28ba",
        ),
        (
            "inference.yml",
            "506fcfac13b3b546ae40d7886b44126420f392adb694e3f8bb6a6286a1f90fdc",
        ),
    ]


def test_a_file_that_matches_its_checksum_is_written(tmp_path: Path) -> None:
    content = b"the weights"

    directory = models.fetch_layout_model(
        tmp_path,
        files=[_file(content)],
        transport=httpx.MockTransport(_served(content)),
    )

    assert directory == models.layout_model_dir(tmp_path)
    assert (directory / "weights.bin").read_bytes() == content
    assert _everything_under(tmp_path) == [directory / "weights.bin"]


def test_a_redirect_to_the_content_is_followed(tmp_path: Path) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "huggingface.co":
            return httpx.Response(302, headers={"Location": "https://cdn.example/w"})
        return httpx.Response(200, content=b"the weights")

    directory = models.fetch_layout_model(
        tmp_path,
        files=[_file(b"the weights")],
        transport=httpx.MockTransport(answer),
    )

    assert (directory / "weights.bin").read_bytes() == b"the weights"


def test_a_file_that_does_not_match_is_refused_and_leaves_nothing(
    tmp_path: Path,
) -> None:
    with pytest.raises(models.ChecksumError, match=r"weights\.bin"):
        models.fetch_layout_model(
            tmp_path,
            files=[_file(b"the weights")],
            transport=httpx.MockTransport(_served(b"something else")),
        )

    assert _everything_under(tmp_path) == []


@pytest.mark.parametrize(
    "failure",
    [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")],
    ids=["no connection", "stalled"],
)
def test_a_download_that_fails_leaves_nothing(
    tmp_path: Path, failure: httpx.HTTPError
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        raise failure

    with pytest.raises(models.DownloadError, match=r"weights\.bin"):
        models.fetch_layout_model(
            tmp_path,
            files=[_file(b"the weights")],
            transport=httpx.MockTransport(answer),
        )

    assert _everything_under(tmp_path) == []


def test_a_status_other_than_success_is_a_failed_download(tmp_path: Path) -> None:
    with pytest.raises(models.DownloadError, match="404"):
        models.fetch_layout_model(
            tmp_path,
            files=[_file(b"the weights")],
            transport=httpx.MockTransport(lambda request: httpx.Response(404)),
        )

    assert _everything_under(tmp_path) == []


def test_a_file_already_there_and_right_is_not_fetched_again(tmp_path: Path) -> None:
    content = b"the weights"
    directory = models.layout_model_dir(tmp_path)
    directory.mkdir(parents=True)
    (directory / "weights.bin").write_bytes(content)

    def answer(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing should be asked for")

    models.fetch_layout_model(
        tmp_path, files=[_file(content)], transport=httpx.MockTransport(answer)
    )

    assert (directory / "weights.bin").read_bytes() == content


def test_a_file_already_there_but_altered_is_replaced(tmp_path: Path) -> None:
    directory = models.layout_model_dir(tmp_path)
    directory.mkdir(parents=True)
    (directory / "weights.bin").write_bytes(b"altered")

    models.fetch_layout_model(
        tmp_path,
        files=[_file(b"the weights")],
        transport=httpx.MockTransport(_served(b"the weights")),
    )

    assert (directory / "weights.bin").read_bytes() == b"the weights"


def test_missing_weights_are_an_error_that_names_the_fetch_command(
    tmp_path: Path,
) -> None:
    with pytest.raises(models.MissingWeightsError, match="slm-ocr models fetch"):
        models.check_layout_model(tmp_path)


def test_altered_weights_are_an_error_that_names_the_fetch_command(
    tmp_path: Path,
) -> None:
    directory = models.layout_model_dir(tmp_path)
    directory.mkdir(parents=True)
    (directory / "weights.bin").write_bytes(b"altered")

    with pytest.raises(models.MissingWeightsError, match="slm-ocr models fetch"):
        models.check_layout_model(tmp_path, files=[_file(b"the weights")])


def test_weights_that_match_pass_the_check(tmp_path: Path) -> None:
    directory = models.layout_model_dir(tmp_path)
    directory.mkdir(parents=True)
    (directory / "weights.bin").write_bytes(b"the weights")

    assert (
        models.check_layout_model(tmp_path, files=[_file(b"the weights")]) == directory
    )
