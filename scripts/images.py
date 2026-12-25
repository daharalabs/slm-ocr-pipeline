"""Build the project's two container images, and measure what `docs/kubernetes.md`
and the pull requests state of them.

    python scripts/images.py build        both images, for this machine
    python scripts/images.py tag          the tag they are built under
    python scripts/images.py sizes        what each takes
    python scripts/images.py check-cost   what one check of a document costs in
                                          the API's image

No image is pushed anywhere (C93 of the milestone 9 breakdown): `build` loads
them into Docker's own store.
"""

import argparse
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Each image's name and its Dockerfile. Both are built from the repository's root.
API = "slm-ocr-api"
WORKER = "slm-ocr-worker"
DOCKERFILES = {
    API: "services/api/Dockerfile",
    WORKER: "services/worker/Dockerfile",
}

# A run of an image as the cluster runs it (C104), of an image built here: a
# name that is missing is an error, never pulled from a registry.
HARDENED = (
    "--rm",
    "--pull",
    "never",
    "--read-only",
    "--cap-drop",
    "ALL",
    "--security-opt",
    "no-new-privileges",
)


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(  # noqa: S603 - git, on arguments from this file
        ["git", *arguments],  # noqa: S607 - whichever git is installed
        cwd=root,
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout.strip()


def tag(root: Path = ROOT) -> str:
    """The commit of the tree at ``root``, with ``-dirty`` if the tree differs
    from it in a file that Git does not ignore."""
    commit = _git(root, "rev-parse", "HEAD")[:12]
    return f"{commit}-dirty" if _git(root, "status", "--porcelain") else commit


def reference(name: str) -> str:
    """The image ``name`` as ``build`` tags it for the tree as it is."""
    return f"{name}:{tag()}"


def _docker(*arguments: str) -> None:
    print("+ docker", *arguments, flush=True)
    subprocess.run(["docker", *arguments], cwd=ROOT, check=True)  # noqa: S603, S607


def _build(options: argparse.Namespace) -> None:
    for name, dockerfile in DOCKERFILES.items():
        command = [
            "buildx",
            "build",
            "--load",
            # No attestation beside the image, which would make a list of it.
            "--provenance=false",
            "--file",
            dockerfile,
            "--tag",
            reference(name),
        ]
        if options.platform:
            command += ["--platform", options.platform]
        if options.gha_cache:
            command += ["--cache-from", f"type=gha,scope={name}"]
        if options.save_cache:
            command += ["--cache-to", f"type=gha,scope={name},mode=max"]
        _docker(*command, ".")


def _filesystem_bytes(image: str) -> int:
    """The size of the tar of the file system of a container of ``image``:
    the same whichever store Docker keeps images in."""
    container = subprocess.run(  # noqa: S603 - docker, on a name from this file
        ["docker", "create", "--pull", "never", image],  # noqa: S607
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout.strip()
    try:
        with subprocess.Popen(  # noqa: S603 - docker, on a name from this file
            ["docker", "export", container],  # noqa: S607
            stdout=subprocess.PIPE,
        ) as export:
            assert export.stdout is not None  # noqa: S101 - it was piped
            size = 0
            while chunk := export.stdout.read(1 << 20):
                size += len(chunk)
        if export.returncode:
            raise subprocess.CalledProcessError(export.returncode, export.args)
        return size
    finally:
        subprocess.run(  # noqa: S603 - docker, on the container made above
            ["docker", "rm", container],  # noqa: S607
            check=True,
            capture_output=True,
        )


def _tag(_: argparse.Namespace) -> None:
    print(tag())


def _sizes(_: argparse.Namespace) -> None:
    for name in DOCKERFILES:
        image = reference(name)
        size = _filesystem_bytes(image)
        print(f"{image}: file system {size / 1e6:.0f} MB, uncompressed", flush=True)
        _docker("image", "ls", image)


def _check_cost(_: argparse.Namespace) -> None:
    script = ROOT / "scripts" / "check_cost.py"
    document = ROOT / "contracts" / "examples" / "documents" / "one-page.pdf"
    mounts = (
        "--volume",
        f"{script}:/measure/check_cost.py:ro",
        "--volume",
        f"{document}:/measure/one-page.pdf:ro",
    )
    run = ("--network", "none", *mounts, "--entrypoint", "python", reference(API))
    _docker("run", *HARDENED, *run, "/measure/check_cost.py")
    # And as the image would be if it held the bytecode that uv compiles and not
    # the standard library's: removed first, which takes root and a root file
    # system that can be written.
    _docker(
        "run",
        "--rm",
        "--pull",
        "never",
        "--user",
        "0",
        *run,
        "/measure/check_cost.py",
        "--without-stdlib-bytecode",
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Build the project's container images, and measure them."
    )
    commands = parser.add_subparsers(required=True)
    build = commands.add_parser("build", help="build both images")
    build.add_argument(
        "--platform", help="the platform to build for (default: this machine's)"
    )
    build.add_argument(
        "--gha-cache",
        action="store_true",
        help="read the layer cache kept in GitHub's Actions cache",
    )
    build.add_argument(
        "--save-cache",
        action="store_true",
        help="write that cache too (CI does on main alone)",
    )
    build.set_defaults(run=_build)
    commands.add_parser("tag", help="print the tag").set_defaults(run=_tag)
    commands.add_parser("sizes", help="print each image's size").set_defaults(
        run=_sizes
    )
    commands.add_parser(
        "check-cost", help="time a check of a document in the API's image"
    ).set_defaults(run=_check_cost)
    options = parser.parse_args(argv)
    try:
        options.run(options)
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)


if __name__ == "__main__":
    main()
