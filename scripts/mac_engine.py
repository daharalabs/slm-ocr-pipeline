"""Run a local **engine** for a recogniser profile on a Mac: a pinned build of
llama.cpp's ``llama-server`` and pinned GGUF weights.

    just mac-engine glm-ocr
    just mac-engine qwen3.5-4b

A smoke test of the pipeline, never a measurement (C63 to C66 in
``plans/milestone-04-inference-on-modal.md``).

Everything is kept under ``~/.cache/slm-ocr/mac-engine/`` and used only with the
size and SHA-256 written here: a file already there is hashed again, and a
download is written under a temporary name and renamed once it has been checked.
What a stopped download left under a temporary name is removed before the file is
downloaded again. The engine's archive is unpacked afresh on each run.
"""

import argparse
import hashlib
import json
import math
import os
import platform
import re
import shutil
import sys
import tarfile
import tempfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import httpx

from slm_ocr.pipeline.documents import DocumentConfig
from slm_ocr.pipeline.profiles import RecogniserProfile, load_profile


@dataclass(frozen=True)
class PinnedFile:
    """A file to download, and the size and SHA-256 it must have."""

    name: str
    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Recogniser:
    """The GGUF files of one recogniser, and the name the engine serves it
    under."""

    served_as: str
    directory: str
    revision: str
    """The commit of the GGUF repository, which both URLs name."""

    weights: PinnedFile
    projector: PinnedFile


@dataclass(frozen=True)
class Pins:
    """What a run downloads."""

    engine: PinnedFile
    server: str
    """Where ``llama-server`` is in the engine's archive."""

    recognisers: Mapping[str, Recogniser]
    """By the recogniser profile's name."""


class MacEngineError(Exception):
    """Why the engine could not be started, for the person who asked."""


ENGINE_BUILD = "b13681"

_GLM_REVISION = "65a42de1148dbed2297e922b5dbc7d9b70c36578"
_QWEN_REVISION = "8d43d974efc48399cb58957ad49c8b26bf5a109c"


def _weight(
    repository: str, revision: str, name: str, size: int, sha256: str
) -> PinnedFile:
    url = f"https://huggingface.co/{repository}/resolve/{revision}/{name}"
    return PinnedFile(name, url, size, sha256)


PINS = Pins(
    engine=PinnedFile(
        f"llama-{ENGINE_BUILD}-bin-macos-arm64.tar.gz",
        "https://github.com/ggml-org/llama.cpp/releases/download/"
        f"{ENGINE_BUILD}/llama-{ENGINE_BUILD}-bin-macos-arm64.tar.gz",
        17_906_490,
        "7394369cf68fb72757fe7308c6a0546b1f764e6f152010f68e0888e8ee02f1fd",
    ),
    server=f"llama-{ENGINE_BUILD}/llama-server",
    recognisers={
        "glm-ocr": Recogniser(
            served_as="zai-org/GLM-OCR",
            directory="GLM-OCR-GGUF",
            revision=_GLM_REVISION,
            weights=_weight(
                "ggml-org/GLM-OCR-GGUF",
                _GLM_REVISION,
                "GLM-OCR-f16.gguf",
                1_785_771_648,
                "b06675e983db9593db78603b06f097e48c0cf078b37731c0a09612f4a249cf6f",
            ),
            projector=_weight(
                "ggml-org/GLM-OCR-GGUF",
                _GLM_REVISION,
                "mmproj-GLM-OCR-Q8_0.gguf",
                484_403_648,
                "9c4b58e33e316ed142eb5dcb41abec3844d3e6e5dc361ffb782c3fa9d175141f",
            ),
        ),
        "qwen3.5-4b": Recogniser(
            served_as="Qwen/Qwen3.5-4B",
            directory="Qwen3.5-4B-GGUF",
            revision=_QWEN_REVISION,
            weights=_weight(
                "ggml-org/Qwen3.5-4B-GGUF",
                _QWEN_REVISION,
                "Qwen3.5-4B-BF16.gguf",
                8_424_393_664,
                "23ac53ca9a982b6e5f400a8d0efc97cf70734192e47ecd4babd8e7e0a53ed579",
            ),
            projector=_weight(
                "ggml-org/Qwen3.5-4B-GGUF",
                _QWEN_REVISION,
                "mmproj-Qwen3.5-4B-BF16.gguf",
                675_569_120,
                "aebc8a348f0be53d0eb7efc28fd2a42aa224c800a6c83fc9d42d5b96c7fa47c0",
            ),
        ),
    },
)

