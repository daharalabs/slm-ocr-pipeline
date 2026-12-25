"""What the two Dockerfiles say, read as files (C92 of the milestone 9
breakdown). What the images they build do is `test_images.py`'s."""

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILES = ("services/api/Dockerfile", "services/worker/Dockerfile")
PINNED = re.compile(
    r"(?P<image>[^:@\s]+):(?P<tag>[^@\s]+)@sha256:(?P<digest>[0-9a-f]{64})"
)


def _bases(dockerfile: str) -> list[str]:
    """What each ``FROM`` of ``dockerfile`` names, other than an earlier stage."""
    stages: set[str] = set()
    bases: list[str] = []
    for line in (ROOT / dockerfile).read_text(encoding="utf-8").splitlines():
        words = line.split()
        if not words or words[0].upper() != "FROM":
            continue
        if words[1] not in stages:
            bases.append(words[1])
        if len(words) == 4 and words[2].upper() == "AS":
            stages.add(words[3])
    return bases


def _pins(dockerfile: str) -> dict[str, tuple[str, str]]:
    """The tag and the digest of each image ``dockerfile`` builds from."""
    pins: dict[str, tuple[str, str]] = {}
    for base in _bases(dockerfile):
        pinned = PINNED.fullmatch(base)
        assert pinned, f"{dockerfile}: {base} is not pinned by digest beside its tag"
        pins[pinned["image"]] = (pinned["tag"], pinned["digest"])
    return pins


def _toml(name: str) -> dict[str, dict[str, object]]:
    return tomllib.loads((ROOT / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_each_from_names_a_digest_with_its_tag_beside_it(dockerfile: str) -> None:
    assert _pins(dockerfile)


def test_both_run_on_one_python_base_of_the_projects_version() -> None:
    api, worker = (_pins(name)["python"] for name in DOCKERFILES)
    assert api == worker
    requires = _toml("core/pyproject.toml")["project"]["requires-python"]
    assert requires == "==3.12.*"
    assert api[0] == "3.12-slim-trixie"


def test_the_api_is_built_with_the_toolchain_of_rust_toolchain_toml() -> None:
    channel = _toml("rust-toolchain.toml")["toolchain"]["channel"]
    assert _pins("services/api/Dockerfile")["rust"][0] == f"{channel}-slim-trixie"


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_uv_is_one_that_the_build_backend_accepts(dockerfile: str) -> None:
    requires = _toml("core/pyproject.toml")["build-system"]["requires"]
    assert requires == ["uv_build>=0.14.0,<0.15.0"]
    assert _pins(dockerfile)["ghcr.io/astral-sh/uv"][0].startswith("0.14.")


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_notice_names_every_base_by_digest(dockerfile: str) -> None:
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    for image, (tag, digest) in _pins(dockerfile).items():
        assert f"{image}:{tag}" in notice
        assert f"sha256:{digest}" in notice


def test_notice_names_the_buildkit_that_ci_builds_with() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    images = re.findall(r"^\s*driver-opts: image=(\S+)$", workflow, re.MULTILINE)
    assert images, "ci.yml names no BuildKit image"
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    for image in images:
        pinned = PINNED.fullmatch(image)
        assert pinned, f"ci.yml: {image} is not pinned by digest beside its tag"
        assert f"{pinned['image']}:{pinned['tag']}" in notice
        assert f"sha256:{pinned['digest']}" in notice
