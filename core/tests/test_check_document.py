"""The **checker**, ``slm-ocr-check-document``: one document on standard input,
one JSON verdict on standard output (task 7.3, C36 and C37)."""

import ctypes
import io
import json
import os
import resource
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from large_documents import AT_THE_PIXEL_LIMIT, OVER_THE_PIXEL_LIMIT, blank_png
from slm_ocr.pipeline import check_document, process_caps

CONTRACT_DOCUMENTS = (
    Path(__file__).resolve().parents[2] / "contracts" / "examples" / "documents"
)

# The console script, beside the interpreter that runs the tests.
CHECKER = Path(sys.executable).with_name("slm-ocr-check-document")


@pytest.fixture(autouse=True)
def oom_score_adj(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Where a checker that runs in this process writes its out-of-memory score,
    in the place of this process's own, which could not be lowered again."""
    path = tmp_path / "oom_score_adj"
    path.write_text("0")
    monkeypatch.setattr(process_caps, "_OOM_SCORE_ADJ", path)
    return path


def run_checker(document: bytes, *options: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603 - the project's own script
        [str(CHECKER), *options],
        input=document,
        capture_output=True,
        check=False,
        timeout=60,
    )


def verdict_of(document: bytes, *options: str) -> Any:
    ran = run_checker(document, *options)
    assert ran.returncode == 0, ran.stderr.decode()
    return json.loads(ran.stdout)


def test_an_accepted_document_is_answered_with_its_page_count() -> None:
    document = (CONTRACT_DOCUMENTS / "two-page-text.pdf").read_bytes()

    assert verdict_of(document) == {"verdict": "accepted", "pages": 2}


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("text-named.pdf", "unsupported_document_type"),
        ("encrypted.pdf", "unreadable_document"),
        ("truncated.jpg", "unreadable_document"),
    ],
)
def test_a_refused_document_is_answered_with_the_contracts_code(
    name: str, code: str
) -> None:
    verdict = verdict_of((CONTRACT_DOCUMENTS / name).read_bytes())

    assert sorted(verdict) == ["message", "verdict"]
    assert verdict["verdict"] == code
    assert verdict["message"]


def test_the_page_limit_is_an_option() -> None:
    document = (CONTRACT_DOCUMENTS / "two-page-text.pdf").read_bytes()

    assert verdict_of(document, "--page-limit", "2")["pages"] == 2
    assert verdict_of(document, "--page-limit", "1")["verdict"] == "too_many_pages"


@pytest.fixture
def prctl(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, ...]]:
    """What the checker asks ``prctl`` for when it runs in this process, which
    must stay as it is."""
    asked: list[tuple[int, ...]] = []

    class Libc:
        def __init__(self, name: str | None, use_errno: bool = False) -> None:
            pass

        def prctl(self, *arguments: int) -> int:
            asked.append(arguments)
            return 0

    monkeypatch.setattr(ctypes, "CDLL", Libc)
    return asked


# PR_SET_DUMPABLE, set to 0.
_NOT_DUMPABLE = (4, 0, 0, 0, 0)


@pytest.fixture
def limits(
    monkeypatch: pytest.MonkeyPatch, prctl: list[tuple[int, ...]]
) -> dict[int, tuple[int, int]]:
    """What the checker asks the kernel for when it runs in this process, which
    must not get the limits."""
    asked: dict[int, tuple[int, int]] = {}

    def get(kind: int) -> tuple[int, int]:
        return resource.RLIM_INFINITY, resource.RLIM_INFINITY

    def record(kind: int, limit: tuple[int, int]) -> None:
        asked[kind] = limit

    monkeypatch.setattr(resource, "getrlimit", get)
    monkeypatch.setattr(resource, "setrlimit", record)
    return asked


def give(monkeypatch: pytest.MonkeyPatch, document: bytes) -> None:
    """Make ``document`` this process's standard input."""
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(document)))


@pytest.mark.usefixtures("limits")
def test_one_json_object_is_written_to_standard_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    give(monkeypatch, (CONTRACT_DOCUMENTS / "two-page-text.pdf").read_bytes())

    check_document.main(["--page-limit", "2"])

    assert capsys.readouterr().out == '{"verdict": "accepted", "pages": 2}'