# The loopback address only; the port the documented commands name.
_HOST = "127.0.0.1"
_PORT = 18080

# `slm-ocr parse --concurrency 2` matches it, so that no request waits in the
# engine's queue past the client's read timeout.
_SLOTS = 2

# C59's bound: the largest image a page becomes, this much for the prompt and
# the profile's token limit, rounded up to a multiple of this.
_PROMPT_TOKENS = 256
_CONTEXT_STEP = 4096


def _context_per_slot(profile: RecogniserProfile) -> int:
    """The context one request needs at most (C59)."""
    geometry = profile.geometry
    # A page's longer side is at most the cap, so no page image is larger than a
    # square at the cap, and no image the client sends than `max_pixels`.
    cap = DocumentConfig().max_long_side
    if cap * cap > geometry.max_pixels:
        image = geometry.max_pixels // geometry.multiple**2
    else:
        width, height = geometry.resized(cap, cap)
        image = width * height // geometry.multiple**2
    needed = image + _PROMPT_TOKENS + profile.max_tokens
    return math.ceil(needed / _CONTEXT_STEP) * _CONTEXT_STEP


def engine_command(
    name: str,
    profile: RecogniserProfile,
    *,
    server: Path,
    files: Path,
    pins: Pins = PINS,
) -> list[str]:
    """The command that serves the recogniser of profile ``name``, whose pinned
    files are in ``files``, with the settings that match ``profile`` (C65)."""
    recogniser = pins.recognisers[name]
    geometry = profile.geometry
    # One image token covers a square of this side.
    token = geometry.multiple**2
    command = [
        str(server),
        "--model", str(files / recogniser.weights.name),
        "--mmproj", str(files / recogniser.projector.name),
        "--alias", recogniser.served_as,
        "--parallel", str(_SLOTS),
        # The engine divides its context among the slots.
        "--ctx-size", str(_SLOTS * _context_per_slot(profile)),
        # Never lower the context, or anything else, to fit the memory there is.
        "--fit", "off",
        # The client has resized each image; the engine is not to again.
        "--image-min-tokens", str(geometry.min_pixels // token),
        "--image-max-tokens", str(geometry.max_pixels // token),
        "--no-cache-prompt",
        "--cache-ram", "0",
        "--host", _HOST,
        "--port", str(_PORT),
        "--no-webui",
        "--offline",
        # By default any web page open in a browser may call the engine, and
        # read what it is working on.
        "--cors-origins", "localhost",
        "--no-slots",
    ]  # fmt: skip
    if (template := profile.sampling.chat_template_kwargs) is not None:
        # Off at the server as well as in each request.
        command += [
            "--chat-template-kwargs",
            json.dumps(template.model_dump(), separators=(",", ":")),
        ]
    return command


# A weight URL fixes the revision it is downloaded from.
_AT_A_COMMIT = re.compile(r"/resolve/[0-9a-f]{40}/")


def _check_names_commit(pinned: PinnedFile) -> None:
    if not _AT_A_COMMIT.search(pinned.url):
        raise MacEngineError(
            f"the URL of {pinned.name} names no commit, so it is not downloaded: "
            f"{pinned.url}"
        )


def _check_platform() -> None:
    system, machine = platform.system(), platform.machine()
    if (system, machine) != ("Darwin", "arm64"):
        raise MacEngineError(
            "the pinned engine is built for macOS on arm64 (an Apple-silicon Mac); "
            f"this is {system} on {machine}"
        )


def cache_dir() -> Path:
    return Path.home() / ".cache" / "slm-ocr" / "mac-engine"


def _matches(path: Path, pinned: PinnedFile) -> bool:
    if not path.is_file() or path.stat().st_size != pinned.size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == pinned.sha256


def _fetch(client: httpx.Client, pinned: PinnedFile, directory: Path) -> Path:
    """``pinned`` in ``directory``, downloaded unless the right file is there."""
    path = directory / pinned.name
    if _matches(path, pinned):
        print(f"kept {pinned.name}")
        return path
    print(f"downloading {pinned.name}", flush=True)
    directory.mkdir(parents=True, exist_ok=True)
    # A process that is terminated removes nothing, so what an earlier run had
    # downloaded may still be there, under a name no later run would choose.
    for left in directory.glob(f"{pinned.name}.*.partial"):
        left.unlink(missing_ok=True)
    # A wrong file does not stay under the name, whatever comes of the download.
    path.unlink(missing_ok=True)
    _download(client, pinned, path)
    return path


def _download(client: httpx.Client, pinned: PinnedFile, path: Path) -> None:
    digest = hashlib.sha256()
    size = 0
    # In the same directory, so that the rename is atomic.
    descriptor, name = tempfile.mkstemp(
        dir=path.parent, prefix=f"{path.name}.", suffix=".partial"
    )
    partial = Path(name)
    try:
        try:
            with (
                os.fdopen(descriptor, "wb") as stream,
                client.stream("GET", pinned.url) as got,
            ):
                got.raise_for_status()
                for chunk in got.iter_bytes():
                    size += len(chunk)
                    # No more than the file can hold is written to the disk.
                    if size > pinned.size:
                        break
                    digest.update(chunk)
                    stream.write(chunk)
        except httpx.HTTPError as error:
            raise MacEngineError(f"cannot download {pinned.name}: {error}") from error
        if size != pinned.size:
            raise MacEngineError(
                f"{pinned.name} from {pinned.url} does not have the size it should; "
                "nothing was written"
            )
        if digest.hexdigest() != pinned.sha256:
            raise MacEngineError(
                f"{pinned.name} from {pinned.url} does not have the SHA-256 it "
                "should; nothing was written"
            )
        partial.chmod(0o644)
        partial.replace(path)
    finally:
        with suppress(FileNotFoundError):
            partial.unlink()


def _unpack(archive: Path, directory: Path) -> None:
    """``archive`` unpacked into ``directory``, which is emptied first, so that
    nothing of an earlier run is left in it."""
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True)
    with tarfile.open(archive) as tar:
        # Refuses a member that would be written, or point, outside the directory.
        tar.extractall(directory, filter="data")


# The engine reads a setting from a variable of these prefixes when the command
# line does not give it.
_ENGINE_VARIABLES = ("LLAMA_", "MTMD_")


def _environment(cache: Path) -> dict[str, str]:
    """This process's environment without the engine's variables, and with the
    engine's own cache in ours."""
    kept = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(_ENGINE_VARIABLES)
    }
    return kept | {"LLAMA_CACHE": str(cache / "llama-cache")}


