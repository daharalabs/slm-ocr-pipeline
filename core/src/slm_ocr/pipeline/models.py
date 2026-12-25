"""Fetching and checking model weights.

Weights are downloaded only by an explicit command, ``slm-ocr models fetch``,
from a URL that names the revision by commit, and are used only if their
SHA-256 is the one written here (C18, S1). A file is written under a temporary
name and renamed once it has been checked, so a partial or altered file is never
found at its place. Loading the weights downloads nothing.

This covers the layout model; the recognisers' weights are the engine's.

The worker's Dockerfile copies this file alone to fetch the weights as the image
is built, so it imports nothing else of the package.
"""

import hashlib
import os
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import httpx

LAYOUT_REPOSITORY = "PaddlePaddle/PP-DocLayoutV3_onnx"
LAYOUT_REVISION = "46bbdf188bb0a772c08aed74882ce7e51a8f1ea6"

MODELS_DIR_VARIABLE = "SLM_OCR_MODELS_DIR"

FETCH_COMMAND = "slm-ocr models fetch"

_TIMEOUT = httpx.Timeout(60)


@dataclass(frozen=True)
class ModelFile:
    """A file of a model, and the SHA-256 it must have."""

    name: str
    sha256: str


LAYOUT_FILES = (
    ModelFile(
        "inference.onnx",
        "45bf71750b00739a41fc209f132eb104a4d6b5bb29483c9078164d8b87cf28ba",
    ),
    ModelFile(
        "inference.yml",
        "506fcfac13b3b546ae40d7886b44126420f392adb694e3f8bb6a6286a1f90fdc",
    ),
)


class ModelError(Exception):
    """Weights that cannot be fetched or used."""


class MissingWeightsError(ModelError):
    """The weights are not in the models directory, or are not the right ones."""


class DownloadError(ModelError):
    """A file could not be downloaded."""


class ChecksumError(ModelError):
    """A downloaded file does not have the SHA-256 it should."""


def models_dir(configured: Path | None = None) -> Path:
    """``configured``, or else ``SLM_OCR_MODELS_DIR``, or else the cache in the
    home directory."""
    if configured is not None:
        return configured
    named = os.environ.get(MODELS_DIR_VARIABLE)
    if named:
        return Path(named)
    return Path.home() / ".cache" / "slm-ocr" / "models"


def layout_model_dir(configured: Path | None = None) -> Path:
    """Where the layout model's files are, one directory for each revision."""
    name = LAYOUT_REPOSITORY.split("/")[1]
    return models_dir(configured) / name / LAYOUT_REVISION


def fetch_layout_model(
    configured: Path | None = None,
    *,
    files: Sequence[ModelFile] = LAYOUT_FILES,
    transport: httpx.BaseTransport | None = None,
) -> Path:
    """Download the layout model's ``files`` that are missing or wrong, and
    return their directory.

    ``transport`` takes the place of the network in tests.
    """
    directory = layout_model_dir(configured)
    directory.mkdir(parents=True, exist_ok=True)
    base = f"https://huggingface.co/{LAYOUT_REPOSITORY}/resolve/{LAYOUT_REVISION}"
    with httpx.Client(
        transport=transport, timeout=_TIMEOUT, follow_redirects=True
    ) as client:
        for file in files:
            path = directory / file.name
            if not (path.is_file() and _sha256(path) == file.sha256):
                _download(client, f"{base}/{file.name}", file, path)
    return directory


def check_layout_model(
    configured: Path | None = None, *, files: Sequence[ModelFile] = LAYOUT_FILES
) -> Path:
    """The directory of the layout model, once each of its ``files`` is there
    with its SHA-256. Raises ``MissingWeightsError``."""
    directory = layout_model_dir(configured)
    for file in files:
        path = directory / file.name
        if not path.is_file():
            problem = f"{path} is missing"
        elif _sha256(path) != file.sha256:
            problem = f"{path} does not have the SHA-256 it should"
        else:
            continue
        raise MissingWeightsError(
            f"the layout model's weights are not ready: {problem}. "
            f"Run `{FETCH_COMMAND}` to download them."
        )
    return directory


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _download(client: httpx.Client, url: str, file: ModelFile, path: Path) -> None:
    """``url`` at ``path``, if what it holds has the SHA-256 of ``file``."""
    digest = hashlib.sha256()
    # In the same directory, so that the rename is atomic.
    descriptor, name = tempfile.mkstemp(
        dir=path.parent, prefix=f"{path.name}.", suffix=".partial"
    )
    partial = Path(name)
    try:
        try:
            with (
                os.fdopen(descriptor, "wb") as stream,
                client.stream("GET", url) as got,
            ):
                got.raise_for_status()
                for chunk in got.iter_bytes():
                    digest.update(chunk)
                    stream.write(chunk)
        except httpx.HTTPError as error:
            raise DownloadError(f"cannot download {url}: {error}") from error
        if digest.hexdigest() != file.sha256:
            raise ChecksumError(
                f"{url} has SHA-256 {digest.hexdigest()}, not {file.sha256}; "
                "nothing was written"
            )
        # Readable by others, as an ordinary file is; `mkstemp` makes it private.
        partial.chmod(0o644)
        partial.replace(path)
    finally:
        with suppress(FileNotFoundError):
            partial.unlink()
