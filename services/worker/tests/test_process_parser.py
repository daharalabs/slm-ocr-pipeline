"""The ``Parser`` that runs a parse process (task 8.3, C72-C74 and C85).

The parse processes here are stand-ins, given as ``WORKER_PARSER``: Python
programs that answer, hang, crash or say too much. ``test_parse_job.py`` runs
the real one.
"""

import asyncio
import hashlib
import json
import logging
import os
import signal
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Literal

import pytest

from slm_ocr.pipeline.report import ParseReport, StageSeconds
from slm_ocr_worker import parsing
from slm_ocr_worker.config import Config
from slm_ocr_worker.parsing import (
    ANSWER_ALLOWANCE,
    Attempt,
    DocumentFault,
    NotStarted,
    Parsed,
    ParseFailed,
    ParserCheckError,
    ProcessParser,
    ResultTooLarge,
    TimedOut,
    Unanswered,
)
from worker_support import config_for

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the worker runs its parse processes on POSIX"
)

REPORT = ParseReport(
    package_version="0.4.0",
    profile="glm-ocr",
    layout_model_revision=None,
    configuration={},
    seconds=StageSeconds(
        open=0,
        triage=0,
        rasterise=0,
        layout=0,
        crop=0,
        recognise=0,
        assemble=0,
        total=1,
    ),
    pages=1,
    regions=0,
    recognition_requests=0,
    retries=0,
    failures=(),
    triage=(),
)


def program(tmp_path: Path, body: str, name: str = "stand-in") -> str:
    """A program that runs ``body`` with this interpreter."""
    path = tmp_path / name
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(0o755)
    return str(path)


def answering(tmp_path: Path, answer: str) -> str:
    """A program that reads its input and writes ``answer``."""
    return program(
        tmp_path,
        "import sys\nsys.stdin.buffer.read()\n"
        f"sys.stdout.buffer.write({answer.encode()!r})\n",
    )


def config_with(parser: str, **variables: str) -> Config:
    return config_for("redis://127.0.0.1:16379", WORKER_PARSER=parser, **variables)


def parsed_by(parser: str, document: bytes = b"%PDF-", **variables: str) -> Attempt:
    """How an attempt ends with ``parser`` as the parse process."""

    async def attempt() -> Attempt:
        return await ProcessParser(config_with(parser, **variables)).parse(
            "job-1", document
        )

    return asyncio.run(attempt(), debug=True)


@pytest.mark.parametrize("outcome", ["succeeded", "partial"])
def test_an_answer_with_a_result_is_parsed_and_its_bytes_are_kept(
    outcome: Literal["succeeded", "partial"], tmp_path: Path
) -> None:
    # Spaced and written as no other encoder would write it.
    result = '{"pages" :  [1.50, "\\u00e9 é"]}'
    answer = (
        f'{{"outcome": "{outcome}", "report": {REPORT.model_dump_json()}, '
        f'"result": {result}}}'
    )

    attempt = parsed_by(answering(tmp_path, answer))

    assert attempt == Parsed(outcome=outcome, result=result.encode(), report=REPORT)
    assert json.loads(result)


def test_an_answer_that_the_parse_failed_is_that(tmp_path: Path) -> None:
    answer = (
        '{"outcome": "failed", "code": "unreadable_document", '
        f'"message": "why", "report": {REPORT.model_dump_json()}}}'
    )

    attempt = parsed_by(answering(tmp_path, answer))

    assert attempt == ParseFailed("unreadable_document", "why", REPORT)


def test_an_answer_that_an_allocation_was_refused_is_the_document_s_fault(
    tmp_path: Path,
) -> None:
    attempt = parsed_by(
        answering(tmp_path, '{"outcome": "memory_limit"}'),
        WORKER_JOB_MEMORY="1000000000",
    )

    assert attempt == DocumentFault(
        "memory_limit",
        "the parse process was refused an allocation under its memory cap of "
        "1000000000 bytes",
    )


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "Killed",
        "[1]",
        "{}",
        '{"outcome": "done"}',
        '{"outcome": "succeeded"}',
        '{"outcome": "succeeded", "result": [1]}',
        '{"outcome": "succeeded", "result": {}, "report": {}}',
        '{"outcome": "succeeded", "result": {}',
        '{"outcome": "succeeded", "result": {}} {}',
        '{"outcome": "succeeded" "result": {}}',
        '{1: "succeeded"}',
        '{"outcome": "failed", "code": 1, "message": "why"}',
        '{"outcome": "failed", "code": "processing_failed"}',
        '{"outcome": "ready"}',
        "[" * 100_000,
    ],
)
def test_an_answer_that_is_not_one_counts_as_an_attempt(
    answer: str, tmp_path: Path
) -> None:
    attempt = parsed_by(answering(tmp_path, answer))

    assert attempt == Unanswered(
        "the parse process answered with what is not an answer"
    )


