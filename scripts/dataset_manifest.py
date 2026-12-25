"""Make the manifests of the benchmarks' datasets from the Hub's API (C128).

    uv run --locked python scripts/dataset_manifest.py

For each dataset pinned in ``slm_ocr_bench.datasets`` it lists the revision's
files and writes their paths, sizes and SHA-256s. A file in Git LFS has its
SHA-256 in the listing (the LFS object ID). A file outside LFS is downloaded to
be hashed, and checked against the Git object ID the listing gives it: these are
the datasets' small files, such as olmOCR-bench's tests and the READMEs. An
image or a PDF is never downloaded.
"""

import argparse
import hashlib
from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Any, cast

import httpx

from slm_ocr_bench import datasets
from slm_ocr_bench.datasets import (
    HUB_ENDPOINT,
    DatasetFile,
    FetchError,
    Manifest,
    hub_client,
    resolve_url,
)

# What a benchmark's pages are. The Hub keeps them in LFS.
_PAGES = frozenset(
    {".bmp", ".gif", ".jpeg", ".jpg", ".pdf", ".png", ".tif", ".tiff", ".webp"}
)


def manifest_from_hub(
    repository: str, revision: str, *, endpoint: str = HUB_ENDPOINT
) -> Manifest:
    """The manifest of ``repository`` at ``revision``, its files in the order of
    their paths."""
    try:
        with hub_client(endpoint) as client:
            entries = _listing(
                client, f"{endpoint}/api/datasets/{repository}/tree/{revision}"
            )
            files = [
                _described(
                    client,
                    resolve_url(endpoint, repository, revision, str(entry["path"])),
                    entry,
                )
                for entry in entries
                if entry["type"] == "file"
            ]
    except httpx.HTTPError as error:
        raise FetchError(f"cannot list {repository} at {revision}: {error}") from error
    return Manifest(repository, revision, tuple(sorted(files, key=lambda f: f.path)))


def _listing(client: httpx.Client, url: str) -> list[dict[str, Any]]:
    """Every entry of the listing at ``url``, which the Hub gives in pages."""
    entries: list[dict[str, Any]] = []
    response = client.get(url, params={"recursive": "true"})
    while True:
        response.raise_for_status()
        entries += cast(list[dict[str, Any]], response.json())
        following = response.links.get("next")
        if following is None:
            return entries
        response = client.get(following["url"])


def _described(client: httpx.Client, url: str, entry: dict[str, Any]) -> DatasetFile:
    path, size = str(entry["path"]), int(entry["size"])
    if "lfs" in entry:
        return DatasetFile(path, size, str(entry["lfs"]["oid"]))
    if PurePosixPath(path).suffix.lower() in _PAGES:
        raise FetchError(
            f"{path} is not in LFS, so the listing gives no SHA-256 for it, and "
            "an image or a PDF is not downloaded to make one"
        )
    response = client.get(url)
    response.raise_for_status()
    data = response.content
    # Git's object ID for a file, which shows that this is the file listed.
    blob = hashlib.sha1(b"blob %d\0" % len(data), usedforsecurity=False)
    blob.update(data)
    if len(data) != size or blob.hexdigest() != entry["oid"]:
        raise FetchError(f"{path} is not the file the listing describes")
    return DatasetFile(path, size, hashlib.sha256(data).hexdigest())


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Make the datasets' manifests.")
    parser.add_argument("--endpoint", default=HUB_ENDPOINT, help="the Hub's URL")
    endpoint = cast(str, parser.parse_args(argv).endpoint)
    datasets.MANIFESTS.mkdir(parents=True, exist_ok=True)
    for name, pin in datasets.DATASETS.items():
        manifest = manifest_from_hub(pin.repository, pin.revision, endpoint=endpoint)
        path = datasets.MANIFESTS / f"{name}.json"
        path.write_text(manifest.to_json(), encoding="utf-8", newline="\n")
        size = sum(file.size for file in manifest.files)
        print(f"{name}: {len(manifest.files)} files, {size} bytes")


if __name__ == "__main__":
    main()
