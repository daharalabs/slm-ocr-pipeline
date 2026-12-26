"""The GLM-OCR SDK, run in an environment of its own (C113, C119).

The SDK runs self-hosted only. Its configuration is the installed package's own
``config.yaml`` with the named keys below changed, and nothing else: a change to
where the pages are sent, or to how they travel there. It runs with an
environment that holds only what it needs, so that no variable of the caller's,
the vendor's API key among them, reaches it, and with an empty ``--env-file``,
so that it looks for no ``.env``. What the SDK makes of the file is read back
and refused if a changed key does not have the value meant, if anything else
differs from the shipped file alone, or if the vendor's cloud is on.

Nothing here imports the SDK: ``benchmarks/envs/glmocr/driver.py`` does.
"""

import json
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from slm_ocr.pipeline import models
from slm_ocr_bench import datasets
from slm_ocr_bench.results import without_secret_keys
from slm_ocr_bench.scorer_environment import (
    passed_on,
    uv_directories,
)

# The release of C119: 0.1.5, of 2026-04-08. The environment locks it.
VERSION = "0.1.5"
TAG = "v0.1.5"
COMMIT = "98ef9846c7045774ff5391a50139e5cbe2850b54"

ENVIRONMENT = Path("benchmarks/envs/glmocr")

# The SDK's layout model, PP-DocLayoutV3 for Transformers, at a pinned commit
# (C57). Its weights are those the SDK would download by name; only the README
# of the repository has changed since the release.
LAYOUT = datasets.Manifest(
    "PaddlePaddle/PP-DocLayoutV3_safetensors",
    "e4f489dc536556fc1be02b973ba06756e0d4a2ac",
    (
        datasets.DatasetFile(
            "config.json",
            2460,
            "3cf834b91d23a756b1519bce4db42c09e852f3e35c35092dd5a3e253a50c071a",
        ),
        datasets.DatasetFile(
            "model.safetensors",
            133270468,
            "5ea422c6cc5fe759a47e1357c35639b58173508e025a3131cbe4b6ac59e2b85e",
        ),
        datasets.DatasetFile(
            "preprocessor_config.json",
            575,
            "519fe0187a43a1ca429e3ad8317bab8700f0d5e8fb3a6e3a0a413ffac078ba42",
        ),
    ),
)

FETCH_LAYOUT = "just bench-fetch glmocr-layout"

# Where the cloud mode would send, were it on: a name that resolves nowhere
# (RFC 2606), so that no page can reach the vendor even then.
NO_CLOUD = "https://cloud-disabled.invalid/"


class SdkError(Exception):
    """The SDK cannot be run, or did not make of its configuration what was
    meant."""


def layout_dir(configured: Path | None = None) -> Path:
    """Where the SDK's layout model is kept, beside the pipeline's."""
    name = LAYOUT.repository.split("/")[1]
    return models.models_dir(configured) / name / LAYOUT.revision


def check_layout(configured: Path | None = None) -> Path:
    """The directory of the layout model, once every file of it is there with its
    size and SHA-256."""
    directory = layout_dir(configured)
    if wrong := datasets.wrong_files(LAYOUT, directory):
        raise SdkError(
            f"the SDK's layout model is not ready: {', '.join(wrong)} in {directory} "
            f"is missing or not as pinned. Run `{FETCH_LAYOUT}` to download it."
        )
    # Whole: the SDK is run in another directory.
    return directory.resolve()


@dataclass(frozen=True)
class Changes:
    """The keys of the shipped ``config.yaml`` a run changes, by their dotted
    names, of two kinds (C119)."""

    where_to_send: Mapping[str, JsonValue]
    transport: Mapping[str, JsonValue]


def api_url(base_url: str) -> str:
    """The chat completions URL of the engine at ``base_url``, with its port
    written: the SDK checks that the engine answers on the port it is
    configured with, which is otherwise 8080 whatever the URL says."""
    split = urlsplit(base_url)
    netloc = split.netloc
    if split.port is None:
        netloc += ":443" if split.scheme == "https" else ":80"
    path = f"{split.path.rstrip('/')}/v1/chat/completions"
    return urlunsplit((split.scheme, netloc, path, split.query, ""))