def test_an_exit_without_an_answer_counts_as_an_attempt(tmp_path: Path) -> None:
    attempt = parsed_by(program(tmp_path, "raise SystemExit(3)\n"))

    assert attempt == Unanswered(
        "the parse process exited with status 3, without an answer"
    )


def test_an_answer_from_a_process_that_then_failed_is_not_used(
    tmp_path: Path,
) -> None:
    body = 'print(\'{"outcome": "memory_limit"}\')\nraise SystemExit(1)\n'

    assert isinstance(parsed_by(program(tmp_path, body)), Unanswered)


def ending_by(tmp_path: Path, name: str) -> str:
    """A program that the signal ``name`` ends."""
    return program(
        tmp_path,
        "import os, resource, signal\n"
        "resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
        f"signal.signal(signal.{name}, signal.SIG_DFL)\n"
        f"os.kill(os.getpid(), signal.{name})\n"
        "signal.pause()\n",
    )


@pytest.mark.parametrize(
    "name", ["SIGSEGV", "SIGBUS", "SIGABRT", "SIGFPE", "SIGILL", "SIGTRAP"]
)
def test_a_crash_is_the_document_s_fault(name: str, tmp_path: Path) -> None:
    attempt = parsed_by(ending_by(tmp_path, name))

    assert attempt == DocumentFault("crashed", f"the parse process was ended by {name}")


def test_the_cap_on_cpu_time_counts_as_running_out_of_time(tmp_path: Path) -> None:
    attempt = parsed_by(ending_by(tmp_path, "SIGXCPU"))

    assert attempt == TimedOut(
        "the parse process was ended by SIGXCPU, its cap on CPU time"
    )


def test_a_signal_no_crash_sends_counts_as_an_attempt(tmp_path: Path) -> None:
    attempt = parsed_by(ending_by(tmp_path, "SIGTERM"))

    assert attempt == Unanswered("the parse process was ended by SIGTERM")


