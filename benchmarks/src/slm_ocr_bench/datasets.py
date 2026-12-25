"""The benchmarks' datasets, fetched at a pinned revision and checked (C128)."""

import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import quote

import httpx

from slm_ocr.pipeline.documents import MAX_DOCUMENT_BYTES

HUB_ENDPOINT = "https://huggingface.co"


@dataclass(frozen=True)
class PinnedDataset:
    """Where a benchmark's dataset is, and the commit of it the project uses."""

    repository: str
    revision: str


# OmniDocBench v1.6 (C114) and olmOCR-bench (C116). Changing a revision means
# making its manifest again: scripts/dataset_manifest.py.
DATASETS = {
    "omnidocbench": PinnedDataset(
        "opendatalab/OmniDocBench", "aa1ee96d106dbe53d0ae59474d75c6e6d9b53fec"
    ),
    "olmocrbench": PinnedDataset(
        "allenai/olmOCR-bench", "54a96a6fb6a2bd3b297e59869491db4d3625b711"
    ),
}

MANIFESTS = Path(__file__).parent / "manifests"

_TIMEOUT = httpx.Timeout(60)
_REPOSITORY = re.compile(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*", re.ASCII)
_COMMIT = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
# The hosts a redirect may lead to, beside the endpoint's own: the Hub and the
# hosts its files are served from.
_HUB_HOST = "huggingface.co"
_HUB_FILE_HOSTS = ".hf.co"
# An endpoint on this machine, as a test's stand-in is, may speak plain HTTP.
_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})


class FetchError(Exception):
    """A dataset that cannot be fetched."""


class ManifestError(FetchError):
    """A manifest that does not say exactly what to fetch."""


class DownloadError(FetchError):
    """A file could not be downloaded."""


class ChecksumError(FetchError):
    """A downloaded file does not have the size or SHA-256 it should."""


@dataclass(frozen=True)
class DatasetFile:
    """A file of a dataset, with the size and SHA-256 it must have."""

    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Manifest:
    """Every file of a dataset at one revision.

    The revision is a commit, so that every URL made from a manifest names one.
    """

    repository: str
    revision: str
    files: tuple[DatasetFile, ...]

    def __post_init__(self) -> None:
        if not _REPOSITORY.fullmatch(self.repository):
            raise ManifestError(f"{self.repository!r} is not a repository")
        if not _COMMIT.fullmatch(self.revision):
            raise ManifestError(
                f"{self.revision!r} is not a commit: a URL must name one, "
                "not a branch or a tag"
            )
        seen: set[str] = set()
        for file in self.files:
            # A path is relative, and every part of it is a name, on Windows too,
            # where "\\" separates and ":" names a drive.
            if any(mark in file.path for mark in "\\:") or any(
                part in ("", ".", "..") for part in file.path.split("/")
            ):
                raise ManifestError(f"{file.path!r} is not a path within a dataset")
            if file.path in seen:
                raise ManifestError(f"{file.path!r} is listed twice")
            seen.add(file.path)
            if file.size < 0:
                raise ManifestError(f"{file.path!r} has no size of {file.size}")
            if not _SHA256.fullmatch(file.sha256):
                raise ManifestError(f"{file.path!r} has no SHA-256: {file.sha256!r}")

    @property
    def total_bytes(self) -> int:
        return sum(file.size for file in self.files)

    def to_json(self) -> str:
        """The manifest as it is committed, one file to a line."""
        head = json.dumps(
            {"repository": self.repository, "revision": self.revision}, indent=2
        ).removesuffix("\n}")
        files = ",\n".join(
            "    " + json.dumps(asdict(file), ensure_ascii=False) for file in self.files
        )
        return f'{head},\n  "files": [\n{files}\n  ]\n}}\n'


