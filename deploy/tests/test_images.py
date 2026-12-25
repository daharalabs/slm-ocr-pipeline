"""The two images that `just images` builds, run with Docker (task 9.1 of the
milestone 9 breakdown). `just test-images` runs these, after `just images`;
elsewhere they are skipped."""

import contextlib
import json
import os
import subprocess
import tarfile
import time
import uuid
from collections.abc import Generator
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pytest

import images

ROOT = Path(__file__).resolve().parents[2]
DOCUMENT = ROOT / "contracts" / "examples" / "documents" / "one-page.pdf"
SITE_PACKAGES = "opt/venv/lib/python3.12/site-packages"
STANDARD_LIBRARY = "usr/local/lib/python3.12"

# The program each image starts.
ENTRYPOINTS = {
    images.API: ["/usr/local/bin/slm-ocr-api"],
    images.WORKER: ["/opt/venv/bin/slm-ocr-worker"],
}

pytestmark = pytest.mark.skipif(
    not os.environ.get("SLM_OCR_TEST_IMAGES"),
    reason="needs the built images: just images, then just test-images",
)

# The source of each package of the project that each image holds.
PACKAGES = {
    images.API: {"slm_ocr": "core/src/slm_ocr"},
    images.WORKER: {
        "slm_ocr": "core/src/slm_ocr",
        "slm_ocr_worker": "services/worker/src/slm_ocr_worker",
    },
}


def _docker(
    *arguments: str, stdin: bytes | None = None, check: bool = True
) -> "subprocess.CompletedProcess[bytes]":
    ran = subprocess.run(  # noqa: S603 - docker, on arguments from these tests
        ["docker", *arguments],  # noqa: S607 - whichever docker is installed
        cwd=ROOT,
        input=stdin,
        capture_output=True,
        check=False,
        timeout=600,
    )
    if check and ran.returncode:
        pytest.fail(f"docker {' '.join(arguments)}: {ran.stderr.decode()}")
    return ran


def _run(
    name: str,
    program: str,
    *arguments: str,
    stdin: bytes | None = None,
    environment: dict[str, str] | None = None,
) -> "subprocess.CompletedProcess[bytes]":
    """``program`` in a container of the image ``name``, with no network and
    held as the cluster holds it."""
    variables = [
        word
        for key, value in (environment or {}).items()
        for word in ("--env", f"{key}={value}")
    ]
    return _docker(
        "run",
        *images.HARDENED,
        "--network",
        "none",
        "--interactive",
        *variables,
        "--entrypoint",
        program,
        images.reference(name),
        *arguments,
        stdin=stdin,
    )


def _config(name: str) -> dict[str, Any]:
    """What a container of the image ``name`` starts with."""
    inspected = _docker("image", "inspect", images.reference(name)).stdout
    return json.loads(inspected)[0]["Config"]


def _files(image: str) -> set[str]:
    """Every path, but for directories, in a container of ``image``."""
    container = f"slm-ocr-test-{uuid.uuid4().hex[:12]}"
    _docker("create", "--name", container, image)
    try:
        exported = _docker("export", container).stdout
    finally:
        _docker("rm", container)
    with tarfile.open(fileobj=BytesIO(exported)) as archive:
        return {member.name for member in archive.getmembers() if not member.isdir()}


def _base(name: str) -> str:
    """The image that the last stage of ``name`` starts from."""
    text = (ROOT / images.DOCKERFILES[name]).read_text(encoding="utf-8")
    froms = [line.split() for line in text.splitlines() if line.startswith("FROM ")]
    return froms[-1][1]


@pytest.mark.parametrize("name", images.DOCKERFILES)
def test_the_image_runs_as_10001(name: str) -> None:
    assert _config(name)["User"] == "10001:10001"

    who = _run(name, "python", "-c", "import os; print(os.getuid(), os.getgid())")

    assert who.stdout.split() == [b"10001", b"10001"]


@pytest.mark.parametrize("name", images.DOCKERFILES)
def test_the_image_starts_its_program_with_no_shell_before_it(name: str) -> None:
    # The exec form: the program is process 1, so SIGTERM reaches it.
    assert _config(name)["Entrypoint"] == ENTRYPOINTS[name]


@pytest.mark.parametrize("name", images.DOCKERFILES)
def test_the_image_turns_telemetry_off_and_writes_no_bytecode(name: str) -> None:
    environment = _config(name)["Env"]

    assert "ORT_DISABLE_TELEMETRY=1" in environment
    assert "PYTHONDONTWRITEBYTECODE=1" in environment