@pytest.mark.usefixtures("limits")
def test_running_out_of_memory_is_a_verdict_on_the_document(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def exhaust(*args: object) -> None:
        raise MemoryError

    monkeypatch.setattr(check_document, "open_document", exhaust)
    give(monkeypatch, b"%PDF-")

    check_document.main([])

    verdict = json.loads(capsys.readouterr().out)
    assert verdict["verdict"] == "unreadable_document"
    assert "memory" in verdict["message"]


@pytest.mark.usefixtures("limits")
def test_any_other_error_ends_the_checker_without_a_verdict(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(*args: object) -> None:
        raise ImportError("no PDFium here")

    monkeypatch.setattr(check_document, "open_document", fail)
    give(monkeypatch, b"%PDF-")

    with pytest.raises(ImportError):
        check_document.main([])

    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("platform", "address_space"), [("linux", True), ("darwin", False)]
)
def test_the_checker_caps_itself_before_it_reads(
    platform: str,
    address_space: bool,
    limits: dict[int, tuple[int, int]],
    prctl: list[tuple[int, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    capped: list[tuple[int, int]] = []

    class Watched(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            capped.append((len(limits), len(prctl)))
            return super().read(size)

    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(Watched(b"text")))

    check_document.main(["--cpu-seconds", "7", "--address-space", "1000000"])

    expected = {resource.RLIMIT_CPU: (7, 8), resource.RLIMIT_CORE: (0, 0)}
    if address_space:
        expected[resource.RLIMIT_AS] = (1_000_000, 1_000_000)
    assert limits == expected
    # Both are Linux's.
    assert prctl == ([_NOT_DUMPABLE] if address_space else [])
    assert capped == [(len(expected), len(prctl))]


@pytest.mark.parametrize(("platform", "score"), [("linux", "1000"), ("darwin", "0")])
def test_on_linux_the_checker_raises_its_oom_score_before_it_reads(
    platform: str,
    score: str,
    oom_score_adj: Path,
    limits: dict[int, tuple[int, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    at_the_read: list[str] = []

    class Watched(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            at_the_read.append(oom_score_adj.read_text())
            return super().read(size)

    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(Watched(b"text")))

    check_document.main([])

    assert at_the_read == [score]


def test_the_default_caps_are_those_of_the_plan(
    limits: dict[int, tuple[int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    give(monkeypatch, b"text")

    check_document.main([])

    assert limits[resource.RLIMIT_CPU] == (10, 11)
    assert limits[resource.RLIMIT_AS] == (2 * 1024**3, 2 * 1024**3)


# The CPU cap's soft limit stays below its hard one, at a second less when the
# process already has a hard limit too low to leave room above.
@pytest.mark.parametrize(
    ("existing", "cpu"),
    [((5, 5), (4, 5)), ((5, resource.RLIM_INFINITY), (5, 6))],
    ids=["soft-and-hard", "soft-only"],
)
@pytest.mark.usefixtures("prctl")
def test_a_cap_is_never_raised_over_one_the_process_already_has(
    existing: tuple[int, int], cpu: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: dict[int, tuple[int, int]] = {}

    def get(kind: int) -> tuple[int, int]:
        return existing

    def record(kind: int, limit: tuple[int, int]) -> None:
        asked[kind] = limit

    monkeypatch.setattr(resource, "getrlimit", get)
    monkeypatch.setattr(resource, "setrlimit", record)
    monkeypatch.setattr(sys, "platform", "linux")
    give(monkeypatch, b"text")

    check_document.main([])

    assert asked[resource.RLIMIT_CPU] == cpu
    assert asked[resource.RLIMIT_AS] == (5, 5)


# The checker with a parser that never stops, started by a process that had
# SIGXCPU ignored, as a child inherits it.
_SPIN = """
import signal
from slm_ocr.pipeline import check_document

def spin(*args):
    while True:
        pass

check_document.open_document = spin
signal.signal(signal.SIGXCPU, signal.SIG_IGN)
check_document.main(["--cpu-seconds", "1"])
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such caps")
def test_the_cap_on_cpu_time_ends_the_checker_with_sigxcpu() -> None:
    ran = subprocess.run(  # noqa: S603 - this interpreter, on the code above
        [sys.executable, "-c", _SPIN],
        input=b"a document",
        capture_output=True,
        check=False,
        timeout=60,
    )

    # Not SIGKILL, which is also how an out-of-memory killer ends a process, and
    # which the API therefore does not put down to the document.
    assert ran.returncode == -signal.SIGXCPU, ran.stderr.decode()


def test_a_process_that_cannot_be_made_undumpable_reads_no_document(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Libc:
        def __init__(self, name: str | None, use_errno: bool = False) -> None:
            pass

        def prctl(self, *arguments: int) -> int:
            return -1

    def ignore(kind: int, limit: tuple[int, int]) -> None:
        pass

    monkeypatch.setattr(ctypes, "CDLL", Libc)
    monkeypatch.setattr(resource, "setrlimit", ignore)
    monkeypatch.setattr(sys, "platform", "linux")
    give(monkeypatch, b"text")

    with pytest.raises(OSError, match="PR_SET_DUMPABLE"):
        check_document.main([])

    assert capsys.readouterr().out == ""


# The checker, and then whether the kernel would dump its process: a core file
# limit of 0 does not keep a dump from the program that core_pattern pipes it to.
_DUMPABLE = """
import ctypes
from slm_ocr.pipeline import check_document

def dumpable():
    return ctypes.CDLL(None).prctl(3, 0, 0, 0, 0)  # PR_GET_DUMPABLE

before = dumpable()
check_document.main([])
print()
print(before, dumpable())
"""


@pytest.mark.skipif(sys.platform != "linux", reason="prctl is Linux's")
def test_on_linux_the_checker_s_process_cannot_be_dumped() -> None:
    ran = subprocess.run(  # noqa: S603 - this interpreter, on the code above
        [sys.executable, "-c", _DUMPABLE],
        input=b"a document",
        capture_output=True,
        check=True,
        timeout=60,
    )

    assert ran.stdout.splitlines()[-1] == b"1 0"


# The checker, and then the score the kernel holds for its process. Written
# before the process is made undumpable, after which its files in /proc are
# root's and no longer its own to write.
_OOM_SCORE = """
from pathlib import Path
from slm_ocr.pipeline import check_document

check_document.main([])
print()
print(Path("/proc/self/oom_score_adj").read_text().strip())
"""


@pytest.mark.skipif(sys.platform != "linux", reason="oom_score_adj is Linux's")
def test_on_linux_the_kernel_is_told_to_kill_the_checker_first() -> None:
    ran = subprocess.run(  # noqa: S603 - this interpreter, on the code above
        [sys.executable, "-c", _OOM_SCORE],
        input=b"a document",
        capture_output=True,
        check=True,
        timeout=60,
    )

    assert ran.stdout.splitlines()[-1] == b"1000"


def test_windows_which_has_no_such_limits_runs_without_them(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "resource", None)  # As importing it fails there.
    give(monkeypatch, b"text")

    check_document.main([])

    assert json.loads(capsys.readouterr().out)["verdict"] == "unsupported_document_type"


def test_the_checker_imports_what_documents_imports_and_no_more() -> None:
    def third_party(module: str) -> set[str]:
        code = (
            f"import sys, {module}; "
            "print(*{name.partition('.')[0] for name in sys.modules} "
            "- sys.stdlib_module_names)"
        )
        ran = subprocess.run(  # noqa: S603 - this interpreter, on the code above
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        return set(ran.stdout.split())

    def ours(module: str) -> set[str]:
        code = (
            f"import sys, {module}; "
            "print(*(name for name in sys.modules if name.startswith('slm_ocr')))"
        )
        ran = subprocess.run(  # noqa: S603 - this interpreter, on the code above
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        return set(ran.stdout.split())

    checker = "slm_ocr.pipeline.check_document"
    documents = "slm_ocr.pipeline.documents"
    assert third_party(checker) == third_party(documents)
    caps = "slm_ocr.pipeline.process_caps"
    assert ours(checker) == ours(documents) | {checker, caps}


# Run by the test below in a process of its own, so that the peak it reads is the
# checker's alone: a child's peak can include its parent's, and pytest's is large.
_MEASURE = """
import json, os, subprocess, sys
with subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE) as process:
    verdict = json.loads(process.stdout.read())
    _, status, usage = os.wait4(process.pid, 0)
    process.returncode = os.waitstatus_to_exitcode(status)
# Linux counts in kibibytes, macOS in bytes.
peak = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
print(json.dumps({"code": process.returncode, "peak": peak, "verdict": verdict}))
"""


def measured(document: bytes, tmp_path: Path) -> Any:
    """The verdict of the checker on ``document``, and its peak resident memory
    in bytes."""
    path = tmp_path / "document"
    path.write_bytes(document)
    with path.open("rb") as stdin:
        ran = subprocess.run(  # noqa: S603 - this interpreter, on the code above
            [sys.executable, "-c", _MEASURE, str(CHECKER)],
            stdin=stdin,
            capture_output=True,
            check=True,
            timeout=60,
        )
    result = json.loads(ran.stdout)
    assert result["code"] == 0
    return result


_PEAK = 128 * 1024**2


@pytest.mark.skipif(not hasattr(os, "wait4"), reason="os.wait4 is POSIX only")
def test_an_image_over_the_pixel_limit_is_refused_before_it_is_decoded(
    tmp_path: Path,
) -> None:
    refused = measured(OVER_THE_PIXEL_LIMIT["rgb-9460x9459.png"](), tmp_path)

    assert refused["verdict"]["verdict"] == "unreadable_document"
    assert refused["verdict"]["message"].endswith("more than 89478485")
    assert refused["peak"] < _PEAK
    # The measurement does see the pixels of an image that is decoded.
    decoded = measured(blank_png(9_459, 9_459, 8, 2), tmp_path)
    assert decoded["verdict"] == {"verdict": "accepted", "pages": 1}
    assert decoded["peak"] > _PEAK


@pytest.mark.skipif(sys.platform != "linux", reason="the cap is set on Linux only")
def test_under_an_address_space_cap_too_low_an_image_is_unreadable() -> None:
    image = AT_THE_PIXEL_LIMIT["rgba16-square.png"]()
    low = str(512 * 1024**2)

    refused = verdict_of(image, "--address-space", low)

    # A verdict of the checker's own: the refused allocation reached it as an
    # error, and did not kill it.
    assert refused["verdict"] == "unreadable_document"
    assert "memory" in refused["message"]
    assert verdict_of(image) == {"verdict": "accepted", "pages": 1}
