"""The checker of a submission, run in a process of its own, and what each of its
endings comes to (``docs/api.md``, "Document checks")."""

import asyncio
import json
import logging
import os
import re
import sys
from pathlib import Path

import pytest

from slm_ocr_contract.suite.documents import fixture, pdf_of_pages
from slm_ocr_modal.target.checker import (
    Checker,
    NoVerdictError,
    Refusal,
    RefusalCode,
)

STAND_IN = Path(__file__).with_name("stand_in_checker.py")
# Larger than a pipe holds, so that a checker that reads none of it breaks the pipe.
LARGE = b"%PDF-" + bytes(4 * 1024 * 1024)

posix = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no signals")


def command(how: str) -> tuple[str, ...]:
    return (sys.executable, str(STAND_IN), how)


def stand_in(how: str, *, time_limit: float = 30.0) -> Checker:
    return Checker(page_limit=7, command=command(how), time_limit=time_limit)


@pytest.fixture
def marks(tmp_path: Path) -> Path:
    """Where the stand-ins that wait say that they have started."""
    marks = tmp_path / "marks"
    marks.mkdir()
    return marks


def check(checker: Checker, document: bytes = b"%PDF-") -> Refusal | None:
    return asyncio.run(checker.check(document))


@pytest.mark.parametrize(
    ("document", "code"),
    [
        (fixture("one-page.pdf"), None),
        (fixture("image.png"), None),
        (fixture("text-named.pdf"), "unsupported_document_type"),
        (fixture("encrypted.pdf"), "unreadable_document"),
        (pdf_of_pages(3), "too_many_pages"),
    ],
    ids=["pdf", "png", "text", "encrypted", "too-many-pages"],
)
def test_the_checker_judges_a_document_with_the_pipelines_code(
    document: bytes, code: str | None
) -> None:
    refusal = check(Checker(page_limit=2), document)

    assert (None if refusal is None else refusal.code) == code


def test_the_checker_is_given_the_page_limit_and_the_caps_of_the_api() -> None:
    # With the time limit a checker has unless it is given one: the API's.
    refusal = check(Checker(page_limit=7, command=command("arguments")))

    assert refusal is not None
    assert json.loads(refusal.message) == [
        "--page-limit",
        "7",
        "--cpu-seconds",
        "10",
        "--address-space",
        str(2 * 1024**3),
    ]


def test_of_what_the_checker_writes_to_standard_error_no_text_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    canary = "canary-7f3a"

    with pytest.raises(NoVerdictError, match="status 1"):
        check(stand_in(f"raise={canary}"))

    (written,) = [r for r in caplog.records if "standard error" in r.message]
    logged = written.__dict__
    # Where it failed and as what, and no line after the exception's own.
    assert logged["exception"] == "KeyError"
    frames = str(logged["traceback"]).splitlines()
    assert len(frames) == 1
    assert re.fullmatch(r'File ".*stand_in_checker\.py", line \d+', frames[0])
    assert logged["stderr_bytes"] > 100
    assert canary not in str(logged)


