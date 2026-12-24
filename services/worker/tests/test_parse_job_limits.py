"""The worst documents parse within the default bounds, against the
**simulator** (task 8.3), and what a parse process takes, printed for the record.

The documents are made when the tests run and none is committed: the images at
the pixel limit that are the **checker**'s worst cases (task 7.3), and a PDF of
500 blank pages, as the contract suite makes it, which tests the page count and
layout detection, not recognition or a result's size. So does the margin that the
check at startup keeps: what a parse of two pages takes beyond the check.

They take minutes, most of them layout detection over the 500 pages, so they are
collected only with ``SLM_OCR_MEASURE_PARSE=1`` (``conftest.py``): ``just
parse-limits``, which CI runs as a job of its own. The start-up of a parse
process is timed too, as the milestone 8 breakdown did it.
"""

import asyncio
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from importlib.metadata import version
from pathlib import Path

import pytest

from simulator_support import MODEL, Simulator
from slm_ocr.pipeline import models
from slm_ocr_contract.suite.documents import pdf_of_pages
from slm_ocr_worker.config import CHECK_HEADROOM
from slm_ocr_worker.parsing import Attempt, Parsed, ProcessParser
from worker_support import config_for

pytestmark = [
    pytest.mark.skipif(
        sys.platform == "win32", reason="the worker runs its parse processes on POSIX"
    ),
    pytest.mark.usefixtures("layout_weights"),
]

ROOT = Path(__file__).resolve().parents[3]
LARGE_DOCUMENTS = ROOT / "core/tests/large_documents.py"
TWO_PAGES = ROOT / "contracts/examples/documents/two-page-text.pdf"

IMAGES = (
    "rgba16-square.png",
    "rgba16-wide.png",
    "rgba16-tall.png",
    "cmyk-progressive.jpg",
)
BLANK_PAGES = "500-blank-pages.pdf"

# Runs the parse process and then writes what it took to the file named. On
# Linux VmPeak is the most address space it had and VmHWM the most memory
# resident; elsewhere only the latter is to be had.
_MEASURED = """#!{python}
import json, os, resource, sys
from slm_ocr_worker import parse_job

status = parse_job.command()
if sys.platform == "linux":
    with open("/proc/self/status") as lines:
        said = dict(line.split(":", 1) for line in lines)
    taken = {{n: int(said[n].split()[0]) * 1024 for n in ("VmPeak", "VmHWM")}}
else:
    taken = {{"VmHWM": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}}
with open(os.environ["PARSE_JOB_MEASURES"], "w") as measures:
    json.dump(taken, measures)
raise SystemExit(status)
"""


def said(capsys: pytest.CaptureFixture[str], line: str) -> None:
    """Print ``line`` to the run's log, captured output or not."""
    with capsys.disabled():
        print(line)


def on() -> str:
    """The machine and versions a figure was taken with."""
    cpus = (
        len(os.sched_getaffinity(0)) if sys.platform == "linux" else os.cpu_count() or 1
    )
    versions = ", ".join(
        f"{name} {version(name)}"
        for name in ("onnxruntime", "pillow", "pypdfium2", "numpy")
    )
    return (
        f"{platform.system()} {platform.machine()}, {cpus} CPUs, "
        f"Python {platform.python_version()}, {versions}"
    )