def running(pid: int) -> bool:
    """Whether the process ``pid`` is there and has not ended."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    if sys.platform != "linux":
        return True
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rpartition(")")[2].split()[0] != "Z"  # Ended, not waited for.


def wait_until(true: Callable[[], bool], seconds: float = 2) -> bool:
    deadline = time.monotonic() + seconds
    while not true():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


# A program that never ends, with a child of its own, both saying who they are.
def hanging(tmp_path: Path) -> str:
    return program(
        tmp_path,
        "import os, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; "
        "time.sleep(60)'])\n"
        f"open({str(tmp_path / 'pids')!r}, 'w').write(f'{{os.getpid()}} "
        "{child.pid}')\n"
        "time.sleep(60)\n",
    )


@pytest.fixture
def pids(tmp_path: Path) -> Iterator[Callable[[], list[int]]]:
    """The processes of ``hanging``, killed afterwards if a test left them."""

    def read() -> list[int]:
        return [int(pid) for pid in (tmp_path / "pids").read_text().split()]

    yield read
    if (tmp_path / "pids").exists():
        for pid in read():
            if running(pid):
                os.kill(pid, signal.SIGKILL)


def test_a_program_that_never_ends_runs_out_of_time_and_leaves_no_process(
    tmp_path: Path, pids: Callable[[], list[int]]
) -> None:
    parser = hanging(tmp_path)
    started = time.monotonic()

    attempt = parsed_by(parser, WORKER_JOB_TIMEOUT="1")

    taken = time.monotonic() - started
    assert attempt == TimedOut("the parse process did not answer within 1 s")
    assert 1 <= taken < 2
    assert len(pids()) == 2
    assert wait_until(lambda: not any(running(pid) for pid in pids()))


def test_cancelling_an_attempt_ends_its_processes_first(
    tmp_path: Path, pids: Callable[[], list[int]]
) -> None:
    parser = ProcessParser(config_with(hanging(tmp_path)))

    async def cancelled() -> list[bool]:
        attempt = asyncio.create_task(parser.parse("job-1", b"%PDF-"))
        async with asyncio.timeout(10):
            while not (tmp_path / "pids").exists() or len(pids()) < 2:
                await asyncio.sleep(0.01)
        attempt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await attempt
        # The process itself has been waited for by now.
        return [running(pids()[0])]

    assert asyncio.run(cancelled()) == [False]
    assert wait_until(lambda: not running(pids()[1]))


def test_cancelling_an_attempt_takes_well_under_the_3_s_a_stop_has(
    tmp_path: Path,
) -> None:
    # Its standard error is held by a process outside its group, so that the wait
    # for what it wrote is as long as it gets.
    said = tmp_path / "pid"
    body = (
        "import os, subprocess, sys, time\n"
        "holder = subprocess.Popen([sys.executable, '-c', 'import time; "
        "time.sleep(60)'], start_new_session=True)\n"
        f"open({str(tmp_path / 'writing')!r}, 'w').write(str(holder.pid))\n"
        f"os.rename({str(tmp_path / 'writing')!r}, {str(said)!r})\n"
        "time.sleep(60)\n"
    )
    parser = ProcessParser(config_with(program(tmp_path, body)))

    async def cancelled() -> float:
        attempt = asyncio.create_task(parser.parse("job-1", b"%PDF-"))
        async with asyncio.timeout(10):
            while not said.exists():
                await asyncio.sleep(0.01)
        since = time.monotonic()
        attempt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await attempt
        return time.monotonic() - since

    try:
        assert asyncio.run(cancelled()) < 1.5
    finally:
        os.kill(int(said.read_text()), signal.SIGKILL)


def test_a_process_killed_from_outside_counts_as_an_attempt(tmp_path: Path) -> None:
    said = tmp_path / "pid"
    body = (
        "import os, time\n"
        f"open({str(tmp_path / 'writing')!r}, 'w').write(str(os.getpid()))\n"
        f"os.rename({str(tmp_path / 'writing')!r}, {str(said)!r})\n"
        "time.sleep(60)\n"
    )
    parser = ProcessParser(config_with(program(tmp_path, body)))

    async def killed() -> Attempt:
        attempt = asyncio.create_task(parser.parse("job-1", b"%PDF-"))
        async with asyncio.timeout(10):
            while not said.exists():
                await asyncio.sleep(0.01)
        os.kill(int(said.read_text()), signal.SIGKILL)
        return await attempt

    assert asyncio.run(killed()) == Unanswered("the parse process was ended by SIGKILL")


def test_a_path_that_cannot_be_run_is_the_worker_s_fault(tmp_path: Path) -> None:
    missing = str(tmp_path / "no-such-program")
    attempt = parsed_by(missing)

    assert isinstance(attempt, NotStarted)
    assert missing in attempt.message
    plain = tmp_path / "not-a-program"
    plain.write_text("text")
    assert isinstance(parsed_by(str(plain)), NotStarted)


def test_the_document_is_given_on_standard_input(tmp_path: Path) -> None:
    body = (
        "import hashlib, json, sys\n"
        "read = sys.stdin.buffer.read()\n"
        "print(json.dumps({'outcome': 'failed', 'code': str(len(read)), "
        "'message': hashlib.sha256(read).hexdigest()}))\n"
    )
    document = os.urandom(10 * 1024 * 1024)

    attempt = parsed_by(program(tmp_path, body), document)

    assert attempt == ParseFailed(
        str(len(document)), hashlib.sha256(document).hexdigest()
    )


def test_a_parse_process_need_not_read_the_whole_document(tmp_path: Path) -> None:
    body = 'print(\'{"outcome": "memory_limit"}\')\n'

    attempt = parsed_by(program(tmp_path, body), bytes(10 * 1024 * 1024))

    assert isinstance(attempt, DocumentFault)


def test_what_the_parse_process_started_outside_its_group_does_not_hold_it(
    tmp_path: Path,
) -> None:
    said = tmp_path / "pid"
    # A process in a session of its own, which the group's kill misses, holding
    # the pipes it inherited.
    body = (
        "import subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; "
        "time.sleep(60)'], start_new_session=True)\n"
        f"open({str(said)!r}, 'w').write(str(child.pid))\n"
        'print(\'{"outcome": "memory_limit"}\')\n'
    )
    started = time.monotonic()
    try:
        attempt = parsed_by(program(tmp_path, body))

        assert isinstance(attempt, DocumentFault)
        assert time.monotonic() - started < 5
    finally:
        os.kill(int(said.read_text()), signal.SIGKILL)


def test_the_parse_process_gets_no_variable_of_the_worker_s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKER_REDIS_URL", "redis://:secret@example:6379")
    monkeypatch.setenv("WORKER_ANYTHING", "secret")
    monkeypatch.setenv("SLM_OCR_MODEL", "kept")
    body = (
        "import json, os\n"
        "print(json.dumps({'outcome': 'failed', 'code': 'environment', "
        "'message': json.dumps(dict(os.environ))}))\n"
    )

    attempt = parsed_by(program(tmp_path, body))

    assert isinstance(attempt, ParseFailed)
    environment = json.loads(attempt.message)
    assert not [name for name in environment if name.startswith("WORKER_")]
    assert environment["SLM_OCR_MODEL"] == "kept"
    assert "secret" not in attempt.message


def test_the_command_line_names_the_job_and_the_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = (
        "import json, sys\n"
        "print(json.dumps({'outcome': 'failed', 'code': 'argv', "
        "'message': json.dumps(sys.argv[1:])}))\n"
    )
    # What the process may run on.
    cpus = (
        len(os.sched_getaffinity(0)) if sys.platform == "linux" else os.cpu_count() or 1
    )

    attempt = parsed_by(
        program(tmp_path, body),
        WORKER_JOB_TIMEOUT="7",
        WORKER_JOB_MEMORY="1000000000",
        WORKER_MAX_RESULT_BYTES="2000",
    )

    assert isinstance(attempt, ParseFailed)
    assert json.loads(attempt.message) == [
        "--job-id=job-1",
        f"--worker-pid={os.getpid()}",
        f"--cpu-seconds={7 * cpus}",
        "--address-space=1000000000",
        "--max-result-bytes=2000",
    ]


def test_the_parse_process_s_standard_error_is_logged_with_the_job_s_id(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    body = (
        "import sys\n"
        "sys.stderr.buffer.write(b'first\\n\\nnot \\xff text\\n' + b'x' * 10000 "
        "+ b'\\nlast, without an end')\n"
        'print(\'{"outcome": "memory_limit"}\')\n'
    )
    caplog.set_level(logging.INFO)

    parsed_by(program(tmp_path, body))

    records = [r for r in caplog.records if r.name == "parse_job.stderr"]
    assert [r.getMessage() for r in records] == [
        "first",
        "not \ufffd text",
        "x" * 4096,
        "last, without an end",
    ]
    assert [vars(r)["job_id"] for r in records] == ["job-1"] * 4


def test_standard_error_is_logged_from_a_process_that_runs_out_of_time(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    body = (
        "import sys, time\nsys.stderr.write('before')\nsys.stderr.flush()\n"
        "time.sleep(60)\n"
    )
    caplog.set_level(logging.INFO)

    # Long enough for the program to have started and written on a busy machine.
    parsed_by(program(tmp_path, body), WORKER_JOB_TIMEOUT="5")

    assert "before" in [r.getMessage() for r in caplog.records]


def result_of(size: int) -> str:
    """An answer whose result is ``size`` bytes long."""
    return f'{{"outcome": "succeeded", "result": {{"a": "{"x" * (size - 9)}"}}}}'


def test_a_result_at_the_limit_is_kept_and_one_over_it_is_not(tmp_path: Path) -> None:
    at = parsed_by(answering(tmp_path, result_of(1000)), WORKER_MAX_RESULT_BYTES="1000")
    over = parsed_by(
        answering(tmp_path, result_of(1001)), WORKER_MAX_RESULT_BYTES="1000"
    )

    assert isinstance(at, Parsed)
    assert len(at.result) == 1000
    assert over == ResultTooLarge(
        "the result is larger than the 1000 bytes a result may have"
    )


def test_an_answer_that_the_result_is_too_large_is_that(tmp_path: Path) -> None:
    attempt = parsed_by(answering(tmp_path, '{"outcome": "result_too_large"}'))

    assert isinstance(attempt, ResultTooLarge)


@pytest.mark.parametrize("ending", ["for ever", "and then ends"])
def test_no_more_is_read_of_an_answer_than_the_limit_and_64_kib(
    ending: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    most = 1000 + ANSWER_ALLOWANCE
    body = "import sys\n" + (
        "while True: sys.stdout.buffer.write(b'x' * 65536)\n"
        if ending == "for ever"
        else f"sys.stdout.buffer.write(b'x' * {most + 10})\n"
    )
    read = os.read
    taken: list[int] = []

    def watched(end: int, size: int) -> bytes:
        data = read(end, size)
        if data.startswith(b"x"):  # Of the answer, and not the loop's own pipe.
            taken.append(len(data))
        return data

    monkeypatch.setattr(os, "read", watched)

    attempt = parsed_by(program(tmp_path, body), WORKER_MAX_RESULT_BYTES="1000")

    assert isinstance(attempt, ResultTooLarge)
    assert sum(taken) == most == 1000 + 64 * 1024


def checked(parser: str, **variables: str) -> None:
    asyncio.run(ProcessParser(config_with(parser, **variables)).check(), debug=True)


def test_the_check_has_768_mib_less_address_space_than_an_attempt(
    tmp_path: Path,
) -> None:
    body = (
        "import json, sys\n"
        "print(json.dumps({'outcome': 'unready', "
        "'message': json.dumps(sys.argv[1:])}))\n"
    )
    cpus = (
        len(os.sched_getaffinity(0)) if sys.platform == "linux" else os.cpu_count() or 1
    )

    with pytest.raises(ParserCheckError) as failed:
        checked(
            program(tmp_path, body),
            WORKER_JOB_TIMEOUT="7",
            WORKER_JOB_MEMORY="1000000000",
            WORKER_MAX_RESULT_BYTES="2000",
        )

    assert json.loads(str(failed.value).partition("failed: ")[2]) == [
        "--check-config",
        f"--worker-pid={os.getpid()}",
        f"--cpu-seconds={7 * cpus}",
        # 1,000,000,000 bytes less 768 MiB.
        "--address-space=194693632",
        "--max-result-bytes=2000",
    ]


def test_a_parse_process_that_answers_ready_passes_the_check(tmp_path: Path) -> None:
    body = (
        "import sys\n"
        "assert sys.argv[1] == '--check-config'\n"
        'print(\'{"outcome": "ready"}\')\n'
    )

    checked(program(tmp_path, body))


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            'print(\'{"outcome": "memory_limit"}\')\n',
            "^WORKER_JOB_MEMORY: 1000000000 bytes are too few for the parse "
            "process, WORKER_PARSER '.*': its check, which runs with 768 MiB "
            "less, was refused an allocation$",
        ),
        (
            'print(\'{"outcome": "unready", "message": "no weights"}\')\n',
            "^WORKER_PARSER: the check of '.*' failed: no weights$",
        ),
        ("raise SystemExit(1)\n", "^WORKER_PARSER: .* exited with status 1"),
        ("print('{}')\n", "^WORKER_PARSER: .* exited with status 0"),
        ("import os\nos.abort()\n", "^WORKER_PARSER: .* ended by SIGABRT"),
    ],
)
def test_a_check_that_fails_names_the_variable_at_fault(
    body: str, expected: str, tmp_path: Path
) -> None:
    with pytest.raises(ParserCheckError, match=expected):
        checked(program(tmp_path, body), WORKER_JOB_MEMORY="1000000000")


def test_a_check_that_hangs_is_ended_long_before_a_job_would_be(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(parsing, "CHECK_TIME_LIMIT", 1)
    body = "import time\ntime.sleep(60)\n"
    started = time.monotonic()

    # The default time limit of a job is 1,800 s.
    with pytest.raises(
        ParserCheckError,
        match=r"^WORKER_PARSER: the check of '.*' failed: the parse process did not "
        r"answer within 1 s; too low a WORKER_JOB_MEMORY can hang it$",
    ):
        checked(program(tmp_path, body))

    assert time.monotonic() - started < 30


def test_a_check_of_a_path_that_cannot_be_run_names_worker_parser() -> None:
    with pytest.raises(ParserCheckError, match=r"^WORKER_PARSER: .*could not be"):
        checked("/no/such/program")


@pytest.mark.parametrize(("given", "got"), [(None, "2"), ("8", "8")])
def test_glibc_s_arenas_are_limited_unless_the_operator_says_how_many(
    given: str | None, got: str, tmp_path: Path
) -> None:
    body = (
        "import json, os\n"
        "print(json.dumps({'outcome': 'failed', 'code': 'environment', "
        "'message': os.environ['MALLOC_ARENA_MAX']}))\n"
    )
    environment = {"PATH": os.environ["PATH"]}
    if given is not None:
        environment["MALLOC_ARENA_MAX"] = given
    parser = ProcessParser(config_with(program(tmp_path, body)), environment)

    attempt = asyncio.run(parser.parse("job-1", b"%PDF-"))

    assert isinstance(attempt, ParseFailed)
    assert attempt.message == got