def changes(
    *, base_url: str, headers: Mapping[str, str], model: str, weights: Path
) -> Changes:
    url = api_url(base_url)
    where: dict[str, JsonValue] = {
        "pipeline.maas.enabled": False,
        "pipeline.maas.api_url": NO_CLOUD,
        "pipeline.ocr_api.api_url": url,
        "pipeline.ocr_api.headers": dict(headers),
        "pipeline.ocr_api.model": model,
        "pipeline.layout.device": "cpu",
        "pipeline.layout.model_dir": str(weights),
    }
    # The shipped file does not verify the engine's certificate, which would give
    # the proxy's token to whoever stands in the way.
    transport: dict[str, JsonValue] = (
        {"pipeline.ocr_api.verify_ssl": True} if url.startswith("https:") else {}
    )
    return Changes(where, transport)


@dataclass(frozen=True)
class Completed:
    """A command that has run."""

    returncode: int
    stdout: str
    stderr: str


# Runs a command with an environment, in a directory, with what is given it on
# standard input.
Execute = Callable[[Sequence[str], Mapping[str, str], Path, str | None], Completed]


def execute(
    command: Sequence[str],
    environment: Mapping[str, str],
    directory: Path,
    stdin: str | None,
) -> Completed:
    try:
        done = subprocess.run(  # noqa: S603 - a list, no shell
            list(command),
            env=dict(environment),
            cwd=directory,
            input=stdin,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as error:
        raise SdkError(f"cannot run {command[0]}: {error}") from error
    return Completed(done.returncode, done.stdout, done.stderr)


class _Configured(BaseModel):
    """What the driver's ``configure`` answers."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    version: str
    packages: dict[str, str]
    effective: dict[str, JsonValue]
    shipped: dict[str, JsonValue]


@dataclass(frozen=True)
class Configuration:
    """The SDK's effective configuration for a run."""

    recorded: dict[str, JsonValue]
    """What a result file says of it: without headers or the engine's address,
    with the names of the changed keys and the versions that can change a
    figure."""

    result_formatter: dict[str, JsonValue]
    skip_labels: frozenset[str]
    """The layout labels whose regions are not recognised, such as pictures."""

    pdf_dpi: JsonValue
    """The resolution PDFs are rendered at."""


def _section(data: Mapping[str, JsonValue], *keys: str) -> dict[str, JsonValue]:
    section: JsonValue = dict(data)
    for key in keys:
        section = cast("dict[str, JsonValue]", section).get(key)
        if not isinstance(section, dict):
            raise SdkError(f"the SDK's configuration has no section {'.'.join(keys)}")
    return cast("dict[str, JsonValue]", section)


def _differences(first: JsonValue, second: JsonValue, at: str) -> list[str]:
    """The dotted keys at which the two configurations differ."""
    if isinstance(first, dict) and isinstance(second, dict):
        return [
            found
            for key in sorted(first.keys() | second.keys())
            for found in _differences(
                first.get(key), second.get(key), f"{at}.{key}" if at else key
            )
        ]
    # ``True`` is not 1 here: a changed type is a change.
    return [] if (type(first), first) == (type(second), second) else [at]


def _checked(answer: _Configured, made: Changes) -> Configuration:
    """The configuration of ``answer``, refused unless it is the shipped one with
    the changes of ``made`` and nothing else."""
    if answer.version != VERSION:
        raise SdkError(
            f"the installed SDK is {answer.version}, not {VERSION}, which is pinned"
        )
    effective = answer.effective
    maas = _section(effective, "pipeline", "maas")
    if maas.get("enabled") is not False:
        raise SdkError("the SDK's cloud mode is on, so it is not run")
    named = {**made.where_to_send, **made.transport}
    for key, meant in named.items():
        *parents, last = key.split(".")
        found = _section(effective, *parents).get(last)
        if (type(found), found) != (type(meant), meant):
            # Not quoted: the headers and the address are secrets.
            raise SdkError(f"the SDK's {key} is not the run's")
    if unnamed := [
        key
        for key in _differences(answer.shipped, effective, "")
        if not any(key == name or key.startswith(f"{name}.") for name in named)
    ]:
        raise SdkError(
            "the SDK's configuration differs from the shipped one in more than the "
            f"keys the run changes: {', '.join(unnamed)}"
        )
    recorded = cast("dict[str, JsonValue]", without_secret_keys(effective))
    # Where the weights are says nothing of which they are; their revision does.
    _section(recorded, "pipeline", "layout").pop("model_dir", None)
    skip = _section(effective, "pipeline", "layout", "label_task_mapping").get("skip")
    return Configuration(
        recorded={
            "sdk_tag": TAG,
            "sdk_commit": COMMIT,
            "packages": dict(answer.packages),
            "where_to_send": list[JsonValue](sorted(made.where_to_send)),
            "transport": list[JsonValue](sorted(made.transport)),
            "effective": recorded,
        },
        result_formatter=_section(effective, "pipeline", "result_formatter"),
        skip_labels=frozenset(cast("list[str]", skip or [])),
        pdf_dpi=_section(effective, "pipeline", "page_loader").get("pdf_dpi"),
    )


class Sdk:
    """The SDK's environment, working in ``directory``, which holds the run's
    configuration, with its headers, and so has to be outside the repository."""

    def __init__(
        self,
        repository: Path,
        environ: Mapping[str, str],
        directory: Path,
        run: Execute = execute,
    ) -> None:
        # Whole paths: the SDK is run in ``directory``, and a relative one would
        # be taken from there.
        directory = directory.resolve()
        self.project = repository.resolve() / ENVIRONMENT
        self.directory = directory
        self.config = directory / "config.yaml"
        self.env_file = directory / "empty.env"
        self.environment = (
            passed_on(environ)
            | uv_directories(environ)
            | {
                # Empty, so that no file of the caller's, such as `.netrc`, is read.
                "HOME": str(directory / "home"),
                "HF_HUB_OFFLINE": "1",
                "HF_HUB_DISABLE_TELEMETRY": "1",
                # The pages go to the engine and nowhere else, so through no
                # proxy of the machine's.
                "NO_PROXY": "*",
            }
        )
        self._run = run

    def check(self) -> None:
        if shutil.which("uv", path=self.environment.get("PATH")) is None:
            raise SdkError("uv is not on PATH")

    def _uv(self, command: Sequence[str], stdin: str | None = None) -> Completed:
        (self.directory / "home").mkdir(parents=True, exist_ok=True)
        # The SDK is given an empty one, so that it looks for none.
        self.env_file.write_text("", "utf-8")
        return self._run(
            ["uv", "run", "--project", str(self.project), "--locked", *command],
            self.environment,
            self.directory,
            stdin,
        )

    def _driver(self, arguments: Sequence[str], stdin: str) -> str:
        done = self._uv(
            ["python", str(self.project / "driver.py"), *arguments], stdin=stdin
        )
        if done.returncode != 0:
            last = "\n".join(done.stderr.strip().splitlines()[-5:])
            raise SdkError(f"the SDK's driver exited {done.returncode}:\n{last}")
        return done.stdout

    def configure(self, made: Changes) -> Configuration:
        """Write the run's configuration, readable by its owner only, and check
        what the SDK makes of it."""
        answered = self._driver(
            [
                "configure",
                "--env-file",
                str(self.env_file),
                "--output",
                str(self.config),
            ],
            json.dumps({**made.where_to_send, **made.transport}),
        )
        try:
            answer = _Configured.model_validate_json(
                answered.strip().rpartition("\n")[2]
            )
        except ValidationError as error:
            # Only its places: the input holds the headers.
            places = ", ".join(str(e["loc"]) for e in error.errors())
            raise SdkError(f"the SDK's driver answered badly at {places}") from None
        self.config.chmod(0o600)
        return _checked(answer, made)

    def parse(self, pages: Path, output: Path) -> Completed:
        """The SDK's own batch command over the images or PDFs of ``pages``
        (C119)."""
        return self._uv(
            [
                "glmocr",
                "parse",
                str(pages.resolve()),
                "--output",
                str(output.resolve()),
                "--config",
                str(self.config),
                "--mode",
                "selfhosted",
                "--env-file",
                str(self.env_file),
            ]
        )

    def reformat(
        self, result_formatter: Mapping[str, JsonValue], raw: Path, output: Path
    ) -> None:
        """Run the SDK's result formatter over the raw JSON under ``raw`` with
        ``result_formatter``'s settings, writing Markdown under ``output``."""
        directories = ["--raw", str(raw.resolve()), "--output", str(output.resolve())]
        self._driver(
            ["reformat", *directories],
            json.dumps(dict(result_formatter)),
        )
