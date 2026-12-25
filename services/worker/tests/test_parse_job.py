"""The parse process itself, ``slm-ocr-parse-job`` (task 8.3): what it answers
and writes. These run it in this process, with the kernel's caps faked, and with
a **single-stage** pipeline, which loads no layout model, against a stand-in
engine. ``test_parse_job_processes.py`` runs it as the worker does.
"""

import ctypes
import io
import json
import logging
import os
import resource
import signal
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from engine_server_support import Answer, Asked, engine_server, reads
from slm_ocr.pipeline import layout_onnx, process_caps
from slm_ocr.pipeline.documents import PageImage
from slm_ocr.pipeline.layout import Region
from slm_ocr.pipeline.report import ParseReport
from slm_ocr.result import Result
from slm_ocr_worker import parse_job

DOCUMENTS = Path(__file__).resolve().parents[3] / "contracts/examples/documents"
TWO_PAGES = DOCUMENTS / "two-page-text.pdf"


class Kernel:
    """What the parse process asked the kernel for, and did not get."""

    def __init__(self) -> None:
        self.limits: dict[int, tuple[int, int]] = {}
        self.prctl: list[tuple[int, int]] = []


@pytest.fixture
def kernel(monkeypatch: pytest.MonkeyPatch) -> Kernel:
    asked = Kernel()

    class Libc:
        def __init__(self, name: str | None, use_errno: bool = False) -> None:
            pass

        def prctl(self, option: int, value: int, *rest: int) -> int:
            asked.prctl.append((option, value))
            return 0

    def get(kind: int) -> tuple[int, int]:
        return resource.RLIM_INFINITY, resource.RLIM_INFINITY

    def record(kind: int, limit: tuple[int, int]) -> None:
        asked.limits[kind] = limit

    monkeypatch.setattr(ctypes, "CDLL", Libc)
    monkeypatch.setattr(resource, "getrlimit", get)
    monkeypatch.setattr(resource, "setrlimit", record)
    return asked


@pytest.fixture(autouse=True)
def oom_score_adj(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Where a parse process that runs in this process writes its out-of-memory
    score, in the place of this process's own, which could not be lowered
    again."""
    path = tmp_path / "oom_score_adj"
    path.write_text("0")
    monkeypatch.setattr(process_caps, "_OOM_SCORE_ADJ", path)
    return path


@pytest.fixture(autouse=True)
def pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pipeline's settings, and no other: single-stage, so that no weights are
    needed, with the engine's URL still to be set."""
    for name in list(os.environ):
        if name.startswith("SLM_OCR_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("SLM_OCR_MODEL", "test/recogniser")
    monkeypatch.setenv("SLM_OCR_PROFILE", "glm-ocr")
    monkeypatch.setenv("SLM_OCR_SHAPE", "single-stage")
    monkeypatch.setenv("SLM_OCR_ENGINE_URL", "http://127.0.0.1:9")


def give(monkeypatch: pytest.MonkeyPatch, document: bytes) -> None:
    """Make ``document`` this process's standard input."""
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(document)))


def answered(
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
    document: bytes,
    answer: Answer,
    *arguments: str,
) -> Any:
    """What the parse process writes for ``document``, against an engine that
    answers every request with ``answer``."""

    def with_answer(number: int, asked: Asked) -> Answer:
        return answer

    with engine_server(with_answer) as engine:
        monkeypatch.setenv("SLM_OCR_ENGINE_URL", engine.base_url)
        give(monkeypatch, document)
        assert parse_job.main(["--job-id=job-1", *arguments]) == 0
    return json.loads(capsysbinary.readouterr().out)