@pytest.fixture(scope="module")
def documents(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A directory of the worst documents."""
    directory = tmp_path_factory.mktemp("worst")
    # In a process of their own: making them takes memory that is not the tests'.
    subprocess.run(  # noqa: S603 - this interpreter, on the project's own script
        [sys.executable, str(LARGE_DOCUMENTS), str(directory), *IMAGES],
        check=True,
        timeout=300,
    )
    (directory / BLANK_PAGES).write_bytes(pdf_of_pages(500))
    return directory


def measured_parser(tmp_path: Path, engine: str) -> tuple[ProcessParser, Path]:
    """A parser with the default bounds whose parse process writes what it took
    to the file that is returned with it."""
    measured = tmp_path / "parse-job"
    measured.write_text(_MEASURED.format(python=sys.executable))
    measured.chmod(0o755)
    measures = tmp_path / "measures.json"
    environment = {n: v for n, v in os.environ.items() if not n.startswith("SLM_OCR_")}
    environment |= {
        "SLM_OCR_ENGINE_URL": engine,
        "SLM_OCR_MODEL": MODEL,
        "SLM_OCR_PROFILE": "glm-ocr",
        "PARSE_JOB_MEASURES": str(measures),
    }
    # The default time limit, memory cap and result cap.
    config = config_for("redis://127.0.0.1:16379", WORKER_PARSER=str(measured))
    return ProcessParser(config, environment), measures


def as_mib(taken: dict[str, int]) -> str:
    return ", ".join(f"{n} {value / 1024**2:.0f} MiB" for n, value in taken.items())


@pytest.mark.parametrize("name", [*IMAGES, BLANK_PAGES])
def test_a_worst_case_parses_within_the_default_bounds(
    name: str,
    documents: Path,
    simulator: Simulator,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser, measures = measured_parser(tmp_path, simulator.url)
    document = (documents / name).read_bytes()

    async def parse() -> Attempt:
        return await parser.parse("job-1", document)

    started = time.monotonic()
    attempt = asyncio.run(parse())
    seconds = time.monotonic() - started

    assert isinstance(attempt, Parsed), attempt
    assert attempt.outcome == "succeeded"
    assert attempt.report is not None
    assert attempt.report.pages == (500 if name == BLANK_PAGES else 1)
    taken = json.loads(measures.read_text())
    if sys.platform == "linux":
        # With room to spare: at least a quarter of the default cap is left.
        assert taken["VmPeak"] <= 6 * 1024**3 * 3 // 4
    said(capsys, f"\nparse of {name}: {seconds:.1f} s, {as_mib(taken)}; {on()}")


def test_the_check_s_headroom_covers_what_a_parse_takes_beyond_it(
    simulator: Simulator, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parser, measures = measured_parser(tmp_path, simulator.url)

    asyncio.run(parser.check())
    check = json.loads(measures.read_text())
    attempt = asyncio.run(parser.parse("job-1", TWO_PAGES.read_bytes()))
    parse = json.loads(measures.read_text())

    assert isinstance(attempt, Parsed), attempt
    if sys.platform == "linux":
        # A cap the check passes under, with that much less, holds the parse.
        assert parse["VmPeak"] - check["VmPeak"] <= CHECK_HEADROOM
    said(capsys, f"\ncheck: {as_mib(check)}; {on()}")
    said(capsys, f"\nparse of {TWO_PAGES.name}: {as_mib(parse)}; {on()}")


def test_measure_the_parse_process_s_start_up(
    capsys: pytest.CaptureFixture[str],
) -> None:
    environment = {n: v for n, v in os.environ.items() if not n.startswith("SLM_OCR_")}
    environment |= {
        "SLM_OCR_ENGINE_URL": "http://127.0.0.1:9",
        "SLM_OCR_MODEL": MODEL,
        "SLM_OCR_PROFILE": "glm-ocr",
        models.MODELS_DIR_VARIABLE: str(models.models_dir()),
    }
    parse_job = str(Path(sys.executable).with_name("slm-ocr-parse-job"))
    commands = {
        "python -c pass": [sys.executable, "-c", "pass"],
        "import slm_ocr.pipeline.parsing": [
            sys.executable,
            "-c",
            "import slm_ocr.pipeline.parsing",
        ],
        # The caps, the imports, the pipeline with its model, one layout run.
        "slm-ocr-parse-job --check-config": [parse_job, "--check-config"],
    }
    for label, command in commands.items():
        seconds: list[float] = []
        for run in range(21):
            started = time.perf_counter()
            subprocess.run(  # noqa: S603 - this project's commands
                command, env=environment, check=True, capture_output=True, timeout=60
            )
            if run:  # The first warms the caches.
                seconds.append(time.perf_counter() - started)
        seconds.sort()
        said(
            capsys,
            f"\nstart-up, {label}: median {statistics.median(seconds) * 1000:.0f} ms, "
            f"p90 {seconds[17] * 1000:.0f} ms; {on()}",
        )
