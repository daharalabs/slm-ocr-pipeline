"""What the runners' tests share: a repository to run from, stand-in engines
and how a run is configured against one."""

import json
import subprocess
from pathlib import Path
from typing import Any

from engine_server_support import Answer, Asked, reads

MODEL = "test/recogniser"
PROXY_VALUE = "Bearer a-made-up-value-of-the-proxy"

SIMULATOR_ENGINE: dict[str, Any] = {
    "kind": "simulator",
    "engine": "llm-d-inference-sim",
    "version": "v1.1.0",
    "served_name": MODEL,
}

MODAL_ENGINE: dict[str, Any] = {
    "kind": "modal",
    "engine": "vllm",
    "version": "0.0.0",
    "image_digest": "sha256:" + "1" * 64,
    "recogniser": {"repository": "example/recogniser", "revision": "2" * 40},
    "served_name": MODEL,
    "app": "example-app",
    "function": "serve",
    "gpu": "L4",
    "max_containers": 1,
}


def _git(repository: Path, *arguments: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    subprocess.run(  # noqa: S603 - fixed arguments, no shell
        ["git", "-C", str(repository), *identity, *arguments],  # noqa: S607
        check=True,
        capture_output=True,
    )


def committed_tree(directory: Path) -> Path:
    """A committed tree at ``directory``, standing in for this repository's."""
    directory.mkdir()
    _git(directory, "init", "--initial-branch=main")
    (directory / "code.py").write_text("1\n")
    _git(directory, "add", "code.py")
    _git(directory, "commit", "-m", "one")
    return directory


def commit_more(repository: Path) -> None:
    (repository / "code.py").write_text("2\n")
    _git(repository, "commit", "-am", "two")


def head(repository: Path) -> str:
    return subprocess.run(  # noqa: S603 - fixed arguments, no shell
        ["git", "-C", str(repository), "rev-parse", "HEAD"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def every_page_reads(number: int, asked: Asked) -> Answer:
    return reads("What the page says.")


def variables(url: str, **more: str) -> dict[str, str]:
    return {
        "SLM_OCR_ENGINE_URL": url,
        "SLM_OCR_MODEL": MODEL,
        "SLM_OCR_PROFILE": "glm-ocr",
        "SLM_OCR_SHAPE": "single-stage",
        **more,
    }


def engine_file(tmp_path: Path, engine: dict[str, Any]) -> Path:
    path = tmp_path / "engine.json"
    path.write_text(json.dumps(engine))
    return path