def load_manifest(benchmark: str) -> Manifest:
    """The committed manifest of ``benchmark``'s dataset."""
    pin = DATASETS[benchmark]
    path = MANIFESTS / f"{benchmark}.json"
    try:
        held = json.loads(path.read_bytes())
        manifest = Manifest(
            held["repository"],
            held["revision"],
            tuple(DatasetFile(**file) for file in held["files"]),
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ManifestError(f"cannot read the manifest {path}: {error!r}") from error
    if (manifest.repository, manifest.revision) != (pin.repository, pin.revision):
        raise ManifestError(
            f"{path} is of {manifest.repository} at {manifest.revision}, "
            f"not of {pin.repository} at {pin.revision}, which is pinned"
        )
    return manifest


def dataset_dir(benchmark: str) -> Path:
    """Where ``benchmark``'s dataset is kept: in the cache in the home
    directory, one directory for each revision (C128)."""
    revision = DATASETS[benchmark].revision
    return Path.home() / ".cache" / "slm-ocr" / "benchmarks" / benchmark / revision


def pages_over_document_limit(manifest: Manifest) -> tuple[DatasetFile, ...]:
    """OmniDocBench's page images that are larger than the largest document the
    pipeline accepts by default (C117)."""
    return tuple(
        file
        for file in manifest.files
        if file.path.startswith("images/") and file.size > MAX_DOCUMENT_BYTES
    )


@dataclass(frozen=True)
class Fetched:
    """What a fetch did: the paths it downloaded and those it kept."""

    downloaded: tuple[str, ...]
    kept: tuple[str, ...]


def resolve_url(
    endpoint: str,
    repository: str,
    revision: str,
    path: str,
    *,
    under: str = "datasets/",
) -> str:
    """Where ``endpoint`` serves the file at ``path`` of ``repository``, as it is
    at the commit ``revision``. ``under`` is where the Hub keeps repositories of
    its kind: ``datasets/``, or nothing for a model's."""
    return f"{endpoint}/{under}{repository}/resolve/{revision}/{quote(path)}"


def wrong_files(manifest: Manifest, directory: Path) -> tuple[str, ...]:
    """The files of ``manifest`` that ``directory`` does not hold with their size
    and SHA-256."""
    return tuple(
        file.path
        for file in manifest.files
        if not _is_right(directory / file.path, file)
    )


def fetch(
    manifest: Manifest,
    directory: Path,
    *,
    endpoint: str = HUB_ENDPOINT,
    under: str = "datasets/",
) -> Fetched:
    """Write every file of ``manifest`` into ``directory``."""
    downloaded: list[str] = []
    kept: list[str] = []
    with hub_client(endpoint) as client:
        for file in manifest.files:
            target = directory / file.path
            if _is_right(target, file):
                kept.append(file.path)
                continue
            url = resolve_url(
                endpoint,
                manifest.repository,
                manifest.revision,
                file.path,
                under=under,
            )
            _download(client, url, file, target)
            downloaded.append(file.path)
    return Fetched(tuple(downloaded), tuple(kept))


def hub_client(
    endpoint: str, *, transport: httpx.BaseTransport | None = None
) -> httpx.Client:
    """A client for the Hub at ``endpoint``: it verifies every server and follows
    the Hub's redirects, refusing one that leads anywhere else.

    Plain HTTP is allowed only if ``endpoint`` is itself an ``http://`` URL of
    this machine, so an HTTPS endpoint is never downgraded.
    """
    hub = httpx.URL(endpoint)
    plain = hub.scheme == "http" and hub.host in _LOOPBACK

    def check(request: httpx.Request) -> None:
        url = request.url
        if url.scheme != "https" and not (plain and url.host in _LOOPBACK):
            raise DownloadError(f"{url} is not HTTPS; nothing is fetched without TLS")
        if not (
            url.host in (hub.host, _HUB_HOST) or url.host.endswith(_HUB_FILE_HOSTS)
        ):
            raise DownloadError(f"{url} is not a host of the Hub; it is not asked")

    return httpx.Client(
        timeout=_TIMEOUT,
        follow_redirects=True,
        transport=transport,
        # Run for every request, a redirect's included.
        event_hooks={"request": [check]},
    )


def _is_right(path: Path, file: DatasetFile) -> bool:
    """Whether the file at ``path`` is there with its size and SHA-256. It is
    read and hashed each time: a present file is not trusted."""
    if not path.is_file() or path.stat().st_size != file.size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == file.sha256


def _download(client: httpx.Client, url: str, file: DatasetFile, target: Path) -> None:
    """``url`` at ``target``, if it has the size and SHA-256 of ``file``.

    It is written under a temporary name and renamed once it has been checked,
    so a partial or altered file is never found at its place.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    # A wrong file is not left in place if the download fails.
    target.unlink(missing_ok=True)
    digest = hashlib.sha256()
    size = 0
    # In the same directory, so that the rename is atomic. The name does not
    # repeat the file's, which may already be as long as a name can be.
    descriptor, name = tempfile.mkstemp(
        dir=target.parent, prefix=".fetch-", suffix=".partial"
    )
    partial = Path(name)
    try:
        try:
            with (
                os.fdopen(descriptor, "wb") as stream,
                client.stream("GET", url) as response,
            ):
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > file.size:
                        break
                    digest.update(chunk)
                    stream.write(chunk)
        except httpx.HTTPError as error:
            raise DownloadError(f"cannot download {url}: {error}") from error
        if size > file.size:
            raise ChecksumError(f"{url} is longer than the {file.size} bytes expected")
        if size != file.size:
            raise ChecksumError(f"{url} is {size} bytes, not {file.size}")
        if digest.hexdigest() != file.sha256:
            raise ChecksumError(
                f"{url} has SHA-256 {digest.hexdigest()}, not {file.sha256}"
            )
        # Readable by others, as an ordinary file is; `mkstemp` makes it private.
        partial.chmod(0o644)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
