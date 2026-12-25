"""Fetching a benchmark's dataset, against a stand-in Hub on this machine."""

import sys
from pathlib import Path

import pytest

from hub_support import manifest_of, serve
from slm_ocr_bench.datasets import ChecksumError, DownloadError, fetch

FILES = {
    "README.md": b"a made-up dataset\n",
    "images/page one.png": b"not really a picture" * 100,
    # A URL reads "#" and "%" otherwise unless they are encoded.
    "images/a #1 %20.png": b"nor is this one",
    "bench_data/pdfs/tables/two.pdf": b"%PDF, made up",
}


def test_every_file_of_the_manifest_is_written(tmp_path: Path) -> None:
    with serve(FILES) as hub:
        report = fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)

    written = {
        path.relative_to(tmp_path).as_posix(): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    assert written == FILES
    assert sorted(report.downloaded) == sorted(FILES)
    assert report.kept == ()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows allows no ? in a name")
def test_a_name_with_a_question_mark_is_asked_for_whole(tmp_path: Path) -> None:
    files = {"images/why? #1 %20.png": b"made up"}
    with serve(files) as hub:
        fetch(manifest_of(files), tmp_path, endpoint=hub.url)

    assert hub.downloads() == ["images/why? #1 %20.png"]
    assert (tmp_path / "images" / "why? #1 %20.png").read_bytes() == b"made up"


def test_a_present_right_file_is_kept_without_a_download(tmp_path: Path) -> None:
    with serve(FILES) as hub:
        fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)
        hub.requests.clear()

        report = fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)

    assert hub.requests == []
    assert report.downloaded == ()
    assert sorted(report.kept) == sorted(FILES)


@pytest.mark.parametrize(
    "wrong",
    [b"a made-up datasex\n", b"a made-up", b"a made-up dataset\nand more\n"],
    ids=["one byte changed", "short", "long"],
)
def test_a_present_wrong_file_is_replaced(tmp_path: Path, wrong: bytes) -> None:
    with serve(FILES) as hub:
        fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)
        (tmp_path / "README.md").write_bytes(wrong)
        hub.requests.clear()

        report = fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)

    assert hub.downloads() == ["README.md"]
    assert report.downloaded == ("README.md",)
    assert (tmp_path / "README.md").read_bytes() == FILES["README.md"]


@pytest.mark.parametrize(
    "served",
    [b"a made-up datasex\n", b"a made-up", b"a made-up dataset\nand more\n"],
    ids=["one byte changed", "short", "long"],
)
@pytest.mark.parametrize("already", [None, b"left from before"], ids=["new", "over"])
def test_a_wrong_file_from_the_server_is_refused_and_leaves_nothing(
    tmp_path: Path, served: bytes, already: bytes | None
) -> None:
    if already is not None:
        (tmp_path / "README.md").write_bytes(already)

    with (
        serve(FILES | {"README.md": served}) as hub,
        pytest.raises(ChecksumError, match=r"README\.md"),
    ):
        fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)

    # Neither under the final name nor under a temporary one.
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == []


def test_a_transfer_cut_off_midway_is_refused_and_can_be_fetched_again(
    tmp_path: Path,
) -> None:
    with serve(FILES) as hub:
        hub.cut_off = {"images/page one.png"}
        with pytest.raises(DownloadError, match=r"images/page%20one\.png"):
            fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)
        assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == ["README.md"]

        hub.cut_off = set[str]()
        report = fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)

    assert report.kept == ("README.md",)
    assert (tmp_path / "images" / "page one.png").read_bytes() == FILES[
        "images/page one.png"
    ]


def test_a_transfer_longer_than_the_file_is_stopped_there(tmp_path: Path) -> None:
    # The server breaks off halfway through far more than the file should be.
    # Reading on to the end would find the break; stopping finds the length.
    with serve({"README.md": b"x" * 4_000_000}) as hub:
        hub.cut_off = {"README.md"}
        with pytest.raises(ChecksumError, match="longer"):
            fetch(manifest_of({"README.md": b"short"}), tmp_path, endpoint=hub.url)

    assert list(tmp_path.iterdir()) == []


def test_a_file_the_server_does_not_have_is_refused(tmp_path: Path) -> None:
    with (
        serve({}) as hub,
        pytest.raises(DownloadError, match=r"README\.md.*404"),
    ):
        fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)


def test_a_file_name_as_long_as_a_file_system_allows_is_written(
    tmp_path: Path,
) -> None:
    # In OmniDocBench's manifest the longest file name, in Chinese, is 243 bytes
    # (its path, 250); this one is 250.
    files = {"images/" + "页" * 82 + ".jpg": b"made up"}
    with serve(files) as hub:
        fetch(manifest_of(files), tmp_path, endpoint=hub.url)

    assert [p.name for p in (tmp_path / "images").iterdir()] == ["页" * 82 + ".jpg"]
