"""``slm-ocr-bench fetch``, against a stand-in Hub and a home directory of the
test's own."""

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

from hub_support import REPOSITORY, REVISION, Hub, manifest_of, serve
from slm_ocr_bench import cli, datasets, glmocr_sdk

FILES = {"README.md": b"a made-up dataset\n", "images/one.png": b"made up"}
SIZE = sum(len(data) for data in FILES.values())


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # what Windows reads
    return home


@contextmanager
def pinned_example(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, bytes]
) -> Generator[Hub]:
    """A benchmark ``example`` whose manifest describes ``FILES``, its Hub
    serving ``files``."""
    manifests = tmp_path / "manifests"
    manifests.mkdir()
    (manifests / "example.json").write_text(manifest_of(FILES).to_json(), "utf-8")
    monkeypatch.setattr(datasets, "MANIFESTS", manifests)
    pinned = datasets.PinnedDataset(REPOSITORY, REVISION)
    monkeypatch.setattr(datasets, "DATASETS", {"example": pinned})
    with serve(files) as hub:
        monkeypatch.setattr(datasets, "HUB_ENDPOINT", hub.url)
        yield hub


def test_fetch_writes_the_dataset_into_the_cache_and_says_where(
    tmp_path: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    working = tmp_path / "working"
    working.mkdir()
    monkeypatch.chdir(working)
    cache = home / ".cache" / "slm-ocr" / "benchmarks" / "example" / REVISION

    with pinned_example(tmp_path, monkeypatch, FILES):
        assert cli.main(["fetch", "example"]) == 0
        first = capsys.readouterr().out
        assert cli.main(["fetch", "example"]) == 0
        again = capsys.readouterr().out

    assert (cache / "images" / "one.png").read_bytes() == FILES["images/one.png"]
    assert f"2 files, {SIZE} bytes, into {cache}" in first
    assert "2 downloaded, 0 already there" in first
    assert "0 downloaded, 2 already there" in again
    # Nothing is written where the command was run.
    assert list(working.iterdir()) == []


def test_a_fetch_that_fails_says_why_and_that_it_can_be_run_again(
    tmp_path: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    served = FILES | {"images/one.png": b"mad3 up"}
    with pinned_example(tmp_path, monkeypatch, served):
        assert cli.main(["fetch", "example"]) == 1

    said = capsys.readouterr()
    assert "images/one.png" in said.err
    assert "SHA-256" in said.err
    assert "run it again" in said.err


def test_a_cache_that_cannot_be_written_is_reported(
    tmp_path: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (home / ".cache").write_text("a file, where a directory is needed", "utf-8")

    with pinned_example(tmp_path, monkeypatch, FILES):
        assert cli.main(["fetch", "example"]) == 1

    assert "slm-ocr-bench fetch: " in capsys.readouterr().err


def test_fetch_takes_one_of_the_two_benchmarks(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["fetch", "nonesuch"])

    assert stopped.value.code == 2
    said = capsys.readouterr().err
    assert "omnidocbench" in said
    assert "olmocrbench" in said


@pytest.mark.parametrize("benchmark", ["omnidocbench", "olmocrbench"])
def test_a_benchmark_s_cache_is_one_directory_for_each_revision(
    benchmark: str, home: Path
) -> None:
    revision = datasets.DATASETS[benchmark].revision

    assert datasets.dataset_dir(benchmark) == (
        home / ".cache" / "slm-ocr" / "benchmarks" / benchmark / revision
    )


def test_fetch_writes_the_baselines_layout_model_where_a_run_checks_for_it(
    tmp_path: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("SLM_OCR_MODELS_DIR", raising=False)
    monkeypatch.setattr(glmocr_sdk, "LAYOUT", manifest_of(FILES))
    directory = home / ".cache" / "slm-ocr" / "models" / "dataset" / REVISION

    with serve(FILES) as hub:
        monkeypatch.setattr(datasets, "HUB_ENDPOINT", hub.url)
        assert cli.main(["fetch", "glmocr-layout"]) == 0

    assert hub.requests == [
        f"/{REPOSITORY}/resolve/{REVISION}/{name}" for name in FILES
    ]
    assert str(directory) in capsys.readouterr().out
    assert glmocr_sdk.check_layout() == directory
