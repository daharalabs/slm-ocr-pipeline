"""PP-DocLayoutV3 itself, with its weights: fetch them with ``just fetch-models``.

The times it prints are those of the machine it runs on.
"""

import importlib.metadata
import os
import platform
import socket
import subprocess
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

from layout_model_support import environment_of_a_user
from slm_ocr.pipeline import cli, layout_onnx
from slm_ocr.pipeline.documents import PageImage, open_document
from slm_ocr.pipeline.layout import (
    LABEL_TABLE,
    LayoutConfig,
    LayoutDetector,
    postprocess,
)

TEXT_PAGE = Path(__file__).parent / "documents" / "text-page.pdf"


@pytest.fixture(scope="module")
def page(layout_weights: Path) -> PageImage:
    return open_document(TEXT_PAGE.read_bytes()).render(1)


@pytest.fixture(scope="module")
def detector(layout_weights: Path) -> layout_onnx.OnnxLayoutDetector:
    return layout_onnx.OnnxLayoutDetector()


def test_the_models_labels_are_those_of_the_table(layout_weights: Path) -> None:
    configuration = (layout_weights / "inference.yml").read_text(encoding="utf-8")

    labels = layout_onnx.read_labels(configuration)

    assert len(labels) == len(set(labels)) == 25
    assert set(labels) == set(LABEL_TABLE)


def test_the_text_page_has_its_title_table_and_text(
    detector: layout_onnx.OnnxLayoutDetector, page: PageImage
) -> None:
    # The type checker holds the adapter to the interface.
    interface: LayoutDetector = detector
    width, height = page.image.size

    found = interface.detect(page)
    regions = postprocess(found, page.image.size, LayoutConfig())

    assert {"doc_title", "table", "text"} <= {region.label for region in regions}
    for region in regions:
        x0, y0, x1, y1 = region.box
        assert 0 <= x0 < x1 <= width
        assert 0 <= y0 < y1 <= height
    # As the model gives them, so that a wrong scale cannot be clamped away.
    for region in found:
        if region.score is not None and region.score >= 0.3:
            x0, y0, x1, y1 = region.box
            assert x0 > -2
            assert y0 > -2
            assert x1 < width + 2
            assert y1 < height + 2
    [title] = [region for region in regions if region.label == "doc_title"]
    assert title.box[3] < height / 8


def test_the_time_of_one_page(
    page: PageImage, capsys: pytest.CaptureFixture[str]
) -> None:
    started = time.perf_counter()
    detector = layout_onnx.OnnxLayoutDetector()
    loaded = time.perf_counter()
    times: list[float] = []
    for _ in range(4):
        before = time.perf_counter()
        detector.detect(page)
        times.append(time.perf_counter() - before)

    with capsys.disabled():
        print(
            f"\nlayout detection of one {page.image.size[0]} x "
            f"{page.image.size[1]} page on {_processor()}, {os.cpu_count()} CPUs, "
            f"{platform.system()} {platform.machine()}, Python "
            f"{platform.python_version()}, onnxruntime "
            f"{importlib.metadata.version('onnxruntime')}: "
            f"load {loaded - started:.2f} s, first page {times[0]:.2f} s, "
            f"then {', '.join(f'{seconds:.2f}' for seconds in times[1:])} s"
        )


def _processor() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                return line.partition(":")[2].strip()
    return platform.processor() or "an unnamed processor"


def test_the_thread_count_is_given_to_onnx_runtime(
    layout_weights: Path, monkeypatch: pytest.MonkeyPatch, page: PageImage
) -> None:
    # Through the adapter, which turns its telemetry off first.
    from slm_ocr.pipeline.layout_onnx import onnxruntime

    threads: list[int] = []

    class Recording(onnxruntime.InferenceSession):
        def __init__(
            self,
            path_or_bytes: str,
            sess_options: onnxruntime.SessionOptions | None = None,
            providers: Sequence[str] | None = None,
        ) -> None:
            assert sess_options is not None
            threads.append(sess_options.intra_op_num_threads)
            super().__init__(path_or_bytes, sess_options, providers)

    monkeypatch.setattr(onnxruntime, "InferenceSession", Recording)

    detector = layout_onnx.OnnxLayoutDetector(threads=1)

    assert threads == [1]
    assert detector.detect(page)


def test_one_detector_serves_several_threads(
    detector: layout_onnx.OnnxLayoutDetector, page: PageImage
) -> None:
    once = detector.detect(page)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(detector.detect, [page] * 4))

    assert results == [once] * 4


# Load the detector and read one page, in a process of its own.
_READ_A_PAGE = """
import sys
from pathlib import Path
from slm_ocr.pipeline.layout_onnx import OnnxLayoutDetector
from slm_ocr.pipeline.documents import open_document
page = open_document(Path(sys.argv[1]).read_bytes()).render(1)
assert OnnxLayoutDetector().detect(page)
"""


def test_reading_a_page_writes_nothing_in_the_home_directory(
    tmp_path: Path, layout_weights: Path
) -> None:
    # A parse writes no file (R9) and contacts no host but the engine (C18).
    # ONNX Runtime's telemetry would do both, and keeps what it has to send in
    # the home directory.
    environment = environment_of_a_user(tmp_path)
    # The weights stay where they are; the default would be under the new home.
    environment["SLM_OCR_MODELS_DIR"] = str(layout_weights.parents[1])

    subprocess.run(  # noqa: S603 - this interpreter, running the code above
        [sys.executable, "-c", _READ_A_PAGE, str(TEXT_PAGE)],
        env=environment,
        check=True,
    )

    assert [path.name for path in tmp_path.rglob("*") if path.is_file()] == []


def _no_network(*arguments: object, **options: object) -> None:
    raise AssertionError("loading the weights must make no network connection")


def test_loading_the_weights_makes_no_network_connection(
    monkeypatch: pytest.MonkeyPatch, layout_weights: Path, page: PageImage
) -> None:
    monkeypatch.setattr(socket.socket, "connect", _no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", _no_network)
    monkeypatch.setattr(socket, "getaddrinfo", _no_network)
    monkeypatch.setattr(socket, "create_connection", _no_network)

    assert layout_onnx.OnnxLayoutDetector().detect(page)


def test_models_fetch_with_the_weights_already_there_asks_for_nothing(
    layout_weights: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"asked for {request.url}")

    code = cli.main(["models", "fetch"], transport=httpx.MockTransport(refuse))

    assert code == 0
    assert capsys.readouterr().out.strip() == str(layout_weights)