@pytest.mark.parametrize(
    ("said", "logged"),
    [
        ("a warning that quotes canary\n", {}),
        (
            'Traceback (most recent call last):\n  File "a.py", line 3, in f\n'
            "    canary()\n",
            {"traceback": 'File "a.py", line 3'},
        ),
        (
            'Traceback (most recent call last):\n  File "a.py", line 3, in f\n'
            "<canary>\n",
            {"traceback": 'File "a.py", line 3'},
        ),
    ],
    ids=["no-traceback", "cut-off", "no-class-name"],
)
def test_only_a_tracebacks_frames_and_class_are_taken_from_standard_error(
    said: str, logged: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(NoVerdictError):
        check(stand_in(f"says={said}"))

    (written,) = [r for r in caplog.records if "standard error" in r.message]
    taken = {
        name: value
        for name, value in written.__dict__.items()
        if name in ("stderr", "traceback", "exception")
    }
    assert taken == logged


def test_an_accepted_verdict_gets_no_refusal() -> None:
    assert check(stand_in('answer={"verdict": "accepted", "pages": 2}')) is None


@pytest.mark.parametrize(
    "code",
    [
        "document_too_large",
        "unsupported_document_type",
        # Among them an allocation over the address-space cap, which the checker
        # answers itself.
        "unreadable_document",
        "too_many_pages",
    ],
)
def test_a_refused_verdict_carries_the_contracts_code(code: RefusalCode) -> None:
    refusal = check(stand_in(f'answer={{"verdict": "{code}", "message": "why"}}'))

    assert refusal == Refusal(code=code, message="why")


@posix
def test_no_answer_within_the_time_limit_refuses_the_document(marks: Path) -> None:
    refusal = check(stand_in(f"wait={marks}", time_limit=0.5))

    assert refusal is not None
    assert refusal.code == "unreadable_document"
    (started,) = marks.iterdir()
    assert not _running(int(started.name))


@posix
@pytest.mark.parametrize(
    "name", ["SIGXCPU", "SIGSEGV", "SIGBUS", "SIGABRT", "SIGFPE", "SIGILL", "SIGTRAP"]
)
def test_death_by_its_cpu_cap_or_by_a_crash_refuses_the_document(name: str) -> None:
    refusal = check(stand_in(f"signal={name}"))

    assert refusal is not None
    assert refusal.code == "unreadable_document"


@posix
@pytest.mark.parametrize("name", ["SIGKILL", "SIGTERM"])
def test_death_by_any_other_signal_is_no_verdict(name: str) -> None:
    with pytest.raises(NoVerdictError, match="signal"):
        check(stand_in(f"signal={name}"))


@pytest.mark.parametrize(
    "how",
    [
        # Ending without success.
        "exit=1",
        # Success with no answer, or with something else.
        "exit=0",
        "answer=not json",
        'answer={"verdict": "certainly"}',
        'answer={"verdict": "accepted"}',
        'answer={"verdict": "unreadable_document"}',
        'answer={"code": "unreadable_document", "message": "why"}',
        'answer={"verdict": "accepted", "pages": "2"}',
        "answer=[1]",
        # More than any verdict.
        "answer=" + " " * 70_000 + '{"verdict": "accepted", "pages": 1}',
    ],
    ids=[
        "failed",
        "silent",
        "not-json",
        "unknown-verdict",
        "no-pages",
        "no-message",
        "no-verdict-member",
        "pages-as-text",
        "no-object",
        "too-long",
    ],
)
def test_ending_without_success_or_answering_something_else_is_no_verdict(
    how: str,
) -> None:
    with pytest.raises(NoVerdictError):
        check(stand_in(how))


def test_a_checker_that_cannot_be_started_is_no_verdict(tmp_path: Path) -> None:
    checker = Checker(page_limit=1, command=(str(tmp_path / "missing"),))

    with pytest.raises(NoVerdictError, match="started"):
        check(checker)


def test_a_checker_that_ends_without_reading_it_all_is_still_heard() -> None:
    assert check(stand_in("without-reading"), LARGE) is None


def test_the_checker_gets_nothing_else_of_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODAL_TASK_ID", "ta-1")
    monkeypatch.setenv("SLM_OCR_ENGINE_HEADERS", "Modal-Key: planted")
    monkeypatch.setenv("LANG", "C.UTF-8")

    refusal = check(stand_in("environment"))

    assert refusal is not None
    names = refusal.message.split()
    assert "LANG" in names
    assert not [name for name in names if name.startswith(("MODAL_", "SLM_OCR_"))]


async def _started(directory: Path, count: int) -> None:
    async with asyncio.timeout(30):
        while len(list(directory.iterdir())) < count:
            await asyncio.sleep(0.01)


def _running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@posix
def test_the_checker_is_run_in_a_process_group_of_its_own() -> None:
    refusal = check(stand_in("group"))

    assert refusal is not None
    pid, group = map(int, refusal.message.split())
    assert group == pid


def test_at_most_two_documents_are_checked_at_once(marks: Path) -> None:
    # With no number of its own given: the default, C172's.
    checker = stand_in(f"wait={marks}")

    async def run() -> None:
        checks = [asyncio.create_task(checker.check(b"%PDF-")) for _ in range(3)]
        await _started(marks, 2)
        # Long enough for a third to have started, were it let.
        await asyncio.sleep(1)
        assert len(list(marks.iterdir())) == 2
        (marks / "release").touch()
        assert await asyncio.gather(*checks) == [None, None, None]

    asyncio.run(run())


@posix
def test_a_check_given_up_leaves_no_process(
    marks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    async def run() -> int:
        checking = asyncio.create_task(stand_in(f"wait={marks}").check(b"%PDF-"))
        await _started(marks, 1)
        (started,) = marks.iterdir()
        checking.cancel()
        with pytest.raises(asyncio.CancelledError):
            await checking
        return int(started.name)

    assert not _running(asyncio.run(run()))