def _replace_process(command: list[str], environment: dict[str, str]) -> None:
    """Run ``command`` in place of this process, in the foreground."""
    sys.stdout.flush()
    os.execve(command[0], command, environment)  # noqa: S606 - a checked file


def main(
    argv: Sequence[str] | None = None,
    *,
    cache: Path | None = None,
    pins: Pins = PINS,
    start: Callable[[list[str], dict[str, str]], None] = _replace_process,
) -> int:
    parser = argparse.ArgumentParser(prog="mac_engine.py")
    parser.add_argument("profile", choices=sorted(pins.recognisers))
    name: str = parser.parse_args(argv).profile
    recogniser = pins.recognisers[name]
    cache = cache or cache_dir()
    try:
        _check_platform()
        for weight_file in (recogniser.weights, recogniser.projector):
            _check_names_commit(weight_file)
        with httpx.Client(follow_redirects=True, timeout=60) as client:
            archive = _fetch(client, pins.engine, cache)
            weights_dir = cache / recogniser.directory / recogniser.revision
            _fetch(client, recogniser.weights, weights_dir)
            _fetch(client, recogniser.projector, weights_dir)
        engine = cache / "engine"
        _unpack(archive, engine)
        if not (engine / pins.server).is_file():
            raise MacEngineError(f"{pins.server} is not in {pins.engine.name}")
        command = engine_command(
            name,
            load_profile(name),
            server=engine / pins.server,
            files=weights_dir,
            pins=pins,
        )
        print(f"starting {command[0]} on http://{_HOST}:{_PORT}", flush=True)
        start(command, _environment(cache))
    except (MacEngineError, OSError, tarfile.TarError) as error:
        print(f"mac-engine: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