@pytest.mark.parametrize("name", images.DOCKERFILES)
def test_the_image_adds_the_programs_and_nothing_of_the_tree(name: str) -> None:
    added = _files(images.reference(name)) - _files(_base(name))
    stdlib_bytecode = {
        path
        for path in added
        if path.startswith(f"{STANDARD_LIBRARY}/") and "/__pycache__/" in path
    }
    weights = {path for path in added if path.startswith("opt/models/")}
    environment = {path for path in added if path.startswith("opt/venv/")}
    binaries = added - stdlib_bytecode - weights - environment

    if name == images.API:
        assert binaries == {"usr/local/bin/slm-ocr-api"}
        assert not weights
    else:
        assert not binaries
        assert sorted(path.rsplit("/", 1)[1] for path in weights) == [
            "inference.onnx",
            "inference.yml",
        ]

    # Of the project's own code, exactly the files of its packages' sources: no
    # test, no data left out and no other member of the workspace.
    installed = {
        path.removeprefix(f"{SITE_PACKAGES}/")
        for path in environment
        if path.startswith(f"{SITE_PACKAGES}/slm_ocr")
        and "/__pycache__/" not in path
        and ".dist-info/" not in path
    }
    sources = {
        f"{package}/{path.relative_to(ROOT / source).as_posix()}"
        for package, source in PACKAGES[name].items()
        for path in (ROOT / source).rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    assert installed == sources


def _modules_without_bytecode(name: str, *directories: str) -> tuple[int, list[str]]:
    """How many modules the image ``name`` holds under ``directories``, and
    those of them with no compiled bytecode."""
    listing = (
        "import importlib.util, json, pathlib, sys\n"
        "sources = [p for directory in sys.argv[1:]"
        " for p in pathlib.Path(directory).rglob('*.py')]\n"
        "missing = [str(p) for p in sources if not pathlib.Path("
        "importlib.util.cache_from_source(str(p))).is_file()]\n"
        "print(json.dumps([len(sources), missing]))"
    )

    ran = _run(name, "python", "-c", listing, *directories)

    modules, missing = json.loads(ran.stdout)
    return modules, missing


@pytest.mark.parametrize("name", images.DOCKERFILES)
def test_the_environment_holds_the_bytecode_of_every_module(name: str) -> None:
    packages = [f"/{SITE_PACKAGES}/{package}" for package in PACKAGES[name]]

    modules, missing = _modules_without_bytecode(name, *packages)

    assert modules > 20
    assert missing == []


@pytest.mark.parametrize("name", images.DOCKERFILES)
def test_the_standard_library_holds_the_bytecode_of_every_module(name: str) -> None:
    modules, missing = _modules_without_bytecode(name, f"/{STANDARD_LIBRARY}")

    assert modules > 500
    assert missing == []


def test_the_checker_is_on_path_and_loads_compiled_bytecode_alone() -> None:
    ran = _run(
        images.API,
        "slm-ocr-check-document",
        stdin=DOCUMENT.read_bytes(),
        environment={"PYTHONVERBOSE": "1"},
    )

    assert json.loads(ran.stdout) == {"verdict": "accepted", "pages": 1}
    # What Python says of each module it loads from a file.
    loaded = [
        line.removeprefix("# code object from ").strip("'")
        for line in ran.stderr.decode().splitlines()
        if line.startswith("# code object from ")
    ]
    print(f"the .pyc files of the checker's imports ({len(loaded)}):")
    print("\n".join(sorted(loaded)))
    assert [path for path in loaded if not path.endswith(".pyc")] == []
    assert any("/slm_ocr/pipeline/__pycache__/documents." in path for path in loaded)
    assert any(f"/{STANDARD_LIBRARY}/" in path for path in loaded)


@contextlib.contextmanager
def _serving(**environment: str) -> Generator[tuple[str, str]]:
    """The API's image serving on a port of this machine: its container and its
    address."""
    container = f"slm-ocr-test-{uuid.uuid4().hex[:12]}"
    options = [option for option in images.HARDENED if option != "--rm"]
    variables = [
        word
        for key, value in environment.items()
        for word in ("--env", f"{key}={value}")
    ]
    _docker(
        "run",
        *options,
        "--detach",
        "--name",
        container,
        "--publish",
        "127.0.0.1::8080",
        *variables,
        images.reference(images.API),
    )
    try:
        port = _docker("port", container, "8080").stdout.decode().split()[0]
        yield container, f"http://{port}"
    finally:
        _docker("rm", "--force", container)


def test_the_api_serves_with_no_job_store_once_its_checker_has_answered() -> None:
    with _serving(
        API_LISTEN_ADDR="0.0.0.0:8080", API_REDIS_URL="redis://127.0.0.1:1"
    ) as (container, address):
        deadline = time.monotonic() + 60
        while True:
            try:
                answered = httpx.get(f"{address}/healthz", timeout=2)
                break
            except httpx.TransportError:
                if time.monotonic() > deadline:
                    pytest.fail(_docker("logs", container).stdout.decode())
                time.sleep(0.2)
        log = _docker("logs", container).stdout.decode()

    assert answered.status_code == 200
    # The API listens only after its check at startup, which runs the checker.
    assert '"listening"' in log


def test_the_worker_passes_its_check_at_startup_without_a_network() -> None:
    ran = _run(
        images.WORKER,
        "slm-ocr-parse-job",
        "--check-config",
        environment={
            "SLM_OCR_ENGINE_URL": "http://engine:8000",
            "SLM_OCR_MODEL": "test/recogniser",
            "SLM_OCR_PROFILE": "glm-ocr",
        },
    )

    assert ran.returncode == 0
    assert json.loads(ran.stdout) == {"outcome": "ready"}


def test_the_workers_weights_are_the_ones_the_code_names() -> None:
    checked = _run(
        images.WORKER,
        "python",
        "-c",
        "from slm_ocr.pipeline import models; print(models.check_layout_model())",
    )

    assert checked.stdout.startswith(b"/opt/models/")


def _bake_definition(**variables: str) -> dict[str, dict[str, Any]]:
    """The targets of ``docker-bake.hcl`` with ``variables`` set, as Buildx
    reads them."""
    ran = subprocess.run(  # noqa: S603 - docker, on a file of the repository
        ["docker", "buildx", "bake", "--file", images.BAKE_FILE, "--print"],  # noqa: S607
        cwd=ROOT,
        env={**os.environ, "IMAGE_TAG": images.tag(), **variables},
        capture_output=True,
        check=True,
        timeout=60,
    )
    return json.loads(ran.stdout)["target"]


def test_the_bake_file_builds_the_images_that_these_tests_check() -> None:
    targets = _bake_definition(IMAGE_GHA_CACHE="", IMAGE_SAVE_CACHE="")

    assert {
        name: (target["dockerfile"], target["tags"]) for name, target in targets.items()
    } == {
        name: (dockerfile, [images.reference(name)])
        for name, dockerfile in images.DOCKERFILES.items()
    }
    assert not any("cache-from" in t or "cache-to" in t for t in targets.values())


@pytest.mark.parametrize("save", ["", "1"])
def test_the_layer_cache_is_written_only_where_ci_says_to(save: str) -> None:
    targets = _bake_definition(IMAGE_GHA_CACHE="1", IMAGE_SAVE_CACHE=save)

    for name, target in targets.items():
        assert [c["scope"] for c in target["cache-from"]] == [name]
        written = target.get("cache-to", [])
        assert [c["scope"] for c in written] == ([name] if save else [])


def _git_ignored_names() -> list[str]:
    """A path for each pattern of .gitignore that names something to leave out."""
    patterns = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    names: list[str] = []
    for pattern in patterns:
        if not pattern or pattern.startswith(("#", "!")):
            continue
        name = pattern.replace("*", "x").replace("[cod]", "c")
        names.append(f"{name}inside" if name.endswith("/") else name)
    return names


def test_the_build_context_holds_no_file_that_git_ignores(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    wanted = [
        "Cargo.lock",
        "core/src/slm_ocr/engine.py",
        "services/api/src/main.rs",
        "services/worker/src/slm_ocr_worker/lua/start_job.lua",
    ]
    # Each at the root and inside a directory that the images are built from.
    ignored = [
        f"{where}{name}"
        for name in _git_ignored_names()
        for where in ("", "core/src/slm_ocr/", "services/api/src/")
    ]
    unwanted = [*ignored, "core/tests/test_a.py", "services/worker/tests/test_a.py"]
    for name in [*wanted, *unwanted]:
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text("", encoding="utf-8")
    (tree / ".dockerignore").write_bytes((ROOT / ".dockerignore").read_bytes())
    everything = tmp_path / "Dockerfile"
    everything.write_text("FROM scratch\nCOPY . /\n", encoding="utf-8")

    sent = _docker(
        "buildx",
        "build",
        "--file",
        str(everything),
        "--output",
        "type=tar,dest=-",
        str(tree),
    ).stdout

    with tarfile.open(fileobj=BytesIO(sent)) as archive:
        context = {m.name for m in archive.getmembers() if not m.isdir()}
    assert set(wanted) <= context
    assert sorted(context & set(unwanted)) == []
