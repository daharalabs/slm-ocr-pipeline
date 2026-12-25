"""Making a dataset's manifest from the Hub's listing, against a stand-in Hub."""

from pathlib import Path

import pytest

import dataset_manifest
from hub_support import REPOSITORY, REVISION, manifest_of, serve
from slm_ocr_bench import datasets
from slm_ocr_bench.datasets import (
    FetchError,
    ManifestError,
    PinnedDataset,
    load_manifest,
)

FILES = {
    "README.md": b"a made-up dataset\n",
    "tests/a.jsonl": b'{"made": "up"}\n',
    "images/one.png": b"not really a picture",
    "pdfs/two.pdf": b"%PDF, made up",
    "images/three.jpg": b"nor this",
    # Downloaded to be hashed, so its name has to be encoded into the URL.
    "notes/why? #1 %20.md": b"made up, too\n",
}
_LARGE = {"images/one.png", "pdfs/two.pdf", "images/three.jpg"}


def test_the_manifest_lists_every_file_and_downloads_only_those_outside_lfs() -> None:
    with serve(FILES) as hub:
        hub.lfs = _LARGE
        hub.page_size = 2  # so that the listing takes several pages

        manifest = dataset_manifest.manifest_from_hub(
            REPOSITORY, REVISION, endpoint=hub.url
        )

    expected = manifest_of(FILES)
    assert manifest.files == tuple(sorted(expected.files, key=lambda f: f.path))
    assert sorted(hub.downloads()) == [
        "README.md",
        "notes/why? #1 %20.md",
        "tests/a.jsonl",
    ]


@pytest.mark.parametrize("name", ["one.png", "scan.JPG", "paper.pdf"])
def test_an_image_or_pdf_outside_lfs_is_not_downloaded_to_be_hashed(
    name: str,
) -> None:
    with (
        serve({name: b"made up"}) as hub,
        pytest.raises(FetchError, match="not in LFS"),
    ):
        dataset_manifest.manifest_from_hub(REPOSITORY, REVISION, endpoint=hub.url)

    assert hub.downloads() == []


def test_a_file_that_is_not_the_one_listed_is_refused() -> None:
    with serve({"README.md": b"as listed"}) as hub:
        hub.served = {"README.md": b"not so!!!"}
        with pytest.raises(FetchError, match=r"README\.md"):
            dataset_manifest.manifest_from_hub(REPOSITORY, REVISION, endpoint=hub.url)


def test_a_listing_the_hub_does_not_give_is_refused() -> None:
    with serve(FILES) as hub, pytest.raises(FetchError, match="404"):
        dataset_manifest.manifest_from_hub(REPOSITORY, "a" * 40, endpoint=hub.url)


def test_the_script_writes_a_manifest_that_is_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(datasets, "MANIFESTS", tmp_path)
    monkeypatch.setattr(
        datasets, "DATASETS", {"example": PinnedDataset(REPOSITORY, REVISION)}
    )

    with serve(FILES) as hub:
        hub.lfs = _LARGE
        dataset_manifest.main(["--endpoint", hub.url])

    read = load_manifest("example")
    assert read.files == tuple(sorted(manifest_of(FILES).files, key=lambda f: f.path))
    size = sum(len(data) for data in FILES.values())
    assert f"example: 6 files, {size} bytes" in capsys.readouterr().out
    # One file to a line, so that a change of revision can be read as a diff.
    lines = (tmp_path / "example.json").read_text(encoding="utf-8").splitlines()
    assert sum('"sha256"' in line for line in lines) == 6


@pytest.mark.parametrize(
    "written",
    [
        "not JSON",
        "{}",
        '{"repository": "example/dataset", "revision": "%s", "files": [{}]}'
        % ("0" * 40),
    ],
)
def test_a_manifest_that_cannot_be_read_is_refused(
    written: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(datasets, "MANIFESTS", tmp_path)
    monkeypatch.setattr(
        datasets, "DATASETS", {"example": PinnedDataset(REPOSITORY, "0" * 40)}
    )
    (tmp_path / "example.json").write_text(written, encoding="utf-8")

    with pytest.raises(ManifestError, match=r"example\.json"):
        load_manifest("example")


def test_a_manifest_of_another_revision_than_the_pin_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(datasets, "MANIFESTS", tmp_path)
    monkeypatch.setattr(
        datasets, "DATASETS", {"example": PinnedDataset(REPOSITORY, "a" * 40)}
    )
    text = manifest_of(FILES).to_json()
    (tmp_path / "example.json").write_text(text, encoding="utf-8")

    with pytest.raises(ManifestError, match="a" * 40):
        load_manifest("example")
