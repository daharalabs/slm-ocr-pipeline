"""The lock of the SDK's environment, which CI installs on Linux and a run may
install on a Mac (C113, C119)."""

import tomllib
from pathlib import Path
from typing import Any, cast

_LOCK = Path(__file__).resolve().parents[1] / "envs" / "glmocr" / "uv.lock"


def _packages() -> list[dict[str, Any]]:
    return cast("list[dict[str, Any]]", tomllib.loads(_LOCK.read_text())["package"])


def _wheels(package: dict[str, Any]) -> list[str]:
    wheels = cast("list[dict[str, str]]", package.get("wheels", []))
    return [wheel["url"].rsplit("/", 1)[1] for wheel in wheels]


def test_every_locked_package_has_something_to_install() -> None:
    # A version can be locked with no file at all, as when a cut-off date keeps
    # every one of its files out.
    empty = [
        f"{package['name']} {package['version']}"
        for package in _packages()
        if "virtual" not in package["source"]
        and "sdist" not in package
        and not _wheels(package)
    ]

    assert empty == []


def test_on_linux_pytorch_is_the_build_without_cuda() -> None:
    packages = _packages()
    for name in ("torch", "torchvision"):
        (linux,) = [
            package
            for package in packages
            if package["name"] == name and package["version"].endswith("+cpu")
        ]
        assert linux["resolution-markers"] == ["sys_platform == 'linux'"]
        assert any("manylinux_2_28_x86_64" in wheel for wheel in _wheels(linux))
    assert not [p["name"] for p in packages if p["name"].startswith("nvidia-")]