@pytest.mark.usefixtures("kernel")
def test_a_parsed_document_is_answered_with_its_result_and_report(
    monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    answer = answered(monkeypatch, capsysbinary, TWO_PAGES.read_bytes(), reads("read"))

    assert sorted(answer) == ["outcome", "report", "result"]
    assert answer["outcome"] == "succeeded"
    result = Result.model_validate_json(json.dumps(answer["result"]))
    assert [element.text for element in result.elements] == ["read", "read"]
    report = ParseReport.model_validate_json(json.dumps(answer["report"]))
    assert (report.pages, report.recognition_requests) == (2, 2)


@pytest.mark.usefixtures("kernel")
def test_a_parse_in_which_everything_failed_is_answered_as_failed(
    monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    answer = answered(
        monkeypatch, capsysbinary, TWO_PAGES.read_bytes(), (500, {}, "broken")
    )

    assert sorted(answer) == ["code", "message", "outcome", "report"]
    assert (answer["outcome"], answer["code"]) == ("failed", "processing_failed")
    assert answer["message"].startswith("recognition failed for all 2 elements")


@pytest.mark.usefixtures("kernel")
def test_a_document_that_is_refused_is_answered_with_the_pipeline_s_code(
    monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    answer = answered(monkeypatch, capsysbinary, b"not a document", reads("read"))

    assert answer["outcome"] == "failed"
    assert answer["code"] == "unsupported_document_type"


@pytest.mark.usefixtures("kernel")
def test_a_result_over_the_limit_is_not_sent(
    monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    answer = answered(
        monkeypatch,
        capsysbinary,
        TWO_PAGES.read_bytes(),
        reads("x" * 5000),
        "--max-result-bytes=4000",
    )

    assert answer == {"outcome": "result_too_large"}


@pytest.mark.usefixtures("kernel")
def test_a_long_report_is_cut_to_stay_beside_a_result_at_the_limit(
    monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    from slm_ocr_contract.suite.documents import pdf_of_pages

    # Every page fails with a long message, and one succeeds.
    def answer(number: int, asked: Asked) -> Answer:
        return reads("read") if number == 0 else (500, {}, "broken " * 1000)

    with engine_server(answer) as engine:
        monkeypatch.setenv("SLM_OCR_ENGINE_URL", engine.base_url)
        monkeypatch.setenv("SLM_OCR_CONCURRENCY", "1")
        # Small page images: the report is what is long here.
        monkeypatch.setenv("SLM_OCR_DPI", "10")
        give(monkeypatch, pdf_of_pages(200))
        assert parse_job.main(["--job-id=job-1"]) == 0
    written = capsysbinary.readouterr().out
    partial = json.loads(written)

    assert partial["outcome"] == "partial"
    assert partial["report"]["pages"] == 200
    assert partial["report"]["triage"] == []
    assert len(partial["report"]["failures"]) == 20
    result = json.dumps(partial["result"], ensure_ascii=False, separators=(",", ":"))
    assert len(written) - len(result.encode()) < 48 * 1024


def test_it_caps_itself_before_it_reads(
    kernel: Kernel,
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    capped: list[int] = []

    class Watched(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            capped.append(len(kernel.limits))
            return super().read(size)

    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(Watched(b"text")))

    parse_job.main(["--cpu-seconds=7", "--address-space=1000000"])

    assert kernel.limits == {
        resource.RLIMIT_CORE: (0, 0),
        resource.RLIMIT_CPU: (7, 8),
        resource.RLIMIT_AS: (1_000_000, 1_000_000),
    }
    # PR_SET_DUMPABLE to 0.
    assert kernel.prctl == [(4, 0)]
    assert capped == [3]


def test_on_linux_it_raises_its_oom_score_before_it_reads(
    kernel: Kernel,
    oom_score_adj: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    at_the_read: list[str] = []

    class Watched(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            at_the_read.append(oom_score_adj.read_text())
            return super().read(size)

    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(Watched(b"text")))

    parse_job.main([])

    assert at_the_read == ["1000"]


def test_the_default_caps_are_the_worker_s_defaults(
    kernel: Kernel,
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    give(monkeypatch, b"text")

    parse_job.main([])

    assert kernel.limits[resource.RLIMIT_CPU] == (1800, 1801)
    assert kernel.limits[resource.RLIMIT_AS] == (6 * 1024**3, 6 * 1024**3)


@pytest.mark.parametrize(("state", "ends"), [("S", False), ("Z", True), (None, True)])
def test_on_linux_it_ends_with_its_worker(
    state: str | None,
    ends: bool,
    kernel: Kernel,
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    give(monkeypatch, b"text")
    read_text = Path.read_text

    def stat(path: Path, *args: Any, **kwargs: Any) -> str:
        if str(path) != "/proc/4321/stat":
            return read_text(path, *args, **kwargs)
        if state is None:
            raise FileNotFoundError
        return f"4321 (a name) with) {state} 1 4321"

    monkeypatch.setattr(Path, "read_text", stat)

    status = parse_job.main(["--worker-pid=4321"])

    # PR_SET_PDEATHSIG with SIGKILL, asked before the worker is looked for.
    assert kernel.prctl[0] == (1, signal.SIGKILL)
    assert (status, capsysbinary.readouterr().out == b"") == (int(ends), ends)


def test_elsewhere_there_is_no_death_signal(
    kernel: Kernel,
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    give(monkeypatch, b"text")

    assert parse_job.main(["--worker-pid=4321"]) == 0

    assert kernel.prctl == []


@pytest.mark.parametrize(
    "error",
    [
        MemoryError(),
        OSError(12, "Cannot allocate memory"),
        RuntimeError("can't start new thread"),
        ImportError("x.so: failed to map segment from shared object"),
        "onnxruntime: [ONNXRuntimeError] : 1 : FAIL : Load model failed:std::bad_alloc",
        "onnxruntime: Failed to allocate memory for requested buffer of size 1",
        "grouped",
        "caused",
    ],
    ids=repr,
)
@pytest.mark.usefixtures("kernel")
def test_a_refused_allocation_is_answered_as_one(
    error: BaseException | str,
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
) -> None:
    if error == "grouped":
        error = ExceptionGroup("parse", [ValueError(), MemoryError()])
    elif error == "caused":
        error = ValueError("wrapped")
        error.__cause__ = MemoryError()
    elif isinstance(error, str):
        fail = type("Fail", (Exception,), {"__module__": "onnxruntime.capi.state"})
        error = fail(error)
    raised = error

    async def refuse(*args: object) -> None:
        raise raised

    monkeypatch.setattr("slm_ocr.pipeline.parsing.Pipeline.parse", refuse)
    give(monkeypatch, b"%PDF-")

    assert parse_job.main([]) == 0

    assert capsysbinary.readouterr().out == b'{"outcome": "memory_limit"}'


@pytest.mark.usefixtures("kernel")
def test_any_other_error_is_reported_by_its_type_and_module_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fail(*args: object) -> None:
        raise ValueError("a line of the document")

    monkeypatch.setattr("slm_ocr.pipeline.parsing.Pipeline.parse", fail)
    give(monkeypatch, b"%PDF-")

    assert parse_job.main([]) == 1

    written = capsys.readouterr()
    assert written.out == ""
    assert written.err == f"slm-ocr-parse-job: ValueError raised in {__name__}\n"


class OwnError(Exception):
    pass


def two_that_cause_each_other() -> BaseException:
    first, second = ValueError(), KeyError()
    first.__context__, second.__context__ = second, first
    return first


@pytest.mark.parametrize(
    ("error", "name"),
    [
        (OwnError("the text"), f"{__name__}.OwnError"),
        (two_that_cause_each_other(), "ValueError"),
    ],
    ids=["a type of its own", "causes in a circle"],
)
@pytest.mark.usefixtures("kernel")
def test_an_error_is_named_with_its_type_s_module(
    error: BaseException,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def fail(*args: object) -> None:
        raise error

    monkeypatch.setattr("slm_ocr.pipeline.parsing.Pipeline.parse", fail)
    give(monkeypatch, b"%PDF-")

    assert parse_job.main([]) == 1

    assert (
        capsys.readouterr().err == f"slm-ocr-parse-job: {name} raised in {__name__}\n"
    )


@pytest.mark.usefixtures("kernel")
def test_what_python_would_write_about_an_error_nothing_caught_is_cut_too(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail() -> None:
        raise ValueError("a line of the document")

    class Falls:
        def __del__(self) -> None:
            fail()

    async def stray(*args: object) -> None:
        thread = threading.Thread(target=fail)
        thread.start()
        thread.join()
        Falls()  # Gone at once, and its destructor fails.
        logging.getLogger("a_library").error("a line of the document")
        raise MemoryError

    monkeypatch.setattr("slm_ocr.pipeline.parsing.Pipeline.parse", stray)
    # As in a process of its own, with no handler but what it adds itself.
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    give(monkeypatch, b"%PDF-")

    assert parse_job.main([]) == 0

    written = capsys.readouterr()
    assert written.err == f"slm-ocr-parse-job: ValueError raised in {__name__}\n" * 2
    assert written.out == '{"outcome": "memory_limit"}'


def test_a_check_of_the_pipeline_s_configuration_answers_ready(
    kernel: Kernel,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")

    assert parse_job.main(["--check-config", "--address-space=1000000"]) == 0

    assert capsys.readouterr().out == '{"outcome": "ready"}'
    # Capped as an attempt is.
    assert kernel.limits[resource.RLIMIT_AS] == (1_000_000, 1_000_000)


@pytest.mark.usefixtures("kernel", "layout_weights")
def test_a_check_of_a_two_stage_pipeline_runs_the_layout_model_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SLM_OCR_SHAPE", "two-stage")
    ran: list[tuple[int, int]] = []
    # The class as the module has it now: a test of the core's reloads it.
    detector_class = layout_onnx.OnnxLayoutDetector
    detect = detector_class.detect

    def watched(
        detector: layout_onnx.OnnxLayoutDetector, page: PageImage
    ) -> list[Region]:
        ran.append(page.image.size)
        return detect(detector, page)

    monkeypatch.setattr(detector_class, "detect", watched)

    assert parse_job.main(["--check-config"]) == 0

    assert capsys.readouterr().out == '{"outcome": "ready"}'
    assert ran == [(800, 800)]


@pytest.mark.usefixtures("kernel")
def test_a_check_says_what_the_pipeline_cannot_work_without(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SLM_OCR_SHAPE", "two-stage")
    monkeypatch.setenv("SLM_OCR_MODELS_DIR", str(tmp_path))

    assert parse_job.main(["--check-config"]) == 0

    answer = json.loads(capsys.readouterr().out)
    assert answer["outcome"] == "unready"
    assert "weights" in answer["message"]


@pytest.mark.usefixtures("kernel")
def test_the_command_keeps_standard_output_for_the_answer(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    async def noisy(*args: object) -> None:
        os.write(1, b"printed by a library\n")
        raise MemoryError

    monkeypatch.setattr("slm_ocr.pipeline.parsing.Pipeline.parse", noisy)
    monkeypatch.setattr(sys, "argv", ["slm-ocr-parse-job"])
    give(monkeypatch, b"%PDF-")

    # The command never puts descriptor 1 back, so the test does.
    kept = os.dup(1)
    try:
        status = parse_job.command()
    finally:
        os.dup2(kept, 1)
        os.close(kept)

    assert status == 0
    written = capfd.readouterr()
    assert written.out == '{"outcome": "memory_limit"}'
    assert written.err == "printed by a library\n"
